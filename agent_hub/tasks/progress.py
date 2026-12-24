"""逻辑子任务进度。只读归并，不调用 Git，也不改任务记录。"""

_CHECKED = {"succeeded", "failed", "timeout", "cancelled"}


def summarize(attempts, metas, results):
    """按 unit_id 汇总有 parent_id 的 worker。

    attempts 是时间正序的执行字典，metas / results 以 task_id 索引。
    同一秒内 task_id 顺序不可靠，当前尝试只沿 retry_of / continue_of 决定。
    进度分母是当前有效的必需子任务，不把重试算成新任务，也不补造验收结论。
    """
    metas = metas or {}
    results = results or {}
    successor, grouped, cache = {}, {}, {}
    links = {a["task_id"]: a.get("links") for a in attempts or [] if a.get("links")}
    for attempt in attempts or []:
        tid = attempt.get("task_id")
        meta = metas.get(tid) if isinstance(tid, str) else None
        if not isinstance(meta, dict):
            continue
        result = results.get(tid) or {}
        if (meta.get("role") == "lead" and meta.get("continue_of") and isinstance(result, dict)
                and result.get("status") == "succeeded" and not result.get("unintegrated_children")
                and isinstance(result.get("reverified_children"), list)):
            for child in result["reverified_children"]:
                if isinstance(child, str):
                    successor[(child, "verified")] = tid
        adopted = meta.get("adopts")
        if isinstance(adopted, str) and adopted:
            successor[adopted] = tid
        if not _worker_child(attempt, meta):
            continue
        uid = attempt.get("unit_id") or _follow(tid, metas, links, cache)
        grouped.setdefault(uid, []).append((attempt, meta))

    units = [_row(uid, members, metas, results, successor) for uid, members in grouped.items()]
    required = [unit for unit in units if not unit["optional"]]
    done = sum(unit["done"] for unit in required)
    return {
        "units": units,
        "progress": {
            "required": len(required),
            "done": done,
            "running": sum(unit["status"] == "running" for unit in units),
            "blocked": sum(not unit["done"] and unit["status"] != "running" for unit in required),
            "percent": None if not required else round(done * 100 / len(required)),
        },
    }


def _worker_child(attempt, meta):
    if not meta.get("parent_id") or meta.get("review_of"):
        return False
    return (attempt.get("role") or meta.get("role") or "worker") == "worker"


def _follow(tid, metas, links, cache):
    """旧记录没有 unit_id 时按同一套来源规则回溯，避免深重试链递归。"""
    visited = set()
    while tid not in cache and tid not in visited:
        visited.add(tid)
        meta = metas[tid]
        if meta.get("unit_id"):
            tid = meta["unit_id"]
            break
        prior = _link(meta, links.get(tid))
        if prior not in metas:
            break
        tid = prior
    origin = cache.get(tid, tid)
    cache.update(dict.fromkeys(visited, origin))
    return origin


def _link(meta, links):
    for source in (meta, links or {}):
        if isinstance(source, dict):
            prior = source.get("retry_of") or source.get("continue_of")
            if isinstance(prior, str) and prior:
                return prior
    return None


def _clock(attempt):
    value = attempt.get("created_at")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    return float(value)


def _title(text):
    line = str(text or "").strip()
    return line.splitlines()[0][:160] if line else ""


def _origin(uid, members, metas):
    found = metas.get(uid)
    if isinstance(found, dict):
        return found
    for attempt, meta in members:
        if attempt["task_id"] == uid:
            return meta
    return members[0][1]


def _row(uid, members, metas, results, successor):
    ids = {attempt["task_id"] for attempt, _meta in members}
    superseded = set()
    for attempt, meta in members:
        prior = _link(meta, attempt.get("links"))
        if prior in ids:
            superseded.add(prior)
    tips = [(attempt, meta) for attempt, meta in members if attempt["task_id"] not in superseded]
    cycled = not tips
    tips = tips or members
    best = max(_clock(attempt) for attempt, _meta in tips)
    tied = [(attempt, meta) for attempt, meta in tips if _clock(attempt) == best]
    judged = []
    for attempt, meta in tied:
        status, human, error, done = _outcome(attempt, meta, results, successor)
        judged.append((attempt, meta, status, human, error, done))
    running = [item for item in judged if item[2] == "running"]
    incomplete = [item for item in judged if not item[5]]
    if running:
        visible, done = running[-1], False
    elif cycled or (len(judged) > 1 and incomplete):
        visible, done = (incomplete or judged)[-1], False
    else:
        visible = judged[-1]
        done = bool(visible[5])
    attempt, meta, status, human, error, _one = visible
    origin = _origin(uid, members, metas)
    return {
        "unit_id": uid, "title": _title(origin.get("prompt") or attempt.get("prompt") or ""),
        "optional": bool(origin.get("optional")), "task_id": attempt["task_id"],
        "worker": str(attempt.get("worker") or meta.get("worker") or ""), "status": status,
        "attempt_count": len(members), "error": error, "needs_human": human, "done": done,
    }


def _outcome(attempt, meta, results, successor):
    result = results.get(attempt["task_id"])
    result = result if isinstance(result, dict) else {}
    status = result.get("status")
    if not isinstance(status, str):
        fallback = attempt.get("status")
        status = fallback if isinstance(fallback, str) else "lost"
    human = bool(result.get("needs_human") or attempt.get("needs_human"))
    error = str(result["error"])[:300] if result.get("error") else None
    if result.get("blocked_by_issue"):
        return status, human, error or "子任务已上报阻塞，等待主控处理", False
    merged, reason = _merged(attempt["task_id"], meta, results, successor)
    if reason and not error:
        error = reason
    return status, human, error, status == "succeeded" and not human and merged


def _merged(tid, meta, results, successor):
    """非隔离任务写在主控工作区里。隔离任务只采信主控收尾时的核对结果。"""
    if not meta.get("isolated_child"):
        return True, None
    if meta.get("optional"):
        return False, None
    lead, seen, owner = None, set(), meta.get("parent_id")
    while isinstance(owner, str) and owner not in seen:
        seen.add(owner)
        record = results.get(owner)
        if isinstance(record, dict) and not record.get("resumable") and record.get("status") in _CHECKED:
            lead = record
        owner = successor.get(owner)
    if (tid, "verified") in successor:
        return True, None
    if lead is None:
        return False, None
    pending = lead.get("unintegrated_children", {})
    if not isinstance(pending, dict) or tid in pending:
        reason = pending.get(tid) if isinstance(pending, dict) else None
        return False, str(reason)[:300] if reason else None
    # 主控因其他子任务未整合而失败时，收尾核对已覆盖全部成功的隔离子任务，未被列出的已整合（KB-032）
    return lead["status"] == "succeeded" or bool(pending), None
