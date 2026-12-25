"""派发的锁内阶段：复核（名额与续跑、预算、父任务）、准备工作区、准备任务文件、发布记录、启动 Runner。

由 hub.delegate 在派发锁和 ExitStack 内按顺序调用，代码从原 delegate 逐字迁移。失败清理沿用 ExitStack：
各步骤登记回滚回调，成功启动后由调用方 pop_all。不要在这里等待模型、长时间测试或终审。
读取任务记录、统计并发和启动进程的函数经 deps 调用 hub 传入的当前实现，测试对 hub 的替换仍然生效。
本模块不导入 agent_hub.hub、runner、server、web。
"""
from __future__ import annotations

import json
import os
import secrets
import subprocess
import sys
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

from .. import (acceptance as accept, agents, bailian, budgets, codex, integration, lifecycle, main_tasks, patrol, review, routing,
                sandbox, snapshot, stages, workspace)
from ..errors import (BudgetExceeded, CapacityExceeded, HubError, InvalidRequest, LaunchFailed,  # noqa: F401
                      WorkspaceConflict)
from ..tasks import repository
from ..tasks.ownership import HANDOVER

# hub 模块中被锁内步骤调用的名字。hub 的对应导入不能删除，测试也通过替换这些名字注入故障
DEPS = (
    "_autofix_dispatched", "_check_session_free", "_claude_path_env", "_discard_unpublished",
    "_dispatch_failed", "_handover_target", "_kiro_base_env", "_rollback_tree", "_safe_meta", "_status",
    "atomic_write", "build_command", "check_not_protected", "check_owner", "child_owner",
    "kiro_continue_prompt", "kiro_env", "kiro_prompt", "kiro_resume_argv", "merge_env", "owned_children",
    "protected_dirs", "running_count", "task_agent_name", "task_path", "tasks_dir", "worker_env",
    "write_task_agent",
)


def deps_of(namespace: dict) -> SimpleNamespace:
    """从 hub 模块当前的全局名字取依赖，调用时求值。"""
    return SimpleNamespace(**{name: namespace[name] for name in DEPS})


def reserve(ctx, deps) -> None:
    """锁内复核规划取消和并发名额，生成任务编号，核对续跑会话、决策批次、接管与移交对象。"""
    if ctx.planned and (deps.tasks_dir(ctx.settings) / ctx.planned["task_id"] / "cancel_requested").exists():
        raise InvalidRequest("规划任务已取消，不再启动监工")
    if (ctx.controller or ctx.stage) and deps.running_count(ctx.settings, kiro=True, exclude=(ctx.planned or {}).get("task_id")) >= ctx.settings.max_kiro_running:
        raise CapacityExceeded(f"百炼 / Codex / Kiro 主控共享并发已达上限 {ctx.settings.max_kiro_running}，请等待已有任务结束")
    if not ctx.controller and not ctx.stage and not ctx.review_of and deps.running_count(ctx.settings, kiro=False) >= ctx.settings.max_running:
        raise CapacityExceeded(f"同时运行的百炼 / Codex / dsh / WorkBuddy 任务已达上限 {ctx.settings.max_running}，请等待已有任务结束")
    ctx.task_id = f"{time.strftime('%Y%m%d-%H%M%S')}-{ctx.worker}-{secrets.token_hex(3)}"
    ctx.task_dir = deps.tasks_dir(ctx.settings) / ctx.task_id
    ctx.project = Path((ctx.continue_info or {}).get("project", ctx.workdir))
    ctx.returning = (ctx.continue_info or {}).get("return_ticket")
    ctx.adopts = None
    ctx.takeover_hint = ""
    ctx.recovery_scope = (ctx.continue_info or {}).get("repair_scope")
    ctx.retry_spec = None
    if ctx.continue_info:
        if ctx.continue_info.get("decision_batch"):
            from .. import intervention
            ctx.recovery_scope = intervention.check_target(ctx.settings, ctx.continue_info["task_id"], ctx.continue_info["decision_batch"])
        deps._check_session_free(ctx.worker, ctx.continue_info, ctx.settings)
        ctx.prior_dir = deps.task_path(ctx.continue_info["task_id"], ctx.settings)
        ctx.timeout_retries = deps._safe_meta(ctx.prior_dir).get("timeout_retries", ctx.timeout_retries)
        if ctx.returning:
            ctx.adopts = ctx.prior_dir.name
        elif deps._status(ctx.prior_dir)["status"] == "lost":
            from .. import takeover
            if ctx.continue_info.get("decision_batch") and not ctx.continue_info.get("manual_retry"):
                raise InvalidRequest("主控已丢失，请核对后手动重投")
            if ctx.source != "web" or not ctx.controller:
                raise InvalidRequest("丢失的主控仅允许人工接管")
            ctx.recovery_scope, ctx.takeover_hint = takeover.prepare(
                ctx.prior_dir, ctx.settings, ctx.continue_info.get("decision_batch"), ctx.recovery_scope)
            ctx.adopts = ctx.prior_dir.name
        elif ctx.is_kiro:
            # 只接管可续跑的中断轮次、同一任务链、尚未移交过的子任务
            if (deps._status(ctx.prior_dir).get("resumable") and not deps._handover_target(ctx.prior_dir)
                    and (deps._safe_meta(ctx.prior_dir).get("agent_root") or ctx.prior_dir.name) == ctx.continue_info.get("agent_root")):
                ctx.adopts = ctx.prior_dir.name


