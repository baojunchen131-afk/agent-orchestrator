"""主任务只读详情。按原始执行归属展示证据，不触发计划重建或派发。"""
import json

from . import hub, main_tasks, plan, timeline


def find(settings, main_id):
    for row in main_tasks.rebuild(settings)["tasks"]:
        if row["main_id"] == main_id:
            return row
    raise hub.HubError("主任务不存在或归属待核对")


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


def _evidence(root, attempt, meta, result):
    tid = attempt["task_id"]
    verdict = {}
    if attempt["role"] == "review" and result.get("verdict_value"):
        try:
            text = (root / tid / "stdout.log").read_text(errors="replace")
            verdict = hub.parse_output(meta["worker"], text)["extra"].get("verdict") or {}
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
        "issues": issues, "summary": verdict.get("summary", ""), "integration": integration(result),
    }


def _review_text(row, review):
    verdict = review.get("verdict_value")
    if verdict == "pass":
        return "通过"
    if verdict == "fail":
        return "驳回"
    if row.get("review_skipped"):
        return "未终审（" + str(row["review_skipped"]) + "）"
    return "审查中，未终审" if row.get("review_id") else "未终审"


def _report(row, records, intg=None):
    current = records.get(row["current_id"], ({}, {}))[1]
    review = records.get(row.get("review_id"), ({}, {}))[1]
    progress = row["progress"]
    done = row["state"] == "completed"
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
        lines.append(row["error"] or row["review_skipped"])
    return {"title": "交付完成" if done else "当前交付进展", "completed": done, "summary": "\n".join(lines),
            "test": test, "review": verdict, "integration": intg}


def build(settings, main_id):
    from . import intervention
    row = find(settings, main_id)
    root = settings.home / "tasks"
    records = {}
    evidence = []
    for attempt in row["attempts"]:
        path = root / attempt["task_id"]
        meta, result = hub._safe_meta(path), hub._status(path)
        records[path.name] = meta, result
        evidence.append(_evidence(root, attempt, meta, result))
    decisions, events = intervention.view(row, settings)
    events.extend(timeline.build(row, settings))
    events.sort(key=lambda e: e["at"])
    intg = integration(records.get(row["current_id"], ({}, {}))[1])
    row = {**row, "integration": intg}
    if intg and intg["status"] == "failed":
        reason = intg["error"] or next((c["name"] + "未通过" for c in intg["checks"] if c["status"] == "failed"), "")
        row["error"] = row.get("error") or "当前轮集成检查未通过" + ("：" + reason if reason else "")
        if row["state"] == "completed":
            row.update(state="abnormal", delivery="failed")
    return {**row, "plan": _plan(root, row, records), "events": events, "evidence": evidence,
            "decisions": decisions, "report": _report(row, records, intg)}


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
