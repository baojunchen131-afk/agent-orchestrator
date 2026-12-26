"""任务管理核心逻辑：派发、查询、等待、取消、统计。MCP server 和网页共用这一份逻辑。

每个任务一个目录：<home>/tasks/<task_id>/
  meta.json     任务描述（worker、prompt、cwd、argv、超时、来源）
  stdin.txt     需要走 stdin 的 prompt（可选）
  runner.pid    后台 runner 进程号
  stdout.log / stderr.log
  result.json   结束后写入：status、exit_code、duration_s
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import secrets
import signal
import subprocess
import sys
import time
from contextlib import contextmanager, ExitStack
from dataclasses import replace
from pathlib import Path

from . import acceptance as accept, bailian, budgets, codex, integration, lifecycle, main_tasks, models, patrol, plan, review, routing, sandbox, snapshot, stages, workspace
from .config import Settings, kiro_env, merge_env, protected_dirs, secret_status, validate, worker_env
from .decisions import is_decision, report_human_items
from .errors import HubError
from .infrastructure.locking import exclusive_lock
from .infrastructure.storage import atomic_write
from .orchestration import dispatch, launch
from .tasks import ownership, query, repository
from .tasks.repository import STATUSES, TASK_ID_RE
from .workers import (SUB_WORKERS, WORKERS, build_command, dsh_event_text, kiro_continue_prompt, kiro_fix_prompt,
                      kiro_prompt,
                      kiro_resume_argv, parse_output, strip_ansi, task_agent_name, write_task_agent)

MAX_WAIT_S, LOG_CHUNK = query.MAX_WAIT_S, query.LOG_CHUNK  # 兼容旧引用，实际定义在 tasks.query
# Kiro 主控任务启动时把自己的 task_id 放进这个环境变量；它通过 MCP 派发的子任务据此记录 parent_id
PARENT_ENV = dispatch.PARENT_ENV



def tasks_dir(settings: Settings) -> Path:
    path = settings.home / "tasks"
    path.mkdir(parents=True, exist_ok=True)
    return path


@contextmanager
def _lock(settings: Settings):
    """跨进程互斥：MCP server 和网页同时派发时，并发上限检查不会被绕过。"""
    with exclusive_lock(tasks_dir(settings) / ".lock", mode="w"):
        yield


resolve_cwd = dispatch.resolve_cwd


def _kiro_base_env(task_id: str) -> dict[str, str]:
    """Kiro 进程的环境：不带 worker 的密钥（Kiro 用不到，带上的话它执行 env 就能看到）。

    env 文件里有的密钥一律去掉；Kiro 拉起的 MCP server 会自己从 env 文件读，再注入给 dsh / WorkBuddy。
    只存在于进程环境、env 文件里没有的密钥保留，否则 MCP server 拿不到。
    """
    from .config import SECRET_KEYS, read_env_file
    in_file = set(read_env_file())
    return {**{k: v for k, v in os.environ.items() if not (k in SECRET_KEYS and k in in_file)}, PARENT_ENV: task_id}


check_not_protected = dispatch.check_not_protected


def list_workdirs(settings: Settings, worker: str = "kiro") -> list[dict]:
    """派发页下拉框的候选目录：每个“允许的工作目录”本身和它下面一层的子目录，标出能不能用、原因、git 信息。

    按最近使用排在前面（看任务记录里的 cwd），其余按名称排序。隐藏目录（. 开头）不列出。
    """
    recent: dict[str, float] = {}
    for d in repository.iter_task_dirs(settings.home / "tasks"):
        m = _safe_meta(d)
        if m.get("cwd") and m.get("source") != "review":
            recent[m["cwd"]] = max(recent.get(m["cwd"], 0), m.get("created_at", 0))
    seen, items = set(), []
    for root in settings.allowed_roots:
        cands = [root]
        try:
            cands += sorted((p for p in root.iterdir() if p.is_dir() and not p.name.startswith(".")), key=lambda p: p.name.lower())
        except OSError:
            pass
        for p in cands:
            p = p.resolve()
            if str(p) in seen:
                continue
            seen.add(str(p))
            reason = ""
            try:
                check_not_protected(p, settings, worker)
            except HubError as exc:
                msg = str(exc)
                reason = ("Kiro 运行目录（可在配置页放开）" if "Kiro 运行目录" in msg
                          else "受保护目录" if "位于受保护目录" in msg
                          else "包含受保护目录" if "包含受保护目录" in msg else msg[:30])
            if any(p == ro or p.is_relative_to(ro) for ro in settings.read_only_roots):
                reason = "在只读参考目录内"
            git = (p / ".git").exists()
            branch = ""
            if git:
                head = p / ".git" / "HEAD" if (p / ".git").is_dir() else None
                try:
                    if head is None:  # worktree：.git 是文件，指向主仓库里的 gitdir
                        gitdir = (p / ".git").read_text().split("gitdir:", 1)[1].strip()
                        head = (p / gitdir if not gitdir.startswith("/") else Path(gitdir)) / "HEAD"
                    ref = head.read_text().strip()
                    branch = ref.removeprefix("ref: refs/heads/") if ref.startswith("ref:") else ref[:8]
                except (OSError, IndexError):
                    pass
            items.append({"path": str(p), "name": p.name if p != root else f"{p.name}（根目录）",
                          "usable": not reason, "reason": reason, "git": git, "branch": branch,
                          "worktree": git and (p / ".git").is_file(), "last_used": recent.get(str(p))})
    items.sort(key=lambda x: (not x["usable"], -(x["last_used"] or 0), x["path"].lower()))
    return items


def task_path(task_id: str, settings: Settings) -> Path:
    return query.task_path(task_id, settings.home / "tasks")


def _pid_alive(pid_file: Path) -> bool:
    return repository.pid_alive(pid_file)


def _status(task_dir: Path) -> dict:
    return query.status(task_dir, _pid_alive)


def _read_meta(task_dir: Path) -> dict:
    return query.read_meta(task_dir)


# 兼容：从 ownership 导出
HANDOVER = ownership.HANDOVER


def _handover_target(lead_dir: Path) -> str | None:
    return ownership.handover_target(lead_dir)


def child_owner(meta: dict, root: Path) -> str | None:
    return ownership.child_owner(meta, root)


def owned_children(lead_id: str, root: Path) -> dict[str, dict]:
    return ownership.owned_children(lead_id, root)


def check_owner(task_id: str, owner: str, settings: Settings) -> dict:
    return ownership.check_owner(task_id, owner, task_path(task_id, settings), tasks_dir(settings))


def _session_key(meta: dict) -> tuple[str, str] | None:
    return ownership.session_key(meta)


def _check_session_free(worker: str, continue_info: dict, settings: Settings) -> None:
    ownership.check_session_free(worker, continue_info, tasks_dir(settings), _status)


def _tail(path: Path, chars: int) -> str:
    return query._tail(path, chars)


def _worker_of(task_dir: Path) -> str:
    return query._worker_of(task_dir)


def running_count(settings: Settings, kiro: bool | None = None, exclude: str | None = None) -> int:
    """kiro=None 统计全部；True 只统计主控和规划者；False 只统计 Codex / dsh / workbuddy。

    exclude：规划者交接给监工时不计自己，名额在派发锁内直接转给监工。
    """
    count = 0
    for d in repository.iter_task_dirs(settings.home / "tasks"):
        if d.name == exclude:
            continue
        meta = _safe_meta(d)
        if kiro is not None and (routing.lead(meta) or meta.get("role") == "planner") != kiro:
            continue
        if kiro is False and _safe_meta(d).get("review_of"):
            continue
        if _status(d)["status"] == "running":
            count += 1
    return count


resolve_model = dispatch.resolve_model


def _rollback_tree(root, task_id, path, child, head):
    try:
        workspace.release(root, task_id, path, child=child, expected_head=head)
        git_ref = f"refs/heads/agent/{task_id}"
        workspace.git(root, "update-ref", "-d", git_ref, head)
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        raise HubError(f"派发失败，请检查保留的工作树或分支 {path}：{exc}") from exc


def _discard_unpublished(directory):
    if (directory / "meta.json").exists():
        return
    for file in ("stdin.txt", "sandbox.sb"):
        (directory / file).unlink(missing_ok=True)
    agents = directory / ".kiro" / "agents"  # Kiro 执行者的任务级 Agent 配置
    if agents.is_dir() and not agents.is_symlink():
        for file in agents.glob("*.json"):
            file.unlink(missing_ok=True)
        for folder in (agents, agents.parent):
            try:
                folder.rmdir()
            except OSError:
                break
    if not any(directory.iterdir()):
        directory.rmdir()


def _dispatch_failed(directory, exc, step="Runner 启动失败"):
    repository.write_result(directory, {
        "status": "failed", "finished_at": time.time(),
        "error": f"{step}：{exc}", "exit_code": None,
    })


def _autofix_dispatched(settings: Settings, root: str | None) -> int:
    return query._autofix_dispatched(settings, root)


def _dispatch_deps():
    """调用时取 hub 的当前函数，测试替换 hub._status 等仍对派发生效。"""
    return dispatch.deps_of(task_path=task_path, status=_status, safe_meta=_safe_meta, check_owner=check_owner)


def delegate(
    worker: str, prompt: str, cwd: str, timeout_s: int | None, settings: Settings, source: str = "mcp",
    model: str | None = None, review_of: str | None = None, continue_info: dict | None = None,
    isolate: bool = False, reviewer: str = "auto", economy: bool = False, saver: bool = False, template: str | None = None,
    preferred_worker: str = "auto", optional: bool = False, retry_of: str | None = None, planner: str = "none",
    planned: dict | None = None, stage: dict | None = None, depends_on: list[str] | None = None,
    timeout_retries: int = 2, acceptance: list[str] | None = None, review_digest: str | None = None, schedule_key: str | None = None,
) -> dict:
    """派发任务。planner 不为 none 时先派只读规划者，规划完成后由 Hub 启动监工（双阶段模式）。

    planned（监工，由规划者的 runner 传入）和 stage（规划者自己的后续参数）只供 Hub 内部使用。
    schedule_key 只用于主控通过 MCP 派发的子任务，记入 meta.schedule_key 供调度器认领；同一主控下不能重复。
    saver 为 True 时启用极致省额模式：锁定 Kiro 主控执行、百炼终审，禁用隐式 Codex。
    """
    ctx = dispatch.prepare(dispatch.DispatchRequest(**locals()), _dispatch_deps())  # locals() 此时只含入参
    planning = dispatch.planner_request(ctx)
    if planning is not None:
        return delegate(**planning)
    deps = launch.deps_of(globals())
    with _lock(ctx.settings), ExitStack() as rollback:
        launch.reserve(ctx, deps)
        launch.check_budget(ctx, deps)
        launch.check_parent(ctx, deps)
        launch.check_isolation(ctx, deps)
        launch.prepare_workspace(ctx, deps, rollback)
        launch.prepare_files(ctx, deps, rollback)
        launch.publish(ctx, deps)
        launch.start_runner(ctx, deps, rollback)
        rollback.pop_all()
    refresh_plan(ctx.task_id, ctx.meta, ctx.settings)
    return launch.reply(ctx)


_choose_planner = dispatch._choose_planner


def start_supervisor(planner_id: str, execution_plan: dict, settings: Settings) -> dict:
    """规划者 runner 收尾时调用：按规划任务记录的参数启动监工。返回写进规划任务 result.json 的字段。"""
    meta = _read_meta(task_path(planner_id, settings))
    stage = meta.get("stage") or {}
    if meta["worker"] == "codex" and settings.codex_proxy:
        # 规划者 runner 的环境带着 Codex 专用代理，不传给监工
        for key in ("https_proxy", "HTTPS_PROXY", "http_proxy", "HTTP_PROXY"):
            if os.environ.get(key) == settings.codex_proxy:
                os.environ.pop(key)
    try:
        t = delegate(stage["worker"], meta["prompt"], meta["cwd"], stage.get("timeout_s"), settings, source="plan",
                     timeout_retries=stage.get("timeout_retries", 2), reviewer=stage.get("reviewer", "auto"), economy=stage.get("economy", False),
                     preferred_worker=stage.get("preferred_worker", "auto"),
                     planned={"task_id": planner_id, "worker": meta["worker"], "route_reason": stage.get("route_reason"),
                              "brief": stages.brief(execution_plan, planner_id, meta["worker"]),
                              "acceptance": accept.merge_plan(stage.get("acceptance"), execution_plan)})
    except (HubError, KeyError, ValueError, OSError) as exc:
        return {"supervisor_error": f"监工启动失败：{exc}"}
    return {"supervisor_id": t["task_id"], "supervisor_worker": t["worker"]}


def refresh_plan(task_id: str, meta: dict | None, settings: Settings) -> None:
    """任务记录变化后刷新所属主控链的计划。计划只是派生视图，失败不影响派发和收尾。"""
    try:
        plan.refresh_task(tasks_dir(settings), task_id, meta)
    except (plan.PlanError, OSError, ValueError, KeyError, TypeError, AttributeError):
        pass


def repair_plan(task_id: str, settings: Settings) -> dict:
    """显式刷新并修复任务所属链的计划（详情查询只读，损坏或待保存时由用户在详情页触发）。"""
    root = tasks_dir(settings)
    meta = _safe_meta(task_path(task_id, settings))
    try:
        data = plan.refresh_task(root, task_id, meta)
    except (plan.PlanError, OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise HubError(f"计划刷新失败：{exc}") from exc
    if data is None:
        raise HubError("该任务不属于主控链，没有计划")
    return {**data, "markdown": plan.render(data)}


def release_worktree(task_id: str, settings: Settings) -> dict:
    """Only the owning Kiro process may release a completed, integrated child."""
    parent_id = os.environ.get(PARENT_ENV, "")
    with _lock(settings):
        directory = task_path(task_id, settings)
        meta = _read_meta(directory)
        if (not parent_id or not meta.get("parent_id") or not meta.get("isolated_child")
                or child_owner(meta, tasks_dir(settings)) != parent_id):
            raise HubError("只能清理当前主控创建的子工作树")
        parent = task_path(parent_id, settings)
        if _status(parent)["status"] != "running" or _status(directory)["status"] != "succeeded":
            raise HubError("主控未运行或子任务未成功")
        root = resolve_cwd(_read_meta(parent)["cwd"], settings)
        path = resolve_cwd(meta["cwd"], settings)
        check_not_protected(path, settings, meta["worker"])
        if any(path.is_relative_to(r) for r in settings.read_only_roots):
            raise HubError("工作树位于只读目录")
        for other in repository.iter_task_dirs(settings.home / "tasks"):
            if _safe_meta(other).get("git_root") == str(path) and _status(other)["status"] == "running":
                raise HubError("工作树仍有运行中的任务")
        try:
            head = workspace.release(root, task_id, path)
            (directory / "released_head").write_text(head)
        except (ValueError, OSError, subprocess.SubprocessError) as exc:
            raise HubError(str(exc)) from exc
        return {"task_id": task_id, "released": True, "branch": f"agent/{task_id}"}


def _claude_path_env(base: dict[str, str]) -> dict[str, str]:
    """claude-bailian 的 PATH 补全，实现见 agents/bailian.py。"""
    from .agents.bailian import path_env
    return path_env(base)


def _review_requirement(settings, meta):
    from . import intervention
    requirement = meta.get("original_prompt") or meta["prompt"]
    answers = intervention.received(settings, meta)
    if answers:
        requirement += "\n本轮运行中已确认的用户答复（ask 和 reject 不授权执行）\n" + json.dumps(answers, ensure_ascii=False)
    return requirement


def _inherited_acceptance(continue_info: dict, settings: Settings) -> dict | None:
    return dispatch._inherited_acceptance(continue_info, settings, _dispatch_deps())


def continue_task(task_id: str, extra: str, timeout_s: int | None, settings: Settings,
                  source: str = "web", as_requirement: bool = True, fix_round: int = 0,
                  *, decision_batch: str | None = None, repair_scope: dict | None = None, manual_retry: bool = False,
                  acceptance: list[str] | None = None, acceptance_reason: str = "") -> dict:
    """在原 Kiro 会话上继续：新建一个任务，用 --resume-id 接着原来的上下文跑。

    验收清单默认继承；只有网页 / API 显式传入 acceptance 且写明理由时才修订，版本递增并保留历史。
    """
    task_dir = task_path(task_id, settings)
    meta = _read_meta(task_dir)
    if acceptance is not None and (source != "web" or not routing.lead(meta)):
        raise HubError("只有用户在网页或 API 续跑主控时可以修订验收清单")
    prior = meta.get("acceptance")
    if prior is not None and not accept.valid(prior):
        raise HubError("原任务的验收清单记录无效，不能续跑")
    try:
        revised, changed = accept.revise(prior, acceptance, acceptance_reason)
    except accept.AcceptanceError as exc:
        raise HubError(str(exc)) from exc
    history = list(meta.get("acceptance_history") or [])
    if changed and prior:
        history.append(prior)
    if timeout_s is None:
        timeout_s = meta["timeout_s"]
    if meta.get("role") == "planner":
        raise HubError("规划任务只读且已退出，请继续它启动的监工任务")
    if meta["worker"] == "kiro" and not routing.lead(meta):
        raise HubError("Kiro 执行任务不支持主控续接")
    chain_roles = {"repair_scope": repair_scope, "decision_batch": decision_batch, "manual_retry": manual_retry,
                   "planner": meta.get("planner"), "planner_id": meta.get("planner_id"),
                   "acceptance": revised, "acceptance_history": history, "acceptance_changed": changed}
    if meta["worker"] in ("codex", "claude"):
        result = _status(task_dir)
        sid = result.get("session_id")
        if result["status"] == "lost" and routing.lead(meta):
            from . import takeover
            sid = takeover.session(task_dir, meta)
        if result["status"] == "running" or not sid or not re.fullmatch(r"[0-9a-fA-F-]{36}", sid):
            raise HubError("任务仍在运行或没有有效会话")
        if meta.get("parent_id") or meta.get("review_of"):
            raise HubError("子工作树由主控管理，不能从网页续接")
        original = _review_requirement(settings, meta)
        requirement = extra.strip() if as_requirement and extra.strip() else None
        if requirement:
            original += "\n补充要求：" + extra
        return delegate(meta["worker"] + ("-lead" if routing.lead(meta) else ""), extra or "继续上一轮任务", meta["cwd"], timeout_s,
                        settings, source=source, model=meta.get("model"),
                        economy=meta.get("economy", False), saver=meta.get("saver", False), reviewer=meta.get("reviewer", "auto"),
                        preferred_worker=meta.get("preferred_worker", "auto"),
                        continue_info={"task_id": task_id, "session_id": sid, "agent_root": meta.get("agent_root"),
                                       "project": meta.get("project", meta["cwd"]), "git_base": meta.get("git_base"),
                                       "original_prompt": original, "fix_round": fix_round,
                                       "requirement": requirement, **chain_roles})
    if meta["worker"] != "kiro":
        raise HubError("只有 Kiro 或 Codex 任务可以继续")
    if _status(task_dir)["status"] == "running":
        raise HubError("任务还在运行，结束后才能继续")
    session_id = _status(task_dir).get("kiro_session_id") or meta.get("kiro_session_id")
    if not session_id:
        from .runner import _find_kiro_session
        session_id = _find_kiro_session(meta, strict=_status(task_dir)["status"] == "lost")
    if not session_id:
        raise HubError("没有找到这个任务的 Kiro 会话，无法继续；请用“以此为模板重新派发”")
    root = meta.get("agent_root") or task_id
    # 同一会话 / 任务链的互斥在 delegate 的派发锁内检查
    # as_requirement=False：extra 是审查问题而不是新需求，不并入“原始任务”，下一轮审查仍按原需求判断
    original = _review_requirement(settings, meta) + (
        f"\n\n补充要求：\n{extra.strip()}" if extra.strip() and as_requirement else "")
    return delegate("kiro", extra or "继续完成上一轮未完成的工作。", meta["cwd"], timeout_s,
                    settings, source=source, economy=meta.get("economy", False), saver=meta.get("saver", False),
                    reviewer=meta.get("reviewer", "auto"),
                    preferred_worker=meta.get("preferred_worker", "auto"),
                    continue_info={"task_id": task_id, "session_id": session_id, "agent_root": root,
                                   "project": meta.get("project", meta["cwd"]), "git_base": meta.get("git_base"), "original_prompt": original,
                                   "fix_round": fix_round, **chain_roles,
                                   "requirement": extra.strip() if extra.strip() and as_requirement else None})


def finish_children(task_dir: Path) -> dict:
    """外部主控声明完成时的子任务收尾核对，与 Hub 内部主控收尾同一规则（未整合的隔离成果会阻断交付）。"""
    from . import runner
    return runner._finish_children(task_dir)


def after_review(review_id: str, settings: Settings) -> dict:
    """审查任务结束后调用（审查员的 runner 里）。审查不通过且有 agent 能修的问题时，续接原 Kiro 会话自动修复。

    返回写进审查任务 result.json 的字段：{autofix_id, autofix_round} 或 {autofix_skipped}。
    需要人决定的问题（needs_human）不交给 Kiro 修，只记录；修复后的 Kiro 任务成功时会再触发审查，直到通过或达到轮数上限。
    """
    rmeta = _read_meta(task_path(review_id, settings))
    kiro_id = rmeta.get("review_of")
    if not kiro_id:
        return {}
    out_file = task_path(review_id, settings) / "stdout.log"
    verdict = parse_output(rmeta["worker"], out_file.read_text(encoding="utf-8", errors="replace")
                           if out_file.exists() else "")["extra"].get("verdict")
    if not verdict:
        return {"autofix_skipped": "审查没有给出结构化结论"}
    if verdict["verdict"] == "pass":
        return {}
    from . import feedback, main_detail
    kdir = task_path(kiro_id, settings)
    meta = _read_meta(kdir)
    if meta.get("source") == "external":  # 外部主控自行返工后再请求复审，Hub 不代为续跑
        return {"autofix_skipped": "外部主控负责返工，修复后请再次请求审查"}
    for _ in range(60):  # 快速裁判可能先于主控写回
        if (kdir / "result.json").exists():
            break
        time.sleep(0.5)
    result = _status(kdir)
    if result.get("review_id") != review_id or result.get("status") != "succeeded":
        return {"autofix_skipped": "无法确认当前审查归属"}
    row = main_detail.find(settings, meta.get("main_id") or kiro_id)
    if row["current_id"] != kiro_id or row.get("review_id") != review_id:
        return {"autofix_skipped": "该轮审查已过期"}
    mapped = feedback.assign(row, kdir.parent, result.get("review_files", []), verdict["issues"])
    evidence = {"review_issues": mapped}
    fixable = [i for i in mapped if i["severity"] in ("high", "medium") and not i["needs_human"]]
    human = [i for i in mapped if i["needs_human"]]
    if not fixable:
        return {**evidence, "autofix_skipped": "剩下的问题都需要你决定" if human else "没有需要修复的 high / medium 问题"}
    evidence.update(feedback.rejection(kdir.parent, kiro_id, review_id, fixable))
    if evidence.get("retry_pause"):
        return evidence
    if settings.review_fix_rounds <= 0:
        return {**evidence, "autofix_skipped": "自动修复已关闭（配置页“审查不通过时自动修复的轮数”为 0）"}
    round_no = int(meta.get("fix_round") or 0) + 1
    if meta.get("saver") and round_no >= 3:
        return {**evidence, "autofix_skipped": "连续三次审查未通过，已暂停，请复制交接摘要"}
    if meta.get("economy") and round_no > 1:
        return {**evidence, "autofix_skipped": "节省模式最多自动修复一次"}
    if round_no > settings.review_fix_rounds:
        return {**evidence, "autofix_skipped": f"已自动修复 {settings.review_fix_rounds} 轮仍未通过，请主控核对"}
    try:  # 预检给出明确原因；派发锁内会再按整链次数核对一次
        budgets.check_autofix(meta.get("budget"), meta.get("economy", False),
                              _autofix_dispatched(settings, meta.get("agent_root") or kiro_id))
    except ValueError as exc:
        return {**evidence, "autofix_skipped": str(exc)}
    try:
        t = continue_task(kiro_id, kiro_fix_prompt(fixable, human, round_no, review_id), None, settings,
                          source="autofix", as_requirement=False, fix_round=round_no,
                          repair_scope=feedback.repair_scope(row, mapped))
    except HubError as exc:
        return {**evidence, "autofix_skipped": f"无法自动修复: {exc}"}
    return {**evidence, "autofix_id": t["task_id"], "autofix_round": round_no}


def review_stale(review_id: str, settings: Settings) -> str:
    """裁判返回时复核：送审后代码摘要若已变化或无法复核，返回原因，该结论不能用于交付。"""
    try:
        rmeta = _read_meta(task_path(review_id, settings))
        if not rmeta.get("review_digest"):
            return ""  # 旧记录没有送审摘要
        meta = _read_meta(task_path(rmeta["review_of"], settings))
        if not meta.get("git_base"):
            return "无法复核送审后的代码摘要：原任务缺少基线，已阻断交付"
        now = review.collect_changes(Path(meta["cwd"]), meta["git_base"])["digest"]
    except Exception as exc:  # noqa: BLE001  复核出错不能默认通过
        return f"无法复核送审后的代码摘要：{type(exc).__name__}: {exc}，已阻断交付"
    return "" if now == rmeta["review_digest"] else "送审后代码已变更，裁判结论已过期，已阻断交付"


def start_review(kiro_task_id: str, settings: Settings, result: dict | None = None) -> dict:
    """Kiro 任务结束后调用（runner 里）。返回 {review_id} 或 {review_skipped: 原因}。"""
    if reason := review.skip_reason(settings.review_mode):
        return {"review_skipped": reason}
    task_dir = task_path(kiro_task_id, settings)
    meta = _read_meta(task_dir)
    base = meta.get("git_base")
    if reason := review.skip_reason(settings.review_mode, bool(base)):
        return {"review_skipped": reason}
    cwd = Path(meta["cwd"])
    try:
        changes = review.collect_changes(cwd, base)
    except (OSError, subprocess.SubprocessError) as exc:
        return {"review_skipped": f"读取 git 改动失败: {exc}"}
    if not changes["files"]:
        return {"review_skipped": "没有代码改动"}
    try:
        key = meta.get("agent_root") or kiro_task_id
        contributors = [m for d in repository.iter_task_dirs(settings.home / "tasks")
                        if (m := _safe_meta(d)).get("budget_root") == key and m.get("worker")]
        reviewer, pairing = routing.reviewer(meta, settings, contributors)
        requirement = _review_requirement(settings, meta)
        result = result if result is not None else _status(task_dir)
        t = delegate(reviewer, review.build_prompt(requirement, cwd, base, changes, meta.get("acceptance"),
                                                   result.get("acceptance")),
                     str(cwd), None, settings,
                     source="review", review_of=kiro_task_id, economy=meta.get("economy", False),
                     review_digest=changes["digest"])
    except (HubError, ValueError) as exc:
        return {"review_skipped": f"无法启动审查: {exc}"}
    return {"review_id": t["task_id"], "review_pair": pairing, "review_worker": reviewer, "review_files": changes["files"],
            "review_digest": changes["digest"]}


def get(task_id: str, settings: Settings, tail_chars: int = 6000) -> dict:
    task_dir = task_path(task_id, settings)
    return query.get(task_id, task_dir, tasks_dir(settings), tail_chars, _pid_alive)


def detail(task_id: str, settings: Settings) -> dict:
    """网页详情页用：完整的 meta + 状态 + 解析后的输出。"""
    task_dir = task_path(task_id, settings)
    return query.detail(task_id, task_dir, tasks_dir(settings), settings, _pid_alive)


def patrol_alerts(owner: str, settings: Settings) -> list[dict]:
    """当前主控尚未收到的巡检提示（异常和里程碑），随它的 wait_task / get_task 结果返回，只交付一次。"""
    if not TASK_ID_RE.match(owner or "") or not routing.lead(_safe_meta(tasks_dir(settings) / owner)):
        return []
    try:
        return patrol.notices(tasks_dir(settings), owner)
    except (OSError, ValueError, KeyError, TypeError):
        return []


def human_items(task_id: str, info: dict, settings: Settings) -> list[dict]:
    return query.human_items(task_id, info, settings, _pid_alive)


def chain_human_items(task_id: str, info: dict, settings: Settings) -> list[dict]:
    return query.chain_human_items(task_id, info, settings, _pid_alive)




def _safe_meta(task_dir: Path) -> dict:
    return query.safe_meta(task_dir)


def _review_info(review_id: str | None, settings: Settings) -> dict | None:
    return query._review_info(review_id, settings, _pid_alive)


def _review_view(info: dict, settings: Settings) -> tuple[dict | None, list]:
    return query._review_view(info, settings, _pid_alive)


def read_log(task_id: str, stream: str, offset: int, settings: Settings) -> dict:
    """从 offset 字节开始读取日志的新增部分，供网页增量刷新。"""
    task_dir = task_path(task_id, settings)
    return query.read_log(task_id, stream, task_dir, _pid_alive, offset)



async def wait(task_id: str, wait_s: int, settings: Settings) -> dict:
    task_dir = task_path(task_id, settings)
    return await query.wait(task_id, wait_s, task_dir, tasks_dir(settings), _pid_alive)


def cancel(task_id: str, settings: Settings) -> dict:
    task_dir = task_path(task_id, settings)
    if _status(task_dir)["status"] != "running":
        return get(task_id, settings)
    (task_dir / "cancel_requested").touch()
    pid_file = task_dir / "runner.pid"
    for _ in range(50):  # 刚派发的任务，runner 可能还没写出 pid
        if pid_file.exists() and pid_file.read_text().strip():
            break
        time.sleep(0.1)
    try:
        os.kill(int(pid_file.read_text()), signal.SIGTERM)
    except (FileNotFoundError, ValueError, ProcessLookupError):
        pass
    for _ in range(100):
        if (task_dir / "result.json").exists():
            break
        time.sleep(0.2)
    return get(task_id, settings)


def _summary(task_dir: Path) -> dict | None:
    return query._summary(task_dir, _pid_alive)


def parse_dsh_lines(text: str) -> list[dict]:
    return query.parse_dsh_lines(text)


def backfill_sessions(settings: Settings) -> dict:
    """给已经结束、但没记录会话 id 的旧任务补上（写进 result.json 的 session 字段，不改其他内容）。

    - kiro：调用一次 `kiro-cli chat --list-sessions`，按任务标记匹配；没有标记的按“目标项目目录 + 任务开头文字”
      匹配，多个候选时取 updatedAt 最接近任务结束时间的。
    - dsh：会话目录在 ~/.dsh/sessions/<cwd 编码>/session-<id>/，取创建时间落在任务运行区间内、最接近开始时间的。
    """
    from datetime import datetime
    filled = {"kiro": 0, "dsh": 0}
    pending = []
    for d in repository.iter_task_dirs(settings.home / "tasks"):
        rf = d / "result.json"
        if not rf.exists():
            continue
        try:
            res = repository.read_result(d)
            meta = _read_meta(d)
        except (OSError, ValueError, RecursionError):
            continue
        if meta["worker"] in ("kiro", "dsh") and not (res.get("kiro_session_id") or res.get("session_id")):
            pending.append((d, meta, res))
    if not pending:
        return filled
    kiro_sessions = []
    if any(m["worker"] == "kiro" for _, m, _ in pending):
        try:
            out = subprocess.run([*settings.kiro_cmd, "chat", "--list-sessions", "-f", "json"],
                                 cwd=str(settings.kiro_workspace), capture_output=True, text=True, timeout=60,
                                 stdin=subprocess.DEVNULL).stdout
            kiro_sessions = [s for g in json.loads(out[out.find("["):]) for s in g.get("sessions") or []]
        except (OSError, ValueError, subprocess.SubprocessError):
            kiro_sessions = []

    def ts(s):
        try:
            return datetime.fromisoformat(s["updatedAt"].replace("Z", "+00:00")).timestamp()
        except (KeyError, ValueError):
            return 0.0

    used = set()
    for d, meta, res in sorted(pending, key=lambda x: x[0].name):
        sid = ""
        start, end = meta["created_at"], res.get("finished_at") or meta["created_at"] + res.get("duration_s", 0)
        if meta["worker"] == "kiro":
            tag = f"agent-hub 任务 {meta.get('agent_root') or d.name}"
            head = " ".join(meta["prompt"].split())[:15]
            cands = [s for s in kiro_sessions if tag in (s.get("title") or "")] or [
                s for s in kiro_sessions
                if (s.get("title") or "").startswith(f"目标项目目录：{meta['cwd']} ") and head in (s.get("title") or "")
                and ts(s) >= start - 60]
            cands = [s for s in cands if s["sessionId"] not in used] or cands
            if cands:
                sid = min(cands, key=lambda s: abs(ts(s) - end))["sessionId"]
                res["kiro_session_id"] = sid
        else:
            folder = Path.home() / ".dsh/sessions" / ("-" + meta["cwd"].replace("/", "-") + "--")
            best = None
            for sd in folder.glob("session-*") if folder.is_dir() else []:
                born = sd.stat().st_birthtime if hasattr(sd.stat(), "st_birthtime") else sd.stat().st_ctime
                if start - 5 <= born <= end + 5 and sd.name not in used:
                    if best is None or born - start < best[0]:
                        best = (born - start, sd.name)
            if best:
                sid = best[1]
                res["session_id"] = sid
        if sid:
            used.add(sid)
            try:
                repository.write_result(d, res)
            except repository.RepositoryError:
                continue  # 旧记录的结果不完整时跳过，不影响其他任务
            filled[meta["worker"]] += 1
    return filled


def _output_session(task_dir: Path, worker: str) -> str:
    return query._output_session(task_dir, worker)


def list_tasks(
    settings: Settings, limit: int = 20, worker: str | None = None, status: str | None = None, q: str | None = None
) -> list[dict]:
    return query.list_tasks(settings.home / "tasks", limit, worker, status, q, _pid_alive)


def stats(settings: Settings, days: int = 7) -> dict:
    """按主任务统计交付，按实际执行统计次数、耗时及已知费用。"""
    return query.stats(settings, days, _pid_alive)



def _extra_workers(settings: Settings) -> dict:
    """经 AGENT_HUB_AGENTS 注册的其他 Worker：只检查命令是否可用，不调用模型。"""
    from . import agents
    from .agents.registry import PLUGIN_ERRORS
    extra = {"plugin_errors": list(PLUGIN_ERRORS)} if PLUGIN_ERRORS else {}
    for name in agents.names():
        if name in WORKERS:
            continue
        adapter = agents.get(name)
        reason = adapter.available(settings)
        extra[name] = {"command": adapter.command(settings), "found": reason is None, "note": reason or adapter.label,
                       "capabilities": agents.capability_table()[name]}
    return extra


def check_workers(settings: Settings) -> dict:
    """检查各 worker 的可执行文件和凭据是否就绪（不调用模型）。"""
    def exists(cmd: list[str]) -> bool:
        return bool(cmd) and all(Path(p).exists() for p in cmd if p.startswith("/"))

    secrets = secret_status()
    key = secrets["DEEPSEEK_API_KEY"]
    bailian = secrets["BAILIAN_API_KEY"]
    kiro_agent = settings.kiro_workspace / ".kiro/agents/orchestrator.json"
    return {
        "kiro": {
            "command": settings.kiro_cmd,
            "found": exists(settings.kiro_cmd),
            "agent_file": str(kiro_agent),
            "agent_found": kiro_agent.is_file(),
            "model": settings.kiro_model or "默认",
            "running": running_count(settings, kiro=True),
            "max_running": settings.max_kiro_running,
            "workspace": str(settings.kiro_workspace),
            "write_scope": settings.kiro_write_scope,
            "read_only_roots": [str(r) for r in settings.read_only_roots],
            "note": "主控：拆解任务、自己做或派给 Codex / dsh / workbuddy、亲自验收。权限由 orchestrator.json 控制",
        },
        "claude": {
            "command": settings.claude_cmd,
            "found": exists(settings.claude_cmd),
            "review_mode": settings.review_mode,
            "model": settings.claude_model, "review_model": settings.review_model,
            "note": "claude-bailian 默认用于裁判，支持指定为主控或执行者",
        },
        "dsh": {
            "command": settings.dsh_cmd,
            "found": exists(settings.dsh_cmd),
            "DEEPSEEK_API_KEY": key,
            "BAILIAN_API_KEY": bailian,
            "note": "" if bailian != "missing" or key != "missing" else "headless 用哪个 provider 取决于 ~/.dsh/profiles/headless/cordis.patch.yml；对应的 key 缺失时任务会失败（MISSING_CREDENTIAL）",
        },
        "codex": {
            "command": settings.codex_cmd, "found": exists(settings.codex_cmd),
            "model": settings.codex_model or "本机默认", "effort": settings.codex_effort or "默认",
            "note": "使用本机 Codex CLI 登录，运行 codex login status 检查。",
        },
        "workbuddy": {
            "command": settings.wb_cmd,
            "found": exists(settings.wb_cmd),
            "permission_mode": settings.wb_permission_mode,
            "CODEBUDDY_API_KEY": secrets["CODEBUDDY_API_KEY"],
            "CODEBUDDY_INTERNET_ENVIRONMENT": secrets["CODEBUDDY_INTERNET_ENVIRONMENT"],
            "note": "found 只表示文件存在。认证方式：完整版 codebuddy 交互 /login，或 .env.local 中的 CODEBUDDY_API_KEY（国内版另需 CODEBUDDY_INTERNET_ENVIRONMENT=internal）",
        },
        **_extra_workers(settings),
        "allowed_roots": [str(r) for r in settings.allowed_roots],
        "home": str(settings.home),
        "running": running_count(settings, kiro=False),
        "max_running": settings.max_running,
    }
