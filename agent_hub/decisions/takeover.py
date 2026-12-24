"""Runner 丢失后只允许人工续接，派发锁内重新检查接管条件。"""
import json
from pathlib import Path

from .. import hub, intervention, recovery, routing
from ..tasks import ownership
from ..tasks import query
from ..tasks import repository


def session(directory, meta):
    sid = meta.get("session_id")
    if meta["worker"] == "codex" and (directory / "stdout.log").is_file():
        from ..codex_recovery import Stream
        stream = Stream(directory / "stdout.log", expected=sid)
        stream.update()
        if stream.wrong_session:
            raise hub.HubError("无法唯一确认原 Codex 会话")
        sid = stream.session or sid
    return sid


def check_workspace(root, cwd, git_root):
    """同一工作区重新派发也不能绕开失联的写入者。"""
    from ..runner_guard import ensure_released
    for directory in root.iterdir():
        if not directory.is_dir() or not repository.TASK_ID_RE.fullmatch(directory.name):
            continue
        meta = ownership.safe_meta(directory)
        # 升级前的失联记录不支持接管，但不能永久阻塞该目录的新任务。
        if "runner_guard_version" not in meta and not (directory / "runner-groups.json").exists():
            continue
        if not meta.get("cwd"):
            continue
        prior = Path(meta["cwd"])
        if (cwd.is_relative_to(prior) or prior.is_relative_to(cwd)
                or (git_root and meta.get("git_root") == str(git_root))):
            if query.status(directory)["status"] == "lost":
                ensure_released(directory)


def prepare(directory, settings, batch, scope):
    from .. import main_detail, runner_guard, live_decisions
    meta = query.read_meta(directory)
    owner = directory.name
    main = meta.get("main_id") or owner
    row = main_detail.find(settings, main)
    if not routing.lead(meta) or row["current_id"] != owner or ownership.handover_target(directory):
        raise hub.HubError("主控已变更或已接管，不能重复继续")
    if (directory / "cancel_requested").exists():
        raise hub.HubError("主控已取消，不能接管")
    runner_guard.ensure_released(directory)
    children = hub.owned_children(owner, directory.parent)
    for attempt in row["attempts"]:
        tid = attempt["task_id"]
        path = directory.parent / tid
        if attempt["status"] == "running":
            raise hub.HubError("还有执行或审查正在运行，不能接管")
        if tid in children or ownership.safe_meta(path).get("review_of") == owner:
            if attempt["status"] in ("cancelled", "timeout") or (path / "cancel_requested").exists():
                raise hub.HubError("子任务或审查已取消或超时，不能接管")
            if attempt["status"] == "lost":
                runner_guard.ensure_released(path)
    store = intervention._load(intervention._path(settings, main))
    questions = live_decisions.pending(directory)
    if questions and not batch and not live_decisions._confirmed(store, owner, questions):
        raise hub.HubError("请先在人工待办答复并手动重投，不能直接继续")
    prior = recovery.for_lead(directory, meta)
    if prior is not None:
        if meta.get("recovery") is not None and not set(scope or {}) <= set(meta["recovery"]):
            raise hub.HubError("不能扩大原恢复范围")
        scope = {**prior, **(scope or {})}
    denied = set(store.get("denied_units", {}).get(owner, []))
    if batch:
        for item in store["items"].values():
            if item.get("batch") == batch and item["response"] in ("ask", "reject"):
                denied.update(item["unit_ids"])
    if scope is not None:
        scope = {k: v for k, v in scope.items() if k not in denied}
    evidence = [{"task_id": tid, "unit_id": m.get("unit_id"), "worker": m.get("worker"),
                 "status": query.status(directory.parent / tid)["status"]} for tid, m in children.items()]
    hint = ("原 Runner 异常退出，已接管原会话。先用 get_task 核对下列子任务，保留已完成成果，"
            "不要重复派发。已确认答复无需再询问，ask 和 reject 不授权执行。完成后重新测试和终审。\n"
            + json.dumps({"children": evidence, "answers": intervention.received(settings, meta)}, ensure_ascii=False))
    return scope, hint
