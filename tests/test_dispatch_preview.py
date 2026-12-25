"""派发页重构：执行模式参数、模板一致性和派发预览（/api/dispatch/preview）。

用假 CLI，不调用模型；预览不得创建任务。"""
import json
import subprocess
import sys
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from agent_hub import web

TESTS = Path(__file__).parent
PY = sys.executable
PORT, TOKEN = 8765, "t"


@pytest.fixture
def env(tmp_path, monkeypatch):
    work = tmp_path / "work"
    work.mkdir()
    subprocess.run(["git", "init", "-q", str(work)], check=True)
    ws = tmp_path / "ws"
    (ws / ".kiro/agents").mkdir(parents=True)
    (ws / ".kiro/agents/orchestrator.json").write_text("{}")
    for key, value in {
        "AGENT_HUB_HOME": tmp_path / "home", "AGENT_HUB_ENV_FILE": tmp_path / "secrets.env",
        "AGENT_HUB_STEERING_FILE": tmp_path / "steering.md", "AGENT_HUB_ALLOWED_ROOTS": work,
        "AGENT_HUB_KIRO_WORKSPACE": ws, "AGENT_HUB_KIRO_SANDBOX": "false",
        "AGENT_HUB_DSH_CMD": f"{PY} {TESTS / 'fake_worker.py'}", "AGENT_HUB_WB_CMD": f"{PY} {TESTS / 'fake_worker.py'}",
        "AGENT_HUB_KIRO_CMD": f"{PY} {TESTS / 'fake_kiro.py'}", "AGENT_HUB_CLAUDE_CMD": f"{PY} {TESTS / 'fake_claude.py'}",
        "AGENT_HUB_CODEX_CMD": f"{PY} {TESTS / 'fake_codex.py'}",
    }.items():
        monkeypatch.setenv(key, str(value))
    monkeypatch.delenv("AGENT_HUB_PARENT_TASK", raising=False)
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    return work


@pytest.fixture
def client(env):
    return TestClient(web.create_app(TOKEN, PORT), base_url=f"http://127.0.0.1:{PORT}",
                      headers={"Authorization": f"Bearer {TOKEN}"})


def body(env, **kw):
    return {"worker": "kiro", "preferred_worker": "kiro", "reviewer": "claude", "planner": "none",
            "cwd": str(env), "prompt": "实现函数", **kw}


def preview(client, data):
    r = client.post("/api/dispatch/preview", json=data)
    assert r.status_code == 200, r.text
    return r.json()


def tasks(env):
    home = env.parent / "home" / "tasks"
    return sorted(p.name for p in home.iterdir()) if home.exists() else []


def test_saver_preview_forbids_codex_and_creates_nothing(client, env):
    p = preview(client, body(env, mode="saver", economy=False, saver=True))
    assert p["ok"] and p["mode"] == "saver" and p["codex"] == "forbidden" and p["codex_roles"] == {}
    assert p["roles"] == {"planner": "不启用", "controller": "Kiro", "worker": "Kiro", "reviewer": "claude-bailian"}
    assert p["steps"][:2] == ["Kiro 主控", "Kiro Worker 并行执行"] and p["steps"][-2:] == ["claude-bailian 独立终审", "交付"]
    assert "未配置测试命令" in p["steps"][2]  # 没有测试命令时不能写成必定自动测试
    assert p["limits"]["economy_caps"] == {} and p["limits"]["max_running"] >= 1
    assert p["effective"] == {"worker": "kiro", "preferred_worker": "kiro", "reviewer": "claude", "planner": "none",
                              "economy": False, "saver": True}
    assert tasks(env) == []


def test_saver_locks_roles_even_if_client_sends_others(client, env):
    p = preview(client, body(env, saver=True, worker="codex-lead", preferred_worker="codex", reviewer="codex", planner="codex"))
    assert p["codex"] == "forbidden" and p["effective"]["worker"] == "kiro" and p["effective"]["planner"] == "none"


def test_codex_plan_template_uses_codex(client, env):
    p = preview(client, body(env, template="complex-codex-plan", mode="standard", planner="codex", preferred_worker="auto"))
    assert p["ok"], p
    assert p["codex"] == "must" and p["codex_roles"]["规划者"] == "must"
    assert p["steps"][0] == "Codex 只读规划" and p["steps"][1] == "Kiro 主控"
    assert p["steps"][2].startswith("自动选择执行者（候选")