def check_budget(ctx, deps) -> None:
    """锁内复核预算：根主控快照预算，续跑、返工、接管和独立审查沿用整链限额。"""
    ctx.chain_budget = None
    if ctx.controller:
        # 根主控派发时快照预算；续跑、自动返工、接管沿用上一轮的快照，不重置限额和起点
        if ctx.continue_info:
            ctx.chain_budget = deps._safe_meta(deps.task_path(ctx.continue_info["task_id"], ctx.settings)).get("budget")
        else:
            try:
                started = deps._safe_meta(deps.tasks_dir(ctx.settings) / ctx.planned["task_id"]).get("created_at") if ctx.planned else None
                ctx.chain_budget = budgets.snapshot(ctx.settings.home, ctx.project, started)
            except (OSError, ValueError) as exc:
                raise BudgetExceeded(f"预算配置无效: {exc}") from exc
        if ctx.continue_info:
            # 手动续跑、决策续跑、接管、自动返工都不能越过整链耗时；自动返工按整链实际派出次数限额
            try:
                if ctx.source == "autofix":
                    budgets.check_autofix(ctx.chain_budget, ctx.economy,
                                          deps._autofix_dispatched(ctx.settings, ctx.continue_info.get("agent_root")))
                else:
                    budgets.check_duration(ctx.chain_budget, ctx.economy, "续跑")
            except ValueError as exc:
                raise BudgetExceeded(str(exc)) from exc
    elif ctx.review_of:
        try:
            budgets.check_duration(deps._safe_meta(deps.task_path(ctx.review_of, ctx.settings)).get("budget"), ctx.economy, "独立审查")
        except ValueError as exc:
            raise BudgetExceeded(str(exc)) from exc


