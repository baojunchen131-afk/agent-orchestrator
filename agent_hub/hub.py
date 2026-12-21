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
import fcntl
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
from .workers import (SUB_WORKERS, WORKERS, build_command, dsh_event_text, kiro_continue_prompt, kiro_fix_prompt,
                      kiro_prompt,
                      kiro_resume_argv, parse_output, strip_ansi, task_agent_name, write_task_agent)

TASK_ID_RE = re.compile(r"^[0-9]{8}-[0-9]{6}-[a-z]+-[0-9a-f]{6}$")
MAX_WAIT_S = 50  # 单次 wait 的上限，避免超过 MCP 客户端的调用超时
LOG_CHUNK = 64 * 1024
STATUSES = ("running", "succeeded", "failed", "timeout", "cancelled", "lost")
# Kiro 主控任务启动时把自己的 task_id 放进这个环境变量；它通过 MCP 派发的子任务据此记录 parent_id
PARENT_ENV = "AGENT_HUB_PARENT_TASK"


class HubError(Exception):
    pass


def tasks_dir(settings: Settings) -> Path:
    path = settings.home / "tasks"
    path.mkdir(parents=True, exist_ok=True)
    return path


@contextmanager
def _lock(settings: Settings):
    """跨进程互斥：MCP server 和网页同时派发时，并发上限检查不会被绕过。"""
    with open(tasks_dir(settings) / ".lock", "w") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def resolve_cwd(cwd: str, settings: Settings) -> Path:
    path = Path(cwd).expanduser().resolve()
    if not path.is_dir():
        raise HubError(f"工作目录不存在: {path}")
    if not any(path == root or path.is_relative_to(root) for root in settings.allowed_roots):
        roots = ", ".join(str(r) for r in settings.allowed_roots)
        raise HubError(f"工作目录 {path} 不在允许的范围内（允许: {roots}）")
    return path


def _kiro_base_env(task_id: str) -> dict[str, str]:
    """Kiro 进程的环境：不带 worker 的密钥（Kiro 用不到，带上的话它执行 env 就能看到）。

    env 文件里有的密钥一律去掉；Kiro 拉起的 MCP server 会自己从 env 文件读，再注入给 dsh / WorkBuddy。
    只存在于进程环境、env 文件里没有的密钥保留，否则 MCP server 拿不到。
    """
    from .config import SECRET_KEYS, read_env_file
    in_file = set(read_env_file())
    return {**{k: v for k, v in os.environ.items() if not (k in SECRET_KEYS and k in in_file)}, PARENT_ENV: task_id}


def check_not_protected(path: Path, settings: Settings, worker: str = "") -> None:
    """工作目录不能是受保护目录或在其内部；默认也不能是 Kiro 运行目录本身、不能是受保护目录的上级。

    配置页打开“允许把 Kiro 运行目录作为目标项目目录”后，Kiro 任务可以用 Kiro 运行目录（以及受保护目录的上级）
    作为目标：受保护目录仍写进 Kiro 的权限配置。Codex / dsh / WorkBuddy 没有可配置的禁止写入列表，始终不放开。
    """
    loose = settings.allow_workspace_target and worker == "kiro"
    if path == settings.kiro_workspace and not loose:
        raise HubError(f"不能把 Kiro 运行目录 {path} 作为工作目录（其中包含 agent-hub 和 .kiro 配置），请选择具体的项目目录；"
                       "如需放开，在配置页打开“允许把 Kiro 运行目录作为目标项目目录”（只对 Kiro 主控任务生效）")
    for p in protected_dirs(settings):
        if path == p or path.is_relative_to(p):
            raise HubError(f"工作目录 {path} 位于受保护目录 {p} 内，agent 不能修改它（可在配置页“受保护目录”调整）")
        if p.is_relative_to(path) and not loose:
            raise HubError(f"工作目录 {path} 包含受保护目录 {p}，worker 在里面可写（可在配置页“受保护目录”调整）")


def list_workdirs(settings: Settings, worker: str = "kiro") -> list[dict]:
    """派发页下拉框的候选目录：每个“允许的工作目录”本身和它下面一层的子目录，标出能不能用、原因、git 信息。

    按最近使用排在前面（看任务记录里的 cwd），其余按名称排序。隐藏目录（. 开头）不列出。
    """
    recent: dict[str, float] = {}
    for d in tasks_dir(settings).iterdir():
        m = _safe_meta(d) if d.is_dir() else {}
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
    if not TASK_ID_RE.match(task_id):
        raise HubError(f"非法的 task_id: {task_id}")
    path = tasks_dir(settings) / task_id
    if not path.is_dir():
        raise HubError(f"任务不存在: {task_id}")
    return path


def _pid_alive(pid_file: Path) -> bool:
    try:
        pid = int(pid_file.read_text())
        os.kill(pid, 0)
        return True
    except (FileNotFoundError, ValueError, ProcessLookupError):
        return False
    except PermissionError:
        return True


