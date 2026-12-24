"""主任务统一时间线。只读尝试的 meta/result，以及已有计划、移交和巡检。

不读日志全文，不写文件，不为缺失记录编造时间。人工答复由详情页合并。
"""
import json
import math

from .. import patrol, plan
from ..tasks.repository import TASK_ID_RE

_HORIZON = 253402300800
_WORKERS = {"kiro": "Kiro", "codex": "Codex", "dsh": "DSH", "workbuddy": "WorkBuddy", "claude": "百炼"}


def _label(worker):
    """经 AGENT_HUB_AGENTS 注册的执行者用适配器名称，未知时用原名。"""
    from ..agents import AgentNotRegistered, get
    try:
        return get(worker).label or worker
    except AgentNotRegistered:
        return str(worker or "执行者")
_FINISH = {"succeeded": "执行完成", "failed": "执行失败", "timeout": "执行超时", "cancelled": "已取消", "lost": "执行丢失"}
_PATROL = {"log_stalled", "stalled", "lost", "overdue", "repeated_failures"}


def build(row, settings):
    """按时间升序返回事件。每项含 id、at、task_id、kind、title、detail。"""
    home = getattr(settings, "home", None)
    attempts = row.get("attempts") if isinstance(row, dict) else None
    if home is None or not isinstance(attempts, list):
        return []
    root = home / "tasks"
    metas, results = {}, {}
    for attempt in attempts:
        if not isinstance(attempt, dict):
            continue
        tid = attempt.get("task_id")
        if not isinstance(tid, str) or not TASK_ID_RE.fullmatch(tid) or tid in metas:
            continue
        meta = _json(root / tid / "meta.json")
        if not isinstance(meta, dict):
            continue
        metas[tid] = meta
        result = _json(root / tid / "result.json")
        results[tid] = result if isinstance(result, dict) else {}
    staged = []
    for tid, meta in metas.items():
        staged += _attempt(tid, meta, results[tid], root)
    links = _links(root, metas)
    staged += _handovers(metas, links)
    staged += _integration(metas, results, links)
    for chain in _chains(metas):
        staged += _revision(chain, _json(root / chain / "plan" / "plan.json"))
        staged += _patrol(chain, metas, _json(root / chain / "patrol" / "patrol.json"))
    staged.sort(key=lambda item: (item[0], item[1], item[2]))
    return [item[3] for item in staged]


