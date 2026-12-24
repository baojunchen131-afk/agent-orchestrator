"""主任务只读详情。按原始执行归属展示证据，不触发计划重建或派发。"""
import json

from .. import main_tasks, plan, timeline
from ..errors import HubError
from ..workers import parse_output
from ..tasks import query
from ..tasks import repository


def find(settings, main_id):
    for row in main_tasks.rebuild(settings)["tasks"]:
        if row["main_id"] == main_id:
            return row
    raise HubError("主任务不存在或归属待核对")


def _plan(root, row, records):
    lead = row["lead_id"]
    if lead:
        chain = records[lead][0].get("agent_root") or lead
        if chain in records:
            data = timeline._json(root / chain / "plan" / "plan.json")
            if plan._valid(data, chain):
                try:
                    return {"revision": data["revision"], "markdown": plan.render(data)}
                except (ValueError, TypeError, KeyError, AttributeError):
                    pass
    draft = records[row["main_id"]][1].get("execution_plan")
    if draft:
        return {"revision": None, "markdown": json.dumps(draft, ensure_ascii=False, indent=2)}
    return None


_STATES = ("passed", "failed", "skipped")
INTEGRATION = {"passed": "通过", "failed": "未通过", "skipped": "已跳过"}


def _text(value, limit):
    return value[:limit] if isinstance(value, str) else ""


def _relpath(value):
    if not isinstance(value, str) or not value or value.startswith(("/", "\\")) or "\x00" in value:
        return False
    return ":" not in value.split("/")[0] and ".." not in value.replace("\\", "/").split("/")


def integration(result):
    """规范化主控 result.json 的 integration；旧记录或格式不符返回 None。"""
    data = (result or {}).get("integration")
    if not isinstance(data, dict) or data.get("status") not in _STATES:
        return None
    checks = []
    for c in data.get("checks") if isinstance(data.get("checks"), list) else []:
        if isinstance(c, dict) and isinstance(c.get("name"), str) and c["name"]:
            checks.append({"name": c["name"][:80], "status": c.get("status") if c.get("status") in _STATES else None,
                           "detail": _text(c.get("detail"), 240)})
    files = data.get("files") if isinstance(data.get("files"), list) else []
    status = data["status"]
    if status == "passed" and any(c["status"] == "failed" for c in checks):
        status = "failed"
    return {"status": status, "branch": _text(data.get("branch"), 200),
            "files": [f for f in files if _relpath(f)][:500], "checks": checks[:50],
            "error": _text(data.get("error"), 500)}


def stale(result):
    """独立审查 result.review_stale 非空表示代码已变、结论过期，返回原因；否则返回空串。"""
    raw = (result or {}).get("review_stale")
    if not raw:
        return ""
    if isinstance(raw, str):
        return raw.strip()[:500] or "代码已变更"
    if isinstance(raw, dict):
        why = next((raw[k] for k in ("reason", "message", "detail") if isinstance(raw.get(k), str) and raw[k].strip()), "")
        return why.strip()[:500] or json.dumps(raw, ensure_ascii=False)[:500]
    return "代码已变更" if raw is True else str(raw)[:500]


def _evidence(root, attempt, meta, result):
    tid = attempt["task_id"]
    verdict = {}
    if attempt["role"] == "review" and result.get("verdict_value"):
        try:
            text = (root / tid / "stdout.log").read_text(errors="replace")
            verdict = parse_output(meta["worker"], text)["extra"].get("verdict") or {}
        except (OSError, ValueError, TypeError, KeyError):
            pass
    issues = result.get("review_issues")
    if issues is None:
        issues = [dict(i, unit_id=None) for i in verdict.get("issues", [])]
    return {
        **{k: attempt[k] for k in ("task_id", "role", "worker", "status")},
        **{k: result.get(k) for k in ("validation", "validation_tail", "review_skipped", "error", "retry_pause", "autofix_skipped")},
        "cwd": meta.get("cwd"), "git_base": meta.get("git_base"),
        "branch": f"agent/{tid}" if meta.get("isolated_child") else (meta.get("snapshot") or {}).get("branch"),
        "files": result.get("review_files") or result.get("changed_files", []), "verdict": result.get("verdict_value"),
        "stale": stale(result) if attempt["role"] == "review" else "", "issues": issues, "summary": verdict.get("summary", ""), "integration": integration(result),
    }


