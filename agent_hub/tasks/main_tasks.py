"""主任务只读投影。按请求从执行记录重建索引，归档偏好独立保存。"""
from collections import defaultdict, deque
import json
import math

from .. import config, lifecycle, plan, routing
from ..tasks import repository


def identity(meta, root):
    """新执行沿用来源的身份。遇到旧记录时沿明确的来源向前追溯。"""
    from ..tasks.repository import TASK_ID_RE
    from ..tasks.query import safe_meta as _safe_meta

    def origin(record, key, fields):
        seen = set()
        current = meta["id"]
        while current not in seen:
            seen.add(current)
            target = record.get(key) or next((record[k] for k in fields if record.get(k)), None)
            if not target or target == current:
                return current
            if not isinstance(target, str) or not TASK_ID_RE.fullmatch(target):
                return None
            if record.get(key):
                return target
            current = target
            record = _safe_meta(root / current)
            if not isinstance(record, dict) or not record:
                return None
        return None

    main = origin(meta, "main_id", ("planner_id", "parent_id", "review_of", "continue_of", "agent_root"))
    unit = origin(meta, "unit_id", ("retry_of", "continue_of")) if meta["role"] == "worker" else None
    return {"main_id": main, "unit_id": unit}


def _read(root):
    from ..tasks.query import status as _status
    metas, results, errors = {}, {}, {}
    for path in repository.list_task_dirs(root, reverse=False):
        tid = path.name
        try:
            meta = repository.read_meta(path)
            if not isinstance(meta, dict) or not meta.get("worker") or meta.get("id", tid) != tid:
                raise ValueError
            if meta.get("role") not in (None, "worker", "lead", "planner", "review"):
                raise ValueError
            metas[tid] = meta
            result = _status(path)
            if not isinstance(result, dict) or not isinstance(result.get("status"), str):
                raise ValueError
            results[tid] = result
        except (OSError, ValueError):
            errors[tid] = "记录缺失或损坏"
    return metas, results, errors


def _resolve(metas, results, errors):
    """将双向记录统一成执行指向来源的边。只有全部来源一致才确认归属。"""
    refs = defaultdict(dict)
    for tid, meta in metas.items():
        for key in ("main_id", "planner_id", "agent_root", "budget_root", "review_root",
                    "parent_id", "review_of", "continue_of", "retry_of", "adopts"):
            target = meta.get(key)
            if target is None or (target == tid and key in ("agent_root", "main_id")):
                continue
            if not isinstance(target, str) or target not in metas:
                errors[tid] = f"{key} 引用缺失或无效：{target}"
            else:
                refs[tid][key] = target
        for key in ("supervisor_id", "autofix_id", "review_id"):
            child = results.get(tid, {}).get(key)
            if not child:
                continue
            if not isinstance(child, str) or child not in metas:
                errors[tid] = f"{key} 引用缺失：{child}"
            elif key in refs[child] and refs[child][key] != tid:
                errors[child] = f"{key} 存在多个来源"
            else:
                refs[child][key] = tid

    pending, children = {}, defaultdict(list)
    for tid in metas:
        sources = set(refs[tid].values())
        pending[tid] = len(sources)
        for source in sources:
            children[source].append(tid)
    ready = deque(tid for tid in metas if not pending[tid])
    mains, units = {}, {}
    while ready:
        tid = ready.popleft()
        for child in children[tid]:
            pending[child] -= 1
            if not pending[child]:
                ready.append(child)
        if tid in errors:
            continue
        meta = metas[tid]
        owners = {mains.get(source) for source in refs[tid].values()}
        if None in owners:
            errors[tid] = "来源任务归属待核对"
            continue
        # plan.chain_of 给出旧主控链；有规划时，主控链本身也归入规划入口。
        chain = plan.chain_of(meta, tid, metas)
        if chain and chain != tid and chain in mains:
            owners.add(mains[chain])
        if len(owners) > 1:
            errors[tid] = "多个主任务归属冲突"
            continue
        owner = next(iter(owners), tid)
        if meta.get("main_id") and meta["main_id"] != owner:
            errors[tid] = "main_id 与来源冲突"
            continue
        if ((refs[tid].get("review_id") and meta.get("review_of") not in (None, refs[tid]["review_id"]))
                or (refs[tid].get("supervisor_id") and meta.get("planner_id") not in (None, refs[tid]["supervisor_id"]))):
            errors[tid] = "双向关联指向不同执行"
            continue
        if _role(meta) == "review" and owner == tid:
            errors[tid] = "审查缺少来源"
            continue
        if _role(meta) == "worker":
            prior = meta.get("retry_of") or meta.get("continue_of")
            unit = units.get(prior) if prior else tid
            if not unit or (meta.get("unit_id") and meta["unit_id"] != unit):
                errors[tid] = "逻辑子任务归属冲突"
                continue
            units[tid] = unit
        mains[tid] = owner
    for tid, count in pending.items():
        if count:
            errors[tid] = "循环引用或依赖循环"
    return mains, units, refs


