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

from .infrastructure.locking import exclusive_lock
from .tasks.repository import read_meta, read_result, write_result  # noqa: F401  write_result 经 _finish_deps 注入

from types import SimpleNamespace

from .execution import finish, supervisor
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
    ctx, deps = finish.context(task_dir, meta, lead, sup, outcome), _finish_deps()
    # 收尾顺序：结果判定 → 审查结论 → 子任务与主控核对 → 集成 → 终审 → 发布 → 投递（见 finish.STEPS）
    finish.settle_status(ctx, deps)
    finish.parse_worker_output(ctx, deps)
    finish.apply_recovery(ctx, deps)
    finish.judge_review(ctx, deps)
    finish.explain_kiro(ctx, deps)
    finish.collect_issues(ctx, deps)
    finish.record_child(ctx, deps)
    finish.close_children(ctx, deps)
    finish.integrate(ctx, deps)
    finish.archive_agent(ctx, deps)
    finish.queue_change(ctx, deps)
    finish.request_review(ctx, deps)
    finish.check_repo(ctx, deps)
    finish.publish(ctx, deps)
    finish.deliver(ctx, deps)
    return 0


def _finish_deps() -> SimpleNamespace:
    """收尾依赖：调用时取 runner 当前的函数（保留测试替换点），审查与返工经 Hub 执行。"""
    hooks = {"review_stale": _review_stale, "after_review": _after_review, "start_review": _start_review}
    return SimpleNamespace(**{name: globals()[name] for name in finish.DEPS}, **hooks)


def _review_stale(task_id, settings):
    from agent_hub import hub
    return hub.review_stale(task_id, settings)


def _after_review(task_id, settings):
    from agent_hub import hub
    return hub.after_review(task_id, settings)


def _start_review(task_id, settings, *extra):
    from agent_hub import hub
    return hub.start_review(task_id, settings, *extra)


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
    redone = _redone(task_dir.parent, pending)
    for name in pending:
        if not TASK_ID_RE.fullmatch(name) or name in redone:  # 已按原编号重做成功的旧成果不再核对（KB-031）
            continue
        child = task_dir.parent / name
        meta = _safe_meta(child)
        if (meta.get("parent_id") in ancestors and meta.get("isolated_child")
                and not meta.get("optional") and _status(child)["status"] == "succeeded"):
            yield name, meta


def _redone(root: Path, names) -> set:
    """names 中已有以 retry_of 指向它、并且执行成功的重做任务的那些编号。"""
    from .tasks import repository
    from .tasks.query import safe_meta as _safe_meta, status as _status
    names = set(names)
    if not names:
        return set()
    return {meta["retry_of"] for d in repository.iter_task_dirs(root)
            if (meta := _safe_meta(d)).get("retry_of") in names and _status(d)["status"] == "succeeded"}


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


def _prior_units(task_dir: Path, verified=()) -> list[str]:
    """用户手动续跑的轮次收尾时，主任务中仍未解决、且不由本轮负责的必需单元（KB-026）。

    只检查网页发起的普通续跑：接管续跑（adopts）、自动返工与决策恢复（带恢复范围）、人工归还由移交与恢复范围核对，
    范围外的单元本来就不允许在这些轮次重派。verified 是本轮收尾已复核整合的历史隔离成果（reverified_children）。
    隔离单元的当前执行已成功时直接核对其成果是否已在主工作区，上一轮主控失败不影响已整合的成果。
    主任务无法确定时返回空列表；其他异常向上抛出，由收尾步骤记录。
    """
    from dataclasses import replace
    from .config import load_settings
    from .errors import HubError
    from .tasks.ownership import owned_children
    from . import main_detail, workspace
    meta = read_meta(task_dir)
    if (meta.get("source") != "web" or not meta.get("continue_of") or meta.get("adopts") or not meta.get("main_id")
            or meta.get("recovery") is not None or meta.get("decision_batch")):
        return []
    try:
        row = main_detail.find(replace(load_settings(), home=task_dir.parent.parent), meta["main_id"])
    except HubError:
        return []
    owned = set(owned_children(task_dir.name, task_dir.parent))
    unresolved = []
    for unit in row.get("units", []):
        tid = unit.get("task_id")
        if unit.get("optional") or unit.get("done") or unit.get("status") == "running" or tid in owned or tid in set(verified):
            continue
        child = task_dir.parent / tid
        child_meta = read_meta(child, strict=False)
        if unit.get("status") == "succeeded" and child_meta.get("isolated_child") and not unit.get("needs_human"):
            try:  # 已成功的隔离成果：以主工作区的实际内容为准
                workspace.verify_integration(Path(meta["cwd"]), child, Path(child_meta["cwd"]))
                continue
            except (KeyError, ValueError, OSError, subprocess.SubprocessError):
                pass
        unresolved.append(unit["unit_id"])
    return sorted(unresolved)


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