def check_parent(ctx, deps) -> None:
    """锁内复核项目策略、父任务状态、重复派发、依赖、重试、节省模式和链上预算。"""
    try:
        ctx.cfg = lifecycle.policy(ctx.settings.home, ctx.project) if ctx.controller else {}
        ctx.parent = {}
        if ctx.parent_id:
            ctx.parent = deps._safe_meta(deps.task_path(ctx.parent_id, ctx.settings))
            ctx.timeout_retries = ctx.parent.get("timeout_retries", ctx.timeout_retries)
            if not routing.lead(ctx.parent):
                raise InvalidRequest("缺少有效主控")
            if (ctx.task_dir.parent / ctx.parent_id / "closing").exists():
                raise InvalidRequest("主控正在退出")
            if (ctx.task_dir.parent / ctx.parent_id / "cancel_requested").exists():
                raise InvalidRequest("主控已请求取消")
            if (ctx.parent.get("takeover") or (ctx.task_dir.parent / ctx.parent_id / "resumes.json").exists()) and not ctx.retry_of:
                # MCP 请求可能已经成功，但断线时主控没有收到 task_id。
                for tid, child in deps.owned_children(ctx.parent_id, ctx.task_dir.parent).items():
                    child_cwd = ctx.parent["cwd"] if child.get("isolated_child") else child.get("cwd")
                    if (child_cwd == str(ctx.workdir) and child.get("prompt", "").strip() == ctx.prompt.strip()
                            and deps._status(ctx.task_dir.parent / tid)["status"] in ("running", "succeeded")):
                        raise InvalidRequest(f"续接前已派发相同任务 {tid}，请用 get_task 或 wait_task 核对，不要重复派发")
            dependencies = []
            for dependency in ctx.depends_on or []:
                prior_meta = deps.check_owner(dependency, ctx.parent_id, ctx.settings)
                dependencies.append(prior_meta.get("unit_id") or dependency)
            ctx.depends_on = list(dict.fromkeys(dependencies))
            from .. import dependencies as dep_rules, recovery
            # 新任务按逻辑子任务的当前执行校验，不采信某次历史成功
            dep_rules.check(ctx.settings, ctx.parent_id, ctx.parent, ctx.depends_on)
            if ctx.retry_of:
                prior = deps.task_path(ctx.retry_of, ctx.settings)
                if deps.child_owner(deps._safe_meta(prior), deps.tasks_dir(ctx.settings)) == ctx.parent_id:
                    paused = deps._status(prior).get("retry_pause")
                    if paused:
                        raise InvalidRequest(paused["reason"] + "，已暂停重试，请主控核对")
                    if any(m.get("retry_of") == ctx.retry_of for m in deps.owned_children(ctx.parent_id, deps.tasks_dir(ctx.settings)).values()):
                        raise InvalidRequest("请使用该子任务最新一次执行的 ID 重试")
            ctx.retry_spec = recovery.check_retry(ctx.settings, ctx.parent_id, ctx.parent, ctx.retry_of, ctx.isolate, ctx.workdir)
            if ctx.retry_spec is not None:
                ctx.optional = ctx.retry_spec["optional"]
            elif ctx.retry_of:
                prior = deps.task_path(ctx.retry_of, ctx.settings)
                previous_meta = deps._safe_meta(prior)
                if not _retryable(ctx, deps, prior, previous_meta):
                    raise InvalidRequest("只能重试同一主控已失败的子任务")
                ctx.optional = previous_meta.get("optional", False)
                ctx.depends_on = previous_meta.get("depends_on", [])
                dep_rules.check(ctx.settings, ctx.parent_id, ctx.parent, ctx.depends_on, previous_meta.get("unit_id") or ctx.retry_of)
            if ctx.economy:
                key = ctx.parent.get("agent_root") or ctx.parent_id
                count = sum(1 for d in repository.iter_task_dirs(ctx.settings.home / "tasks")
                            if deps._safe_meta(d).get("budget_root") == key)
                if count >= 2:
                    raise BudgetExceeded("节省模式已派发两次，请主控自行完成剩余任务")
            if not ctx.review_of:
                key = ctx.parent.get("agent_root") or ctx.parent_id
                chain = [{"worker": m.get("worker"), "status": deps._status(d)["status"]} for d in repository.iter_task_dirs(ctx.settings.home / "tasks")
                         if (m := deps._safe_meta(d)).get("budget_root") == key]
                try:
                    budgets.check_dispatch(ctx.parent.get("budget"), ctx.economy, chain, ctx.worker)
                except ValueError as exc:
                    raise BudgetExceeded(str(exc)) from exc
            if ctx.parent and deps._status(deps.task_path(ctx.parent_id, ctx.settings))["status"] != "running":
                raise InvalidRequest("父任务已结束")
            if ctx.parent.get("project") != ctx.parent.get("cwd") and ctx.parent.get("project"):
                if not ctx.workdir.is_relative_to(Path(ctx.parent["cwd"])):
                    raise InvalidRequest("子任务必须在父任务独立工作树内执行")
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        raise WorkspaceConflict(f"无法准备工作区或验收配置: {exc}") from exc


