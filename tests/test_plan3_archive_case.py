"""Plan3 A0：用脱敏的目录归档案例（三轮主控）固定人工待办的历史问题，作为 A1–A6 的回归基线。

案例来自正式环境的主任务 20261225-153958-kiro-90d520，路径已替换为 /Users/tester，不读取正式任务库。
- 第 1 轮 90d520：结构化 L3 审批 + 汇报中「是什么 / 为什么要你定 / 选项 / 建议」四段。
- 第 2 轮 373925：用户答 A 后续跑，主控发现可写范围不足，再问一次（实为环境配置）。
- 第 3 轮 fe6d36：用户选择扩大权限后续跑，配置未变；主控把它标为 notify，汇报里是设置步骤和交接摘要。
"""
import json
import shutil
from pathlib import Path

import pytest

from agent_hub import config, intervention

CASE = Path(__file__).parent / "fixtures" / "plan3_archive_case"
ROUNDS = ["20261225-153958-kiro-90d520", "20261225-154935-kiro-373925", "20261225-162531-kiro-fe6d36"]
MAIN = ROUNDS[0]


def home_with(tmp_path, monkeypatch, rounds, store=None, real=False):
    """real=True 时把案例中的 /Users/tester 换成临时目录并建出 workspace / hub-p2-review，供权限预检使用。"""
    home = tmp_path / "home"
    (home / "tasks").mkdir(parents=True)
    base = (tmp_path / "u").resolve() if real else Path("/Users/tester")
    fix = (lambda text: text.replace("/Users/tester", str(base))) if real else (lambda text: text)
    for tid in rounds:
        (home / "tasks" / tid).mkdir()
        for f in (CASE / "tasks" / tid).iterdir():
            (home / "tasks" / tid / f.name).write_text(fix(f.read_text(encoding="utf-8")), encoding="utf-8")
    if store is not None:
        (home / "decisions").mkdir()
        (home / "decisions" / f"{MAIN}.json").write_text(fix(json.dumps(store, ensure_ascii=False)))
    if real:
        (base / "baojun" / "workspace" / "hub-p2-review").mkdir(parents=True)
    monkeypatch.setenv("AGENT_HUB_HOME", str(home))
    monkeypatch.setenv("AGENT_HUB_ENV_FILE", str(tmp_path / "none.env"))
    monkeypatch.setenv("AGENT_HUB_ALLOWED_ROOTS", str(base / "baojun" / "workspace"))
    monkeypatch.setenv("AGENT_HUB_KIRO_WRITE_SCOPE", "target")
    monkeypatch.delenv("AGENT_HUB_PARENT_TASK", raising=False)
    return config.load_settings()


def final_store():
    return json.loads((CASE / "decisions" / f"{MAIN}.json").read_text(encoding="utf-8"))


def test_round1_structured_approval_and_report_fields_are_one_card(tmp_path, monkeypatch):
    """问题 1、2：四段字段与结构化 L3 审批只出现一张审批卡，等级和选项来自结构化记录。"""
    s = home_with(tmp_path, monkeypatch, ROUNDS[:1])
    items = intervention.inbox(s)
    assert len(items) == 1, [i["question"][:40] for i in items]
    card, = items
    assert card["level"] == "L3" and card["action"] == "approval" and len(card["options"]) == 4
    assert card["recommendation"]


def test_answered_question_is_not_asked_again(tmp_path, monkeypatch):
    """问题 3、7：第 1 轮审批已答 A 并投递，后续轮次不再出现原审批或它的碎片。"""
    s = home_with(tmp_path, monkeypatch, ROUNDS, final_store())
    for item in intervention.inbox(s):
        assert "是否批准清理/归档" not in item["question"]
        for fragment in ("**是什么", "**为什么要你定", "**选项", "**建议"):
            assert not item["question"].startswith(fragment), item["question"]


def test_notify_round_has_no_business_cards(tmp_path, monkeypatch):
    """问题 5、6：第 3 轮主控标为 notify，汇报中的设置步骤、路径和交接摘要不能变成 L2 业务决策。"""
    s = home_with(tmp_path, monkeypatch, ROUNDS, final_store())
    items = intervention.inbox(s)
    business = [i for i in items if i.get("blocker", "decision") == "decision" and i["level"] == "L2"]
    assert business == [], [i["question"][:40] for i in business]


def test_permission_block_is_one_environment_card(tmp_path, monkeypatch):
    """问题 4、5：可写范围不足只显示一张「待环境配置」卡，说明已确认方案 A 和需要的目录。"""
    s = home_with(tmp_path, monkeypatch, ROUNDS, final_store())
    items = intervention.inbox(s)
    assert len(items) == 1, [i["question"][:40] for i in items]
    card, = items
    assert card["blocker"] == "environment"
    assert any("/Users/tester/baojun/archive" in p for p in card.get("paths", []))


