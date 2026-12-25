"""Runner 收尾：结果解析、审查结论、子任务收尾、集成、终审、结果发布和续接投递。

runner.run 在进程监管结束后按 STEPS 的顺序调用，代码从原 run 逐字迁移。读写同一个上下文 ctx；
runner 的工具函数与对 Hub 的续跑、审查调用都经 deps 注入（见 runner._finish_deps），本模块不导入
agent_hub.hub、runner、server、web。退出码为零但缺证据、未合入、测试失败或审查过期均不能完成。
"""
from __future__ import annotations

import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

from .. import timeout_recovery
from ..errors import HubError

# 对 Hub 的审查与返工调用，由 runner 注入（runner 延迟导入 hub）
HOOKS = ("review_stale", "after_review", "start_review")
# runner 模块中被收尾步骤调用的名字；测试通过替换 runner 的这些名字注入故障
DEPS = (
    "_auth_failed", "_final_snapshot", "_find_kiro_session", "_finish_children", "_finish_planning", "_prior_units",
    "_schedule_incomplete", "_startup_offline", "_transient_error", "_wait", "read_result", "write_result",
)


def context(task_dir: Path, meta: dict, lead: bool, sup, outcome) -> SimpleNamespace:
    """收尾上下文：监管结果加上各步骤共享的中间值（main, next_change, output, result, status）。"""
    return SimpleNamespace(task_dir=task_dir, meta=meta, lead=lead, sup=sup, **vars(outcome),
                           main=None, next_change=None, output=None, result=None, status=None)


def settle_status(ctx, deps) -> None:
    """按监管结果确定初始状态、续接记录和超时说明；未登录时退出码为零也按失败处理。"""
    if ctx.sup.cancelled:
        ctx.status = "cancelled"
    elif ctx.timed_out:
        ctx.status = "timeout"
    else:
        ctx.status = "succeeded" if ctx.exit_code == 0 else "failed"
    ctx.result = {
        "status": ctx.status, "exit_code": ctx.exit_code,
        "duration_s": round(time.time() - ctx.started, 1), "finished_at": time.time(),
        # 各阶段时间：派发到 runner_started_at 为排队，到 worker_started_at 为准备，到 worker_exited_at 为执行（含续接与
        # 超时恢复），之后到 finished_at 为收尾。真实验收按执行阶段计算并发。
        "timing": {"runner_started_at": ctx.started, "worker_started_at": ctx.launched_at,
                   "worker_exited_at": ctx.exited_at},
    }
    if ctx.resumes:
        ctx.result["resumes"] = ctx.resumes
    if ctx.status == "timeout":
        ctx.result["error"] = f"执行超过 {ctx.meta['timeout_s']} 秒上限，已停止本次执行"
        if ctx.pause_reason:
            timeout_recovery.pause(ctx.result, ctx.task_dir, ctx.pause_reason)
    # 未登录时 worker 可能以退出码 0 结束但没有产出，此时按失败处理
    if ctx.status == "succeeded" and deps._auth_failed(ctx.task_dir):
        ctx.result["status"] = "failed"
        ctx.result["error"] = "worker 未登录或凭据无效（Authentication required），请先登录"


def parse_worker_output(ctx, deps) -> None:
    """解析 worker 输出：由适配器识别 CLI 报告的失败，记录用量和会话标识。"""
    ctx.output = None
    adapter = _adapter(ctx.meta.get("worker"))
    if adapter is not None and adapter.parse_on_finish:
        # 记下 worker 自己的会话 id（列表页显示、以后可用于续接）
        try:
            from agent_hub.workers import parse_output
            out_text = (ctx.task_dir / "stdout.log").read_text(encoding="utf-8", errors="replace")
            ctx.output = parse_output(ctx.meta["worker"], out_text)
            parsed = ctx.output["extra"]
            for field in ("usage", "total_cost_usd"):
                if parsed.get(field) is not None:
                    ctx.result[field] = parsed[field]
            ctx.sid = parsed.get("session_id")
            if ctx.sid:
                ctx.result["session_id"] = str(ctx.sid)
        except OSError:
            return
        try:  # 失败识别出错不能让结果写不出来，也不能当作成功
            adapter.failure(ctx.output, ctx.result, ctx.meta, ctx.task_dir)
        except OSError:
            pass
        except Exception as exc:  # noqa: BLE001
            ctx.result.update(status="failed", error=f"{adapter.label or adapter.name} 结果核对出错：{exc}")


def _adapter(name):
    from ..agents import AgentNotRegistered, get
    try:
        return get(name)
    except AgentNotRegistered:
        return None


