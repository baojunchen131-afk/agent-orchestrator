"""独立的后台进程：执行一个任务目录里描述的命令，并写回结果。

由 hub.delegate 以新会话（start_new_session）启动，因此 MCP server 重启
不会打断正在运行的 worker。用法：python -m agent_hub.runner <task_dir>
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

from . import timeout_recovery
from .infrastructure.locking import exclusive_lock
from .tasks.repository import read_meta, read_result, write_result

from .execution import supervisor
# 兼容旧引用：进程监管工具已迁到 execution/supervisor.py
from .execution.supervisor import (KILL_GRACE_S, MAX_RESUMES, MIN_RESUME_LEFT_S, _find_kiro_session,  # noqa: F401
                                   _group_exited, _patrol_ticker, _PatrolTicker, _startup_offline, _strip_resume,
                                   _transient_error, _wait, revert_handover, stop_group, write_json)


def run(task_dir: Path) -> int:
    meta = read_meta(task_dir)
    from agent_hub.routing import lead as is_lead
    lead = is_lead(meta)
    sup = supervisor.Supervisor(task_dir)
    outcome = supervisor.supervise(sup, task_dir, meta, lead)
    if isinstance(outcome, int):
        return outcome  # 启动前取消或无法启动，结果已写出
    started, deadline, resumes, patrol_tick = outcome.started, outcome.deadline, outcome.resumes, outcome.patrol_tick
    exit_code, timed_out, recovery_error = outcome.exit_code, outcome.timed_out, outcome.recovery_error
    pause_reason, session_id, sid = outcome.pause_reason, outcome.session_id, outcome.sid

    if sup.cancelled:
        status = "cancelled"
    elif timed_out:
        status = "timeout"
    else:
        status = "succeeded" if exit_code == 0 else "failed"
    result = {
        "status": status, "exit_code": exit_code,
        "duration_s": round(time.time() - started, 1), "finished_at": time.time(),
    }
    if resumes:
        result["resumes"] = resumes
    if status == "timeout":
        result["error"] = f"执行超过 {meta['timeout_s']} 秒上限，已停止本次执行"
        if pause_reason:
            timeout_recovery.pause(result, task_dir, pause_reason)
    # 未登录时 worker 可能以退出码 0 结束但没有产出，此时按失败处理
    if status == "succeeded" and _auth_failed(task_dir):
        result["status"] = "failed"
        result["error"] = "worker 未登录或凭据无效（Authentication required），请先登录"
    output = None
    if meta.get("worker") in ("workbuddy", "claude", "dsh", "codex"):
        # 记下 worker 自己的会话 id（列表页显示、以后可用于续接）
        try:
            from agent_hub.workers import parse_output
            out_text = (task_dir / "stdout.log").read_text(encoding="utf-8", errors="replace")
            output = parse_output(meta["worker"], out_text)
            parsed = output["extra"]
            if result["status"] == "succeeded" and (
                (meta["worker"] == "workbuddy" and parsed.get("is_error") is True)
                or (meta["worker"] == "dsh" and parsed.get("finish_reason") == "error")
            ):
                reason = output["text"].strip()[:1000] or "CLI 返回错误标记"
                result.update(status="failed", error=f"{meta['worker']} 执行失败：{reason}")
            if meta["worker"] == "codex" and status == "timeout":
                if "request timed out" in str(parsed.get("codex_error", "")).lower():
                    result["error"] += "。Codex 报告请求超时，请检查网络连接"
            if meta["worker"] == "codex" and result["status"] in ("succeeded", "failed"):
                if result["status"] == "succeeded" and parsed.get("codex_error"):
                    result.update(status="failed", error=parsed["codex_error"])
                elif result["status"] == "failed" and meta.get("parent_id"):
                    errors = (task_dir / "stderr.log").read_text(errors="replace")
                    if "initialize in-process app-server" in errors and "Operation not permitted" in errors:
                        result["error"] = "Codex 在主控沙箱内初始化失败，请使用 Hub 直接派发，避免重复重试"
            if meta["worker"] == "claude" and result["status"] == "succeeded":
                if parsed.get("is_error") is not False or not output["text"].strip():
                    result.update(status="failed", error="百炼执行失败或未返回有效的 CLI 结果")
            for field in ("usage", "total_cost_usd"):
                if parsed.get(field) is not None:
                    result[field] = parsed[field]
            sid = parsed.get("session_id")
            if sid:
                result["session_id"] = str(sid)
        except OSError:
            pass
    if recovery_error and status not in ("timeout", "cancelled"):
        result.update(status="failed", error=recovery_error, session_id=sid)
    if meta.get("role") == "planner":
        result.update(_finish_planning(task_dir, meta, result))
    if meta.get("review_of") and result["status"] == "succeeded":
        # 审查不通过时自动交回 Kiro 修复；需要人决定的问题只记录
        try:
            from agent_hub import hub
            from agent_hub.config import load_settings
            from agent_hub.workers import parse_output
            v = parse_output(meta["worker"], (task_dir / "stdout.log").read_text(encoding="utf-8", errors="replace"))["extra"].get("verdict")
            if v is None:
                result.update(status="failed", error="审查结论格式无效，请检查 verdict、issues 数组及问题严重度")
            else:
                if any(i["needs_human"] for i in v["issues"]):
                    result["needs_human"] = True
                result["verdict_value"] = v["verdict"]
                try:
                    stale = hub.review_stale(task_dir.name, load_settings())
                except Exception as exc:  # noqa: BLE001  复核出错不能默认通过
                    stale = f"无法复核送审后的代码摘要：{type(exc).__name__}: {exc}，已阻断交付"
                if stale:  # 送审后代码变化：结论不覆盖当前代码，不据此返工或交付
                    result["review_stale"] = stale
                else:
                    result.update(hub.after_review(task_dir.name, load_settings()))
        except Exception as exc:  # noqa: BLE001
            result["autofix_skipped"] = f"启动自动修复出错: {exc}"
    if lead and meta.get("worker") == "kiro":
        session_id = session_id or _find_kiro_session(meta, strict=bool(pause_reason))
        if session_id:
            result["kiro_session_id"] = session_id
        if status == "failed" and _startup_offline(task_dir):
            # 启动时连不上服务，模型列表拿不到，CLI 会报“模型不存在”，容易误判成配置问题
            result["error"] = ("Kiro 启动时连不上服务（取不到 MCP 设置和模型列表），多半是网络或代理问题。"
                               "检查配置页的“Kiro 代理地址”是否可用，然后重新派发")
        elif status == "failed":
            reason = _transient_error(task_dir, 0)
            if reason:
                result["error"] = f"Kiro 网络中断：{reason}" + (f"（已自动续跑 {len(resumes)} 次）" if resumes else "")
                result["resumable"] = bool(session_id)
    if (lead or meta.get("parent_id")) and not meta.get("review_of") and result["status"] == "succeeded":
        from agent_hub import issues
        from agent_hub.workers import parse_output
        from agent_hub.decisions import report_human_items
        if output is None:
            try:
                log = (task_dir / "stdout.log").read_text(encoding="utf-8", errors="replace")
                output = parse_output(meta["worker"], log)
            except OSError:
                output = {"text": ""}
        report = output["text"]
        items = issues.parse(report, lead=lead)
        if items:
            result["hub_issues"] = items
        if lead and meta.get("acceptance"):
            # 每轮只认本轮输出里的取证；未通过或缺证据都不能算完成
            from agent_hub import acceptance
            result["acceptance"], reason = acceptance.evaluate(meta["acceptance"], report)
            if reason:
                result.update(status="failed", error=reason)
        if lead:
            if report_human_items(report) or any(i["action"] in ("user", "approval") for i in items):
                result["needs_human"] = True
        else:
            for item in items:
                item["unit_ids"] = [meta.get("unit_id") or task_dir.name]
            if any(i["blocking"] for i in items):
                result["blocked_by_issue"] = True
    if meta.get("parent_id") and not meta.get("review_of"):
        from agent_hub import feedback, review
        feedback.child_failure(task_dir, meta, result)
        if result["status"] == "succeeded" and meta.get("git_base"):
            try:
                result["changed_files"] = review.collect_changes(Path(meta["cwd"]), meta["git_base"])["files"]
            except (OSError, ValueError, subprocess.SubprocessError):
                result["changed_files"] = []
    if lead and not result.get("resumable"):
        children = _finish_children(task_dir)
        result.update(children)
        if children.get("failed_children"):
            paused = [tid for tid in children["failed_children"]
                      if read_result(task_dir.parent / tid, strict=False).get("retry_pause")]
            if paused and not sup.cancelled:
                result.update(needs_human=True)
                result.setdefault("retry_pause", {"reason": "必需子任务已暂停，请人工核对", "attempts": paused})
        if children.get("pending_children") or children.get("failed_children"):
            if result["status"] == "succeeded":
                result["status"] = "failed"
            reason = "等待子任务停止超时" if children.get("pending_children") else "必需子任务未成功"
            result.setdefault("error", reason + "：" + ", ".join(children.get("pending_children") or children["failed_children"]))
        if children.get("unintegrated_children") and result["status"] == "succeeded":
            reasons = "；".join(f"{name}：{msg}" for name, msg in children["unintegrated_children"].items())
            result.update(status="failed", error="无法确认子任务已整合：" + reasons)
        incomplete = _schedule_incomplete(task_dir)
        if incomplete:
            result["incomplete_nodes"] = incomplete
            if result["status"] == "succeeded":
                result.update(status="failed", error="调度计划仍有未成功的节点：" + ", ".join(incomplete))
        if sup.cancelled:
            result["status"] = "cancelled"
    if lead and (task_dir / "live-decisions.json").exists():
        from agent_hub import live_decisions
        live_decisions.close(task_dir, meta, result)
    if lead:
        # 独立集成阶段：子任务整合、仓库状态、构建、全量测试和复查；失败则不送审、不交付
        from agent_hub import integration


        try:
            integration.stage(task_dir, meta, result, start=sup.start, wait=_wait, deadline=deadline,
                              cancelled=lambda: sup.cancelled)
        except Exception as exc:  # noqa: BLE001  集成阶段出错不能让结果写不出来
            integration.crashed(result, exc)
        if sup.cancelled:
            result["status"] = "cancelled"
    if meta.get("agent_file"):
        # 本任务专用的 agent 配置只在运行期间需要；保留一份副本在任务目录里便于事后查看权限
        agent = Path(meta["agent_file"])
        try:
            (task_dir / "agent.json").write_bytes(agent.read_bytes())
            agent.unlink()
        except OSError:
            pass
    next_change = False
    if lead and result["status"] == "succeeded" and not result.get("needs_human"):
        from agent_hub import changes as amendments, hub
        main = meta.get("main_id") or task_dir.name
        pending_file = task_dir.parent.parent / "changes" / main / "changes.json"
        if pending_file.is_file():
            try:
                next_change = amendments.queued(pending_file)
                if next_change:
                    result["review_skipped"] = "已确认追加需求，由下一轮集成后统一送审"
            except amendments.ChangeError as exc:
                result.update(status="failed", error=str(exc))
    if lead and not meta.get("review_of") and result["status"] == "succeeded" and not result.get("review_skipped"):
        # 集成检查通过、准备送审：给最终交付状态再存一个快照；失败只提示，不改任务状态
        _final_snapshot(meta, result)
    if lead and result["status"] == "succeeded" and not result.get("review_skipped"):
        # 独立审查：用另一个模型家族、新的上下文看 diff；失败只记录原因，不影响 Kiro 任务本身的状态
        try:
            from agent_hub import hub
            from agent_hub.config import load_settings
            # 有验收清单时把本轮初审证据一并送审（result.json 此时尚未写出）
            extra = (result,) if meta.get("acceptance") else ()
            result.update(hub.start_review(task_dir.name, load_settings(), *extra))
        except Exception as exc:  # noqa: BLE001  审查出错不能让结果写不出来
            result["review_skipped"] = f"启动审查出错: {exc}"
    if lead and meta.get("snapshot"):
        # 和派发前的快照对比：分支被切换、提交丢失、用户原有的未提交改动被改动，都提示并给出恢复命令
        try:
            from agent_hub import snapshot
            changes = snapshot.check(Path(meta["cwd"]), meta["snapshot"])
            if changes["warnings"]:
                result["repo_changes"] = changes
        except Exception as exc:  # noqa: BLE001
            result["repo_changes"] = {"warnings": [f"检查仓库状态出错: {exc}"], "restore": []}
    result.update(finished_at=time.time(), duration_s=round(time.time() - started, 1))
    if patrol_tick:
        patrol_tick.stop(result["status"])
    write_result(task_dir, result)
    if next_change:
        from agent_hub.config import load_settings
        from dataclasses import replace
        try:
            amendments.deliver(replace(load_settings(), home=task_dir.parent.parent), main, task_dir.name)
        except (ValueError, OSError, KeyError, hub.HubError) as exc:
            # 结果发布后变更文件仍可能损坏，继续处理待投递的人工决定。
            result["review_skipped"] = f"追加需求续接失败，请核对变更记录：{exc}"
            write_result(task_dir, result)
    main = meta.get("main_id")
    if main and (task_dir.parent.parent / "decisions" / (main + ".json")).exists():
        from agent_hub import intervention
        from agent_hub.config import load_settings
        from dataclasses import replace
        intervention.drain(replace(load_settings(), home=task_dir.parent.parent), main)
    return 0


def _final_snapshot(meta: dict, result: dict) -> None:
    """主控收尾快照：只在派发前快照有效时存，且项目路径必须仍是原始仓库（不能是工作树或别的仓库）。"""
    snap = meta.get("snapshot")
    if not (isinstance(snap, dict) and all(isinstance(snap.get(k), str) and snap[k] for k in ("root", "commit", "ref"))):
        return  # 非 Git 或旧任务：没有可对照的派发前快照
    try:
        from agent_hub import snapshot
        workdir = Path(meta["cwd"])
        root = Path(snap["root"]).resolve()
        top = Path(snapshot._git(workdir, "rev-parse", "--show-toplevel").strip()).resolve()
        git_dir = Path(snapshot._git(workdir, "rev-parse", "--absolute-git-dir").strip()).resolve()
        common = snapshot._git(workdir, "rev-parse", "--git-common-dir").strip()
        common = Path(common) if Path(common).is_absolute() else workdir / common
        if top != root or git_dir != common.resolve():
            raise ValueError(f"项目路径 {workdir} 已不是派发时的原始仓库 {root}")
        final = snapshot.take(workdir, meta["id"] + "-final")
        if not final:
            raise ValueError("目标目录读不到 Git 提交")
        if Path(final["root"]).resolve() != root:
            raise ValueError(f"快照仓库 {final['root']} 与原始仓库 {root} 不一致")
        result["final_snapshot"] = final
    except Exception as exc:  # noqa: BLE001  快照失败不阻断任务，只留提示
        result["final_snapshot_error"] = f"收尾快照未保存：{exc}"


def _finish_planning(task_dir: Path, meta: dict, result: dict) -> dict:
    """规划者退出后：校验执行计划，成功才由 Hub 启动监工；任何失败都不启动监工，原因写进结果。"""
    if result["status"] != "succeeded":
        return {"supervisor_skipped": "规划未成功，没有启动监工"}
    try:
        from agent_hub import hub, stages
        from agent_hub.config import load_settings
        from agent_hub.workers import parse_output
        text = parse_output(meta["worker"], (task_dir / "stdout.log").read_text(encoding="utf-8", errors="replace"))["text"]
        plan, reason = stages.parse_plan(text)
        if plan is None:
            return {"status": "failed", "error": f"规划输出不是可验证的执行计划：{reason}",
                    "supervisor_skipped": "执行计划无效，没有启动监工"}
        started = hub.start_supervisor(task_dir.name, plan, load_settings())
    except Exception as exc:  # noqa: BLE001  结果必须写得出来
        return {"status": "failed", "error": f"监工启动失败：{exc}"}
    out = {"execution_plan": plan, **started}
    if started.get("supervisor_error"):
        out.update(status="failed", error=started["supervisor_error"])
    return out


def _pending_integrations(task_dir):
    """普通续跑只复核同一工作区、同一祖先链中明确未合入的隔离成果。"""
    from .tasks.repository import TASK_ID_RE
    from .tasks.query import safe_meta as _safe_meta, status as _status

    current = _safe_meta(task_dir)
    prior = current.get("continue_of")
    ancestors, pending, checked = set(), set(), set()
    while isinstance(prior, str) and TASK_ID_RE.fullmatch(prior) and prior not in ancestors:
        directory = task_dir.parent / prior
        meta = _safe_meta(directory)
        if meta.get("cwd") != current.get("cwd") or meta.get("main_id") != current.get("main_id"):
            break
        ancestors.add(prior)
        result = _status(directory)
        verified = result.get("reverified_children")
        if result.get("status") == "succeeded" and isinstance(verified, list):
            checked.update(key for key in verified if isinstance(key, str))
        missing = result.get("unintegrated_children")
        if isinstance(missing, dict):
            pending.update(missing.keys() - checked)
        prior = meta.get("continue_of")
    for name in pending:
        if not TASK_ID_RE.fullmatch(name):
            continue
        child = task_dir.parent / name
        meta = _safe_meta(child)
        if (meta.get("parent_id") in ancestors and meta.get("isolated_child")
                and not meta.get("optional") and _status(child)["status"] == "succeeded"):
            yield name, meta


def _finish_children(task_dir: Path) -> dict:
    from .tasks.query import safe_meta as _safe_meta, status as _status
    from .tasks.ownership import owned_children
    from . import workspace

    # 与派发共享锁，关闭入口后不会再有新子任务落在扫描窗口之外。
    with exclusive_lock(task_dir.parent / ".lock"):
        (task_dir / "closing").touch()
        # 包括续跑时从中断主控接管的子任务，它们保留原 parent_id
        children = owned_children(task_dir.name, task_dir.parent)

    pending = set()
    for name in children:
        child = task_dir.parent / name
        if _status(child)["status"] != "running":
            continue
        pending.add(name)
        (child / "cancel_requested").touch()
        try:
            os.kill(int((child / "runner.pid").read_text()), signal.SIGTERM)
        except (OSError, ValueError):
            pass  # 尚无 PID 时，Runner 启动后会先检查取消标记。
    stopped = sorted(pending)
    deadline = time.monotonic() + KILL_GRACE_S + 6
    while pending and time.monotonic() < deadline:
        pending = {name for name in pending if _status(task_dir.parent / name)["status"] == "running"}
        if pending:
            time.sleep(0.05)

    succeeded = {name for name in children if _status(task_dir.parent / name)["status"] == "succeeded"}
    resolved = set(succeeded)
    for name in succeeded:
        while (name := children[name].get("retry_of")) in children and name not in resolved:
            resolved.add(name)
    failed = sorted(name for name, meta in children.items() if not meta.get("optional") and name not in resolved)
    from . import recovery
    scope = recovery.for_lead(task_dir, _safe_meta(task_dir)) or {}
    superseded = {meta.get("retry_of") for meta in children.values()}
    for uid, spec in scope.items():
        if spec["optional"]:
            continue
        retries = [name for name, meta in children.items() if meta.get("unit_id") == uid
                   and meta.get("retry_of") == spec["retry_of"]]
        if not retries:
            failed.append(spec["retry_of"])
        elif not any(meta.get("unit_id") == uid and name in succeeded
                     and not _status(task_dir.parent / name).get("blocked_by_issue")
                     and name not in superseded for name, meta in children.items()):
            failed.extend(name for name in retries if name not in failed)
    unintegrated = {}
    recheck = dict(_pending_integrations(task_dir))
    for name in sorted(succeeded | recheck.keys()):
        meta = children.get(name) or recheck[name]
        if not meta.get("isolated_child") or meta.get("optional"):
            continue
        try:
            root = Path(_safe_meta(task_dir)["cwd"])
            workspace.verify_integration(root, task_dir.parent / name, Path(meta["cwd"]))
        except (KeyError, ValueError, OSError, subprocess.SubprocessError) as exc:
            unintegrated[name] = str(exc)
    outcomes = {"reverified_children": sorted(recheck.keys() - unintegrated.keys()),
                "unintegrated_children": unintegrated, "cancelled_children": stopped,
                "pending_children": sorted(pending), "failed_children": failed}
    return {key: value for key, value in outcomes.items() if value}


def _schedule_incomplete(task_dir: Path) -> list[str]:
    """主控目录有 schedule.json 时，由调度器给出未成功的节点；没有文件不导入调度器。"""
    if not (task_dir / "schedule.json").exists():
        return []
    try:
        from agent_hub import scheduler
        nodes = scheduler.incomplete(task_dir)
    except Exception as exc:  # noqa: BLE001  无法确认调度完成时按未完成处理
        return [f"无法读取调度状态：{type(exc).__name__}: {exc}"]
    if not isinstance(nodes, (list, tuple)):
        return ["无法读取调度状态：返回值不是节点列表"]
    return [str(n) for n in nodes]


def _auth_failed(task_dir: Path) -> bool:
    try:
        stdout = (task_dir / "stdout.log").read_text(encoding="utf-8", errors="replace")
        stderr = (task_dir / "stderr.log").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return not stdout.strip() and "authentication required" in stderr.lower()


def main(task_dir: Path) -> int:
    try:
        return run(task_dir)
    except BaseException:
        # 异常退出且没写结果：撤销移交，避免子任务归属停在已退出的主控上
        if not (task_dir / "result.json").exists():
            try:
                revert_handover(task_dir, read_meta(task_dir))
            except (OSError, ValueError):
                pass
        raise
    finally:
        _refresh_plan(task_dir)


def _refresh_plan(task_dir: Path) -> None:
    """任务结束后按真实记录刷新所属主控链的计划；失败不影响结果。"""
    try:
        from agent_hub import plan
        plan.refresh_task(task_dir.parent, task_dir.name)
        # 规划者不属于主控链；它的结果（执行计划）写进所启动监工的链计划
        supervisor = read_result(task_dir).get("supervisor_id")
        if supervisor:
            plan.refresh_task(task_dir.parent, supervisor)
    except Exception:  # noqa: BLE001
        pass


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1])))
