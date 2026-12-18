import json

from agent_hub.issues import LEAD_HINT, WORKER_HINT, parse


def _fence(payload, tail="\n日志继续\n") -> str:
    body = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
    return f"普通日志不要当成问题\n```json\n{{\"verdict\": \"fail\"}}\n```\n```hub_issue\n{body}\n```{tail}"


def _item(**over):
    data = {
        "question": "价格表保留月付还是只留年付？",
        "evidence": "需求同时写了月付和年付",
        "tried": "对照了 brief 第 3 节",
        "impact": "价格展示和结算测试",
        "recommendation": "保留月付并增加年付",
        "options": ["保留月付", "只留年付"],
        "blocking": True,
        "level": "L2",
        "reason": "两种价格策略互相矛盾",
        "unit_ids": ["price"],
    }
    data.update(over)
    return data


def test_hints_ignore_logs_and_old_reports():
    assert "hub_issue" in WORKER_HINT and "action" in WORKER_HINT
    assert all(word in LEAD_HINT for word in ("notify", "self", "user", "approval", "reason", "L3"))
    assert parse("子任务失败了，需要批准删除生产数据") == []
    assert parse('```json\n{"question": "要删库吗", "level": "L3", "action": "approval"}\n```') == []
    assert parse("## 需要用户决定的事项\n- 端口用 80 还是 8080\n", lead=True) == []
    assert parse("```hub_issue\n[]\n```") == []
    assert parse("```hub_issue\n{broken\n```") == []


def test_worker_action_is_always_report():
    low = parse(_fence(_item(action="approval", level="L0", blocking=True, reason="我想直接批准")))
    assert low[0]["action"] == "report" and low[0]["level"] == "L0" and low[0]["blocking"] is False
    high = parse(_fence(_item(level="L3", action="self", blocking=False)))
    assert high[0]["action"] == "report" and high[0]["level"] == "L3" and high[0]["blocking"] is True
    loose = parse(_fence(_item(level="", action="approval", options=["保留月付", "保留月付", "", "只留年付"],
                               unit_ids="price")))
    assert loose[0]["action"] == "report" and loose[0]["level"] == "L1" and loose[0]["blocking"] is False
    assert loose[0]["options"] == ["保留月付", "只留年付"] and loose[0]["unit_ids"] == ["price"]


def test_worker_dedup_keeps_later_issue_and_merges_units():
    first = _item(evidence="旧证据", unit_ids=["price"])
    second = _item(evidence="新证据", unit_ids=["billing"])
    text = _fence(first, tail="") + "\n" + _fence([second, {"question": "  "}, "坏项", {"level": "L3"}])
    got = parse(text)
    assert len(got) == 1
    assert got[0]["evidence"] == "新证据" and got[0]["unit_ids"] == ["price", "billing"]
    assert got[0]["action"] == "report"


def test_lead_low_levels_do_not_escalate_and_reason_is_required():
    rows = [
        _item(level="L0", action="approval"),
        _item(question="磁盘临时不足", level="L1", action="user", evidence="df 显示 90%"),
        _item(question="只记一笔", level="L1", action="notify"),
        _item(reason="  "),
        _item(question="空理由", reason="无"),
    ]
    got = parse(_fence(rows), lead=True)
    assert [(item["question"], item["action"], item["level"], item["blocking"]) for item in got] == [
        ("价格表保留月付还是只留年付？", "notify", "L0", False),
        ("磁盘临时不足", "self", "L1", False),
        ("只记一笔", "notify", "L1", False),
    ]


def test_lead_l3_needs_approval_and_unclear_issue_is_not_approved():
    rows = [
        _item(level="L3", action="self", question="是否删除生产订单表？"),
        _item(level="L3", action="approval", evidence="不清楚", question="要不要处理一下？"),
        _item(level="", action="approval", question="能否上线？"),
        _item(level="L2", action="approval"),
        _item(level="L2", action="user", evidence="不明确", question="方案还没说清"),
    ]
    got = {item["question"]: item for item in parse(_fence({"issues": rows}), lead=True)}
    assert got["是否删除生产订单表？"]["action"] == "approval"
    assert got["是否删除生产订单表？"]["blocking"] is True
    assert got["要不要处理一下？"]["action"] == "approval"  # 证据不明仍需审批
    assert got["能否上线？"]["action"] == "self"
    assert got["价格表保留月付还是只留年付？"]["action"] == "user"
    assert got["方案还没说清"]["action"] == "self"
    assert all(item["action"] != "approval" or item["level"] == "L3" for item in got.values())


def test_lead_later_classification_wins():
    later = _item(action="self", unit_ids=["tax"], recommendation="主控先按月付实现")
    got = parse(_fence(_item(action="user", blocking=False)) + _fence(later), lead=True)
    assert len(got) == 1
    assert got[0]["action"] == "self" and got[0]["blocking"] is False
    assert got[0]["unit_ids"] == ["price", "tax"] and got[0]["recommendation"] == "主控先按月付实现"


def test_kiro_rendered_block_is_not_a_second_human_item():
    from agent_hub.workers import parse_output
    from agent_hub.decisions import report_human_items
    question = "演示标签用蓝色还是绿色？"
    raw = "## 结论\n完成\n## 需要用户决定的事项\n无\n\n\x1b[1mhub_issue\n\x1b[0m" + json.dumps(
        {"classification": "notify", "question": question, "level": "L2", "reason": "已确认"}
    )
    report = parse_output("kiro", raw)["text"]
    assert not report_human_items(report)
    assert parse(report, lead=True)[0]["action"] == "notify"
    assert report_human_items(report + "\n- 端口用哪个？") == ["端口用哪个？"]
    assert parse_output("kiro", "## 结论\nhub_issue\n不合法")["text"].endswith("不合法")