def _review_text(row, review):
    if row.get("review_stale"):
        return "结论已过期（" + row["review_stale"] + "），需重新审查"
    verdict = review.get("verdict_value")
    if verdict == "pass":
        return "通过"
    if verdict == "fail":
        return "驳回"
    if row.get("review_skipped"):
        return "未终审（" + str(row["review_skipped"]) + "）"
    return "审查中，未终审" if row.get("review_id") else "未终审"


def _report(row, records, intg=None, decisions=None, acceptance=None):
    current = records.get(row["current_id"], ({}, {}))[1]
    review = records.get(row.get("review_id"), ({}, {}))[1]
    progress = row["progress"]
    done = row["state"] == "completed" and not row.get("review_stale")
    test = {"passed": "通过", "failed": "未通过"}.get(current.get("validation"), "未确认")
    verdict = _review_text(row, review)
    lines = [row["prompt"], f"执行记录 {len(records)} 条，涉及 {len(row['units'])} 个逻辑子任务。"]
    if progress["required"]:
        lines.append(f"必需任务完成 {progress['done']}/{progress['required']}，阻塞 {progress['blocked']} 项。")
    lines.append(f"当前轮测试{test}；独立审查{verdict}。测试通过不等于审查通过。")
    if intg:
        where = f"，分支 {intg['branch']}" if intg["branch"] else ""
        lines.append(f"当前轮集成检查{INTEGRATION[intg['status']]}{where}，差异文件 {len(intg['files'])} 个。")
        failed = [c["name"] + ("：" + c["detail"] if c["detail"] else "") for c in intg["checks"] if c["status"] == "failed"]
        if failed:
            lines.append("未通过的检查：" + "；".join(failed))
    if row["needs_attention"]:
        lines.append("有待答复的事项，请在人工决策中处理。")
    if row.get("error") or row.get("review_skipped"):
        lines.append(row.get("error") or row["review_skipped"])
    from .. import delivery_report
    metrics = delivery_report.metrics(row, records, decisions=decisions, acceptance=acceptance,
                                      intg=intg, review_text=verdict)
    lines.append(delivery_report.summary(metrics))
    if current.get("final_snapshot_error"):
        lines.append(str(current["final_snapshot_error"]))
    return {"title": "交付完成" if done else "当前交付进展", "completed": done, "summary": "\n".join(lines),
            "test": test, "review": verdict, "integration": intg, "metrics": metrics}


def _int(value):
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _acceptance_version(tid, meta, result):
    """规范化一轮主控的验收清单与逐项证据；没有清单返回 None。"""
    data = meta.get("acceptance")
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        return None
    got = result.get("acceptance") if isinstance(result.get("acceptance"), dict) else {}
    checked = {}
    for item in got.get("items") if isinstance(got.get("items"), list) else []:
        if isinstance(item, dict) and isinstance(item.get("id"), str):
            checked[item["id"]] = item
    version = _int(data.get("version"))
    got_version = _int(got.get("version"))
    # 证据声明的版本与清单版本不同，不能算作本轮逐项结论
    mismatch = got_version is not None and version is not None and got_version != version
    items = []
    for item in data["items"][:100]:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str):
            continue
        res = checked.get(item["id"], {})
        passed = res.get("passed") if isinstance(res.get("passed"), bool) else None
        if mismatch:
            passed = None
        items.append({"id": item["id"][:80], "text": _text(item.get("text"), 2000), "passed": passed,
                      "evidence": "" if mismatch else _text(res.get("evidence"), 2000)})
    return {"task_id": tid, "version": version, "reason": _text(data.get("reason"), 2000),
            "reported": bool(checked) and not mismatch, "items": items,
            "evidence_version": got_version if mismatch else None}


def _acceptance(row, records):
    versions = [v for a in row["attempts"] if a["role"] == "lead"
                for v in [_acceptance_version(a["task_id"], *records.get(a["task_id"], ({}, {})))] if v]
    if not versions:
        return None
    current = next((v for v in versions if v["task_id"] == row["current_id"]), versions[-1])
    return {"current": current, "history": [v for v in versions if v is not current][::-1]}


SCHEDULE_STATES = ("queued", "running", "succeeded", "failed", "blocked")


def _owner(row):
    current = next((a for a in row["attempts"] if a["task_id"] == row.get("current_id")), None)
    return current["task_id"] if current and current["role"] == "lead" else row.get("lead_id")


