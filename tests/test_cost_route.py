"""routing.json 顺序/权重与 failover 过滤。只用假命令，不调用模型。"""
import json
import sys
from pathlib import Path

import pytest

from agent_hub import routing
from agent_hub.config import Settings

CMD = [sys.executable]


@pytest.fixture
def env(tmp_path, monkeypatch):
    work = tmp_path / "work"
    (work / ".git").mkdir(parents=True)
    ws = tmp_path / "ws"
    (ws / ".kiro/agents").mkdir(parents=True)
    (ws / ".kiro/agents/orchestrator.json").write_text("{}")
    home = tmp_path / "home"
    home.mkdir()
    s = Settings(home=home, allowed_roots=(work,), kiro_cmd=CMD, kiro_workspace=ws, dsh_cmd=CMD,
                 wb_cmd=CMD, codex_cmd=CMD, claude_cmd=CMD)
    down = {}
    monkeypatch.setattr(routing, "unavailable", lambda settings, worker, cwd: down.get(worker, ""))
    return s, work, down


def write(s, data):
    (s.home / "routing.json").write_text(json.dumps(data) if not isinstance(data, str) else data)


def test_no_config_keeps_builtin(env):
    s, work, _ = env
    assert routing.choose("修复 bug", s, False, work) == ("kiro", "编码优先 Kiro")
    assert routing.choose("写周报", s, False, work) == ("workbuddy", "文档任务优先 WorkBuddy")
    assert routing.choose("整理一下", s, False, work) == ("dsh", "常规执行优先 DSH")
    assert routing.choose("整理一下", s, True, work)[0] == "kiro"


def test_orders_applied_per_category(env):
    s, work, _ = env
    write(s, {"code_order": ["codex", "kiro"], "docs_order": ["claude"], "general_order": ["workbuddy"],
              "controller_order": ["codex", "kiro"]})
    worker, reason = routing.choose("修复 bug", s, False, work)
    assert worker == "codex" and "code_order" in reason
    assert routing.choose("写周报", s, False, work)[0] == "claude"
    assert routing.choose("整理一下", s, False, work)[0] == "workbuddy"
    assert routing.choose("整理一下", s, True, work)[0] == "codex"


def test_order_skips_unusable(env):
    s, work, _ = env
    write(s, {"code_order": ["codex", "dsh"]})
    worker, reason = routing.choose("修复 bug", s, False, work.parent)  # 非 git 目录，codex 不可用
    assert worker == "dsh" and "改用 dsh" in reason


def test_failover_skip_and_reason(env):
    s, work, down = env
    down["kiro"] = "额度用尽"
    worker, reason = routing.choose("修复 bug", s, False, work)
    assert worker == "dsh" and "跳过 kiro: 额度用尽" in reason
    down.update(dsh="超时", codex="限流")
    with pytest.raises(ValueError, match="跳过 kiro: 额度用尽；dsh: 超时；codex: 限流"):
        routing.choose("修复 bug", s, False, work)


def test_failover_not_applied_to_controller_or_random(env):
    s, work, down = env
    down.update({w: "down" for w in routing.WORKERS})
    assert routing.choose("修复 bug", s, True, work)[0] == "kiro"
    assert routing.choose("修复 bug", s, False, work, randomize=True)[0] in routing.WORKERS


def test_weights_random_only_available(env, monkeypatch):
    s, work, _ = env
    write(s, {"weights": {"kiro": 5, "dsh": 3}})
    s2 = Settings(**{**s.__dict__, "codex_cmd": ["/no/such"], "wb_cmd": ["/no/such"]})
    # 候选 kiro=5、dsh=3、claude=1（未列出默认 1），共 9
    picks = {}
    for n in range(9):
        monkeypatch.setattr(routing.secrets, "randbelow", lambda total, n=n: (total == 9 or pytest.fail()) and n)
        worker, reason = routing.choose("x", s2, False, work, randomize=True)
        picks[worker] = picks.get(worker, 0) + 1
    assert picks == {"kiro": 5, "dsh": 3, "claude": 1}
    assert "weights" in reason and "kiro=5" in reason and "codex" not in reason


def test_eligible_still_respected(env):
    s, work, _ = env
    write(s, {"code_order": ["kiro", "codex"]})
    assert routing.choose("修复 bug", s, False, work, eligible=lambda w: w != "kiro")[0] == "codex"


@pytest.mark.parametrize("data, msg", [
    ("{bad", "无法解析"),
    ([], "顶层必须是对象"),
    ({"foo": 1}, "未知字段"),
    ({"code_order": []}, "非空字符串数组"),
    ({"code_order": "kiro"}, "非空字符串数组"),
    ({"code_order": [1]}, "非空字符串数组"),
    ({"code_order": ["gpt"]}, "无效执行者"),
    ({"controller_order": ["dsh"]}, "无效执行者"),
    ({"docs_order": ["dsh", "dsh"]}, "重复"),
    ({"weights": []}, "非空对象"),
    ({"weights": {"kiro": 0}}, "正整数"),
    ({"weights": {"kiro": 1.5}}, "正整数"),
    ({"weights": {"kiro": True}}, "正整数"),
    ({"weights": {"nobody": 1}}, "无效执行者"),
])
def test_strict_validation(env, data, msg):
    s, work, _ = env
    write(s, data)
    with pytest.raises(ValueError, match=msg):
        routing.choose("修复 bug", s, False, work)
