"""派发锁内校验显式依赖。按逻辑子任务的当前执行判断，沿传递前置检查。"""
from ..errors import ApprovalDenied, HubError
from ..tasks import ownership
from ..tasks import query


def check(settings, owner, parent, depends_on, unit=None, row=None, allowed=None):
    """前置及传递前置均须当前执行成功、无待确认决策、无拒绝或追问、无待恢复项。

    depends_on 为逻辑子任务编号或其任一执行编号。unit 为本次重试所属逻辑子任务，用于识别成环。
    无依赖时直接放行，独立任务不受等待中的问题影响。
    """
    if not depends_on:
        return
    if not isinstance(depends_on, list) or not all(isinstance(d, str) for d in depends_on):
        raise HubError("依赖记录无效，请主控核对")
    from .. import intervention, live_decisions, main_detail, recovery
    main = parent.get("main_id") or owner
    row = row or main_detail.find(settings, main)
    if allowed is None:
        allowed = recovery.for_lead(query.task_path(owner, settings.home / "tasks"), parent) or {}
    units = {u["unit_id"]: u for u in row["units"]}
    ids = {a["task_id"]: a["unit_id"] for a in row["attempts"] if a.get("unit_id")}
    store = intervention._load(intervention._path(settings, main))
    denied = set(store.get("denied_units", {}).get(owner, []))
    directory = query.task_path(owner, settings.home / "tasks")
    questions = live_decisions.pending(directory)
    waiting = set()
    if questions and not live_decisions._confirmed(store, owner, questions):
        waiting = {uid for q in questions for uid in q.get("unit_ids", [])}
    unit = ids.get(unit, unit)
    state = {}  # 1 为在当前访问路径上，2 为已完成校验；菱形共享祖先只校验一次

    def enter(dep):
        if dep == unit or state.get(dep) == 1:
            raise HubError("依赖任务成环，不能派发")
        if state.get(dep) == 2:
            return None
        current = units.get(dep)
        if current is None:
            raise HubError(f"依赖任务 {dep} 不存在或不属于当前主任务")
        if dep in waiting:
            raise ApprovalDenied(f"依赖任务 {dep} 有待确认的人工决策")
        if dep in denied:
            raise ApprovalDenied(f"依赖任务 {dep} 被用户拒绝或要求追问")
        if dep in allowed and current["task_id"] == allowed[dep]["retry_of"]:
            raise HubError(f"依赖任务 {dep} 尚未恢复")
        result = query.status(query.task_path(current["task_id"], settings.home / "tasks"))
        if result["status"] != "succeeded" or result.get("blocked_by_issue") or result.get("needs_human"):
            raise HubError(f"依赖任务 {dep} 尚未成功")
        # 汇总行会把非列表抹成空列表，直接读当前执行的原始记录，损坏不静默放过
        parents = ownership.safe_meta(query.task_path(current["task_id"], settings.home / "tasks")).get("depends_on")
        parents = [] if parents is None else parents
        if not isinstance(parents, list) or not all(isinstance(d, str) for d in parents):
            raise HubError(f"依赖任务 {dep} 的依赖记录损坏，请主控核对")
        state[dep] = 1
        return dep, iter([ids.get(d, d) for d in parents])

    for root in depends_on:
        frame = enter(ids.get(root, root))
        stack = [frame] if frame else []
        while stack:
            dep, children = stack[-1]
            child = next(children, None)
            if child is None:
                state[dep] = 2
                stack.pop()
                continue
            frame = enter(child)
            if frame:
                stack.append(frame)