def test_auto_and_random_routes_report_may(client, env):
    p = preview(client, body(env, mode="standard", preferred_worker="auto", reviewer="auto"))
    assert p["codex"] == "may" and p["codex_roles"].get("执行者") == "may"
    p = preview(client, body(env, mode="standard", worker="random", preferred_worker="random", reviewer="claude"))
    assert "随机选择（候选" in p["roles"]["controller"] and p["codex_roles"].get("主控") == "may"
    p = preview(client, body(env, mode="standard"))  # 全部指定 Kiro 与百炼
    assert p["codex"] == "none"
    p = preview(client, body(env, mode="standard", preferred_worker="dsh", reviewer="auto"))  # 自动裁判可能选 Codex
    assert p["codex_roles"] == {"裁判": "may"}
    p = preview(client, body(env, mode="economy", preferred_worker="auto"))
    assert any("低推理" in w for w in p["warnings"])


def test_economy_preview_shows_caps(client, env):
    p = preview(client, body(env, mode="economy", preferred_worker="codex"))
    assert p["mode"] == "economy" and p["limits"]["economy_caps"] == {"max_children": 2, "max_autofix": 1}
    assert p["limits"]["budget"]["max_children"] == 2 and any("低推理" in w for w in p["warnings"])


def test_budget_and_tests_come_from_config(client, env):
    home = env.parent / "home"
    home.mkdir(exist_ok=True)
    (home / "budgets.json").write_text(json.dumps({"default": {"max_children": 5, "max_parallel": 3}}))
    (home / "projects.json").write_text(json.dumps({str(env.resolve()): {"tests": [["python3", "-m", "pytest"]]}}))
    p = preview(client, body(env, mode="economy"))
    assert p["limits"]["budget"]["max_children"] == 2 and p["limits"]["budget"]["max_parallel"] == 3
    assert p["steps"][2].startswith("自动集成测试（1 条测试命令")
    assert preview(client, body(env, mode="standard"))["limits"]["budget"]["max_children"] == 5


def test_review_off_is_reported_and_blocks_saver(client, env):
    home = env.parent / "home"
    home.mkdir(exist_ok=True)
    (home / "config.json").write_text(json.dumps({"review_mode": "off"}))
    p = preview(client, body(env, mode="standard"))
    assert p["roles"]["reviewer"] == "独立审查已关闭" and any("已关闭" in w for w in p["warnings"])
    p = preview(client, body(env, mode="saver"))
    assert not p["ok"] and "独立审查" in p["error"]


def test_illegal_combinations_are_errors(client, env):
    p = preview(client, body(env, mode="standard", planner="codex", reviewer="codex"))
    assert not p["ok"] and "自审" in p["error"]
    p = preview(client, body(env, mode="saver", economy=True))
    assert not p["ok"] and "不能同时开启" in p["error"]
    p = preview(client, body(env, mode="fast"))
    assert not p["ok"] and "执行模式" in p["error"]
    r = client.post("/api/tasks", json=body(env, mode="economy", saver=True))
    assert r.status_code == 400 and "不能同时开启" in r.json()["error"]
    assert tasks(env) == []


def test_template_mismatch_rejected_and_custom_allowed(client, env):
    p = preview(client, body(env, template="daily-coding", mode="standard"))
    assert not p["ok"] and "不一致" in p["error"]
    r = client.post("/api/tasks", json=body(env, template="daily-coding", mode="standard"))
    assert r.status_code == 400 and "不一致" in r.json()["error"]
    assert preview(client, body(env, mode="standard"))["ok"]  # 不带模板即自定义


def test_direct_worker_preview(client, env):
    p = preview(client, {"worker": "dsh", "cwd": str(env), "prompt": "整理"})
    assert p["ok"] and p["direct"] and p["steps"][0] == "DSH 直接执行" and p["codex"] == "none"
    p = preview(client, {"worker": "random-worker", "cwd": str(env), "prompt": "整理"})
    assert p["direct"] and "候选" in p["roles"]["worker"]


def test_preview_matches_actual_dispatch(client, env):
    """预览的 effective 与实际派发写入 meta 的角色和模式一致。"""
    data = body(env, template="daily-coding", mode="saver", saver=True, economy=False)
    p = preview(client, data)
    r = client.post("/api/tasks", json=data)
    assert r.status_code == 200, r.text
    meta = json.loads((env.parent / "home" / "tasks" / r.json()["task_id"] / "meta.json").read_text())
    assert {k: meta.get(k) for k in ("worker", "preferred_worker", "reviewer", "economy", "saver", "template")} == {
        "worker": p["effective"]["worker"], "preferred_worker": p["effective"]["preferred_worker"],
        "reviewer": p["effective"]["reviewer"], "economy": False, "saver": True, "template": "daily-coding"}
    client.post(f"/api/tasks/{r.json()['task_id']}/cancel")
