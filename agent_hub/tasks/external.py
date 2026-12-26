"""Plan3 C1/C2：外部主控（在 Kiro / Codex 客户端里直接工作的 Agent）经 MCP 登记主任务。

登记后，同一 MCP 连接（一个 MCP 服务进程只服务一个客户端）派发的 Worker、重试、审查都以该主任务为父任务，
归属依据是注册时签发的凭据与连接身份，不按提示词、目录或时间猜测。

- 同一外部主控 + 外部会话编号重复登记幂等：返回同一主任务；重新绑定（断开后恢复）需要出示凭据。
- 主任务记录是一个 role=lead、source=external 的任务目录；runner.pid 指向当前 MCP 服务进程，
  连接断开后按原有规则显示为失联，重新绑定后恢复为运行中。
- 不读取客户端私有数据、不扫描聊天记录。没有接入本协议的外部客户端，千机无法获知其会话（技术边界）。
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import time
from pathlib import Path

from ..infrastructure.locking import exclusive_lock
from ..infrastructure.storage import atomic_write
from . import repository

CONTROLLERS = {"kiro": "kiro", "codex": "codex", "claude": "claude", "claude-bailian": "claude"}
STAGES = ("planning", "dispatching", "integrating", "testing", "reviewing", "fixing", "delivering")
FINAL = ("succeeded", "failed")


class ExternalError(ValueError):
    pass


def _index(settings) -> Path:
    return settings.home / "external-mains.json"


def _load(settings) -> dict:
    try:
        return json.loads(_index(settings).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _key(controller: str, session: str) -> str:
    return f"{controller}:{session}"


def _check(controller, session):
    if controller not in CONTROLLERS:
        raise ExternalError("controller 只能是 kiro、codex 或 claude-bailian")
    if not isinstance(session, str) or not 1 <= len(session.strip()) <= 200 or any(ord(c) < 32 for c in session):
        raise ExternalError("外部会话编号无效")
    return CONTROLLERS[controller], session.strip()


def register(settings, controller: str, session_id: str, prompt: str, cwd: str, *, acceptance=None, token: str = "",
             pid: int | None = None, review_base: str = "") -> dict:
    """登记或重新绑定外部主任务。返回 {main_id, token?, created}；token 只在首次登记时返回。"""
    from ..orchestration import budgets, dispatch
    controller, session_id = _check(controller, session_id)
    if not isinstance(prompt, str) or not prompt.strip():
        raise ExternalError("原始需求不能为空")
    project = dispatch.resolve_cwd(cwd, settings)
    dispatch.check_not_protected(project, settings, controller)
    pid = pid or os.getpid()
    root = settings.home / "tasks"
    root.mkdir(parents=True, exist_ok=True)
    with exclusive_lock(settings.home / "external-mains.lock"):
        index = _load(settings)
        found = index.get(_key(controller, session_id))
        if found:
            if not token or not hmac.compare_digest(_digest(token), found["token_sha256"]):
                raise ExternalError("该外部会话已登记，重新绑定需要出示登记时返回的凭据")
            task = root / found["main_id"]
            if (repository.read_result(task, strict=False) or {}).get("status") in FINAL:
                raise ExternalError("该外部主任务已结束，不能重新绑定")
            (task / "runner.pid").write_text(str(pid))
            _activity(task, "rebind", f"外部主控重新连接（进程 {pid}）")
            return {"main_id": found["main_id"], "created": False}
        frozen = None
        if acceptance:
            from ..quality import acceptance as accept
            frozen = accept.freeze(acceptance)
        tid = f"{time.strftime('%Y%m%d-%H%M%S')}-{controller}-{secrets.token_hex(3)}"
        task = repository.create_task_dir(tid, root)
        token = secrets.token_urlsafe(24)
        meta = {"worker": controller, "role": "lead", "source": "external", "prompt": prompt, "cwd": str(project),
                "project": str(project), "created_at": time.time(), "agent_root": tid, "timeout_s": None,
                "preferred_worker": "auto", "reviewer": "auto", "economy": False, "saver": False, "planner": "none",
                "external": {"controller": controller, "session_id": session_id},
                "budget": budgets.snapshot(settings.home, project), "acceptance": frozen,
                "git_base": _baseline(project, review_base)}  # C3：正式独立审查按登记时（或显式历史提交）的基线比较改动
        repository.write_meta(task, meta)
        (task / "runner.pid").write_text(str(pid))
        _activity(task, "register", "外部主控登记主任务")
        index[_key(controller, session_id)] = {"main_id": tid, "token_sha256": _digest(token), "created_at": time.time()}
        atomic_write(_index(settings), json.dumps(index, ensure_ascii=False, indent=2))
        return {"main_id": tid, "token": token, "created": True}


def _baseline(project, review_base: str = ""):
    """审查基线。默认取登记时的工作区快照；review_base 为历史提交时，必须是当前 HEAD 的祖先，
    以该提交的树为基线（覆盖登记前已提交的本轮改动），登记前已有的未跟踪文件仍不计入。"""
    from ..quality import review
    try:
        base = review.baseline(project)
    except Exception:  # noqa: BLE001 - 非 Git 仓库或读取失败时不做独立审查
        base = None
    if not review_base:
        return base
    import re
    import subprocess
    if base is None:
        raise ExternalError("目标目录不是 Git 仓库，不能指定历史审查基线")
    if not re.fullmatch(r"[0-9a-fA-F]{7,40}", review_base):
        raise ExternalError("review_base 必须是提交编号")

    def git(*args):
        return subprocess.run(["git", "-C", str(project), *args], capture_output=True, text=True, timeout=30)
    full = git("rev-parse", "--verify", "--quiet", review_base + "^{commit}")
    if full.returncode:
        raise ExternalError(f"找不到提交 {review_base}")
    commit = full.stdout.strip()
    if git("merge-base", "--is-ancestor", commit, "HEAD").returncode:
        raise ExternalError(f"{review_base} 不是当前 HEAD 的祖先，不能作为审查基线")
    tree = git("rev-parse", commit + "^{tree}").stdout.strip()
    return {**base, "head": commit, "tree": tree, "index_tree": None, "historical_base": commit}


def request_review(settings, main_id: str, token: str, start_review) -> dict:
    """C3：外部主控请求正式独立审查（复用 Hub 的审查流程：review_of、结构化 verdict、代码摘要、过期判定）。

    start_review 由调用方传入（hub.start_review），任务层不依赖 hub。
    """
    task = owned(settings, main_id, token)
    if (repository.read_result(task, strict=False) or {}).get("status") in FINAL:
        raise ExternalError("外部主任务已结束")
    reply = start_review(main_id, settings, result={})
    _activity(task, "review", reply.get("review_id") or reply.get("review_skipped", ""), review=reply)
    return reply


def _latest_review(task: Path) -> dict | None:
    try:
        events = json.loads((task / "external.json").read_text(encoding="utf-8"))["events"]
    except (FileNotFoundError, KeyError, ValueError):
        return None
    for e in reversed(events):
        if e.get("kind") == "review":
            return e.get("review")
    return None


def _activity(task: Path, kind: str, note: str, **extra) -> None:
    with exclusive_lock(task / ".external.lock"):  # update / review / finish 可能并发：读改写加锁，避免丢事件
        _append(task, kind, note, **extra)


def _append(task: Path, kind: str, note: str, **extra) -> None:
    path = task / "external.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        data = {"events": []}
    data["events"].append({"at": time.time(), "kind": kind, "note": note[:500], **extra})
    data["last_activity"] = time.time()
    if extra.get("stage"):
        data["stage"] = extra["stage"]
    atomic_write(path, json.dumps(data, ensure_ascii=False, indent=2))


def owned(settings, main_id: str, token: str) -> Path:
    """校验调用方持有该外部主任务的凭据。"""
    repository.validate_task_id(main_id)
    for entry in _load(settings).values():
        if entry["main_id"] == main_id:
            if token and hmac.compare_digest(_digest(token), entry["token_sha256"]):
                return settings.home / "tasks" / main_id
            break
    raise ExternalError("凭据与外部主任务不匹配")


def update(settings, main_id: str, token: str, *, stage: str = "", note: str = "") -> dict:
    task = owned(settings, main_id, token)
    if stage and stage not in STAGES:
        raise ExternalError("阶段只能是 " + "、".join(STAGES))
    if (repository.read_result(task, strict=False) or {}).get("status") in FINAL:
        raise ExternalError("外部主任务已结束")
    (task / "runner.pid").write_text(str(os.getpid()))
    _activity(task, "update", note or stage, stage=stage or None)
    return {"main_id": main_id, "stage": stage or None}


def finish(settings, main_id: str, token: str, *, status: str, summary: str = "", error: str = "", review=None,
           children=None) -> dict:
    """结束外部主任务：写入 result.json。status 只表示外部主控的执行结论，交付结论由整合核对、测试与正式审查判定。

    children：调用方传入的子任务收尾核对（runner._finish_children），与 Hub 内部主控同一规则——
    未整合的隔离子任务会进入 unintegrated_children，主任务不会显示为已完成。仍有子任务在执行时拒绝完成。
    """
    if status not in FINAL:
        raise ExternalError("status 只能是 succeeded 或 failed")
    task = owned(settings, main_id, token)
    with exclusive_lock(task / ".finish.lock"):
        old = repository.read_result(task, strict=False) or {}
        if old.get("status") in FINAL:
            return {"main_id": main_id, "status": old["status"], "repeated": True}
        from .ownership import owned_children
        # 与派发共用同一把锁：在锁内用统一的状态判断（含 Runner 启动宽限期）检查子任务，通过后才写 closing，
        # 之后不会再有新子任务挂到本主任务下；拒绝时不留下 closing，也不会取消任何子任务（KB-045）
        with exclusive_lock(task.parent / ".lock"):
            running = [tid for tid in owned_children(main_id, task.parent)
                       if repository.compute_status(task.parent / tid).get("status") == "running"]
            if running and status == "succeeded":
                raise ExternalError("仍有子任务在执行，不能声明完成：" + "、".join(running[:5]))
            (task / "closing").touch()
        result = {"status": status, "finished_at": time.time(), "external": True, "output": summary[:20000]}
        if children:
            result.update(children(task))  # unintegrated_children / reverified_children
        if error:
            result["error"] = error[:2000]
        if status == "succeeded" and review:
            # 交付由独立审查判定：沿用最近一次正式审查（代码变化后作废），没有则现在发起。review=(start_review, review_stale)
            start_review, review_stale = review
            latest = _latest_review(task)
            if not latest or not latest.get("review_id") or review_stale(latest["review_id"], settings):
                latest = start_review(main_id, settings, result={})
            result.update({k: v for k, v in latest.items() if k.startswith("review_")})
        repository.write_result(task, result)
        _activity(task, "finish", status)
    return {"main_id": main_id, "status": status}