def _retryable(ctx, deps, prior, previous_meta) -> bool:
    """retry_of 的目标：本主控已失败的子任务；或同一主控链上一轮留下、已失败或成果被判未整合的子任务（KB-031）。

    跨轮重做时要求原主控已结束、该编号尚未被重做过，以免与仍在运行的上一轮或另一次重做冲突。
    """
    root = deps.tasks_dir(ctx.settings)
    status = deps._status(prior)
    owner = deps.child_owner(previous_meta, root) if previous_meta.get("parent_id") else None
    if not owner or status["status"] == "running":
        return False
    empty = (status["status"] == "succeeded" and previous_meta.get("isolated_child")
             and (status.get("changed_files") == [] or status.get("blocked_by_issue")))
    if owner == ctx.parent_id:
        # Plan3：隔离子任务“成功”但没有产出任何改动或上报了阻塞，同样允许按原编号重做（实际交付为空）
        return status["status"] != "succeeded" or bool(empty)
    chain = ctx.parent.get("agent_root") or ctx.parent_id
    if previous_meta.get("budget_root") != chain or deps._status(root / owner)["status"] == "running":
        return False
    for d in repository.iter_task_dirs(root):
        meta = deps._safe_meta(d)
        if meta.get("retry_of") == ctx.retry_of:
            return False  # 应使用最新一次执行的编号
    if status["status"] != "succeeded" or empty:
        return True
    for d in repository.iter_task_dirs(root):  # 成功但被某轮主控判为未整合（成果有误或未合入）
        meta = deps._safe_meta(d)
        if (meta.get("agent_root") or d.name) == chain and ctx.retry_of in (deps._status(d).get("unintegrated_children") or {}):
            return True
    return False


def check_isolation(ctx, deps) -> None:
    """锁内复核隔离派发条件、调度键唯一和同一主控的写入方式。"""
    try:
        if ctx.isolate and (not ctx.parent or not routing.lead(ctx.parent) or
                        ctx.workdir != Path(ctx.parent["cwd"]) or ctx.worker not in agents.names()):
            raise InvalidRequest("隔离派发需要运行中的主控，cwd 必须是主控项目根目录")
        if ctx.schedule_key:
            # 锁内检查：同一主控下同一调度键只能派发一次，调度器据此精确认领
            for other in repository.iter_task_dirs(ctx.settings.home / "tasks"):
                m = deps._safe_meta(other) if other.name != ctx.task_id else {}
                if m.get("schedule_key") == ctx.schedule_key and m.get("parent_id") and (
                        m["parent_id"] == ctx.parent_id or deps.child_owner(m, deps.tasks_dir(ctx.settings)) == ctx.parent_id):
                    raise InvalidRequest(f"调度键 {ctx.schedule_key} 已由子任务 {other.name} 认领，不能重复派发")
        if ctx.parent_id:
            for sibling, existing in deps.owned_children(ctx.parent_id, deps.tasks_dir(ctx.settings)).items():
                if (bool(existing.get("isolated_child")) != ctx.isolate
                        and deps._status(deps.tasks_dir(ctx.settings) / sibling)["status"] == "running"):
                    raise WorkspaceConflict("同一主控不能混用并行隔离和共享写入，请等当前批次结束")
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        raise WorkspaceConflict(f"无法准备工作区或验收配置: {exc}") from exc