def apply_recovery(ctx, deps) -> None:
    """续接未确认原会话时按失败处理；规划者完成后交接监工。"""
    if ctx.recovery_error and ctx.status not in ("timeout", "cancelled"):
        ctx.result.update(status="failed", error=ctx.recovery_error, session_id=ctx.sid)
    if ctx.meta.get("role") == "planner":
        ctx.result.update(deps._finish_planning(ctx.task_dir, ctx.meta, ctx.result))


def judge_review(ctx, deps) -> None:
    """独立审查的结论：格式校验、需要人决定的问题、送审后代码变化，以及自动返工。"""
    if ctx.meta.get("review_of") and ctx.result["status"] == "succeeded":
        # 审查不通过时自动交回 Kiro 修复；需要人决定的问题只记录
        try:
            from agent_hub.config import load_settings
            from agent_hub.workers import parse_output
            v = parse_output(ctx.meta["worker"], (ctx.task_dir / "stdout.log").read_text(encoding="utf-8", errors="replace"))["extra"].get("verdict")
            if v is None:
                ctx.result.update(status="failed", error="审查结论格式无效，请检查 verdict、issues 数组及问题严重度")
            else:
                if any(i["needs_human"] for i in v["issues"]):
                    ctx.result["needs_human"] = True
                ctx.result["verdict_value"] = v["verdict"]
                try:
                    stale = deps.review_stale(ctx.task_dir.name, load_settings())
                except Exception as exc:  # noqa: BLE001  复核出错不能默认通过
                    stale = f"无法复核送审后的代码摘要：{type(exc).__name__}: {exc}，已阻断交付"
                if stale:  # 送审后代码变化：结论不覆盖当前代码，不据此返工或交付
                    ctx.result["review_stale"] = stale
                else:
                    ctx.result.update(deps.after_review(ctx.task_dir.name, load_settings()))
        except Exception as exc:  # noqa: BLE001
            ctx.result["autofix_skipped"] = f"启动自动修复出错: {exc}"


def explain_kiro(ctx, deps) -> None:
    """记录 Kiro 会话，识别启动离线和网络中断，标出可续跑。"""
    if ctx.lead and ctx.meta.get("worker") == "kiro":
        ctx.session_id = ctx.session_id or deps._find_kiro_session(ctx.meta, strict=bool(ctx.pause_reason))
        if ctx.session_id:
            ctx.result["kiro_session_id"] = ctx.session_id
        if ctx.status == "failed" and deps._startup_offline(ctx.task_dir):
            # 启动时连不上服务，模型列表拿不到，CLI 会报“模型不存在”，容易误判成配置问题
            ctx.result["error"] = ("Kiro 启动时连不上服务（取不到 MCP 设置和模型列表），多半是网络或代理问题。"
                               "检查配置页的“Kiro 代理地址”是否可用，然后重新派发")
        elif ctx.status == "failed":
            reason = deps._transient_error(ctx.task_dir, 0)
            if reason:
                ctx.result["error"] = f"Kiro 网络中断：{reason}" + (f"（已自动续跑 {len(ctx.resumes)} 次）" if ctx.resumes else "")
                ctx.result["resumable"] = bool(ctx.session_id)


def collect_issues(ctx, deps) -> None:
    """解析汇报中的问题分级与验收证据，标出待人工决定或阻塞的问题。"""
    if (ctx.lead or ctx.meta.get("parent_id")) and not ctx.meta.get("review_of") and ctx.result["status"] == "succeeded":
        from agent_hub import issues
        from agent_hub.workers import parse_output
        if ctx.output is None:
            try:
                log = (ctx.task_dir / "stdout.log").read_text(encoding="utf-8", errors="replace")
                ctx.output = parse_output(ctx.meta["worker"], log)
            except OSError:
                ctx.output = {"text": ""}
        report = ctx.output["text"]
        items = issues.parse(report, lead=ctx.lead)
        if items:
            ctx.result["hub_issues"] = items
        if ctx.lead and ctx.meta.get("acceptance"):
            # 每轮只认本轮输出里的取证；未通过或缺证据都不能算完成
            from agent_hub import acceptance
            ctx.result["acceptance"], reason = acceptance.evaluate(ctx.meta["acceptance"], report)
            if reason:
                ctx.result.update(status="failed", error=reason)
        if ctx.lead:
            from agent_hub.decisions import needs_human
            if needs_human(report, items):  # 与待办聚合同一规则：环境阻塞不能假成功，notify 不升级
                ctx.result["needs_human"] = True
        else:
            for item in items:
                item["unit_ids"] = [ctx.meta.get("unit_id") or ctx.task_dir.name]
            if any(i["blocking"] for i in items):
                ctx.result["blocked_by_issue"] = True