def test_decision_ids_unchanged_for_history(tmp_path, monkeypatch):
    """新增的 blocker 等展示字段不改变决策编号：第 1 轮审批的编号与历史记录一致。"""
    s = home_with(tmp_path, monkeypatch, ROUNDS[:1])
    card, = intervention.inbox(s)
    assert card["decision_id"] in final_store()["items"]
    assert card["blocker"] == "approval"


def test_independent_question_in_text_is_still_reported(tmp_path, monkeypatch):
    """结构化记录存在时，汇报正文中未被覆盖的明确问句仍兜底成题，不漏报独立问题。"""
    s = home_with(tmp_path, monkeypatch, ROUNDS[:1])
    log = s.home / "tasks" / ROUNDS[0] / "stdout.log"
    log.write_text(log.read_text(encoding="utf-8").replace("## 需要用户决定的事项\n", "## 需要用户决定的事项\n- 归档包是否需要加密？\n", 1),
                   encoding="utf-8")
    questions = [i["question"] for i in intervention.inbox(s)]
    assert "归档包是否需要加密？" in questions and len(questions) == 2, questions


def _respond(s, card, action, request, **extra):
    return intervention.respond(s, card["decision_id"], dict(main_id=MAIN, revision=card["revision"], request_id=request,
                                                              action=action, **extra))


def test_environment_card_blocks_until_config_changes(tmp_path, monkeypatch):
    """问题 4（A3）：配置未变时重新检测不通过、不能重新派发；修改可写范围后检测通过，按新配置只派发一次。"""
    from agent_hub import hub
    calls = []
    monkeypatch.setattr(hub, "continue_task", lambda *a, **k: calls.append((a, k)) or {"task_id": "20261225-170000-kiro-aaaaaa"})
    s = home_with(tmp_path, monkeypatch, ROUNDS, final_store(), real=True)
    card, = intervention.inbox(s)
    for bad in ("choose", "answer", "accept"):
        with pytest.raises(hub.HubError, match="配置"):
            _respond(s, card, bad, "bad-" + bad, answer="A")
    checked = _respond(s, card, "recheck", "r1")
    assert checked["preflight"]["ok"] is False and checked["preflight"]["missing"]
    with pytest.raises(hub.HubError, match="重新检测尚未通过"):
        _respond(s, checked, "redispatch", "d0")
    assert calls == []
    # 用户在配置页扩大可写范围（模拟）：允许 workspace 与 archive，Kiro 可写全部允许目录
    base = tmp_path / "u" / "baojun"
    monkeypatch.setenv("AGENT_HUB_ALLOWED_ROOTS", f"{base / 'workspace'}:{base / 'archive'}")
    monkeypatch.setenv("AGENT_HUB_KIRO_WRITE_SCOPE", "allowed")
    (base / "archive").mkdir()
    s = config.load_settings()
    card, = intervention.inbox(s)
    checked = _respond(s, card, "recheck", "r2")
    assert checked["preflight"]["ok"], checked["preflight"]
    done = _respond(s, checked, "redispatch", "d1")
    again = _respond(s, checked, "redispatch", "d1")  # 重复提交同一请求：幂等
    assert len(calls) == 1 and done["state"] == "dispatched" and again["state"] == "dispatched"
    assert "按新配置" in calls[0][0][1]


def test_redispatch_rechecks_right_before_launch(tmp_path, monkeypatch):
    """检测通过后配置又被改回：派发前复查不通过，不启动续跑。"""
    from agent_hub import hub
    calls = []
    monkeypatch.setattr(hub, "continue_task", lambda *a, **k: calls.append(a) or {"task_id": "x"})
    s = home_with(tmp_path, monkeypatch, ROUNDS, final_store(), real=True)
    base = tmp_path / "u" / "baojun"
    (base / "archive").mkdir()
    monkeypatch.setenv("AGENT_HUB_ALLOWED_ROOTS", f"{base / 'workspace'}:{base / 'archive'}")
    monkeypatch.setenv("AGENT_HUB_KIRO_WRITE_SCOPE", "allowed")
    s = config.load_settings()
    card, = intervention.inbox(s)
    checked = _respond(s, card, "recheck", "r1")
    assert checked["preflight"]["ok"]
    monkeypatch.setenv("AGENT_HUB_KIRO_WRITE_SCOPE", "target")
    s2 = config.load_settings()
    with pytest.raises(hub.HubError, match="重新检测尚未通过"):
        _respond(s2, checked, "redispatch", "d1")
    assert calls == []