def prepare_workspace(ctx, deps, rollback) -> None:
    """准备工作区：人工占用、独立工作树、接管冲突、提示词、非 Kiro 命令、Git 写入互斥和基线。"""
    try:
        from .. import manual
        if ctx.isolate or (ctx.cfg.get("worktree") and not ctx.continue_info):
            manual.check(ctx.settings, ctx.workdir, workspace.root_of(ctx.workdir), None)
            if any(ctx.workdir.is_relative_to(r) for r in ctx.settings.read_only_roots):
                raise InvalidRequest("不能从只读目录创建工作树")
            target = workspace.destination(ctx.workdir, ctx.task_id, ctx.isolate)
            if not any(target.is_relative_to(r) for r in ctx.settings.allowed_roots):
                raise InvalidRequest("独立工作树目录需要在 allowed_roots 内")
            deps.check_not_protected(target, ctx.settings, ctx.worker)
            if any(target.is_relative_to(r) for r in ctx.settings.read_only_roots):
                raise InvalidRequest("工作树位于只读目录")
            root = ctx.workdir
            head = workspace.current_commit(root)
            if head is None:
                raise WorkspaceConflict("独立工作树需要仓库已有首次提交，请先提交或关闭工作树隔离")
            ctx.workdir = workspace.create(root, ctx.task_id, ctx.isolate)
            rollback.callback(deps._rollback_tree, root, ctx.task_id, ctx.workdir, ctx.isolate, head)
        ctx.git_root = workspace.root_of(ctx.workdir)
        from .. import takeover
        takeover.check_workspace(ctx.task_dir.parent, ctx.workdir, ctx.git_root)
        ctx.held = manual.check(ctx.settings, ctx.workdir, ctx.git_root, ctx.continue_info)
        if ctx.held:
            ctx.cfg = {**ctx.cfg, "tests": ctx.cfg.get("tests") or deps._safe_meta(ctx.prior_dir).get("tests", [])}
        ctx.work_prompt = ctx.prompt + (f"\n\n{ctx.planned['brief']}" if ctx.planned and ctx.planned.get("brief") else "")
        if ctx.takeover_hint:
            ctx.work_prompt += "\n" + ctx.takeover_hint
        if ctx.recovery_scope is not None:
            ctx.work_prompt += ("\n本轮派发仅限以下任务，请按依赖顺序用 retry_of 和原隔离方式逐项恢复，"
                            "空清单表示不得派发。\n" + json.dumps(ctx.recovery_scope, ensure_ascii=False))
        if ctx.controller or (ctx.parent_id and not ctx.review_of):
            from ..issues import LEAD_HINT, WORKER_HINT
            ctx.work_prompt += "\n\n" + (LEAD_HINT if ctx.controller else WORKER_HINT)
        if ctx.controller and ctx.frozen:
            ctx.work_prompt += accept.hint(ctx.frozen)
        if not ctx.is_kiro:
            ctx.run_dir = ctx.workdir
            if ctx.stage:
                plan_task = ctx.prompt + (accept.listing(ctx.frozen) + "执行计划不得删减或放宽上述清单。" if ctx.frozen else "")
                ctx.argv, ctx.stdin_text = stages.command(ctx.worker, ctx.settings, stages.planner_prompt(
                    plan_task, str(ctx.workdir), ctx.stage["worker"].removesuffix("-lead"), ctx.preferred_worker, ctx.reviewer))
            elif ctx.worker == "claude" and not ctx.review_of:
                ctx.argv, ctx.stdin_text = bailian.command(ctx.settings, ctx.work_prompt, ctx.workdir, ctx.task_id, ctx.controller,
                                                   (ctx.continue_info or {}).get("session_id"))
            elif ctx.controller:
                ctx.argv, ctx.stdin_text = codex.lead_command(ctx.settings, ctx.work_prompt, ctx.workdir, ctx.task_id, ctx.economy)
            else:
                ctx.argv, ctx.stdin_text = deps.build_command(ctx.worker, ctx.work_prompt, ctx.settings, cwd=ctx.workdir)
            if ctx.controller and ctx.preferred_worker not in ("auto", "random"):
                ctx.stdin_text = f"用户指定执行者 {ctx.execution_name}，派发时只选它。\n" + ctx.stdin_text
            if ctx.worker == "codex" and ctx.review_of:
                ctx.argv[ctx.argv.index("--sandbox") + 1] = "read-only"
                ctx.stdin_text = ctx.prompt
            if ctx.worker == "codex" and ctx.continue_info and not ctx.returning:
                ctx.argv[-1:] = ["resume", ctx.continue_info["session_id"], "-"]
        if ctx.git_root and not ctx.review_of and not ctx.stage:
            # 续跑主控接管的子任务可以继续使用共享目录；其他运行中的写入仍互斥
            inherited = deps.owned_children(ctx.adopts, deps.tasks_dir(ctx.settings)) if ctx.adopts else {}
            for other in repository.iter_task_dirs(ctx.settings.home / "tasks"):
                if other.name == ctx.parent_id or other.name in inherited:
                    continue
                active = deps._safe_meta(other)
                if active.get("git_root") != str(ctx.git_root) or deps._status(other)["status"] != "running":
                    continue
                if ctx.source == "autofix" and active.get("review_of") == ctx.continue_info["task_id"]:
                    continue
                raise WorkspaceConflict(f"Git 工作区正由 {other.name} 使用，请等待或使用独立工作树")
        if ctx.controller and not ctx.git_base:
            ctx.git_base = review.baseline(ctx.workdir)
        if ctx.parent_id and ctx.git_root and (ctx.isolate or ctx.workdir == Path(ctx.parent["cwd"])):
            try:
                ctx.git_base = review.baseline(ctx.workdir)
            except (OSError, ValueError, subprocess.SubprocessError):
                ctx.git_base = None  # 无法定位文件时由主控核对
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        raise WorkspaceConflict(f"无法准备工作区或验收配置: {exc}") from exc