def record_child(ctx, deps) -> None:
    """子任务收尾：失败反馈给主控，记录本轮改动的文件。"""
    if ctx.meta.get("parent_id") and not ctx.meta.get("review_of"):
        from agent_hub import feedback, review
        feedback.child_failure(ctx.task_dir, ctx.meta, ctx.result)
        if ctx.result["status"] == "succeeded" and ctx.meta.get("git_base"):
            try:
                ctx.result["changed_files"] = review.collect_changes(Path(ctx.meta["cwd"]), ctx.meta["git_base"])["files"]
            except (OSError, ValueError, subprocess.SubprocessError):
                ctx.result["changed_files"] = []


def close_children(ctx, deps) -> None:
    """主控收尾：关闭新派发入口，核对必需子任务、未合入成果和调度计划。"""
    if ctx.lead and not ctx.result.get("resumable"):
        children = deps._finish_children(ctx.task_dir)
        ctx.result.update(children)
        if children.get("failed_children"):
            paused = [tid for tid in children["failed_children"]
                      if deps.read_result(ctx.task_dir.parent / tid, strict=False).get("retry_pause")]
            if paused and not ctx.sup.cancelled:
                ctx.result.update(needs_human=True)
                ctx.result.setdefault("retry_pause", {"reason": "必需子任务已暂停，请人工核对", "attempts": paused})
        if children.get("pending_children") or children.get("failed_children"):
            if ctx.result["status"] == "succeeded":
                ctx.result["status"] = "failed"
            reason = "等待子任务停止超时" if children.get("pending_children") else "必需子任务未成功"
            ctx.result.setdefault("error", reason + "：" + ", ".join(children.get("pending_children") or children["failed_children"]))
        if children.get("unintegrated_children") and ctx.result["status"] == "succeeded":
            reasons = "；".join(f"{name}：{msg}" for name, msg in children["unintegrated_children"].items())
            ctx.result.update(status="failed", error="无法确认子任务已整合：" + reasons)
        if ctx.result["status"] == "succeeded":
            # KB-026：续跑轮次也要核对之前轮次未解决的必需单元；本轮已复核整合的历史成果不算
            try:
                unresolved = deps._prior_units(ctx.task_dir, ctx.result.get("reverified_children") or [])
            except Exception as exc:  # noqa: BLE001  核对出错不能让结果写不出来，记录后交给主任务视图与终审
                unresolved = []
                ctx.result["prior_units_skipped"] = f"无法核对之前轮次的子任务：{type(exc).__name__}: {exc}"
            if unresolved:
                ctx.result.update(status="failed", unresolved_units=unresolved,
                                  error="之前轮次的必需子任务仍未成功，请按原编号用 retry_of 重派：" + ", ".join(unresolved))
        incomplete = deps._schedule_incomplete(ctx.task_dir)
        if incomplete:
            ctx.result["incomplete_nodes"] = incomplete
            if ctx.result["status"] == "succeeded":
                ctx.result.update(status="failed", error="调度计划仍有未成功的节点：" + ", ".join(incomplete))
        if ctx.sup.cancelled:
            ctx.result["status"] = "cancelled"


def integrate(ctx, deps) -> None:
    """关闭在线决策，执行独立集成阶段（整合、仓库状态、构建、全量测试和复查）。"""
    if ctx.lead and (ctx.task_dir / "live-decisions.json").exists():
        from agent_hub import live_decisions
        live_decisions.close(ctx.task_dir, ctx.meta, ctx.result)
    if ctx.lead:
        # 独立集成阶段：子任务整合、仓库状态、构建、全量测试和复查；失败则不送审、不交付
        from agent_hub import integration

        try:
            integration.stage(ctx.task_dir, ctx.meta, ctx.result, start=ctx.sup.start, wait=deps._wait, deadline=ctx.deadline,
                              cancelled=lambda: ctx.sup.cancelled)
        except Exception as exc:  # noqa: BLE001  集成阶段出错不能让结果写不出来
            integration.crashed(ctx.result, exc)
        if ctx.sup.cancelled:
            ctx.result["status"] = "cancelled"


def archive_agent(ctx, deps) -> None:
    """保存任务专用 Agent 配置副本后删除原文件。"""
    if ctx.meta.get("agent_file"):
        # 本任务专用的 agent 配置只在运行期间需要；保留一份副本在任务目录里便于事后查看权限
        agent = Path(ctx.meta["agent_file"])
        try:
            (ctx.task_dir / "agent.json").write_bytes(agent.read_bytes())
            agent.unlink()
        except OSError:
            pass