def _schedule_view(raw, owner):
    nodes = []
    for n in (raw or {}).get("nodes") if isinstance((raw or {}).get("nodes"), list) else []:
        if not isinstance(n, dict) or not isinstance(n.get("id"), str):
            continue
        prio = n.get("priority")
        deps = n.get("depends_on") if isinstance(n.get("depends_on"), list) else []
        nodes.append({"id": n["id"][:120], "prompt": _text(n.get("prompt"), 1000),
                      "priority": prio if isinstance(prio, int) and not isinstance(prio, bool) else 0,
                      "depends_on": [d[:120] for d in deps if isinstance(d, str)],
                      "status": n.get("status") if n.get("status") in SCHEDULE_STATES else "blocked",
                      "task_id": n.get("task_id") if isinstance(n.get("task_id"), str) else None,
                      "error": _text(n.get("error"), 500)})
    return {"owner": owner, "nodes": nodes}


def _schedule(root, row):
    """当前主控目录有 schedule.json 时才导入调度器；旧记录返回 None。"""
    owner = _owner(row)
    if not owner or not (root / owner / "schedule.json").is_file():
        return None
    try:
        from .. import scheduler
        return _schedule_view(scheduler.view(root / owner), owner)
    except Exception as exc:  # noqa: BLE001 调度视图失败不影响详情其余部分
        return {"owner": owner, "nodes": [], "error": "调度视图不可用：" + str(exc)[:200]}


def prioritize(settings, main_id, node_id, priority):
    """调整当前主控排队节点的优先级，返回新视图。"""
    row = find(settings, main_id)
    owner = _owner(row)
    if not owner or not (settings.home / "tasks" / owner / "schedule.json").is_file():
        raise HubError("当前主控没有调度图")
    from .. import scheduler
    view = _schedule_view(scheduler.view(settings.home / "tasks" / owner), owner)
    node = next((n for n in view["nodes"] if n["id"] == node_id), None)
    if node is None:
        raise HubError("调度节点不存在")
    if node["status"] != "queued":
        raise HubError("只能调整排队中的节点")
    return _schedule_view(scheduler.prioritize(settings, owner, node_id, priority), owner)


def build(settings, main_id):
    from .. import intervention
    row = find(settings, main_id)
    root = settings.home / "tasks"
    records = {}
    evidence = []
    for attempt in row["attempts"]:
        path = root / attempt["task_id"]
        meta, result = query.safe_meta(path), query.status(path)
        records[path.name] = meta, result
        evidence.append(_evidence(root, attempt, meta, result))
    decisions, events = intervention.view(row, settings)
    events.extend(timeline.build(row, settings))
    events.sort(key=lambda e: e["at"])
    intg = integration(records.get(row["current_id"], ({}, {}))[1])
    row = {**row, "integration": intg}
    why = stale(records.get(row.get("review_id"), ({}, {}))[1])
    if why:
        row["review_stale"] = why
        row["error"] = row.get("error") or "独立审查结论已过期：" + why
        if row["state"] == "completed":
            row.update(state="abnormal", delivery="unverified")
    if intg and intg["status"] == "failed":
        reason = intg["error"] or next((c["name"] + "未通过" for c in intg["checks"] if c["status"] == "failed"), "")
        row["error"] = row.get("error") or "当前轮集成检查未通过" + ("：" + reason if reason else "")
        if row["state"] == "completed":
            row.update(state="abnormal", delivery="failed")
    from .. import checkpoints, changes
    row.setdefault("manual", False)
    row["saver"] = records.get(row["current_id"], ({}, {}))[0].get("saver", False)
    try:
        row["requirements"] = changes.list_changes(main_id, settings) if repository.TASK_ID_RE.fullmatch(main_id) else []
    except changes.ChangeError as exc:
        row.update(requirements=[], state="abnormal", error=str(exc))
    acceptance = _acceptance(row, records)
    points = checkpoints.list_points(row, records)
    from ..saver import brief
    report = _report(row, records, intg, decisions, acceptance)
    brief(row, records, report)
    return {**row, "plan": _plan(root, row, records), "events": events, "evidence": evidence,
            "decisions": decisions, "report": report,
            "checkpoints": points, "acceptance": acceptance, "schedule": _schedule(root, row)}


def page(settings, main_id, cursor="", limit=50):
    if not 1 <= limit <= 200:
        raise ValueError("每页事件数应在 1 到 200 之间")
    events = build(settings, main_id)["events"]
    start = 0
    if cursor:
        start = next((i + 1 for i, e in enumerate(events) if e["id"] == cursor), None)
        if start is None:
            raise ValueError("事件游标已失效，请刷新时间线")
    batch = events[start:start + limit]
    return {"events": batch, "next_cursor": batch[-1]["id"] if start + limit < len(events) else None}
