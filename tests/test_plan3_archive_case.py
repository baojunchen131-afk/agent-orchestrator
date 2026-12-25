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


def home_with(tmp_path, monkeypatch, rounds, store=None):
    home = tmp_path / "home"
    (home / "tasks").mkdir(parents=True)
    for tid in rounds:
        shutil.copytree(CASE / "tasks" / tid, home / "tasks" / tid)
    if store is not None:
        (home / "decisions").mkdir()
        (home / "decisions" / f"{MAIN}.json").write_text(json.dumps(store, ensure_ascii=False))
    monkeypatch.setenv("AGENT_HUB_HOME", str(home))
    monkeypatch.setenv("AGENT_HUB_ENV_FILE", str(tmp_path / "none.env"))
    monkeypatch.setenv("AGENT_HUB_ALLOWED_ROOTS", "/Users/tester/baojun/workspace")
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


@pytest.mark.xfail(strict=True, reason="A0 复现：待 A1/A2 修复")
def test_notify_round_has_no_business_cards(tmp_path, monkeypatch):
    """问题 5、6：第 3 轮主控标为 notify，汇报中的设置步骤、路径和交接摘要不能变成 L2 业务决策。"""
    s = home_with(tmp_path, monkeypatch, ROUNDS, final_store())
    items = intervention.inbox(s)
    business = [i for i in items if i.get("blocker", "decision") == "decision" and i["level"] == "L2"]
    assert business == [], [i["question"][:40] for i in business]


@pytest.mark.xfail(strict=True, reason="A0 复现：待 A1/A2 修复")
def test_permission_block_is_one_environment_card(tmp_path, monkeypatch):
    """问题 4、5：可写范围不足只显示一张「待环境配置」卡，说明已确认方案 A 和需要的目录。"""
    s = home_with(tmp_path, monkeypatch, ROUNDS, final_store())
    items = intervention.inbox(s)
    assert len(items) == 1, [i["question"][:40] for i in items]
    card, = items
    assert card["blocker"] == "environment"
    assert any("/Users/tester/baojun/archive" in p for p in card.get("paths", []))