def queue_change(ctx, deps) -> None:
    """检查已确认的追加需求，需要续接时跳过本轮终审。"""
    ctx.next_change = False
    if ctx.lead and ctx.result["status"] == "succeeded" and not ctx.result.get("needs_human"):
        from agent_hub import changes as amendments
        ctx.main = ctx.meta.get("main_id") or ctx.task_dir.name
        pending_file = ctx.task_dir.parent.parent / "changes" / ctx.main / "changes.json"
        if pending_file.is_file():
            try:
                ctx.next_change = amendments.queued(pending_file)
                if ctx.next_change:
                    ctx.result["review_skipped"] = "已确认追加需求，由下一轮集成后统一送审"
            except amendments.ChangeError as exc:
                ctx.result.update(status="failed", error=str(exc))


def request_review(ctx, deps) -> None:
    """保存交付快照并启动独立审查。"""
    if ctx.lead and not ctx.meta.get("review_of") and ctx.result["status"] == "succeeded" and not ctx.result.get("review_skipped"):
        # 集成检查通过、准备送审：给最终交付状态再存一个快照；失败只提示，不改任务状态
        deps._final_snapshot(ctx.meta, ctx.result)
    if ctx.lead and ctx.result["status"] == "succeeded" and not ctx.result.get("review_skipped"):
        # 独立审查：用另一个模型家族、新的上下文看 diff；失败只记录原因，不影响 Kiro 任务本身的状态
        try:
            from agent_hub.config import load_settings
            # 有验收清单时把本轮初审证据一并送审（result.json 此时尚未写出）
            extra = (ctx.result,) if ctx.meta.get("acceptance") else ()
            ctx.result.update(deps.start_review(ctx.task_dir.name, load_settings(), *extra))
        except Exception as exc:  # noqa: BLE001  审查出错不能让结果写不出来
            ctx.result["review_skipped"] = f"启动审查出错: {exc}"


def check_repo(ctx, deps) -> None:
    """与派发前快照对比，提示分支切换、提交丢失和用户原有改动被修改。"""
    if ctx.lead and ctx.meta.get("snapshot"):
        # 和派发前的快照对比：分支被切换、提交丢失、用户原有的未提交改动被改动，都提示并给出恢复命令
        try:
            from agent_hub import snapshot
            changes = snapshot.check(Path(ctx.meta["cwd"]), ctx.meta["snapshot"])
            if changes["warnings"]:
                ctx.result["repo_changes"] = changes
        except Exception as exc:  # noqa: BLE001
            ctx.result["repo_changes"] = {"warnings": [f"检查仓库状态出错: {exc}"], "restore": []}


def publish(ctx, deps) -> None:
    """写入最终结果，停止巡检。"""
    ctx.result.update(finished_at=time.time(), duration_s=round(time.time() - ctx.started, 1))
    if ctx.patrol_tick:
        ctx.patrol_tick.stop(ctx.result["status"])
    deps.write_result(ctx.task_dir, ctx.result)


def record_delivery(task_dir, kind: str, error: str) -> None:
    """发布后的投递结果（追加需求续接等）单独追加记录，不改写已发布的执行结果。"""
    import json
    import time
    from agent_hub.infrastructure.storage import atomic_write
    path = task_dir / "deliveries.json"
    try:
        events = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        events = []
    events.append({"at": time.time(), "kind": kind, "error": error[:1000]})
    atomic_write(path, json.dumps(events[-50:], ensure_ascii=False, indent=2))


def deliver(ctx, deps) -> None:
    """结果发布后投递追加需求和人工决定。"""
    if ctx.next_change:
        from agent_hub import changes as amendments
        from agent_hub.config import load_settings
        from dataclasses import replace
        try:
            amendments.deliver(replace(load_settings(), home=ctx.task_dir.parent.parent), ctx.main, ctx.task_dir.name)
        except (ValueError, OSError, KeyError, HubError) as exc:
            # C7：result.json 已发布，不再改写；续接失败单独记入 deliveries.json，变更仍保持待投递，可在页面重投。
            # 继续处理待投递的人工决定。
            record_delivery(ctx.task_dir, "change", f"追加需求续接失败，请核对变更记录后重投：{exc}")
    ctx.main = ctx.meta.get("main_id")
    if ctx.main and (ctx.task_dir.parent.parent / "decisions" / (ctx.main + ".json")).exists():
        from agent_hub import intervention
        from agent_hub.config import load_settings
        from dataclasses import replace
        intervention.drain(replace(load_settings(), home=ctx.task_dir.parent.parent), ctx.main)


STEPS = (settle_status, parse_worker_output, apply_recovery, judge_review, explain_kiro, collect_issues, record_child, close_children, integrate, archive_agent, queue_change, request_review, check_repo, publish, deliver,)