def prepare_files(ctx, deps, rollback) -> None:
    """创建任务目录并写入 Agent 配置、Kiro 命令、恢复点、沙箱配置和标准输入。"""
    try:
        repository.create_task_dir(ctx.task_id, ctx.task_dir.parent)
        rollback.callback(deps._discard_unpublished, ctx.task_dir)
        ctx.agent_file = None
        if ctx.is_kiro and (not ctx.controller or ctx.project != ctx.workdir):
            ctx.settings = replace(ctx.settings, kiro_write_scope="target")
        if ctx.is_kiro:
            agent_root = (ctx.continue_info or {}).get("agent_root") or ctx.task_id
            instruction = ("节省模式，整条任务链最多派发两次子任务。\n" if ctx.economy else "") + ctx.work_prompt
            if ctx.saver:
                from ..saver import knowledge
                instruction += knowledge(ctx.prompt)
                instruction = ("极致省额模式：锁定 Kiro 主控执行、百炼终审，禁止隐式调用 Codex。\n"
                              "遇到问题先查本地知识库，普通问题自行处理，审批要求不变。\n"
                              "连续三次失败时暂停，提供可复制的 Codex 交接摘要（包含任务 ID、当前进度、剩余工作）。\n\n") + instruction
            if ctx.controller and ctx.preferred_worker in ("auto", "random") and not ctx.continue_info:
                instruction += "\n派发编码子任务时使用 worker=auto，由 Hub 按用户的执行策略分配。"
            if ctx.preferred_worker not in ("auto", "random"):
                instruction = f"用户指定执行者 {ctx.execution_name}，派发时只选它。\n" + instruction
            if not ctx.controller:
                ctx.run_dir = ctx.task_dir
            ctx.agent_file = deps.write_task_agent(ctx.settings, ctx.task_id, ctx.workdir, agent_task_id=agent_root,
                                          worker_dir=None if ctx.controller else ctx.run_dir)
            rollback.callback(Path(ctx.agent_file).unlink, missing_ok=True)
            if ctx.continue_info and not ctx.returning:
                ctx.argv, ctx.stdin_text = deps.build_command(ctx.worker, "", ctx.settings, kiro_agent=deps.task_agent_name(agent_root))
                ctx.argv = deps.kiro_resume_argv(ctx.argv, ctx.continue_info["session_id"],
                                        deps.kiro_continue_prompt(instruction, str(ctx.workdir)))
            else:
                task_prompt = (deps.kiro_prompt(instruction, str(ctx.workdir), ctx.task_id) if ctx.controller else
                               f"目标项目目录：{ctx.workdir}\n请在目标目录执行，禁止派发。\n{ctx.work_prompt}")
                ctx.argv, ctx.stdin_text = deps.build_command(ctx.worker, task_prompt, ctx.settings,
                                                 kiro_agent=deps.task_agent_name(agent_root))
        ctx.snap = None
        if ctx.controller:
            try:  # 恢复点：存在目标仓库的 refs/agent-hub/snapshots/<task_id>，不碰工作区和暂存区
                ctx.snap = snapshot.take(ctx.workdir, ctx.task_id)
            except (OSError, subprocess.SubprocessError):
                ctx.snap = None
        ctx.sandboxed = False
        ctx.protect_bailian = ctx.worker == "claude" and not ctx.review_of and not ctx.owner_meta.get("sandboxed")
        if ((ctx.is_kiro and not ctx.owner_meta.get("sandboxed")) or ctx.protect_bailian) and ctx.settings.kiro_sandbox and sandbox.available():
            # 系统沙箱：shell 重定向、子进程写文件都受限。可写范围和 Kiro 权限配置一致，另加 git 元数据目录
            writable = [ctx.workdir] if ctx.protect_bailian or ctx.settings.kiro_write_scope == "target" else list(ctx.settings.allowed_roots)
            if not any(ctx.workdir.is_relative_to(r) for r in writable):
                writable.append(ctx.workdir)  # 千机管理目录里的目标不在 allowed_roots 内：只放开目标自身
            from ..workers import git_dirs_outside
            writable += [Path(d) for d in git_dirs_outside(ctx.workdir)]
            if ctx.stage:
                writable = []  # 规划者只读：只放行 CLI 自身的状态和临时目录
            denied = [*deps.protected_dirs(ctx.settings), *ctx.settings.read_only_roots]
            profile = ctx.task_dir / "sandbox.sb"
            profile.write_text(sandbox.build_profile(writable, denied), encoding="utf-8")
            ctx.argv = sandbox.wrap(ctx.argv, profile)
            ctx.sandboxed = True
        if ctx.stdin_text is not None:
            (ctx.task_dir / "stdin.txt").write_text(ctx.stdin_text, encoding="utf-8")
    except OSError as exc:
        raise WorkspaceConflict(f"无法准备任务文件：{exc}") from exc
    except (ValueError, KeyError, TypeError) as exc:
        raise InvalidRequest(f"无法准备任务文件：{exc}") from exc


