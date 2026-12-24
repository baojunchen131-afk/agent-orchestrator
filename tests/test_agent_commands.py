"""C2 前置：各 Agent 各角色的启动命令基线（命令行、标准输入）。在迁移前的版本生成，迁移后对照。

重新生成必须在 BASELINE 对应版本的副本中执行：UPDATE_AGENT_COMMANDS=1 pytest tests/test_agent_commands.py
"""
import json
import os
import re
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from agent_hub import bailian, codex, stages, workers
from agent_hub.config import Settings

TESTS = Path(__file__).parent
ROOT = TESTS.parent
GOLDEN = TESTS / "fixtures" / "agent_commands.json"
BASELINE = "fb20fdd"


@pytest.fixture
def settings(tmp_path):
    ws = tmp_path / "ws"
    (ws / ".kiro/agents").mkdir(parents=True)
    (ws / ".kiro/agents/orchestrator.json").write_text("{}")
    return Settings(home=tmp_path / "home", allowed_roots=(tmp_path,), kiro_workspace=ws, kiro_cmd=["kiro-cli"],
                    dsh_cmd=["dsh"], wb_cmd=["codebuddy"], codex_cmd=["codex"], claude_cmd=["claude-bailian"])


def _variants(settings):
    return {"default": settings,
            "models": replace(settings, kiro_model="glm-5", claude_model="qwen4-max", review_model="qwen3.7-plus",
                              codex_model="gpt-x", codex_effort="high", wb_model="hy4std",
                              dsh_model="bailian/deepseek-v4.1-flash", codex_proxy="http://127.0.0.1:9")}


def _codex_review(settings):
    """迁移后用 review_command；迁移前的做法是把执行者命令改为 read-only 沙箱、审查提示原样走 stdin。"""
    if hasattr(codex, "review_command"):
        return codex.review_command(settings, "审查")
    argv, _ = workers.build_command("codex", "审查", settings)
    argv[argv.index("--sandbox") + 1] = "read-only"
    return argv, "审查"


def _commands(settings, cwd):
    out = {}
    for label, s in _variants(settings).items():
        out[f"{label}/kiro-worker"] = workers.build_command("kiro", "写 hello", s)
        out[f"{label}/kiro-lead"] = workers.build_command("kiro", "写 hello", s, kiro_agent="orchestrator-T1")
        out[f"{label}/dsh"] = workers.build_command("dsh", "写 hello", s, cwd=cwd)
        out[f"{label}/workbuddy"] = workers.build_command("workbuddy", "写 hello", s, cwd=cwd)
        out[f"{label}/codex-worker"] = workers.build_command("codex", "写 hello", s, cwd=cwd)
        out[f"{label}/codex-lead"] = codex.lead_command(s, "写 hello", cwd, "T1", False)
        out[f"{label}/codex-lead-economy"] = codex.lead_command(s, "写 hello", cwd, "T1", True)
        out[f"{label}/codex-review"] = _codex_review(s)
        out[f"{label}/claude-review"] = workers.build_command("claude", "审查", s, cwd=cwd)
        out[f"{label}/claude-lead"] = bailian.command(s, "写 hello", cwd, "T1", True)
        out[f"{label}/claude-lead-resume"] = bailian.command(s, "写 hello", cwd, "T1", True, "sess-1")
        out[f"{label}/claude-worker"] = bailian.command(s, "写 hello", cwd, "T1", False)
        for planner in stages.PLANNERS:
            out[f"{label}/{planner}-planner"] = stages.command(planner, s, "规划")
    return out


def _normalize(value, tmp):
    text = json.dumps(value, ensure_ascii=False, sort_keys=True)
    text = text.replace(str(tmp), "<TMP>").replace(sys.executable, "<PY>").replace(str(ROOT), "<REPO>")
    return json.loads(re.sub(r"<REPO>[^\"]*?/agent_hub", "<REPO>/agent_hub", text))


def _git_worktree(root):
    import subprocess
    root.mkdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty",
                    "-m", "init"], check=True)
    subprocess.run(["git", "-C", str(root), "worktree", "add", "-q", str(root / "wt")], check=True)
    return root / "wt"


def test_commands_match_baseline(settings, tmp_path):
    cwd = tmp_path / "work"
    cwd.mkdir()
    commands = _commands(settings, cwd)
    worktree = _git_worktree(tmp_path / "repo")  # Git 工作树：审查、DSH、WorkBuddy 需要 --add-dir 访问 Git 元数据
    for name, call in (("claude-review", lambda: workers.build_command("claude", "审查", settings, cwd=worktree)),
                       ("dsh", lambda: workers.build_command("dsh", "写 hello", settings, cwd=worktree)),
                       ("workbuddy", lambda: workers.build_command("workbuddy", "写 hello", settings, cwd=worktree))):
        commands[f"worktree/{name}"] = call()
    data = {"baseline": BASELINE, "commands": _normalize(commands, tmp_path)}
    if os.environ.get("UPDATE_AGENT_COMMANDS"):
        GOLDEN.write_text(json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    expected = json.loads(GOLDEN.read_text(encoding="utf-8"))
    assert expected["baseline"] == BASELINE
    assert sorted(data["commands"]) == sorted(expected["commands"])
    for key, value in data["commands"].items():
        assert value == expected["commands"][key], key
