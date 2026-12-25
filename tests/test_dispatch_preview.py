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
    assert p["roles"] == {"planner": "不启用独立规划", "controller": "Kiro", "worker": "Kiro（按需派发）",
                          "reviewer": "claude-bailian（满足条件时终审）"}
    assert p["steps"][:2] == ["Kiro 主控", "Kiro 按需执行，支持并行"]
    assert p["steps"][-2:] == ["claude-bailian 独立终审（存在代码改动且满足独立审查条件）", "交付"]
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
    assert p["steps"][2] == "按任务内容和可用性自动选择执行者，支持并行"
    assert p["roles"]["worker"].startswith("自动选择（候选")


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
    assert p["roles"]["reviewer"] == "不做终审（独立审查已关闭）" and any("已关闭" in w for w in p["warnings"])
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


def _codex(client, env, **kw):
    p = preview(client, body(env, **kw))
    return p["codex"], p["codex_roles"], {d["role"]: d["reason"] for d in p["codex_detail"]}


@pytest.mark.parametrize("kw, codex, roles", [
    (dict(mode="saver"), "forbidden", {}),
    (dict(mode="saver", worker="codex-lead", preferred_worker="codex", reviewer="codex"), "forbidden", {}),
    (dict(mode="standard"), "none", {}),
    (dict(mode="standard", planner="codex"), "must", {"规划者": "must"}),
    (dict(mode="standard", worker="codex-lead", reviewer="claude"), "must", {"主控": "must"}),
    (dict(mode="standard", preferred_worker="codex"), "may", {"执行者": "may"}),
    (dict(mode="standard", reviewer="codex"), "may", {"裁判": "may"}),
    (dict(mode="standard", reviewer="auto", preferred_worker="dsh"), "may", {"裁判": "may"}),
    (dict(mode="standard", preferred_worker="auto"), "may", {"执行者": "may"}),
    (dict(mode="standard", preferred_worker="random"), "may", {"执行者": "may"}),
    (dict(mode="standard", worker="random"), "may", {"主控": "may"}),
    (dict(mode="standard", planner="codex", preferred_worker="codex"), "must", {"规划者": "must", "执行者": "may"}),
], ids=["saver", "saver-locks", "standard-kiro", "codex-planner", "codex-lead", "codex-worker", "codex-reviewer",
        "auto-reviewer", "auto-route", "random-route", "random-lead", "mixed"])
def test_codex_usage_by_role(client, env, kw, codex, roles):
    got, got_roles, reasons = _codex(client, env, **kw)
    assert (got, got_roles) == (codex, roles)
    assert all(reasons.values())  # 每个角色都给出触发条件


def test_codex_reviewer_not_counted_when_review_cannot_run(client, env, monkeypatch):
    _, _, reasons = _codex(client, env, mode="standard", reviewer="codex")
    assert reasons["裁判"] == "存在代码改动且满足独立审查条件"
    nogit = env.parent / "nogit"  # 不是 Git 仓库：派发前就能确定不做终审
    nogit.mkdir()
    monkeypatch.setenv("AGENT_HUB_ALLOWED_ROOTS", f"{env}:{nogit}")
    p = preview(client, {**body(env, mode="standard", reviewer="codex"), "cwd": str(nogit)})
    assert (p["codex"], p["codex_roles"]) == ("none", {}) and "不是 git 仓库" in p["roles"]["reviewer"]
    (env.parent / "home").mkdir(exist_ok=True)
    (env.parent / "home" / "config.json").write_text(json.dumps({"review_mode": "off"}))
    assert _codex(client, env, mode="standard", reviewer="codex")[:2] == ("none", {})
    assert _codex(client, env, mode="standard", reviewer="auto", preferred_worker="dsh")[:2] == ("none", {})


def test_direct_codex_is_must(client, env):
    p = preview(client, {"worker": "codex", "cwd": str(env), "prompt": "实现"})
    assert p["codex"] == "must" and p["codex_detail"][0]["reason"] == "直接派发给 Codex 执行"