def _status(task_dir: Path) -> dict:
    result_file = task_dir / "result.json"
    if result_file.exists():
        try:
            result = json.loads(result_file.read_text(encoding="utf-8"))
            if isinstance(result, dict) and result.get("status") in STATUSES:
                return result
        except (ValueError, RecursionError):
            pass
    extra = {}
    if (task_dir / "live-decisions.json").exists() and not (task_dir / "cancel_requested").exists():
        from .live_decisions import pending
        questions = pending(task_dir)
        if questions:
            extra = {"needs_human": True, "hub_issues": questions}
    if (task_dir / "resumes.json").exists():
        try:
            extra["resumes"] = json.loads((task_dir / "resumes.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
    pid_file = task_dir / "runner.pid"
    if not pid_file.exists():
        # runner 刚启动、还没写 pid；超过 30 秒仍没有则视为丢失
        try:
            age = time.time() - task_dir.stat().st_mtime
        except FileNotFoundError:
            return {"status": "lost", "missing": task_dir.name}
        if age < 30:
            return {"status": "running", **extra}
    elif _pid_alive(pid_file):
        return {"status": "running", **extra}
    return {"status": "lost", **extra, "error": "runner 进程已退出但没有写结果，可能被强制终止"}


def _read_meta(task_dir: Path) -> dict:
    return json.loads((task_dir / "meta.json").read_text(encoding="utf-8"))


HANDOVER = "handover"  # 可续跑的中断主控目录里记录接管它子任务的续跑主控 ID


def _handover_target(lead_dir: Path) -> str | None:
    """lead_dir 的子任务已移交给哪个主控；只认对方 meta 里 adopts 指回来的记录。"""
    try:
        target = (lead_dir / HANDOVER).read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not TASK_ID_RE.match(target) or _safe_meta(lead_dir.parent / target).get("adopts") != lead_dir.name:
        return None
    return target


def child_owner(meta: dict, root: Path) -> str | None:
    """子任务当前的有效主控：从来源 parent_id 出发，沿续跑移交记录走到最新一轮。"""
    owner = meta.get("parent_id")
    seen = set()
    while owner and owner not in seen and TASK_ID_RE.match(owner):
        seen.add(owner)
        target = _handover_target(root / owner)
        if not target:
            break
        owner = target
    return owner


def owned_children(lead_id: str, root: Path) -> dict[str, dict]:
    """lead_id 当前负责的子任务（自己派发的和接管的）：{task_id: meta}。"""
    found = {}
    for child in root.iterdir():
        if child.is_dir() and child.name != lead_id:
            meta = _safe_meta(child)
            if meta.get("parent_id") and child_owner(meta, root) == lead_id:
                found[child.name] = meta
    return found


def check_owner(task_id: str, owner: str, settings: Settings) -> dict:
    meta = _safe_meta(task_path(task_id, settings))
    if child_owner(meta, tasks_dir(settings)) != owner:
        raise HubError("主控只可查询自己的子任务")
    return meta


def _session_key(meta: dict) -> tuple[str, str] | None:
    sid = meta.get("kiro_session_id") or meta.get("session_id")
    return (meta.get("worker", ""), sid) if sid else None


def _check_session_free(worker: str, continue_info: dict, settings: Settings) -> None:
    """续跑互斥（在派发锁内调用）：同一 worker 的同一会话或同一任务链同时只能有一个运行中的任务。"""
    sid = continue_info.get("session_id")
    root = continue_info.get("agent_root")
    prior = continue_info.get("task_id")
    for d in tasks_dir(settings).iterdir():
        if not d.is_dir():
            continue
        m = _safe_meta(d)
        if not m or m.get("worker") != worker or _status(d)["status"] != "running":
            continue
        same_chain = bool(root) and (m.get("agent_root") or d.name) == root
        if d.name == prior or same_chain or (sid and _session_key(m) == (worker, sid)):
            raise HubError(f"同一会话的任务 {d.name} 正在运行，请等它结束")


def _tail(path: Path, chars: int) -> str:
    if not path.exists():
        return ""
    text = path.read_text(encoding="utf-8", errors="replace")
    return text if len(text) <= chars else "…(前面省略)…\n" + text[-chars:]


def _worker_of(task_dir: Path) -> str:
    # task_id 的格式是 <日期>-<时间>-<worker>-<随机>
    parts = task_dir.name.split("-")
    return parts[2] if len(parts) == 4 else ""


def running_count(settings: Settings, kiro: bool | None = None, exclude: str | None = None) -> int:
    """kiro=None 统计全部；True 只统计主控和规划者；False 只统计 Codex / dsh / workbuddy。

    exclude：规划者交接给监工时不计自己，名额在派发锁内直接转给监工。
    """
    count = 0
    for d in tasks_dir(settings).iterdir():
        if not d.is_dir() or d.name == exclude:
            continue
        meta = _safe_meta(d)
        if kiro is not None and (routing.lead(meta) or meta.get("role") == "planner") != kiro:
            continue
        if kiro is False and _safe_meta(d).get("review_of"):
            continue
        if _status(d)["status"] == "running":
            count += 1
    return count


def resolve_model(worker: str, model: str | None, settings: Settings) -> tuple[Settings, str]:
    """按任务指定 Codex / dsh / workbuddy 的模型。返回 (本任务使用的 settings, 实际模型名；空表示默认)。

    指定的模型必须在 models.available_models 返回的可选列表里；列表读取失败时只校验格式。
    """
    field = {"claude": "claude_model", "codex": "codex_model", "dsh": "dsh_model", "workbuddy": "wb_model"}.get(worker)
    model = (model or "").strip()
    if not model:
        return settings, (getattr(settings, field) if field else "") or ""
    if not field:
        raise HubError("只有 claude-bailian、Codex、dsh 和 workbuddy 支持按任务指定模型")
    info = {} if worker in ("codex", "claude") else models.available_models(settings)[worker]
    if info.get("choices") and model not in info["choices"]:
        raise HubError(f"{worker} 不支持模型 {model}，可选值: {', '.join(info['choices'])}（不传 model 则用默认）")
    try:
        validate({field: model})
    except ValueError as exc:
        raise HubError(str(exc)) from exc
    return replace(settings, **{field: model}), model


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
    if not any(directory.iterdir()):
        directory.rmdir()


def _dispatch_failed(directory, exc):
    from .runner import write_json
    write_json(directory / "result.json", {"status": "failed", "finished_at": time.time(),
               "error": f"Runner 启动失败：{exc}", "exit_code": None})


def _autofix_dispatched(settings: Settings, root: str | None) -> int:
    """整条任务链已实际派出的自动返工次数；Runner 没启动起来的不算。"""
    if not root:
        return 0
    count = 0
    for d in tasks_dir(settings).iterdir():
        m = _safe_meta(d) if d.is_dir() else {}
        if (m.get("source") == "autofix" and routing.lead(m) and (m.get("agent_root") or d.name) == root
                and not str(_status(d).get("error") or "").startswith("Runner 启动失败")):
            count += 1
    return count


def delegate(
    worker: str, prompt: str, cwd: str, timeout_s: int | None, settings: Settings, source: str = "mcp",
    model: str | None = None, review_of: str | None = None, continue_info: dict | None = None,
    isolate: bool = False, reviewer: str = "auto", economy: bool = False, saver: bool = False, template: str | None = None,
    preferred_worker: str = "auto", optional: bool = False, retry_of: str | None = None, planner: str = "none",
    planned: dict | None = None, stage: dict | None = None, depends_on: list[str] | None = None,
    acceptance: list[str] | None = None, review_digest: str | None = None, schedule_key: str | None = None,
) -> dict:
    """派发任务。planner 不为 none 时先派只读规划者，规划完成后由 Hub 启动监工（双阶段模式）。

    planned（监工，由规划者的 runner 传入）和 stage（规划者自己的后续参数）只供 Hub 内部使用。
    schedule_key 只用于主控通过 MCP 派发的子任务，记入 meta.schedule_key 供调度器认领；同一主控下不能重复。
    saver 为 True 时启用极致省额模式：锁定 Kiro 主控执行、百炼终审，禁用隐式 Codex。
    """
    aliases = {"claude-bailian": "claude", "claude-bailian-lead": "claude-lead"}
    if not all(isinstance(x, str) for x in (worker, reviewer, preferred_worker, planner)):
        raise HubError("角色必须是字符串")
    worker, reviewer, preferred_worker, planner = (aliases.get(x, x) for x in (worker, reviewer, preferred_worker, planner))
    if preferred_worker not in ("auto", "random", *SUB_WORKERS):
        raise HubError("无效的执行者")
    if reviewer not in ("auto", "claude", "codex") or not isinstance(economy, bool) or not isinstance(saver, bool):
        raise HubError("审查员或成本模式不合法")
    if planner not in stages.PLANNER_CHOICES:
        raise HubError("规划者只能是 none、auto、codex 或 claude-bailian（只读规划）")
    if (planned and source != "plan") or (source == "plan" and not planned) or (stage and (
            source != "web" or worker not in stages.PLANNERS or planner != "none")):
        raise HubError("规划阶段参数只供 Hub 内部使用")
    if template is not None:
        from .template_stats import TEMPLATES
        if source != "web" or not isinstance(template, str) or template not in TEMPLATES:
            raise HubError("无效的任务模板")
    requested = worker
    if source == "mcp" and worker == "kiro":
        raise HubError("未知 worker: kiro，执行模式请用 kiro-worker")
    controller = source in ("web", "autofix", "plan") and worker in ("kiro", "codex-lead", "claude-lead", "auto", "random")
    # 极致省额模式：锁定 Kiro 主控执行、百炼终审，禁用隐式 Codex
    if saver:
        if source not in ("web", "autofix"):
            raise HubError("极致省额模式仅支持网页或 API 派发")
        if not controller:
            raise HubError("极致省额模式需要主控任务")
        if settings.review_mode == "off":
            raise HubError("请先开启独立审查再使用极致省额模式")
        worker = "kiro"
        model = None
        preferred_worker = "kiro"
        reviewer = "claude"
        planner = "none"
        economy = False
    if worker in ("kiro-worker", "random-worker", "auto-worker"):
        worker = worker.removesuffix("-worker")
    if planner != "none" and (not controller or source != "web" or continue_info):
        raise HubError("规划者只用于网页或 API 新派发的主控任务")
    if acceptance is not None and (not controller or source != "web" or continue_info):
        raise HubError("验收清单只能在网页或 API 新派发主控时提供，续跑请用 continue_task 显式修订")
    try:
        frozen = accept.freeze(acceptance)  # 规划前冻结用户清单
    except accept.AcceptanceError as exc:
        raise HubError(str(exc)) from exc
    if continue_info:
        frozen = _inherited_acceptance(continue_info, settings)
    elif planned:
        frozen = planned.get("acceptance")
        if frozen is not None and not accept.valid(frozen):
            raise HubError("执行计划合并后的验收清单无效")
    elif stage:
        frozen = stage.get("acceptance")
    execution_name = "kiro-worker" if preferred_worker == "kiro" else preferred_worker
    reason = "手动选择"
    owner = os.environ.get(PARENT_ENV, "") if source == "mcp" else ""
    owner_meta = _safe_meta(task_path(owner, settings)) if owner and TASK_ID_RE.match(owner) else {}
    if owner_meta:
        saver = owner_meta.get("saver", False)
        economy = owner_meta.get("economy", False)
        selected = owner_meta.get("preferred_worker", "auto")
        if selected != "auto" and worker in ("auto", "random", *SUB_WORKERS):
            if worker != selected:
                model = None
            worker, reason = selected, "主控任务指定执行者"
    if worker in ("auto", "random"):
        def eligible(candidate):
            if settings.review_mode == "off":
                return True
            if controller:
                if candidate == reviewer:
                    return False
                if planner == "none" and reviewer == "auto":
                    return True
                try:
                    chosen = _choose_planner(planner, reviewer, settings) if planner != "none" else None
                    participants = []
                    if chosen and preferred_worker not in ("auto", "random"):
                        participants.append({"worker": preferred_worker, "model": getattr(settings, preferred_worker + "_model", "")})
                    routing.reviewer({"worker": candidate, "model": getattr(settings, candidate + "_model", ""),
                                      "planner": chosen, "reviewer": reviewer}, settings, participants)
                except (ValueError, HubError):
                    return False
            elif owner_meta.get("planner"):
                try:
                    routing.reviewer(owner_meta, settings, [{"worker": candidate, "model": getattr(settings, candidate + "_model", "")}])
                except ValueError:
                    return False
            return True
        try:
            worker, reason = routing.choose(prompt, settings, controller, resolve_cwd(cwd, settings), owner_meta,
                                            randomize=worker == "random", eligible=eligible)
        except ValueError as exc:
            raise HubError(str(exc)) from exc
    elif controller and worker.endswith("-lead"):
        worker = worker.removesuffix("-lead")
    if planned and planned.get("route_reason"):
        reason = planned["route_reason"]  # 自动选择的监工在规划前已确定，保留当时的理由
    if economy and worker == "codex":
        settings = replace(settings, codex_effort="low")
    allowed = SUB_WORKERS if source == "mcp" else WORKERS
    if source == "review" and (not review_of or worker not in ("claude", "codex")):
        raise HubError("裁判必须关联原任务")
    if review_of and source != "review" or review_digest and not review_of:
        raise HubError("只允许独立审查流程指定原任务")
    if worker not in allowed:
        raise HubError(f"未知 worker: {worker}，可选值: {', '.join(allowed)}")
    if not prompt.strip():
        raise HubError("prompt 不能为空")
    workdir = resolve_cwd(cwd, settings)
    check_not_protected(workdir, settings, worker)
    if worker in ("codex", "claude") and not review_of and any(workdir.is_relative_to(r) or r.is_relative_to(workdir)
                                                   for r in settings.read_only_roots):
        raise HubError("工作目录与只读目录重叠")
    if owner_meta.get("worker") in ("codex", "claude") and not workdir.is_relative_to(Path(owner_meta["cwd"])):
        raise HubError("子任务必须位于主控项目内")
    default_timeout = min(settings.review_timeout_s, settings.max_timeout_s) if review_of else settings.default_timeout_s
    timeout = default_timeout if timeout_s is None else timeout_s
    if not 1 <= timeout <= settings.max_timeout_s:
        raise HubError(f"timeout_s 必须在 1 到 {settings.max_timeout_s} 之间")
    is_kiro = worker == "kiro"
    used_model = settings.kiro_model if is_kiro else ""
    if is_kiro and model:
        raise HubError("Kiro 的模型在配置页设置，不支持按任务指定")
    if is_kiro:
        # Kiro 必须在 workspace 根目录运行才能加载 .kiro；用户选的项目目录写进 prompt
        if not (settings.kiro_workspace / ".kiro/agents/orchestrator.json").is_file():
            raise HubError(f"缺少主控 agent 配置: {settings.kiro_workspace}/.kiro/agents/orchestrator.json")
        run_dir = settings.kiro_workspace
        if any(workdir == ro or workdir.is_relative_to(ro) for ro in settings.read_only_roots):
            raise HubError(f"目标项目目录 {workdir} 在只读参考目录内，Kiro 不能修改它")
        argv = stdin_text = None  # 需要 task_id 生成专用 agent，在锁内拼装
        # 结束后用来生成审查用的 diff；继续任务沿用原任务的基线，审查覆盖所有轮次的改动
        git_base = (continue_info or {}).get("git_base")
    else:
        git_base = (continue_info or {}).get("git_base")
        run_dir = workdir
        settings, used_model = resolve_model(worker, model, settings)
        if worker == "claude" and review_of:
            used_model = settings.review_model
    parent_id = os.environ.get(PARENT_ENV, "") if source == "mcp" else ""
    if parent_id and not TASK_ID_RE.match(parent_id):
        parent_id = ""

    if controller and preferred_worker == "kiro" and not (settings.kiro_workspace / ".kiro/agents/orchestrator.json").is_file():
        raise HubError("指定的 Kiro 执行者缺少 agent 配置")
    if controller and preferred_worker not in ("auto", "random") and not routing.available(
        getattr(settings, ("wb" if preferred_worker == "workbuddy" else preferred_worker) + "_cmd")
    ):
        raise HubError("指定执行者的命令不可用，请检查配置")
    plan_worker = planner if planner != "none" else ((planned or {}).get("worker") or (continue_info or {}).get("planner"))
    if planner != "none":
        plan_worker = planner = _choose_planner(planner, reviewer, settings)
    if controller and (plan_worker or reviewer != "auto") and settings.review_mode != "off":
        try:
            contributors = []
            if plan_worker and preferred_worker not in ("auto", "random"):
                contributors.append({"worker": preferred_worker, "model": getattr(settings, preferred_worker + "_model", "")})
            routing.reviewer({"worker": worker, "model": used_model, "reviewer": reviewer,
                              "planner": plan_worker}, settings, contributors)
        except ValueError as exc:
            raise HubError(str(exc)) from exc
    if depends_on and (not parent_id or retry_of or not isinstance(depends_on, list)
                       or not all(isinstance(d, str) for d in depends_on)):
        raise HubError("只有新子任务可以指定依赖，重试自动继承")
    if not isinstance(optional, bool) or ((optional or retry_of) and not parent_id):
        raise HubError("只有子任务可设置 optional 或 retry_of")
    if schedule_key is not None and not isinstance(schedule_key, str):
        raise HubError("schedule_key 必须是字符串")
    schedule_key = (schedule_key or "").strip() or None
    if schedule_key and (source != "mcp" or not parent_id or review_of):
        raise HubError("schedule_key 只能用于主控通过 MCP 派发的子任务")
    if schedule_key and (len(schedule_key) > 200 or any(ord(c) < 32 or ord(c) == 127 for c in schedule_key)):
        raise HubError("schedule_key 不能超过 200 字或包含控制字符")
    if planner != "none":
        # 双阶段：先派只读规划者，监工参数记在规划任务里，规划成功后由 Hub 启动监工
        lead_name = worker if worker == "kiro" else worker + "-lead"
        return delegate(planner, prompt, str(workdir), timeout, settings, source="web", reviewer=reviewer,
                        economy=economy, saver=saver, template=template, preferred_worker=preferred_worker,
                        stage={"worker": lead_name, "preferred_worker": preferred_worker, "reviewer": reviewer,
                               "economy": economy, "timeout_s": timeout, "route_reason": reason,
                               **({"acceptance": frozen} if frozen else {})})
    with _lock(settings), ExitStack() as rollback:
        if planned and (tasks_dir(settings) / planned["task_id"] / "cancel_requested").exists():
            raise HubError("规划任务已取消，不再启动监工")
        if (controller or stage) and running_count(settings, kiro=True, exclude=(planned or {}).get("task_id")) >= settings.max_kiro_running:
            raise HubError(f"百炼 / Codex / Kiro 主控共享并发已达上限 {settings.max_kiro_running}，请等待已有任务结束")
        if not controller and not stage and not review_of and running_count(settings, kiro=False) >= settings.max_running:
            raise HubError(f"同时运行的百炼 / Codex / dsh / WorkBuddy 任务已达上限 {settings.max_running}，请等待已有任务结束")
        task_id = f"{time.strftime('%Y%m%d-%H%M%S')}-{worker}-{secrets.token_hex(3)}"
        task_dir = tasks_dir(settings) / task_id
        project = Path((continue_info or {}).get("project", workdir))
        returning = (continue_info or {}).get("return_ticket")
        adopts = None
        takeover_hint = ""
        recovery_scope = (continue_info or {}).get("repair_scope")
        retry_spec = None
        if continue_info:
            if continue_info.get("decision_batch"):
                from . import intervention
                recovery_scope = intervention.check_target(settings, continue_info["task_id"], continue_info["decision_batch"])
            _check_session_free(worker, continue_info, settings)
            prior_dir = task_path(continue_info["task_id"], settings)
            if returning:
                adopts = prior_dir.name
            elif _status(prior_dir)["status"] == "lost":
                from . import takeover
                if continue_info.get("decision_batch") and not continue_info.get("manual_retry"):
                    raise HubError("主控已丢失，请核对后手动重投")
                if source != "web" or not controller:
                    raise HubError("丢失的主控仅允许人工接管")
                recovery_scope, takeover_hint = takeover.prepare(
                    prior_dir, settings, continue_info.get("decision_batch"), recovery_scope)
                adopts = prior_dir.name
            elif is_kiro:
                # 只接管可续跑的中断轮次、同一任务链、尚未移交过的子任务
                if (_status(prior_dir).get("resumable") and not _handover_target(prior_dir)
                        and (_safe_meta(prior_dir).get("agent_root") or prior_dir.name) == continue_info.get("agent_root")):
                    adopts = prior_dir.name
        chain_budget = None
        if controller:
            # 根主控派发时快照预算；续跑、自动返工、接管沿用上一轮的快照，不重置限额和起点
            if continue_info:
                chain_budget = _safe_meta(task_path(continue_info["task_id"], settings)).get("budget")
            else:
                try:
                    started = _safe_meta(tasks_dir(settings) / planned["task_id"]).get("created_at") if planned else None
                    chain_budget = budgets.snapshot(settings.home, project, started)
                except (OSError, ValueError) as exc:
                    raise HubError(f"预算配置无效: {exc}") from exc
            if continue_info:
                # 手动续跑、决策续跑、接管、自动返工都不能越过整链耗时；自动返工按整链实际派出次数限额
                try:
                    if source == "autofix":
                        budgets.check_autofix(chain_budget, economy,
                                              _autofix_dispatched(settings, continue_info.get("agent_root")))
                    else:
                        budgets.check_duration(chain_budget, economy, "续跑")
                except ValueError as exc:
                    raise HubError(str(exc)) from exc
        elif review_of:
            try:
                budgets.check_duration(_safe_meta(task_path(review_of, settings)).get("budget"), economy, "独立审查")
            except ValueError as exc:
                raise HubError(str(exc)) from exc
        try:
            cfg = lifecycle.policy(settings.home, project) if controller else {}
            parent = {}
            if parent_id:
                parent = _safe_meta(task_path(parent_id, settings))
                if not routing.lead(parent):
                    raise HubError("缺少有效主控")
                if (task_dir.parent / parent_id / "closing").exists():
                    raise HubError("主控正在退出")
                if (task_dir.parent / parent_id / "cancel_requested").exists():
                    raise HubError("主控已请求取消")
                if (parent.get("takeover") or (task_dir.parent / parent_id / "resumes.json").exists()) and not retry_of:
                    # MCP 请求可能已经成功，但断线时主控没有收到 task_id。
                    for tid, child in owned_children(parent_id, task_dir.parent).items():
                        child_cwd = parent["cwd"] if child.get("isolated_child") else child.get("cwd")
                        if (child_cwd == str(workdir) and child.get("prompt", "").strip() == prompt.strip()
                                and _status(task_dir.parent / tid)["status"] in ("running", "succeeded")):
                            raise HubError(f"续接前已派发相同任务 {tid}，请用 get_task 或 wait_task 核对，不要重复派发")
                dependencies = []
                for dependency in depends_on or []:
                    prior_meta = check_owner(dependency, parent_id, settings)
                    dependencies.append(prior_meta.get("unit_id") or dependency)
                depends_on = list(dict.fromkeys(dependencies))
                from . import dependencies as deps, recovery
                # 新任务按逻辑子任务的当前执行校验，不采信某次历史成功
                deps.check(settings, parent_id, parent, depends_on)
                if retry_of:
                    prior = task_path(retry_of, settings)
                    if child_owner(_safe_meta(prior), tasks_dir(settings)) == parent_id:
                        paused = _status(prior).get("retry_pause")
                        if paused:
                            raise HubError(paused["reason"] + "，已暂停重试，请主控核对")
                        if any(m.get("retry_of") == retry_of for m in owned_children(parent_id, tasks_dir(settings)).values()):
                            raise HubError("请使用该子任务最新一次执行的 ID 重试")
                retry_spec = recovery.check_retry(settings, parent_id, parent, retry_of, isolate, workdir)
                if retry_spec is not None:
                    optional = retry_spec["optional"]
                elif retry_of:
                    prior = task_path(retry_of, settings)
                    previous = _safe_meta(prior)
                    if (not previous.get("parent_id") or child_owner(previous, tasks_dir(settings)) != parent_id
                            or _status(prior)["status"] in ("running", "succeeded")):
                        raise HubError("只能重试同一主控已失败的子任务")
                    optional = previous.get("optional", False)
                    depends_on = previous.get("depends_on", [])
                    deps.check(settings, parent_id, parent, depends_on, previous.get("unit_id") or retry_of)
                if economy:
                    key = parent.get("agent_root") or parent_id
                    count = sum(1 for d in tasks_dir(settings).iterdir() if d.is_dir()
                                and _safe_meta(d).get("budget_root") == key)
                    if count >= 2:
                        raise HubError("节省模式已派发两次，请主控自行完成剩余任务")
                if not review_of:
                    key = parent.get("agent_root") or parent_id
                    chain = [{"worker": m.get("worker"), "status": _status(d)["status"]} for d in tasks_dir(settings).iterdir()
                             if d.is_dir() and (m := _safe_meta(d)).get("budget_root") == key]
                    try:
                        budgets.check_dispatch(parent.get("budget"), economy, chain, worker)
                    except ValueError as exc:
                        raise HubError(str(exc)) from exc
                if parent and _status(task_path(parent_id, settings))["status"] != "running":
                    raise HubError("父任务已结束")
                if parent.get("project") != parent.get("cwd") and parent.get("project"):
                    if not workdir.is_relative_to(Path(parent["cwd"])):
                        raise HubError("子任务必须在父任务独立工作树内执行")
            if isolate and (not parent or not routing.lead(parent) or
                            workdir != Path(parent["cwd"]) or worker not in SUB_WORKERS):
                raise HubError("隔离派发需要运行中的主控，cwd 必须是主控项目根目录")
            if schedule_key:
                # 锁内检查：同一主控下同一调度键只能派发一次，调度器据此精确认领
                for other in tasks_dir(settings).iterdir():
                    m = _safe_meta(other) if other.is_dir() and other.name != task_id else {}
                    if m.get("schedule_key") == schedule_key and m.get("parent_id") and (
                            m["parent_id"] == parent_id or child_owner(m, tasks_dir(settings)) == parent_id):
                        raise HubError(f"调度键 {schedule_key} 已由子任务 {other.name} 认领，不能重复派发")
            if parent_id:
                for sibling, existing in owned_children(parent_id, tasks_dir(settings)).items():
                    if (bool(existing.get("isolated_child")) != isolate
                            and _status(tasks_dir(settings) / sibling)["status"] == "running"):
                        raise HubError("同一主控不能混用并行隔离和共享写入，请等当前批次结束")
            from . import manual
            if isolate or (cfg.get("worktree") and not continue_info):
                manual.check(settings, workdir, workspace.root_of(workdir), None)
                if any(workdir.is_relative_to(r) for r in settings.read_only_roots):
                    raise HubError("不能从只读目录创建工作树")
                target = workspace.destination(workdir, task_id, isolate)
                if not any(target.is_relative_to(r) for r in settings.allowed_roots):
                    raise HubError("独立工作树目录需要在 allowed_roots 内")
                check_not_protected(target, settings, worker)
                if any(target.is_relative_to(r) for r in settings.read_only_roots):
                    raise HubError("工作树位于只读目录")
                root = workdir
                head = workspace.current_commit(root)
                if head is None:
                    raise HubError("独立工作树需要仓库已有首次提交，请先提交或关闭工作树隔离")
                workdir = workspace.create(root, task_id, isolate)
                rollback.callback(_rollback_tree, root, task_id, workdir, isolate, head)
            git_root = workspace.root_of(workdir)
            from . import takeover
            takeover.check_workspace(task_dir.parent, workdir, git_root)
            held = manual.check(settings, workdir, git_root, continue_info)
            if held:
                cfg = {**cfg, "tests": cfg.get("tests") or _safe_meta(prior_dir).get("tests", [])}
            work_prompt = prompt + (f"\n\n{planned['brief']}" if planned and planned.get("brief") else "")
            if takeover_hint:
                work_prompt += "\n" + takeover_hint
            if recovery_scope is not None:
                work_prompt += ("\n本轮派发仅限以下任务，请按依赖顺序用 retry_of 和原隔离方式逐项恢复，"
                                "空清单表示不得派发。\n" + json.dumps(recovery_scope, ensure_ascii=False))
            if controller or (parent_id and not review_of):
                from .issues import LEAD_HINT, WORKER_HINT
                work_prompt += "\n\n" + (LEAD_HINT if controller else WORKER_HINT)
            if controller and frozen:
                work_prompt += accept.hint(frozen)
            if not is_kiro:
                run_dir = workdir
                if stage:
                    plan_task = prompt + (accept.listing(frozen) + "执行计划不得删减或放宽上述清单。" if frozen else "")
                    argv, stdin_text = stages.command(worker, settings, stages.planner_prompt(
                        plan_task, str(workdir), stage["worker"].removesuffix("-lead"), preferred_worker, reviewer))
                elif worker == "claude" and not review_of:
                    argv, stdin_text = bailian.command(settings, work_prompt, workdir, task_id, controller,
                                                       (continue_info or {}).get("session_id"))
                elif controller:
                    argv, stdin_text = codex.lead_command(settings, work_prompt, workdir, task_id, economy)
                else:
                    argv, stdin_text = build_command(worker, work_prompt, settings, cwd=workdir)
                if controller and preferred_worker not in ("auto", "random"):
                    stdin_text = f"用户指定执行者 {execution_name}，派发时只选它。\n" + stdin_text
                if worker == "codex" and review_of:
                    argv[argv.index("--sandbox") + 1] = "read-only"
                    stdin_text = prompt
                if worker == "codex" and continue_info and not returning:
                    argv[-1:] = ["resume", continue_info["session_id"], "-"]
            if git_root and not review_of and not stage:
                # 续跑主控接管的子任务可以继续使用共享目录；其他运行中的写入仍互斥
                inherited = owned_children(adopts, tasks_dir(settings)) if adopts else {}
                for other in tasks_dir(settings).iterdir():
                    if not other.is_dir() or other.name == parent_id or other.name in inherited:
                        continue
                    active = _safe_meta(other)
                    if active.get("git_root") != str(git_root) or _status(other)["status"] != "running":
                        continue
                    if source == "autofix" and active.get("review_of") == continue_info["task_id"]:
                        continue
                    raise HubError(f"Git 工作区正由 {other.name} 使用，请等待或使用独立工作树")
            if controller and not git_base:
                git_base = review.baseline(workdir)
            if parent_id and git_root and (isolate or workdir == Path(parent["cwd"])):
                try:
                    git_base = review.baseline(workdir)
                except (OSError, ValueError, subprocess.SubprocessError):
                    git_base = None  # 无法定位文件时由主控核对
        except (ValueError, OSError, subprocess.SubprocessError) as exc:
            raise HubError(f"无法准备工作区或验收配置: {exc}") from exc
        task_dir.mkdir()
        rollback.callback(_discard_unpublished, task_dir)
        agent_file = None
        if is_kiro and (not controller or project != workdir):
            settings = replace(settings, kiro_write_scope="target")
        if is_kiro:
            agent_root = (continue_info or {}).get("agent_root") or task_id
            instruction = ("节省模式，整条任务链最多派发两次子任务。\n" if economy else "") + work_prompt
            if saver:
                from .saver import knowledge
                instruction += knowledge(prompt)
                instruction = ("极致省额模式：锁定 Kiro 主控执行、百炼终审，禁止隐式调用 Codex。\n"
                              "遇到问题先查本地知识库，普通问题自行处理，审批要求不变。\n"
                              "连续三次失败时暂停，提供可复制的 Codex 交接摘要（包含任务 ID、当前进度、剩余工作）。\n\n") + instruction
            if controller and preferred_worker in ("auto", "random") and not continue_info:
                instruction += "\n派发编码子任务时使用 worker=auto，由 Hub 按用户的执行策略分配。"
            if preferred_worker not in ("auto", "random"):
                instruction = f"用户指定执行者 {execution_name}，派发时只选它。\n" + instruction
            if not controller:
                run_dir = task_dir
            agent_file = write_task_agent(settings, task_id, workdir, agent_task_id=agent_root,
                                          worker_dir=None if controller else run_dir)
            rollback.callback(Path(agent_file).unlink, missing_ok=True)
            if continue_info and not returning:
                argv, stdin_text = build_command(worker, "", settings, kiro_agent=task_agent_name(agent_root))
                argv = kiro_resume_argv(argv, continue_info["session_id"],
                                        kiro_continue_prompt(instruction, str(workdir)))
            else:
                task_prompt = (kiro_prompt(instruction, str(workdir), task_id) if controller else
                               f"目标项目目录：{workdir}\n请在目标目录执行，禁止派发。\n{work_prompt}")
                argv, stdin_text = build_command(worker, task_prompt, settings,
                                                 kiro_agent=task_agent_name(agent_root))
        snap = None
        if controller:
            try:  # 恢复点：存在目标仓库的 refs/agent-hub/snapshots/<task_id>，不碰工作区和暂存区
                snap = snapshot.take(workdir, task_id)
            except (OSError, subprocess.SubprocessError):
                snap = None
        sandboxed = False
        protect_bailian = worker == "claude" and not review_of and not owner_meta.get("sandboxed")
        if ((is_kiro and not owner_meta.get("sandboxed")) or protect_bailian) and settings.kiro_sandbox and sandbox.available():
            # 系统沙箱：shell 重定向、子进程写文件都受限。可写范围和 Kiro 权限配置一致，另加 git 元数据目录
            writable = [workdir] if protect_bailian or settings.kiro_write_scope == "target" else list(settings.allowed_roots)
            from .workers import git_dirs_outside
            writable += [Path(d) for d in git_dirs_outside(workdir)]
            if stage:
                writable = []  # 规划者只读：只放行 CLI 自身的状态和临时目录
            denied = [*protected_dirs(settings), *settings.read_only_roots]
            profile = task_dir / "sandbox.sb"
            profile.write_text(sandbox.build_profile(writable, denied), encoding="utf-8")
            argv = sandbox.wrap(argv, profile)
            sandboxed = True
        if stdin_text is not None:
            (task_dir / "stdin.txt").write_text(stdin_text, encoding="utf-8")
        meta = {
            "id": task_id, "worker": worker, "prompt": prompt, "cwd": str(workdir), "argv": argv,
            "timeout_s": timeout, "created_at": time.time(), "source": source, "model": used_model,
            "run_dir": str(run_dir), "parent_id": parent_id or None,
            "agent_file": str(agent_file) if agent_file else None,
            "role": "lead" if controller else "review" if review_of else "planner" if stage else "worker",
            "stage": stage, "planner": plan_worker if controller else None,
            "planner_id": ((planned or {}).get("task_id") or (continue_info or {}).get("planner_id")) if controller else None,
            "preferred_worker": preferred_worker,
            "template": template, "requested": requested, "route_reason": reason, "reviewer": reviewer, "economy": economy, "saver": saver,
            "review_root": (_safe_meta(task_path(review_of, settings)).get("agent_root") or review_of) if review_of else None,
            "budget_root": (parent.get("agent_root") or parent_id) if parent_id else None,
            "budget": chain_budget,
            "isolated_child": isolate, "optional": optional, "retry_of": retry_of,
            "project": str(project), "tests": cfg.get("tests", []), "build": cfg.get("build", []),
            # 派发时的分支，集成阶段据此判断分支是否被切换
            "integration_branch": integration.branch_of(workdir) if controller else None,
            "git_root": str(git_root) if git_root and not stage else None,
            "git_base": git_base, "review_of": review_of,
            "recovery": recovery_scope,
            "depends_on": retry_spec["depends_on"] if retry_spec else (depends_on or []),
            "decision_batch": (continue_info or {}).get("decision_batch"),
            "continue_of": (continue_info or {}).get("task_id"),
            # 本轮的补充需求（续接时由用户填写）；计划文件损坏时据此重建
            "requirement": (continue_info or {}).get("requirement"),
            "original_prompt": (continue_info or {}).get("original_prompt"),
            "agent_root": (continue_info or {}).get("agent_root") or (task_id if controller else None),
            "kiro_session_id": (continue_info or {}).get("session_id") if is_kiro else None,
            "session_id": (continue_info or {}).get("session_id") if not is_kiro else None,
            "adopts": adopts, "takeover": bool(takeover_hint), "runner_guard_version": 1,
            "fix_round": (continue_info or {}).get("fix_round", 0),
            "sandboxed": sandboxed if is_kiro or protect_bailian else None,
            "snapshot": snap,
            # 自动巡检配置随任务固定下来，Runner 按它定时检查（只对主控）
            "patrol": patrol.config_of(settings) if controller else None,
        }
        if schedule_key:
            meta["schedule_key"] = schedule_key
        if review_digest:
            meta["review_digest"] = review_digest  # 送审时的代码摘要，裁判返回时据此复核
        if controller and frozen:
            meta["acceptance"] = frozen
            history = (continue_info or {}).get("acceptance_history") or []
            if history:
                meta["acceptance_history"] = history
        meta.update(main_tasks.identity(meta, task_dir.parent))
        (task_dir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        if adopts:
            # 先登记移交再启动，续跑主控一启动就能管理子任务；启动失败时撤销，子任务仍归原主控，可再次续跑
            handover = tasks_dir(settings) / adopts / HANDOVER
            handover.with_suffix(".tmp").write_text(task_id, encoding="utf-8")
            handover.with_suffix(".tmp").replace(handover)
            rollback.callback(handover.unlink, missing_ok=True)
        if held:
            previous = held.read_text()
            held.unlink()
            rollback.callback(held.write_text, previous)
        # 密钥只通过环境变量传给 runner/worker，不写进任何文件
        try:
            subprocess.Popen(
                [sys.executable, "-m", "agent_hub.runner", str(task_dir)],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                start_new_session=True, cwd=str(Path(__file__).resolve().parents[1]),
                env=(merge_env(_kiro_base_env(task_id), kiro_env(settings)) if is_kiro
                     else codex.environment(task_dir, settings.codex_proxy) if worker == "codex"
                     else _claude_path_env(worker_env({**os.environ, **settings.extra_env})) if worker == "claude"
                     else worker_env({**os.environ, **settings.extra_env})),
            )
        except Exception as exc:
            _dispatch_failed(task_dir, exc)
            raise HubError(f"Runner 启动失败：{exc}") from exc
        rollback.pop_all()
    refresh_plan(task_id, meta, settings)
    return {"task_id": task_id, "worker": worker, "cwd": str(workdir), "timeout_s": timeout,
            **({"branch": f"agent/{task_id}"} if isolate else {}), "role": meta["role"],
            "model": used_model or "默认", "status": "running"}


def _choose_planner(planner: str, reviewer: str, settings: Settings) -> str:
    """规划者必须可用；自动选择优先 Codex，避开指定的裁判（禁止自审）。"""
    names = {"codex": "Codex CLI 命令", "claude": "claude-bailian 命令"}
    options = list(stages.PLANNERS) if planner == "auto" else [planner]
    for name in options:
        if planner == "auto" and name == reviewer:
            continue
        if routing.available(getattr(settings, name + "_cmd")):
            return name
    if planner == "auto":
        raise HubError("没有可用的规划者：Codex 和 claude-bailian 都不可用或与裁判相同，请检查配置页命令或改为不规划")
    raise HubError(f"规划者 {planner} 不可用，请检查配置页的“{names[planner]}”，或改为不规划")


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
                     reviewer=stage.get("reviewer", "auto"), economy=stage.get("economy", False),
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
        for other in tasks_dir(settings).iterdir():
            if other.is_dir() and _safe_meta(other).get("git_root") == str(path) and _status(other)["status"] == "running":
                raise HubError("工作树仍有运行中的任务")
        try:
            head = workspace.release(root, task_id, path)
            (directory / "released_head").write_text(head)
        except (ValueError, OSError, subprocess.SubprocessError) as exc:
            raise HubError(str(exc)) from exc
        return {"task_id": task_id, "released": True, "branch": f"agent/{task_id}"}


def _claude_path_env(base: dict[str, str]) -> dict[str, str]:
    """claude-bailian 是 `exec claude` 的脚本；claude 装在 nvm 目录下，网页服务的 PATH 不一定包含它。"""
    import glob
    import shutil
    dirs = [os.path.dirname(p) for p in [shutil.which("claude", path=base.get("PATH"))] if p]
    dirs += sorted(os.path.dirname(p) for p in glob.glob(os.path.expanduser("~/.nvm/versions/node/*/bin/claude")))
    if not dirs:
        # npm 原生包在更新时可能已安装二进制，但 bin/claude 链接尚未生成。
        import platform
        arch = {"arm64": "arm64", "x86_64": "x64"}.get(platform.machine())
        if arch and platform.system() == "Darwin":
            native = ("~/.nvm/versions/node/*/lib/node_modules/@anthropic-ai/claude-code/"
                      f"node_modules/@anthropic-ai/claude-code-darwin-{arch}/claude")
            dirs.extend(os.path.dirname(p) for p in sorted(glob.glob(os.path.expanduser(native)), reverse=True)
                        if os.path.isfile(p) and os.access(p, os.X_OK))
    path = os.pathsep.join(dict.fromkeys([*dirs, *base.get("PATH", "").split(os.pathsep)]))
    return {**base, "PATH": path}


def _review_requirement(settings, meta):
    from . import intervention
    requirement = meta.get("original_prompt") or meta["prompt"]
    answers = intervention.received(settings, meta)
    if answers:
        requirement += "\n本轮运行中已确认的用户答复（ask 和 reject 不授权执行）\n" + json.dumps(answers, ensure_ascii=False)
    return requirement


def _inherited_acceptance(continue_info: dict, settings: Settings) -> dict | None:
    """续跑、接管、返工继承上一轮清单；只有用户修订（版本递增）才能改变，不能自动降低。"""
    try:
        prior = _safe_meta(task_path(continue_info["task_id"], settings)).get("acceptance")
    except HubError:
        prior = None
    if "acceptance" not in continue_info:
        return prior
    new = continue_info["acceptance"]
    if new is not None and not accept.valid(new):
        raise HubError("验收清单格式无效")
    if prior and not continue_info.get("acceptance_changed") and new != prior:
        raise HubError("验收清单只能由用户显式修订，不能自动降低")
    if prior and continue_info.get("acceptance_changed") and (not new or new["version"] <= prior["version"]
                                                            or not new["reason"].strip()):
        raise HubError("修订验收清单必须写明理由并递增版本")
    return new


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
    if settings.review_mode == "off":
        return {"review_skipped": "独立审查已关闭"}
    task_dir = task_path(kiro_task_id, settings)
    meta = _read_meta(task_dir)
    base = meta.get("git_base")
    if not base:
        return {"review_skipped": "目标目录不是 git 仓库，无法生成 diff"}
    cwd = Path(meta["cwd"])
    try:
        changes = review.collect_changes(cwd, base)
    except (OSError, subprocess.SubprocessError) as exc:
        return {"review_skipped": f"读取 git 改动失败: {exc}"}
    if not changes["files"]:
        return {"review_skipped": "没有代码改动"}
    try:
        key = meta.get("agent_root") or kiro_task_id
        contributors = [m for d in tasks_dir(settings).iterdir() if d.is_dir()
                        and (m := _safe_meta(d)).get("budget_root") == key and m.get("worker")]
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
    meta = _read_meta(task_dir)
    info = {"task_id": task_id, "worker": meta["worker"], "cwd": meta["cwd"], "model": meta.get("model") or "", **_status(task_dir)}
    info.update(main_id=meta.get("main_id"), unit_id=meta.get("unit_id"),
                role=meta.get("role", "lead" if routing.lead(meta) else "review" if meta.get("review_of") else "worker"),
                route_reason=meta.get("route_reason"), economy=meta.get("economy", False), saver=meta.get("saver", False),
                preferred_worker=meta.get("preferred_worker", "auto"), requested=meta.get("requested"), reviewer=meta.get("reviewer", "auto"))
    if routing.lead(meta):
        info["delivery"] = lifecycle.delivery(task_dir, info, _status, info)
        info["project"] = meta.get("project", meta["cwd"])
    if meta.get("parent_id"):
        info["parent_id"] = meta["parent_id"]
    if info["status"] == "running":
        info["elapsed_s"] = round(time.time() - meta["created_at"], 1)
        tail = _tail(task_dir / "stdout.log", 6000 if meta["worker"] == "dsh" else 1500)
        if meta["worker"] == "dsh" and "\"type\"" in tail:
            tail = "".join(dsh_event_text(e) for e in parse_dsh_lines(tail))[-1500:]
        info["stdout_tail"] = tail
        return info
    stdout_file = task_dir / "stdout.log"
    stdout = stdout_file.read_text(encoding="utf-8", errors="replace") if stdout_file.exists() else ""
    parsed = parse_output(meta["worker"], stdout)
    text = parsed["text"]
    info["output"] = text if len(text) <= tail_chars else "…(前面省略)…\n" + text[-tail_chars:]
    info.update(parsed["extra"])
    if info["status"] != "succeeded":
        info["stderr_tail"] = _tail(task_dir / "stderr.log", 3000)
    info["log_dir"] = str(task_dir)
    return info


def detail(task_id: str, settings: Settings) -> dict:
    """网页详情页用：完整的 meta + 状态 + 解析后的输出。"""
    task_dir = task_path(task_id, settings)
    meta = _read_meta(task_dir)
    info = get(task_id, settings, tail_chars=200_000)
    root = tasks_dir(settings)
    owned = owned_children(task_id, root) if routing.lead(meta) else {}
    children = [s for s in (_summary(root / name) for name in sorted(owned)) if s]
    if routing.lead(meta):
        chain = meta.get("agent_root") or task_id
        spent = {"dispatched": 0, "input": 0, "output": 0, "cached": 0, "usd": 0, "priced": 0, "metered": 0, "unpriced": 0}
        chain_children = []
        planner_id = _safe_meta(root / chain).get("planner_id") if TASK_ID_RE.match(chain) else None
        rows, records = main_tasks.statistics_snapshot(settings)
        # 旧链接保留本次执行和日志。手动续跑后不允许将历史驳回当作当前待修问题。
        for row in rows:
            if not row["lead_id"]:
                continue
            ids = [a["task_id"] for a in row["attempts"]]
            if task_id in ids and ids.index(task_id) < ids.index(row["lead_id"]):
                info["superseded_by"] = row["lead_id"]
                info["main_delivery"] = row["delivery"]
                break
        for folder, m, res in records:
            # 规划阶段的用量计入同一条链，但不算派发次数
            if chain not in (m.get("agent_root"), m.get("budget_root"), m.get("review_root")) and folder.name != planner_id:
                continue
            if m.get("budget_root"):
                spent["dispatched"] += 1
                if m["budget_root"] == chain:
                    chain_children.append({"worker": m.get("worker"), "status": res.get("status")})
            usage = res.get("usage") or {}
            if usage:
                spent["metered"] += 1
                for name in ("input", "output", "cached"):
                    spent[name] += usage.get("cached_input_tokens" if name == "cached" else name + "_tokens", 0) or 0
            if isinstance(res.get("total_cost_usd"), (float, int)):
                spent["priced"] += 1
                spent["usd"] += res["total_cost_usd"]
            else:
                spent["unpriced"] += 1  # 没有报价的执行不算免费，费用合计只是下限
        spent["usd_complete"] = spent["unpriced"] == 0
        spent.update(budgets.view(meta.get("budget"), meta.get("economy", False), chain_children, _autofix_dispatched(settings, chain)))
        info["budget"] = spent
        try:
            info["plan"] = plan.view(root, chain)
        except (plan.PlanError, OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            info["plan"] = {"error": f"计划不可用：{exc}"}
        try:
            info["patrol"] = patrol.view(root, chain)
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            info["patrol"] = {"error": f"巡检记录不可用：{exc}"}
    review, review_history = _review_view(info, settings)
    # 网页展示用：冻结的原始完整清单（失败、未取证时也返回）；本轮逐项结果另放 acceptance_result
    info["acceptance_result"] = info.pop("acceptance", None)
    info["acceptance"] = meta.get("acceptance")
    if meta.get("acceptance_history"):
        info["acceptance_history"] = meta["acceptance_history"]
    return {**info, "prompt": meta["prompt"], "argv": meta["argv"], "timeout_s": meta["timeout_s"],
            "created_at": meta["created_at"], "source": meta.get("source", "mcp"),
            "run_dir": meta.get("run_dir", meta["cwd"]), "children": children,
            "review_of": meta.get("review_of"), "review": review, "review_history": review_history,
            "continue_of": meta.get("continue_of"),
            "stage": meta.get("stage"), "planner": meta.get("planner"), "planner_id": meta.get("planner_id"),
            "adopts": meta.get("adopts"), "handed_over_to": _handover_target(task_dir),
            "snapshot": {k: v for k, v in (meta.get("snapshot") or {}).items() if k in ("ref", "commit", "branch", "head")} or None,
            "fix_round": meta.get("fix_round") or 0,
            "human_items": chain_human_items(task_id, info, settings),
            "continued_by": [d.name for d in sorted(tasks_dir(settings).iterdir())
                             if d.is_dir() and _worker_of(d) == meta["worker"]
                             and _safe_meta(d).get("continue_of") == task_id] if meta["worker"] in ("kiro", "codex", "claude") else [],
            "can_continue": bool(meta["worker"] in ("codex", "claude") and not meta.get("parent_id") and not meta.get("review_of")
                                 and meta.get("role") != "planner" and (info.get("session_id") or
                                 (info["status"] == "lost" and routing.lead(meta))) and info["status"] != "running")
                            or routing.lead(meta) and meta["worker"] == "kiro" and info["status"] not in ("running", "succeeded")
                            or bool(routing.lead(meta) and meta["worker"] == "kiro" and info["status"] == "succeeded"
                                    and (info.get("kiro_session_id") or meta.get("kiro_session_id")))}


def patrol_alerts(owner: str, settings: Settings) -> list[dict]:
    """当前主控尚未收到的巡检提示（异常和里程碑），随它的 wait_task / get_task 结果返回，只交付一次。"""
    if not TASK_ID_RE.match(owner or "") or not routing.lead(_safe_meta(tasks_dir(settings) / owner)):
        return []
    try:
        return patrol.notices(tasks_dir(settings), owner)
    except (OSError, ValueError, KeyError, TypeError):
        return []


def human_items(task_id: str, info: dict, settings: Settings) -> list[dict]:
    """需要用户决定的事项：Kiro 汇报里的一节 + 它的审查里标为 needs_human 的问题。"""
    items = [{"source": "Kiro 汇报" if info["worker"] == "kiro" else "百炼汇报" if info["worker"] == "claude" else "Codex 汇报", "text": t} for t in report_human_items(info.get("output", ""))
             if info.get("role") == "lead"]
    rid = info.get("review_id")
    if info.get("review_of") or info.get("role") == "review":
        rid = task_id
    if rid:
        try:
            reviewed = get(rid, settings, tail_chars=0)
        except HubError:
            reviewed = {}
        for i in reviewed.get("review_issues", (reviewed.get("verdict") or {}).get("issues", [])):
            if i.get("needs_human"):
                loc = f"{i.get('file', '')}{':' + str(i['line']) if i.get('line') else ''}"
                item = {"source": "独立审查", "text": f"{i.get('problem', '')}" + (f"（{loc}）" if loc else "")}
                if i.get("unit_id") and reviewed.get("review_issues"):
                    item["unit_ids"] = [i["unit_id"]]
                if i.get("evidence") and reviewed.get("review_issues"):
                    item["evidence"] = i["evidence"]
                items.append(item)
    return items


def chain_human_items(task_id: str, info: dict, settings: Settings) -> list[dict]:
    """沿“任务 → 审查 → 自动修复任务 → 审查 …”收集需要你决定的事项，和交付状态（lifecycle.delivery）口径一致。

    只有主控任务走整条链；同一段文字只出现一次，标明来自哪一轮。
    """
    items, seen_text, seen_task = [], set(), set()
    cur, cur_info, rnd = task_id, info, 0
    while cur and cur not in seen_task:
        seen_task.add(cur)
        for x in human_items(cur, cur_info, settings):
            key = " ".join(x["text"].split())
            if key not in seen_text:
                seen_text.add(key)
                items.append({**x, "source": x["source"] + (f"（第 {rnd} 轮修复）" if rnd else ""), "task_id": cur})
        if cur_info.get("role") != "lead" or not cur_info.get("review_id"):
            break
        try:
            nxt = get(cur_info["review_id"], settings, tail_chars=0).get("autofix_id")
            cur_info = get(nxt, settings, tail_chars=0) if nxt else {}
        except HubError:
            break
        cur, rnd = nxt, rnd + 1
    return items


def _safe_meta(task_dir: Path) -> dict:
    try:
        return _read_meta(task_dir)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def _review_info(review_id: str | None, settings: Settings) -> dict | None:
    if not review_id:
        return None
    try:
        r = get(review_id, settings, tail_chars=0)
    except HubError:
        return None
    item = {"task_id": review_id, "status": r["status"], "verdict": r.get("verdict"), "models": r.get("models")}
    if r.get("review_stale"):
        # 结论已过期或无法复核：不把旧的 pass 当作有效终审
        item.update(verdict=None, stale_verdict=r.get("verdict"), review_stale=r["review_stale"])
    return item


def _review_view(info: dict, settings: Settings) -> tuple[dict | None, list]:
    """当前审查用交付链上的最新一轮；没有链信息时仍用本任务自己的 review_id。更早的轮次放进历史。"""
    if "latest_review_id" in info:
        current = info.get("latest_review_id")
        prior = [rid for rid in info.get("review_ids") or [] if rid != current]
    else:
        current, prior = info.get("review_id"), []
    history = []
    for rid in prior:
        item = _review_info(rid, settings)
        if item:
            history.append(item)
    return _review_info(current, settings), history


def read_log(task_id: str, stream: str, offset: int, settings: Settings) -> dict:
    """从 offset 字节开始读取日志的新增部分，供网页增量刷新。"""
    if stream not in ("stdout", "stderr"):
        raise HubError("stream 只能是 stdout 或 stderr")
    task_dir = task_path(task_id, settings)
    path = task_dir / f"{stream}.log"
    data = b""
    status = _status(task_dir)["status"]
    size = path.stat().st_size if path.exists() else 0
    offset = max(0, min(offset, size))
    if size > offset:
        with open(path, "rb") as fh:
            fh.seek(offset)
            data = fh.read(LOG_CHUNK)
        # 不在 UTF-8 多字节字符中间截断：去掉末尾不完整的字节（最多 3 个），留到下次再读
        for cut in range(4):
            chunk = data[: len(data) - cut] if cut else data
            try:
                chunk.decode("utf-8")
            except UnicodeDecodeError:
                continue
            data = chunk
            break
    # 去掉终端颜色和光标控制码（Kiro 的输出是给终端看的）。控制码以 ESC 开头，
    # 末尾不完整的一段留到下次再读，避免被拆成两半后显示成乱码。
    esc = data.rfind(b"\x1b")
    if esc != -1 and esc > len(data) - 32 and not re.search(rb"\x1b\[[0-9;?]*[A-Za-z]", data[esc:]):
        data = data[:esc]
    text = strip_ansi(data.decode("utf-8", errors="replace"))
    if stream == "stdout" and _read_meta(task_dir)["worker"] == "dsh" and text.lstrip().startswith("{"):
        # dsh 的 --json 事件流：只处理完整的行，转成可读文本；没读完的半行留到下次
        last_nl = data.rfind(b"\n")
        if last_nl >= 0:
            data = data[:last_nl + 1]
        else:
            # 事件可跨越多个块。活动任务的半行等到换行或任务结束再消费。
            with path.open("rb") as log:
                log.seek(offset)
                data = log.readline(size - offset)
            if status == "running" and not data.endswith(b"\n"):
                data = b""
        text = ""
        for line in data.decode("utf-8", errors="replace").splitlines():
            try:
                e = json.loads(line)
                text += dsh_event_text(e) if isinstance(e, dict) else line + "\n"
            except json.JSONDecodeError:
                text += line + "\n"
    return {
        "data": text, "offset": offset + len(data),
        "size": size, "status": status,
    }


async def wait(task_id: str, wait_s: int, settings: Settings) -> dict:
    deadline = time.monotonic() + max(0, min(wait_s, MAX_WAIT_S))
    task_dir = task_path(task_id, settings)
    while time.monotonic() < deadline and _status(task_dir)["status"] == "running":
        await asyncio.sleep(1)
    return get(task_id, settings)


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
    try:
        meta = _read_meta(task_dir)
    except (FileNotFoundError, json.JSONDecodeError):
        return None
    status = _status(task_dir)
    prompt = meta["prompt"].strip()
    session_id = status.get("kiro_session_id") or meta.get("kiro_session_id") or status.get("session_id")
    if not session_id and meta["worker"] in ("workbuddy", "claude", "dsh", "codex") and status["status"] != "running":
        session_id = _output_session(task_dir, meta["worker"])  # 兼容 runner 记录会话 id 之前的任务
    return {
        "delivery": lifecycle.delivery(task_dir, status, _status) if routing.lead(meta) else None,
        "role": meta.get("role"), "optional": meta.get("optional", False), "retry_of": meta.get("retry_of"),
        "session_id": session_id or "",
        "task_id": task_dir.name, "worker": meta["worker"], "status": status["status"],
        "cwd": meta["cwd"], "prompt": (prompt.splitlines()[0] if prompt else "")[:80],
        "created_at": meta["created_at"], "duration_s": status.get("duration_s"),
        "source": meta.get("source", "mcp"), "parent_id": meta.get("parent_id"), "model": meta.get("model") or "",
        "review_of": meta.get("review_of"), "fix_round": meta.get("fix_round") or 0,
        "needs_human": bool(status.get("needs_human")),
    }


def parse_dsh_lines(text: str) -> list[dict]:
    from .workers import _dsh_events
    return _dsh_events(text)


def backfill_sessions(settings: Settings) -> dict:
    """给已经结束、但没记录会话 id 的旧任务补上（写进 result.json 的 session 字段，不改其他内容）。

    - kiro：调用一次 `kiro-cli chat --list-sessions`，按任务标记匹配；没有标记的按“目标项目目录 + 任务开头文字”
      匹配，多个候选时取 updatedAt 最接近任务结束时间的。
    - dsh：会话目录在 ~/.dsh/sessions/<cwd 编码>/session-<id>/，取创建时间落在任务运行区间内、最接近开始时间的。
    """
    from datetime import datetime
    filled = {"kiro": 0, "dsh": 0}
    pending = []
    for d in tasks_dir(settings).iterdir():
        rf = d / "result.json"
        if not d.is_dir() or not rf.exists():
            continue
        try:
            res = json.loads(rf.read_text(encoding="utf-8"))
            meta = _read_meta(d)
        except (OSError, json.JSONDecodeError):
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
            filled[meta["worker"]] += 1
            tmp = d / "result.json.tmp"
            tmp.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(d / "result.json")
    return filled


def _output_session(task_dir: Path, worker: str) -> str:
    try:
        stdout = (task_dir / "stdout.log").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return str(parse_output(worker, stdout)["extra"].get("session_id") or "")


def list_tasks(
    settings: Settings, limit: int = 20, worker: str | None = None, status: str | None = None, q: str | None = None
) -> list[dict]:
    items = []
    for d in sorted((d for d in tasks_dir(settings).iterdir() if d.is_dir()), reverse=True):
        if worker and f"-{worker}-" not in d.name:
            continue
        item = _summary(d)
        if item is None or (status and (item["delivery"] or item["status"]) != status):
            continue
        if q:
            # 按任务内容、任务 id、会话 id 搜索
            try:
                haystack = " ".join([_read_meta(d)["prompt"], item["task_id"], item["session_id"]]).lower()
            except (FileNotFoundError, json.JSONDecodeError):
                continue
            if q.lower() not in haystack:
                continue
        items.append(item)
        if len(items) >= limit:
            break
    return items


def stats(settings: Settings, days: int = 7) -> dict:
    """按主任务统计交付，按实际执行统计次数、耗时及已知费用。"""
    from .template_stats import template_stats as _template_stats

    now = time.time()
    since = now - days * 86400
    per_worker = {w: {"total": 0, "deliveries": 0, "passed": 0, **{s: 0 for s in STATUSES}, "durations": [], "cost_usd": 0.0} for w in WORKERS}
    day_keys = [time.strftime("%Y-%m-%d", time.localtime(now - i * 86400)) for i in reversed(range(days))]
    per_day = {k: {w: 0 for w in WORKERS} for k in day_keys}
    rows, records = main_tasks.statistics_snapshot(settings)
    records = list(records)
    for row in rows:
        delivery = row["delivery"]
        if not delivery or delivery in ("running", "validating", "reviewing", "fixing"):
            continue
        if row["lead_created_at"] < since or row["lead_worker"] not in per_worker:
            continue
        w = per_worker[row["lead_worker"]]
        w["deliveries"] += 1
        w["passed"] += int(delivery == "passed")

    # 归档或关联待核对不影响真实调用次数，自动修复和每轮审查均有独立成本。
    for d, meta, item in records:
        created = meta.get("created_at")
        if (not isinstance(created, (int, float)) or created < since or meta.get("worker") not in per_worker
                or item["status"] not in STATUSES):
            continue
        w = per_worker[meta["worker"]]
        w["total"] += 1
        w[item["status"]] += 1
        if item.get("duration_s") is not None:
            w["durations"].append(item["duration_s"])
        cost = item.get("total_cost_usd")
        if cost is None and meta["worker"] == "workbuddy" and item["status"] != "running":
            try:
                cost = get(d.name, settings, tail_chars=0).get("total_cost_usd")
            except HubError:
                pass
        if isinstance(cost, (int, float)):
            w["cost_usd"] += cost
        day = time.strftime("%Y-%m-%d", time.localtime(created))
        if day in per_day:
            per_day[day][meta["worker"]] += 1
    result = {}
    for name, w in per_worker.items():
        durations = w.pop("durations")
        finished = w["total"] - w["running"]
        result[name] = {
            **w,
            "delivery_rate": round(w["passed"] / w["deliveries"], 3) if w["deliveries"] else None,
            "success_rate": round(w["succeeded"] / finished, 3) if finished else None,
            "avg_duration_s": round(sum(durations) / len(durations), 1) if durations else None,
            "cost_usd": round(w["cost_usd"], 4),
        }
    # 添加模板统计
    template_data = _template_stats(settings, days, snapshot=(rows, records))
    return {
        "days": days,
        "workers": result,
        "per_day": [{"date": k, **v} for k, v in per_day.items()],
        "templates": template_data["templates"],
        "saver": template_data["saver"],
    }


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
        "allowed_roots": [str(r) for r in settings.allowed_roots],
        "home": str(settings.home),
        "running": running_count(settings, kiro=False),
        "max_running": settings.max_running,
    }