def test_unstated_question_on_second_line_and_authorization_request_kept(tmp_path, monkeypatch):
    """审查 major：问句在续行、非问句式的授权请求，在结构化记录存在时仍兜底成题。"""
    s = home_with(tmp_path, monkeypatch, ROUNDS[:1])
    log = s.home / "tasks" / ROUNDS[0] / "stdout.log"
    extra = "- 关于加密\n  归档包要不要加密？\n- 删除未推送的目录需要你明确授权\n"
    log.write_text(log.read_text(encoding="utf-8").replace("## 需要用户决定的事项\n", "## 需要用户决定的事项\n" + extra, 1),
                   encoding="utf-8")
    questions = [i["question"] for i in intervention.inbox(s)]
    assert len(questions) == 3, questions
    assert any("加密" in q for q in questions) and any("明确授权" in q for q in questions)


def test_needs_human_rule_matches_inbox():
    """审查 blocker：收尾判定与待办聚合同一规则——环境阻塞必须进入人工处理，notify 的设置说明不升级。"""
    from agent_hub.decisions import needs_human
    env = dict(question="可写范围不足，需要扩大可写目录", level="L1", action="notify", reason="r", blocker="environment")
    note = dict(question="已完成盘点", level="L0", action="notify", reason="r")
    assert needs_human("", [env])
    assert not needs_human("## 需要用户决定的事项\n- **可写目录：** /a\n", [note])
    assert needs_human("## 需要用户决定的事项\n- 是否上线？\n", [note])
    assert needs_human("## 需要用户决定的事项\n- 是否上线？\n", [])
    self_dep = dict(question="缺少依赖，已自行安装", level="L1", action="self", reason="r")
    assert not needs_human("", [self_dep])


def test_l3_with_environment_blocker_still_needs_authorization():
    """审查 major：L3 审批即使标了 blocker=environment，也按待操作授权处理。"""
    from agent_hub.decisions import blocker_of
    assert blocker_of(dict(level="L3", action="approval", blocker="environment", question="删除目录需要写权限")) == "approval"


def test_preflight_uses_lead_rule_for_non_kiro(tmp_path, monkeypatch):
    """审查 major：百炼 / Codex 主控只能写目标目录，扩大 kiro_write_scope 对它们无效。"""
    from agent_hub.execution import preflight
    s = home_with(tmp_path, monkeypatch, ROUNDS[:1], real=True)
    base = tmp_path / "u" / "baojun"
    other = base / "workspace" / "other"
    other.mkdir()
    monkeypatch.setenv("AGENT_HUB_KIRO_WRITE_SCOPE", "allowed")
    s = config.load_settings()
    project = base / "workspace" / "hub-p2-review"
    assert preflight.check(s, project, [str(other)], True)["ok"]
    assert not preflight.check(s, project, [str(other)], False)["ok"]


def test_statement_with_or_is_not_question():
    from agent_hub.decisions import explicit_question
    assert not explicit_question("失败时重试或者报错")
    assert explicit_question("用 A 方案还是 B 方案？")


def test_child_l3_report_turns_environment_card_into_approval(tmp_path):
    """第二轮审查 major：子任务把同一问题报为 L3 时，卡片成为待操作授权，不能一键 redispatch。"""
    import json as _json
    from types import SimpleNamespace
    from agent_hub import hub
    s = SimpleNamespace(home=tmp_path)
    lead, child = "20261225-100001-kiro-000001", "20261225-100002-kiro-000002"
    q = "可写范围不足，需要扩大可写目录后删除旧目录"
    for tid, meta, result in (
            (lead, dict(role="lead", agent_root=lead), dict(needs_human=True, hub_issues=[dict(question=q, level="L2", action="notify",
                                                                                             reason="r", blocker="environment")])),
            (child, dict(role="worker", parent_id=lead, budget_root=lead, unit_id=child),
             dict(hub_issues=[dict(question=q, level="L3", action="report", reason="r")]))):
        d = tmp_path / "tasks" / tid
        d.mkdir(parents=True)
        (d / "meta.json").write_text(_json.dumps({"worker": "kiro", "prompt": "p", "cwd": "/w", "created_at": 1, **meta}))
        (d / "result.json").write_text(_json.dumps({"status": "succeeded", **result}))
    card, = intervention.inbox(s)
    assert card["level"] == "L3" and card["blocker"] == "approval"
    with pytest.raises(hub.HubError):
        intervention.respond(s, card["decision_id"], dict(main_id=lead, revision=card["revision"], request_id="x", action="redispatch"))