def test_serial_and_concurrency_labels(client, env):
    home = env.parent / "home"
    home.mkdir(exist_ok=True)
    p = preview(client, body(env, mode="saver"))
    assert p["limits"]["serial"] is False and p["limits"]["task_parallel"] == p["limits"]["max_running"]
    (home / "budgets.json").write_text(json.dumps({"default": {"max_parallel": 1}}))
    p = preview(client, body(env, mode="saver"))
    assert p["limits"]["serial"] is True and p["steps"][1] == "Kiro 按需执行，串行执行"
    (home / "config.json").write_text(json.dumps({"max_running": 1}))
    (home / "budgets.json").unlink()
    p = preview(client, body(env, mode="standard", preferred_worker="dsh"))
    assert p["limits"]["serial"] is True and p["steps"][1] == "DSH 按需执行，串行执行"


def test_sandboxed_lead_never_routes_children_to_codex(client, env, monkeypatch):
    """KB-036 补充：Kiro / 百炼主控在系统沙箱中运行时，子任务自动和随机路由不会选 Codex（routing.choose 的沙箱规则）。"""
    from agent_hub.execution import sandbox
    if not sandbox.available():
        pytest.skip("本机没有 sandbox-exec")
    monkeypatch.setenv("AGENT_HUB_KIRO_SANDBOX", "true")
    for worker in ("auto", "random"):
        p = preview(client, body(env, mode="standard", preferred_worker=worker, reviewer="claude"))
        assert "Codex" not in p["roles"]["worker"] and p["codex"] == "none", p["roles"]
    p = preview(client, body(env, mode="standard", worker="codex-lead", preferred_worker="auto", reviewer="claude"))
    assert "Codex" in p["roles"]["worker"] and p["codex_roles"]["执行者"] == "may"  # Codex 主控不进沙箱


def test_auto_reviewer_respects_family_rule(client, env):
    p = preview(client, body(env, mode="standard", worker="codex-lead", preferred_worker="dsh", reviewer="auto"))
    assert "裁判" not in p["codex_roles"]  # Codex 主控时自动裁判不会选同家族的 Codex
    p = preview(client, body(env, mode="standard", planner="codex", preferred_worker="dsh", reviewer="auto"))
    assert "裁判" not in p["codex_roles"]


def test_random_lead_excludes_named_reviewer(client, env):
    p = preview(client, body(env, mode="standard", worker="random", preferred_worker="kiro", reviewer="codex"))
    assert "Codex" not in p["roles"]["controller"] and "主控" not in p["codex_roles"]


def test_random_lead_candidates_use_dispatch_rule(client, env):
    """随机主控候选与 dispatch.route_eligible 一致：规划者为 Codex、裁判自动时，百炼主控没有可用裁判，实际不会被选中。"""
    p = preview(client, body(env, mode="standard", worker="random", planner="codex", reviewer="auto", preferred_worker="kiro"))
    assert "随机选择（候选" in p["roles"]["controller"] and "claude-bailian" not in p["roles"]["controller"], p["roles"]
    p = preview(client, body(env, mode="standard", worker="random", planner="none", reviewer="auto", preferred_worker="kiro"))
    assert "claude-bailian" in p["roles"]["controller"]  # 不规划、自动裁判时三种主控都可选


@pytest.mark.parametrize("kw", [
    dict(mode="standard", worker="random", preferred_worker="random", reviewer="auto"),
    dict(mode="standard", worker="random", preferred_worker="auto", reviewer="claude"),
    dict(mode="standard", worker="kiro", preferred_worker="random", reviewer="auto"),
    dict(mode="saver", worker="random"),
], ids=["random-lead-random-worker", "random-lead-auto", "random-worker-auto-reviewer", "saver"])
def test_preview_is_stable_over_100_runs(client, env, kw):
    """C6：相同输入重复预览 100 次结果一致；预览不做真实随机抽选。"""
    first = preview(client, body(env, **kw))
    for _ in range(99):
        again = preview(client, body(env, **kw))
        assert (again["codex"], again["codex_roles"], again["roles"], again["steps"]) == (
            first["codex"], first["codex_roles"], first["roles"], first["steps"])


def test_real_random_dispatch_stays_within_preview_candidates(client, env):
    data = body(env, mode="standard", worker="random", preferred_worker="kiro", reviewer="claude")
    p = preview(client, data)
    names = {"kiro": "kiro", "codex": "codex", "claude": "claude"}
    for _ in range(6):
        r = client.post("/api/tasks", json=data)
        assert r.status_code == 200, r.text
        assert names[r.json()["worker"]] in p["candidates"]
        client.post(f"/api/tasks/{r.json()['task_id']}/cancel")