def _attempt(tid, meta, result, root):
    out = []
    role = "review" if meta.get("review_of") else (meta.get("role") or ("lead" if meta.get("worker") == "kiro" else "worker"))
    start = _time(meta.get("created_at"))
    if start is not None:
        if role == "planner":
            _put(out, "plan", start, tid, "开始规划", _who(meta), 10, f"plan:{tid}:start")
        elif role == "lead" and (meta.get("source") == "autofix" or _round(meta)):
            _put(out, "autofix", start, tid, "自动返工", f"第 {_round(meta) or 1} 轮", 20, f"autofix:{tid}")
        elif meta.get("retry_of"):
            _put(out, "retry", start, tid, "重试执行", _clip(f"重试 {meta['retry_of']}：{meta.get('prompt') or ''}"), 30, f"retry:{tid}")
        else:
            title = "续接主控" if role == "lead" and meta.get("continue_of") else {
                "lead": "派发主控", "review": "派发审查", "worker": "派发执行" if meta.get("parent_id") else "直接派发",
            }.get(role, "派发任务")
            if role == "worker" and meta.get("continue_of"):
                title = "续接执行"
            _put(out, "dispatch", start, tid, title, _who(meta), 40, f"dispatch:{tid}")
    resumes = result.get("resumes") or _json(root / tid / "resumes.json") or []
    for index, resume in enumerate(resumes, start=1):
        at = _time(resume.get("at")) if isinstance(resume, dict) else None
        if at is not None:
            title = (f"超时后第 {resume.get('attempt', index)} 次恢复" if resume.get("kind") == "timeout"
                     else f"网络中断后第 {index} 次自动续接")
            _put(out, "resume", at, tid, title,
                 _clip(resume.get("reason")), 45, f"resume:{tid}:{index}")
    done = _time(result.get("finished_at"))
    if done is None:
        return out
    for i, issue in enumerate(result.get("hub_issues") or []):
        title = {"report": "子任务上报", "notify": "主控提醒", "self": "主控自行处理",
                 "user": "请求决定", "approval": "请求审批"}.get(issue.get("action"), "上报问题")
        _put(out, "decision", done, tid, title, _clip(issue["question"] + " " + issue.get("reason", "")),
             65, f"issue:{tid}:{i}")
    body = result.get("execution_plan")
    if role == "planner" and isinstance(body, dict):
        steps = body.get("steps")
        text = body.get("summary") or (f"共 {len(steps)} 步" if isinstance(steps, list) else "")
        _put(out, "plan", done, tid, "规划完成", _clip(text) or "已得到执行计划", 15, f"plan:{tid}:done")
    if result.get("validation") in ("passed", "failed"):
        ok = result["validation"] == "passed"
        _put(out, "test", done, tid, "测试通过" if ok else "测试未通过",
             "约定测试已通过" if ok else _clip(result.get("error") or "约定测试未通过"), 70, f"test:{tid}")
    if role == "review" and result.get("verdict_value") in ("pass", "fail"):
        ok = result["verdict_value"] == "pass"
        _put(out, "review", done, tid, "审查通过" if ok else "审查驳回", "结论为通过" if ok else "结论为不通过", 80, f"review:{tid}")
    skipped = result.get("review_skipped")
    if role != "review" and isinstance(skipped, str) and skipped.strip():
        _put(out, "review", done, tid, "跳过审查", _clip(skipped), 81, f"review-skip:{tid}")
    reason = result.get("autofix_skipped")
    pause = result.get("retry_pause")
    if pause:
        _put(out, "pause", done, tid, "暂停自动重试", pause["reason"] + " · " + "、".join(pause["attempts"]),
             85, f"pause:{tid}")
    elif isinstance(reason, str) and reason.strip():
        _put(out, "autofix", done, tid, "未自动返工", _clip(reason), 85, f"autofix-skip:{tid}")
    status = result.get("status")
    if status in _FINISH:
        _put(out, "finish", done, tid, _FINISH[status], _clip(result.get("error") or "正常结束"), 110, f"finish:{tid}")
    return out


def _links(root, metas):
    """只承认 meta.adopts；移交文件冲突时不用。后出现的接管覆盖同一来源。"""
    links = {}
    for tid, meta in metas.items():
        adopts = meta.get("adopts")
        if not isinstance(adopts, str) or adopts not in metas:
            continue
        pointed = _pointer(root / adopts / "handover")
        if pointed not in (None, tid):
            continue
        links[adopts] = tid
    return links


def _handovers(metas, links):
    out = []
    for source, tid in links.items():
        at = _time(metas[tid].get("created_at"))
        if at is None:
            continue
        _put(out, "handover", at, tid, "移交主控", f"从 {source} 接管子任务", 45, f"handover:{source}:{tid}")
    return out


def _owner_at(meta, links, metas, when):
    """移交发生前，子任务仍属于当时的主控。"""
    owner, seen = meta.get("parent_id"), set()
    while isinstance(owner, str) and owner not in seen:
        seen.add(owner)
        nxt = links.get(owner)
        if not nxt:
            return owner
        created = _time((metas.get(nxt) or {}).get("created_at"))
        if created is None or created > when:
            return owner
        owner = nxt
    return None