def publish(ctx, deps) -> None:
    """生成并发布 meta.json。之后的失败都要写入结果，见 start_runner。"""
    try:
        ctx.meta = {
            "id": ctx.task_id, "worker": ctx.worker, "prompt": ctx.prompt, "cwd": str(ctx.workdir), "argv": ctx.argv,
            "timeout_retries": ctx.timeout_retries if ctx.controller or ctx.parent_id or (ctx.source == "web" and not ctx.stage) else 0,
            "max_timeout_s": ctx.settings.max_timeout_s,
            "timeout_s": ctx.timeout, "created_at": time.time(), "source": ctx.source, "model": ctx.used_model,
            "run_dir": str(ctx.run_dir), "parent_id": ctx.parent_id or None,
            "agent_file": str(ctx.agent_file) if ctx.agent_file else None,
            "role": "lead" if ctx.controller else "review" if ctx.review_of else "planner" if ctx.stage else "worker",
            "stage": ctx.stage, "planner": ctx.plan_worker if ctx.controller else None,
            "planner_id": ((ctx.planned or {}).get("task_id") or (ctx.continue_info or {}).get("planner_id")) if ctx.controller else None,
            "preferred_worker": ctx.preferred_worker,
            "template": ctx.template, "requested": ctx.requested, "route_reason": ctx.reason, "reviewer": ctx.reviewer, "economy": ctx.economy, "saver": ctx.saver,
            "review_root": (deps._safe_meta(deps.task_path(ctx.review_of, ctx.settings)).get("agent_root") or ctx.review_of) if ctx.review_of else None,
            "budget_root": (ctx.parent.get("agent_root") or ctx.parent_id) if ctx.parent_id else None,
            "budget": ctx.chain_budget,
            "isolated_child": ctx.isolate, "optional": ctx.optional, "retry_of": ctx.retry_of,
            "project": str(ctx.project), "tests": ctx.cfg.get("tests", []), "build": ctx.cfg.get("build", []),
            # 派发时的分支，集成阶段据此判断分支是否被切换
            "integration_branch": integration.branch_of(ctx.workdir) if ctx.controller else None,
            "git_root": str(ctx.git_root) if ctx.git_root and not ctx.stage else None,
            "git_base": ctx.git_base, "review_of": ctx.review_of,
            "recovery": ctx.recovery_scope,
            "depends_on": ctx.retry_spec["depends_on"] if ctx.retry_spec else (ctx.depends_on or []),
            "decision_batch": (ctx.continue_info or {}).get("decision_batch"),
            "continue_of": (ctx.continue_info or {}).get("task_id"),
            # 本轮的补充需求（续接时由用户填写）；计划文件损坏时据此重建
            "requirement": (ctx.continue_info or {}).get("requirement"),
            "original_prompt": (ctx.continue_info or {}).get("original_prompt"),
            "agent_root": (ctx.continue_info or {}).get("agent_root") or (ctx.task_id if ctx.controller else None),
            "kiro_session_id": (ctx.continue_info or {}).get("session_id") if ctx.is_kiro else None,
            "session_id": (ctx.continue_info or {}).get("session_id") if not ctx.is_kiro else None,
            "adopts": ctx.adopts, "takeover": bool(ctx.takeover_hint), "runner_guard_version": 1,
            "fix_round": (ctx.continue_info or {}).get("fix_round", 0),
            "sandboxed": ctx.sandboxed if ctx.is_kiro or ctx.protect_bailian else None,
            "snapshot": ctx.snap,
            # 自动巡检配置随任务固定下来，Runner 按它定时检查（只对主控）
            "patrol": patrol.config_of(ctx.settings) if ctx.controller else None,
        }
        if ctx.schedule_key:
            ctx.meta["schedule_key"] = ctx.schedule_key
        if ctx.review_digest:
            ctx.meta["review_digest"] = ctx.review_digest  # 送审时的代码摘要，裁判返回时据此复核
        if ctx.controller and ctx.frozen:
            ctx.meta["acceptance"] = ctx.frozen
            history = (ctx.continue_info or {}).get("acceptance_history") or []
            if history:
                ctx.meta["acceptance_history"] = history
        ctx.meta.update(main_tasks.identity(ctx.meta, ctx.task_dir.parent))
        repository.write_meta(ctx.task_dir, ctx.meta)
    except OSError as exc:
        raise WorkspaceConflict(f"无法准备任务文件：{exc}") from exc
    except (ValueError, KeyError, TypeError) as exc:
        raise InvalidRequest(f"无法准备任务文件：{exc}") from exc