def _role(meta):
    if meta.get("review_of"):
        return "review"
    return meta.get("role") or ("lead" if routing.lead(meta) else "worker")


def _lead_delivery(main, attempts, metas, results, mains, root):
    """最新一次非自动修复主控，并沿其自动修复链取交付结论。直接执行或没有主控时为空。"""
    lead = None
    for attempt in attempts:
        meta = metas[attempt["task_id"]]
        round_no = meta.get("fix_round") or 0
        if (attempt["role"] != "lead" or "autofix_id" in attempt["links"] or meta.get("source") == "autofix"
                or (isinstance(round_no, (int, float)) and not isinstance(round_no, bool) and round_no > 0)):
            continue
        lead = attempt
    if lead is None:
        return {"delivery": None, "lead_id": None, "lead_worker": None, "lead_created_at": None}

    def read_status(path):
        # 复用本次读到的结果。缺失、未归属或属于别的主任务时不能当成通过。
        tid = path.name
        if mains.get(tid) != main:
            return {"status": "lost", "missing": tid}
        return results[tid]

    details = {}
    state = lifecycle.delivery(root / lead["task_id"], results[lead["task_id"]], read_status, details)
    return {"delivery": state, "lead_id": lead["task_id"], "lead_worker": lead["worker"],
            "lead_created_at": lead["created_at"], "current_id": details["latest_lead_id"],
            "review_id": details["latest_review_id"], "review_skipped": details["latest_review_skipped"]}


def _center(row, metas, results):
    """待办只来自当前主控和审查。子任务阻塞时其他任务仍可运行。"""
    from ..progress import summarize
    attempts = row["attempts"]
    row.update(summarize(attempts, metas, results))
    progress = row["progress"]
    delivery = row["delivery"]
    current = row.get("current_id") or attempts[-1]["task_id"]
    row["current_id"] = current
    result = results.get(current, {})
    review = results.get(row.get("review_id"), {})
    row["needs_attention"] = attention = bool(delivery == "needs_human" or
        result.get("needs_human") or review.get("needs_human"))
    running = delivery in ("running", "fixing") or (not delivery and result.get("status") == "running")
    row["is_running"] = bool(running or progress["running"])
    row["error"] = str(review.get("error") or result.get("error") or "")[:240]
    if attention:
        state = "attention"
    elif delivery in ("validating", "reviewing"):
        state = delivery
    elif row["is_running"]:
        state = "running"
    elif (delivery or result.get("status")) in ("failed", "rejected", "lost", "timeout", "cancelled") or progress["blocked"]:
        state = "abnormal"
    elif (delivery == "passed" and review.get("verdict_value") == "pass"
          and progress["done"] == progress["required"]):
        state = "completed"
    elif row.get("direct") and result.get("status") == "succeeded" and not (metas.get(current) or {}).get("acceptance"):
        # C4：直接派发的 Worker 没有验收要求，执行成功即结束；不是交付验收通过
        state = "succeeded"
    else:
        state = "unverified"  # 需要独立验收但尚未完成：待验收
    row["state"] = state
    for unit in row["units"]:
        meta = metas[unit["task_id"]]
        unit["branch"] = "agent/" + unit["task_id"] if meta.get("isolated_child") else None
        dependencies = meta.get("depends_on")
        unit["depends_on"] = dependencies if isinstance(dependencies, list) else []


