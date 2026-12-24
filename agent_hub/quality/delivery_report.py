"""统一交付报告（C6）：只读汇总主任务的真实执行字段，缺失的数据明确标为未知，不估算。"""
import math
import time

ENDED = ("succeeded", "failed", "cancelled", "timeout", "lost")
TOKENS = ("input_tokens", "output_tokens", "cached_input_tokens")
DECISION_STATES = {"pending": "待答复", "deferred": "已搁置", "failed": "投递失败", "answered": "已答复",
                   "queued": "待投递", "dispatched": "已投递", "closed": "已关闭"}
OPEN = ("pending", "deferred", "failed")
VALIDATION = {"passed": "通过", "failed": "未通过"}


def _num(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return value


def _rel(value):
    if not isinstance(value, str) or not value or value.startswith(("/", "\\")) or "\x00" in value:
        return False
    return ":" not in value.split("/")[0] and ".." not in value.replace("\\", "/").split("/")


def _files(value):
    return [f for f in value if _rel(f)] if isinstance(value, list) else []


def _interval(attempt, meta, result, now):
    """返回 (start, end, running)；缺少起点或终点返回 None。"""
    start = _num(meta.get("created_at"))
    if start is None or start <= 0:
        return None
    end = _num(result.get("finished_at"))
    if end is None and _num(result.get("duration_s")) is not None:
        end = start + result["duration_s"]
    status = result.get("status") or attempt.get("status")
    if end is None:
        if status in ENDED:
            return None
        return start, max(start, now), True
    return start, max(start, end), False


def _union(spans):
    total, cur = 0.0, None
    for start, end in sorted(spans):
        if cur and start <= cur[1]:
            cur[1] = max(cur[1], end)
            continue
        if cur:
            total += cur[1] - cur[0]
        cur = [start, end]
    if cur:
        total += cur[1] - cur[0]
    return round(total, 1)


def _duration(attempts, records, now):
    spans, busy, unknown, running = [], 0.0, [], False
    for a in attempts:
        meta, result = records.get(a["task_id"], ({}, {}))
        span = _interval(a, meta or {}, result or {}, now)
        if span is None:
            unknown.append(a["task_id"])
            continue
        spans.append(span[:2])
        busy += span[1] - span[0]
        running = running or span[2]
    return {"wall_s": _union(spans) if spans else None, "agent_s": round(busy, 1) if spans else None,
            "first_at": min(s[0] for s in spans) if spans else None,
            "last_at": max(s[1] for s in spans) if spans else None,
            "running": running, "unknown": unknown}


def _calls(attempts, records):
    by_worker, by_role, models, unknown_model = {}, {}, {}, 0
    tokens = dict.fromkeys(TOKENS, 0)
    known, unknown_usage, cost, cost_known = 0, [], 0.0, 0
    for a in attempts:
        meta, result = records.get(a["task_id"], ({}, {}))
        meta, result = meta or {}, result or {}
        worker = str(a.get("worker") or meta.get("worker") or "unknown")
        by_worker[worker] = by_worker.get(worker, 0) + 1
        by_role[a["role"]] = by_role.get(a["role"], 0) + 1
        model = meta.get("model")
        if isinstance(model, str) and model.strip():
            models[model.strip()] = models.get(model.strip(), 0) + 1
        else:
            unknown_model += 1
        usage = result.get("usage")
        values = {k: _num(usage.get(k)) for k in TOKENS} if isinstance(usage, dict) else {}
        if values and any(v is not None for v in values.values()):
            known += 1
            for k, v in values.items():
                tokens[k] += int(v or 0)
        else:
            unknown_usage.append(a["task_id"])
        if _num(result.get("total_cost_usd")) is not None:
            cost += result["total_cost_usd"]
            cost_known += 1
    return {"total": len(attempts), "by_worker": by_worker, "by_role": by_role,
            "models": models, "model_unknown": unknown_model,
            "usage": {"known": known, "unknown": len(unknown_usage), "unknown_ids": unknown_usage,
                      "tokens": tokens if known else None,
                      "cost_usd": round(cost, 6) if cost_known else None, "cost_known": cost_known}}


def _autofix(a, meta):
    rnd = meta.get("fix_round")
    return bool("autofix_id" in (a.get("links") or {}) or meta.get("source") == "autofix"
                or (_num(rnd) is not None and rnd > 0))


def _rework(row, records):
    leads = [a for a in row["attempts"] if a["role"] == "lead"]
    reviews = [a for a in row["attempts"] if a["role"] == "review"]
    autofix = sum(_autofix(a, records.get(a["task_id"], ({}, {}))[0] or {}) for a in leads)
    rejected = sum((records.get(a["task_id"], ({}, {}))[1] or {}).get("verdict_value") == "fail" for a in reviews)
    retries = sum(max(0, (u.get("attempt_count") or 1) - 1) for u in row.get("units") or [])
    return {"lead_rounds": len(leads), "autofix": autofix, "review_rounds": len(reviews),
            "review_rejected": rejected, "unit_retries": retries}


def _decisions(items):
    states = {}
    for item in items or []:
        s = item.get("state") if isinstance(item, dict) else None
        states[s or "unknown"] = states.get(s or "unknown", 0) + 1
    return {"total": sum(states.values()), "open": sum(states.get(s, 0) for s in OPEN), "by_state": states}


def _changes(row, records, intg):
    latest, every = [], []
    current = (records.get(row.get("current_id"), ({}, {}))[1]) or {}
    review = (records.get(row.get("review_id"), ({}, {}))[1]) or {}
    for f in (intg or {}).get("files") or _files(review.get("review_files")) or _files(current.get("changed_files")):
        if f not in latest:
            latest.append(f)
    for a in row["attempts"]:
        result = records.get(a["task_id"], ({}, {}))[1] or {}
        integ = result.get("integration") if isinstance(result.get("integration"), dict) else {}
        for f in _files(result.get("changed_files")) + _files(result.get("review_files")) + _files(integ.get("files")):
            if f not in every:
                every.append(f)
    for f in latest:
        if f not in every:
            every.append(f)
    return {"latest": latest[:500], "all_count": len(every), "all": every[:500]}


def _acceptance(acc):
    if not acc:
        return None
    items = acc["current"]["items"]
    return {"version": acc["current"]["version"], "task_id": acc["current"]["task_id"],
            "reported": acc["current"]["reported"], "total": len(items),
            "passed": sum(i["passed"] is True for i in items), "failed": sum(i["passed"] is False for i in items),
            "unknown": sum(i["passed"] is None for i in items), "history": len(acc["history"])}


def _tests(row, records):
    rounds = []
    for a in row["attempts"]:
        if a["role"] == "lead":
            v = (records.get(a["task_id"], ({}, {}))[1] or {}).get("validation")
            rounds.append({"task_id": a["task_id"], "validation": v if v in VALIDATION else None})
    current = (records.get(row.get("current_id"), ({}, {}))[1] or {}).get("validation")
    return {"current": current if current in VALIDATION else None, "rounds": rounds}


def metrics(row, records, *, decisions=None, acceptance=None, intg=None, review_text="", now=None):
    now = time.time() if now is None else now
    review = records.get(row.get("review_id"), ({}, {}))[1] or {}
    verdict = None if row.get("review_stale") else review.get("verdict_value")
    return {
        "latest_round": {"lead_id": row.get("current_id"), "review_id": row.get("review_id")},
        "duration": _duration(row["attempts"], records, now),
        "calls": _calls(row["attempts"], records),
        "rework": _rework(row, records),
        "decisions": _decisions(decisions),
        "changes": _changes(row, records, intg),
        "acceptance": _acceptance(acceptance),
        "tests": _tests(row, records),
        "review": {"review_id": row.get("review_id"), "verdict": verdict if verdict in ("pass", "fail") else None,
                   "stale": row.get("review_stale") or "", "text": review_text},
        "missing_records": [a["task_id"] for a in row["attempts"] if not (records.get(a["task_id"], ({}, {}))[0])],
    }


def _secs(value):
    if value is None:
        return "未知"
    value = int(round(value))
    h, rest = divmod(value, 3600)
    m, s = divmod(rest, 60)
    return (f"{h} 小时 " if h else "") + (f"{m} 分 " if h or m else "") + f"{s} 秒"


def _pairs(data):
    return "、".join(f"{k} {v} 次" for k, v in sorted(data.items(), key=lambda kv: (-kv[1], kv[0])))


def summary(m):
    d, c, r, u = m["duration"], m["calls"], m["rework"], m["calls"]["usage"]
    lines = ["【交付报告】"]
    head = m["latest_round"]
    lines.append(f"最新轮主控 {head['lead_id'] or '无'}，最新审查 {head['review_id'] or '无'}。")
    wall = _secs(d["wall_s"]) + ("（仍在进行，按当前时间计）" if d["running"] else "")
    lines.append(f"耗时：实际经过 {wall}（并行时段只计一次），各执行累计 {_secs(d['agent_s'])}。"
                 + (f"另有 {len(d['unknown'])} 条执行缺少时间记录，未计入。" if d["unknown"] else ""))
    lines.append(f"Agent 调用：共 {c['total']} 次" + (f"，{_pairs(c['by_worker'])}" if c["by_worker"] else "") + "。")
    models = _pairs(c["models"]) if c["models"] else ""
    lines.append("模型：" + (models or "全部未知") + (f"；{c['model_unknown']} 次未记录模型" if models and c["model_unknown"] else "") + "。")
    if u["known"]:
        t = u["tokens"]
        text = f"用量：{u['known']} 次有记录，输入 {t['input_tokens']}、输出 {t['output_tokens']}、缓存 {t['cached_input_tokens']} tokens"
        if u["unknown"]:
            text += f"；{u['unknown']} 次用量未知，合计不完整，不能视为免费"
    else:
        text = "用量：全部未知（执行未上报），不能视为免费"
    if u["cost_usd"] is not None:
        text += f"；已上报费用 {u['cost_usd']} 美元（{u['cost_known']} 次）"
    lines.append(text + "。")
    lines.append(f"返工：主控 {r['lead_rounds']} 轮，其中自动返工 {r['autofix']} 次；审查 {r['review_rounds']} 次，驳回 "
                 f"{r['review_rejected']} 次；子任务重试 {r['unit_retries']} 次。")
    dec = m["decisions"]
    if dec["total"]:
        states = "、".join(f"{DECISION_STATES.get(k, k)} {v}" for k, v in sorted(dec["by_state"].items()))
        lines.append(f"决策：共 {dec['total']} 项（{states}），未处理 {dec['open']} 项。")
    else:
        lines.append("决策：无。")
    ch = m["changes"]
    if ch["latest"]:
        shown = "、".join(ch["latest"][:20]) + (f" 等 {len(ch['latest'])} 个" if len(ch["latest"]) > 20 else "")
        lines.append(f"变更文件（最新轮）：{shown}；历次累计 {ch['all_count']} 个。")
    else:
        lines.append(f"变更文件（最新轮）：未记录；历次累计 {ch['all_count']} 个。")
    acc = m["acceptance"]
    if acc is None:
        lines.append("验收项：无验收清单。")
    elif not acc["reported"]:
        lines.append(f"验收项：清单 v{acc['version']} 共 {acc['total']} 项，尚无本版本逐项结论。")
    else:
        lines.append(f"验收项：清单 v{acc['version']} 共 {acc['total']} 项，通过 {acc['passed']}，未通过 {acc['failed']}，"
                     f"未确认 {acc['unknown']}。")
    t = m["tests"]
    hist = [VALIDATION.get(x["validation"], "未确认") for x in t["rounds"]]
    lines.append(f"测试：最新轮{VALIDATION.get(t['current'], '未确认')}" + (f"；各轮依次 {' → '.join(hist)}" if len(hist) > 1 else "") + "。")
    lines.append("最终审查：" + (m["review"]["text"] or "未终审") + "。")
    if m["missing_records"]:
        lines.append(f"历史记录残缺：{len(m['missing_records'])} 条执行缺少元数据，相关项按未知处理。")
    return "\n".join(lines)
