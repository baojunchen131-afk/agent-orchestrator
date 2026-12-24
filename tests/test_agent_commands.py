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
BASELINE = "d262e14"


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


def _kiro_texts_and_agents(settings, tmp):
    """Kiro 的提示词与任务级 Agent 配置（主控与执行者、可写范围和只读目录两种配置）。"""
    base = {"name": "orchestrator", "prompt": "主控", "tools": ["read", "write", "shell", "@agent-hub"],
            "allowedTools": ["read", "grep", "write", "@agent-hub/get_task"],
            "mcpServers": {"agent-hub": {"command": "uv", "autoApprove": ["get_task"]}},
            "toolsSettings": {"write": {"deniedPaths": ["/etc/**"]}, "shell": {"deniedCommands": ["rm -rf .*"]}}}
    (settings.kiro_workspace / ".kiro/agents/orchestrator.json").write_text(json.dumps(base))
    issues = [{"severity": "high", "problem": "空指针", "file": "a.py", "line": 3, "evidence": "e", "unit_id": "U1"}]
    out = {"kiro_prompt": workers.kiro_prompt("实现登录", "/p", "T1"),
           "kiro_fix_prompt": workers.kiro_fix_prompt(issues, [dict(issues[0], needs_human=True)], 2, "R1"),
           "kiro_continue_prompt": workers.kiro_continue_prompt("补充", "/p"),
           "kiro_continue_interrupted": workers.kiro_continue_prompt("", "/p", interrupted=True),
           "task_agent_name": workers.task_agent_name("T1")}
    settings = replace(settings, protected_roots=(tmp / "protected",))  # 固定受保护目录，基线不依赖仓库位置
    home_ro = Path.home() / "plan2-readonly-sample"
    narrow = replace(settings, kiro_write_scope="target", read_only_roots=(tmp / "ro", home_ro))
    wide = replace(settings, kiro_write_scope="allowed")
    for label, s in (("default", settings), ("target-readonly", narrow), ("allowed-roots", wide)):
        lead = workers.write_task_agent(s, "T1", tmp / "project", "ROOT1")
        out[f"agent/{label}/lead"] = json.loads(lead.read_text(encoding="utf-8"))
        folder = tmp / f"worker-{label}"
        folder.mkdir()
        worker = workers.write_task_agent(s, "T2", tmp / "project", worker_dir=folder)
        out[f"agent/{label}/worker"] = json.loads(worker.read_text(encoding="utf-8"))
    return out


def _normalize(value, tmp):
    text = json.dumps(value, ensure_ascii=False, sort_keys=True)
    for path in {str(tmp), str(tmp.resolve())}:  # 拒绝命令里的路径经过正则转义
        text = text.replace(json.dumps(re.escape(path), ensure_ascii=False)[1:-1], "<TMP>")
    text = text.replace(str(tmp.resolve()), "<TMP>").replace(str(tmp), "<TMP>").replace(sys.executable, "<PY>").replace(str(ROOT), "<REPO>")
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
    commands.update(_kiro_texts_and_agents(settings, tmp_path))
    data = {"baseline": BASELINE, "commands": _normalize(commands, tmp_path).copy()}
    text = json.dumps(data["commands"], ensure_ascii=False)
    home = str(Path.home())
    text = text.replace(json.dumps(re.escape(home), ensure_ascii=False)[1:-1], "<HOME>").replace(home, "<HOME>")
    data["commands"] = json.loads(text)
    if os.environ.get("UPDATE_AGENT_COMMANDS"):
        GOLDEN.write_text(json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    expected = json.loads(GOLDEN.read_text(encoding="utf-8"))
    assert expected["baseline"] == BASELINE
    assert sorted(data["commands"]) == sorted(expected["commands"])
    for key, value in data["commands"].items():
        assert value == expected["commands"][key], key