def _archives(home):
    path = home / "main-archives.json"
    if not path.exists():
        return set()
    entries = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(entries, list) or not all(isinstance(x, str) for x in entries):
        raise ValueError("归档记录格式无效")
    return set(entries)


def rebuild(settings, *, search=""):
    root = settings.home / "tasks"
    return _project(root, *_read(root), _archives(settings.home), search, center=True)


def statistics_snapshot(settings):
    """从一次读取生成交付记录与原始执行，避免统计两个时点的数据。"""
    root = settings.home / "tasks"
    metas, results, errors = _read(root)
    index = _project(root, metas, results, errors, set(), "", center=True)
    return index["tasks"], ((root / tid, metas[tid], result) for tid, result in results.items())


def _project(root, metas, results, errors, archived, search, *, center=False):
    mains, units, refs = _resolve(metas, results, errors)
    groups = defaultdict(list)
    matches = set()
    for tid, main in mains.items():
        meta, result = metas[tid], results[tid]
        created = meta.get("created_at")
        prompt = str(meta.get("prompt") or "").strip()
        matched = bool(search and (search in tid.casefold() or search in prompt.casefold()))
        if matched:
            matches.add(main)
        finished = result.get("finished_at")
        groups[main].append({
            "finished_at": finished if isinstance(finished, (int, float)) and math.isfinite(finished) else 0,
            "matched": matched,
            "task_id": tid, "unit_id": units.get(tid), "role": _role(meta),
            "worker": str(meta["worker"]), "status": result["status"],
            "created_at": created if isinstance(created, (int, float)) and math.isfinite(created) else 0,
            "prompt": prompt[:160],
            "needs_human": bool(result.get("needs_human")), "links": refs[tid],
        })
    rows = []
    flagged = 0
    projects = set()
    for main, attempts in groups.items():
        attempts.sort(key=lambda a: (a["created_at"], a["task_id"]))
        meta = metas[main]
        project = str(meta.get("project") or meta.get("cwd") or "")
        if project:
            projects.add(project)
        has_flag = any(a["needs_human"] for a in attempts)
        flagged += has_flag
        if search and main not in matches and search not in project.casefold():
            continue
        rows.append({
            "main_id": main, "project": project,
            "prompt": str(meta.get("original_prompt") or meta.get("prompt") or "").strip()[:160],
            "archived": main in archived, "direct": _role(meta) == "worker",
            "unit_count": len({a["unit_id"] for a in attempts if a["unit_id"]}),
            "updated_at": max(max(a["created_at"], a["finished_at"]) for a in attempts), "attempts": attempts,
            "flagged": has_flag,
            **_lead_delivery(main, attempts, metas, results, mains, root),
        })
        if center:
            _center(rows[-1], metas, results)
            if (root.parent / "manual" / (main + ".json")).is_file():
                rows[-1].update(manual=True, state="unverified", error="人工接管中")
            deliveries = root / rows[-1]["current_id"] / "deliveries.json"
            if deliveries.is_file():  # C7：发布后的投递失败单独记录，展示在主任务上
                try:
                    rows[-1]["delivery_error"] = json.loads(deliveries.read_text(encoding="utf-8"))[-1]["error"]
                    rows[-1]["error"] = rows[-1]["error"] or rows[-1]["delivery_error"]
                except (OSError, ValueError, IndexError, KeyError):
                    pass
            accepted = root.parent / "manual-acceptance" / (main + ".json")
            if rows[-1]["state"] in ("unverified", "succeeded") and accepted.is_file():
                # C5：人工补验收只对当时的当前执行有效；与自动验收通过分开标记
                try:
                    entry = json.loads(accepted.read_text(encoding="utf-8"))[-1]
                except (OSError, ValueError, IndexError, KeyError):
                    entry = None
                if entry and entry.get("current_id") == rows[-1]["current_id"]:
                    rows[-1].update(state="completed", acceptance_mode="manual", manual_acceptance=entry)
            pending = root.parent / "changes" / main / "changes.json"
            if rows[-1]["state"] == "completed" and pending.is_file():
                from ..changes import ChangeError, _load_changes
                try:
                    if any(c.get("delivery") in ("queued", "failed") for c in _load_changes(pending)["changes"]):
                        rows[-1].update(state="unverified", error="追加需求尚未投递")
                except ChangeError as exc:
                    rows[-1].update(state="abnormal", error=str(exc))
    rows.sort(key=lambda row: (row["updated_at"], row["main_id"]), reverse=True)
    return {"tasks": rows, "projects": sorted(projects),
            "exceptions": [{"task_id": k, "reason": errors[k]} for k in sorted(errors)],
            "counts": {"records": len(mains) + len(errors), "assigned": len(mains),
                       "main": len(groups), "exceptions": len(errors),
                       "archived": len(archived.intersection(groups)), "flagged": flagged}}


