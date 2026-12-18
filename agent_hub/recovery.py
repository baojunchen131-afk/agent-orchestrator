"""人工答复后按逻辑子任务限制重派。范围来自服务端决策快照。"""
from . import hub


def scope(row, group):
    """保留已完成的无关项。仅沿明确依赖扩展到尚未完成的下游项。"""
    by_unit = {u["unit_id"]: u for u in row["units"]}
    ids = {a["task_id"]: a["unit_id"] for a in row["attempts"] if a.get("unit_id")}
    selected = set()
    excluded = set()
    for item in group:
        if item["response"] in ("ask", "reject"):
            excluded.update(item["unit_ids"])
        else:
            selected.update(item["unit_ids"])
    if not by_unit and not any(i["response"] in ("ask", "reject") for i in group):
        return None  # 首次拆解前的需求澄清
    selected.difference_update(excluded)
    deps = {uid: [ids.get(d, d) for d in u.get("depends_on", []) if isinstance(d, str)]
            for uid, u in by_unit.items()}
    while True:
        more = {uid for uid, u in by_unit.items() if uid not in excluded and not u["done"]
                and selected.intersection(deps[uid])}
        if more <= selected:
            break
        selected.update(more)
    return {uid: dict(retry_of=u["task_id"], depends_on=deps[uid], isolate=bool(u["branch"]),
                      optional=u["optional"])
            for uid, u in by_unit.items() if uid in selected}


def for_lead(directory, meta):
    from . import intervention
    main = meta.get("main_id") or directory.name
    if not hub.TASK_ID_RE.fullmatch(main):
        return None
    path = directory.parent.parent / "decisions" / (main + ".json")
    scope = intervention._load(path).get("scopes", {}).get(directory.name)
    if meta.get("recovery") is None:
        return scope
    return {**meta["recovery"], **(scope or {})}


def check_retry(settings, owner, parent, retry, isolate, cwd):
    """派发锁内只接受当前尝试，防止同一旧版本被重复或跨主任务重派。"""
    from . import main_detail
    allowed = for_lead(hub.task_path(owner, settings), parent)
    if allowed is None:
        return None
    row = main_detail.find(settings, parent.get("main_id") or owner)
    current = {u["unit_id"]: u for u in row["units"]}
    uid = next((key for key, u in current.items() if u["task_id"] == retry), None)
    if row["current_id"] != owner or uid not in allowed:
        raise hub.HubError("本次恢复只能用 retry_of 重派受影响子任务的当前执行")
    from . import intervention
    store = intervention._load(intervention._path(settings, row["main_id"]))
    if uid in store.get("denied_units", {}).get(owner, []):
        raise hub.HubError("用户拒绝或要求追问，该子任务不能重派")
    spec = allowed[uid]
    source = hub.task_path(retry, settings)
    meta = hub._safe_meta(source)
    status = hub._status(source)
    if status["status"] == "running" or (spec["retry_of"] != retry and
            status["status"] == "succeeded" and not status.get("blocked_by_issue")):
        raise hub.HubError("该子任务正在执行或已经恢复")
    if isolate != spec["isolate"] or str(cwd) != (parent["cwd"] if isolate else meta["cwd"]):
        raise hub.HubError("恢复子任务应沿用原工作目录和隔离方式")
    for dep in spec["depends_on"]:
        unit = current.get(dep)
        if not unit or (dep in allowed and unit["task_id"] == allowed[dep]["retry_of"]):
            raise hub.HubError("依赖任务尚未恢复")
        result = hub._status(hub.task_path(unit["task_id"], settings))
        if result["status"] != "succeeded" or result.get("blocked_by_issue") or result.get("needs_human"):
            raise hub.HubError("依赖任务尚未成功")
    return spec