def start_runner(ctx, deps, rollback) -> None:
    """登记移交、释放人工接管凭证并启动 Runner；任一步失败写入失败结果后抛出，由调用方的 ExitStack 回滚。"""
    # 元数据已发布：之后任何一步失败都写入失败结果，避免留下没有 Runner 却显示运行中的任务（可直接重试）
    step = "Runner 启动失败"
    try:
        if ctx.adopts:
            # 先登记移交再启动，续跑主控一启动就能管理子任务；启动失败时撤销，子任务仍归原主控，可再次续跑
            step = "Runner 启动失败：无法登记移交"
            handover = deps.tasks_dir(ctx.settings) / ctx.adopts / HANDOVER
            deps.atomic_write(handover, ctx.task_id)
            rollback.callback(handover.unlink, missing_ok=True)
        if ctx.held:
            step = "Runner 启动失败：无法释放人工接管凭证"
            previous = ctx.held.read_text(encoding="utf-8")
            ctx.held.unlink()
            # 接管记录含归还凭证，按原方式私有、原子地恢复
            rollback.callback(deps.atomic_write, ctx.held, previous, private=True)
        step = "Runner 启动失败"
        # 密钥只通过环境变量传给 runner/worker，不写进任何文件
        subprocess.Popen(
            [sys.executable, "-m", "agent_hub.runner", str(ctx.task_dir)],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True, cwd=str(Path(__file__).resolve().parents[2]),
            env=(deps.merge_env(deps._kiro_base_env(ctx.task_id), deps.kiro_env(ctx.settings)) if ctx.is_kiro
                 else agents.get(ctx.worker).environment(deps.worker_env({**os.environ, **ctx.settings.extra_env}),
                                                         ctx.task_dir, ctx.settings)),
        )
    except Exception as exc:
        deps._dispatch_failed(ctx.task_dir, exc, step)
        error = type(exc) if isinstance(exc, HubError) else LaunchFailed  # 保留原分类，其余按启动失败可重试
        raise error(f"{step}：{exc}") from exc


def reply(ctx) -> dict:
    """派发成功后的返回值。"""
    return {"task_id": ctx.task_id, "worker": ctx.worker, "cwd": str(ctx.workdir), "timeout_s": ctx.timeout,
            **({"branch": f"agent/{ctx.task_id}"} if ctx.isolate else {}), "role": ctx.meta["role"],
            "model": ctx.used_model or "默认", "status": "running"}