_SCOPES = ("active", "archived", "all", "flagged")
_STATES = ("running", "attention", "validating", "reviewing", "completed", "abnormal", "unverified", "succeeded")
_FACETS = ("active", "archived", *_STATES)
_STATE_FACETS = frozenset(_STATES) - {"running", "attention"}


def _bound(value):
    if value is None or value == "":
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError("筛选或分页参数无效")
    return value


def _matches_state(row, state):
    if state == "attention":
        return row["needs_attention"]
    if state == "running":
        return row["is_running"]
    return row["state"] == state


def _in_scope(row, scope):
    if scope != "all" and row["archived"] != (scope == "archived"):
        return False
    return scope != "flagged" or row["flagged"]


def _facets(rows):
    facets = dict.fromkeys(_FACETS, 0)
    for row in rows:
        if row["archived"]:
            facets["archived"] += 1
            continue
        facets["active"] += 1
        if row["is_running"]:
            facets["running"] += 1
        if row["needs_attention"]:
            facets["attention"] += 1
        state = row["state"]
        if state in _STATE_FACETS:
            facets[state] += 1
    return facets


def query(settings, *, q="", project="", scope="active", offset=0, limit=30,
          lead="", state="", since=None, until=None):
    since, until = _bound(since), _bound(until)
    if scope not in _SCOPES or state not in ("", *_STATES) or offset < 0 or not 1 <= limit <= 100:
        raise ValueError("筛选或分页参数无效")
    index = rebuild(settings, search=q.strip().casefold())
    # facets 在状态和 scope 之前计数。project_counts 含这两者，但不按项目收窄。
    facet_rows, counted = [], []
    for row in index["tasks"]:
        if lead and row["lead_worker"] != lead:
            continue
        updated = row["updated_at"]
        if (since is not None and updated < since) or (until is not None and updated >= until):
            continue
        if not project or row["project"] == project:
            facet_rows.append(row)
        if _in_scope(row, scope) and (not state or _matches_state(row, state)):
            counted.append(row)
    project_counts = {}
    for row in counted:
        project_counts[row["project"]] = project_counts.get(row["project"], 0) + 1
    rows = [row for row in counted if not project or row["project"] == project]
    return {**index, "total": len(rows), "tasks": rows[offset:offset + limit],
            "facets": _facets(facet_rows), "project_counts": project_counts}


def set_archived(settings, main_id, archived):
    from ..infrastructure.locking import exclusive_lock
    if not isinstance(archived, bool):
        raise ValueError("archived 必须为布尔值")
    if not any(r["main_id"] == main_id for r in rebuild(settings)["tasks"]):
        raise ValueError("主任务不存在或归属待核对")
    with exclusive_lock(settings.home / "tasks" / ".lock", mode="w"):  # 与派发锁相同（hub._lock）
        entries = _archives(settings.home)
        if archived:
            entries.add(main_id)
        else:
            entries.discard(main_id)
        config._atomic_write(settings.home / "main-archives.json", json.dumps(sorted(entries)))
    return {"main_id": main_id, "archived": archived}