def _integration(metas, results, links):
    out, chosen = [], {}
    for tid, result in results.items():
        done = _time(result.get("finished_at"))
        pending = result.get("unintegrated_children")
        if done is None or not isinstance(pending, dict):
            continue
        for child in sorted(name for name in pending if name in metas):
            _put(out, "integrate", done, child, "集成未完成", _clip(str(pending[child] or "未能确认已整合")), 60,
                 f"integrate:{tid}:{child}")
    for owner, result in results.items():
        done = _time(result.get("finished_at"))
        if done is None or result.get("status") != "succeeded" or result.get("resumable"):
            continue
        pending = result.get("unintegrated_children") if isinstance(result.get("unintegrated_children"), dict) else {}
        for tid, meta in metas.items():
            if not meta.get("isolated_child") or meta.get("optional") or tid in pending:
                continue
            child = results.get(tid) or {}
            child_done = _time(child.get("finished_at"))
            if child.get("status") != "succeeded" or child_done is None or child_done > done:
                continue
            if _owner_at(meta, links, metas, done) != owner:
                continue
            previous = chosen.get(tid)
            if previous is None or done < previous[0]:
                chosen[tid] = (done, owner)
    for tid, (done, owner) in chosen.items():
        _put(out, "integrate", done, tid, "已集成", "隔离子任务已随主控收尾核对", 61, f"integrate:{owner}:{tid}")
    return out


def _revision(chain, data):
    if not plan._valid(data, chain):
        return []
    at = _time(data.get("updated_at")) or _time(data.get("created_at"))
    if at is None or isinstance(data.get("revision"), bool):
        return []
    goal = _clip(data.get("goal") or "")
    detail = f"当前可见 r{data['revision']}" + (f"：{goal}" if goal else "")
    return _one("revision", at, chain, "计划修订", detail, 100, f"revision:{chain}:{data['revision']}")


def _patrol(chain, metas, data):
    if not patrol._valid(data, chain):
        return []
    out = []
    for item in data["events"]:
        if not isinstance(item, dict) or item.get("suppressed"):
            continue
        kind, seq, at = item.get("kind"), item.get("seq"), _time(item.get("at"))
        if at is None or not isinstance(kind, str) or isinstance(seq, bool) or not isinstance(seq, int):
            continue
        task = item.get("task_id")
        if not isinstance(task, str) or task not in metas:
            task = item.get("lead") if isinstance(item.get("lead"), str) and item["lead"] in metas else chain
        text = _clip(item.get("message") or patrol.KIND_CN.get(kind) or "巡检记录")
        if kind == "all_children_done":
            _put(out, "integrate", at, task, "等待集成", text, 59, f"integrate:wait:{chain}:{seq}")
        elif kind in _PATROL:
            _put(out, "patrol", at, task, patrol.KIND_CN.get(kind, "巡检提示"), text, 90, f"patrol:{chain}:{seq}")
    return out


def _chains(metas):
    found = []
    for tid, meta in metas.items():
        chain = plan.chain_of(meta, tid, metas)
        if isinstance(chain, str) and chain in metas and chain not in found:
            found.append(chain)
    return found


def _who(meta):
    name = _WORKERS.get(meta.get("worker")) or _label(meta.get("worker"))
    return _clip(f"{name}：{meta.get('prompt') or ''}".rstrip("："))


def _round(meta):
    number = meta.get("fix_round")
    return number if isinstance(number, int) and not isinstance(number, bool) and number > 0 else 0


def _put(out, kind, at, task_id, title, detail, order, ident):
    out.append((at, order, ident, {"id": ident, "at": at, "task_id": task_id, "kind": kind,
                                   "title": title, "detail": detail or "无补充说明"}))


def _one(kind, at, task_id, title, detail, order, ident):
    out = []
    _put(out, kind, at, task_id, title, detail, order, ident)
    return out


def _time(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    if not 0 <= value < _HORIZON:
        return None
    return value


def _clip(text, limit=80):
    line = " ".join(str(text or "").split())
    return line if len(line) <= limit else line[:limit - 1] + "…"


def _json(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None


def _pointer(path):
    try:
        text = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    except UnicodeDecodeError:
        return ""
    return text if TASK_ID_RE.fullmatch(text) else ""
