"""C3 完成条件：只注册一个测试用 Worker（不改派发与执行流程），即可完成派发、执行、解析、查询和取消。"""
import asyncio
import json
import sys
import time
from pathlib import Path

import pytest

from agent_hub import agents, hub
from agent_hub.config import Settings

SPEC = "tests.echo_agent:EchoAdapter"


@pytest.fixture
def settings(tmp_path, monkeypatch):
    work = (tmp_path / "work").resolve()
    work.mkdir()
    monkeypatch.setenv("AGENT_HUB_AGENTS", SPEC)  # Runner 子进程按同一环境变量注册
    monkeypatch.delenv(hub.PARENT_ENV, raising=False)
    agents.load_plugins(SPEC)
    yield Settings(home=tmp_path / "home", allowed_roots=(work,), max_running=4)
    agents.unregister("echo")


async def _finish(tid, settings):
    for _ in range(30):
        info = await hub.wait(tid, 5, settings)
        if info["status"] != "running":
            return info
    raise AssertionError("任务没有结束")


def test_registered_worker_runs_end_to_end(settings):
    assert "echo" in agents.names()
    reply = hub.delegate("echo", "写 hello", str(settings.allowed_roots[0]), None, settings, source="web")
    assert reply["worker"] == "echo" and reply["role"] == "worker"
    info = asyncio.run(_finish(reply["task_id"], settings))
    assert info["status"] == "succeeded", info
    assert info["output"].startswith("done in") and "ECHO 写 hello" in info["output"]
    assert info["session_id"] == "echo-s1"
    result = json.loads((hub.task_path(reply["task_id"], settings) / "result.json").read_text())
    assert result["session_id"] == "echo-s1"
    summary = hub.list_tasks(settings)[0]
    assert summary["worker"] == "echo" and summary["session_id"] == "echo-s1"
    assert hub.stats(settings)["workers"]["echo"]["succeeded"] == 1


def test_registered_worker_failure_hook(settings):
    tid = hub.delegate("echo", "REPORTBAD", str(settings.allowed_roots[0]), None, settings, source="web")["task_id"]
    info = asyncio.run(_finish(tid, settings))
    assert info["status"] == "failed" and info["error"] == "echo 报告失败"


def test_registered_worker_can_be_cancelled(settings):
    tid = hub.delegate("echo", "SLEEP", str(settings.allowed_roots[0]), None, settings, source="web")["task_id"]
    time.sleep(1)
    assert hub.cancel(tid, settings)["status"] == "cancelled"


def test_unknown_worker_still_rejected(settings):
    with pytest.raises(hub.HubError, match="未知 worker: nope，可选值: kiro, dsh, codex, workbuddy, claude, echo"):
        hub.delegate("nope", "x", str(settings.allowed_roots[0]), None, settings, source="web")


def test_plugin_spec_errors_are_explicit():
    with pytest.raises(agents.AgentError, match="无法加载 Agent 适配器 missing.module:X"):
        agents.load_plugins("missing.module:X")


def test_registered_worker_as_mcp_child_and_budget(settings, monkeypatch):
    import os
    from agent_hub import budgets, scheduler
    lead = "20261224-100000-kiro-aaaaaa"
    folder = settings.home / "tasks" / lead
    folder.mkdir(parents=True)
    (folder / "meta.json").write_text(json.dumps({"id": lead, "worker": "kiro", "role": "lead", "prompt": "主控",
                                                  "cwd": str(settings.allowed_roots[0]), "created_at": time.time(),
                                                  "timeout_s": 60, "agent_root": lead, "main_id": lead}))
    (folder / "runner.pid").write_text(str(os.getpid()))  # 视为运行中的主控
    monkeypatch.setenv(hub.PARENT_ENV, lead)
    child = hub.delegate("echo", "子任务", str(settings.allowed_roots[0]), None, settings)
    info = asyncio.run(_finish(child["task_id"], settings))
    assert info["status"] == "succeeded" and info["parent_id"] == lead
    assert budgets.validate({"default": {"max_per_worker": {"echo": 1}}})
    with pytest.raises(ValueError, match="未知 Worker: nope"):
        budgets.validate({"default": {"max_per_worker": {"nope": 1}}})
    assert "echo" in scheduler.WORKERS + tuple(agents.names())


async def test_registered_worker_through_mcp_tool(settings, monkeypatch):
    import os
    from agent_hub import server
    monkeypatch.setenv("AGENT_HUB_HOME", str(settings.home))
    monkeypatch.setenv("AGENT_HUB_ALLOWED_ROOTS", str(settings.allowed_roots[0]))
    monkeypatch.setenv("AGENT_HUB_ENV_FILE", "/nonexistent")
    reply = await server.mcp.call_tool("delegate_task", {"worker": "echo", "prompt": "经 MCP", "cwd": str(settings.allowed_roots[0])})
    assert not reply.is_error, reply.content
    data = json.loads(reply.content[0].text)
    assert data["worker"] == "echo"
    bad = await server.mcp.call_tool("delegate_task", {"worker": "nope", "prompt": "x", "cwd": str(settings.allowed_roots[0])})
    assert "未知 worker: nope" in bad.content[0].text


def test_routing_config_and_model_for_registered_worker(settings):
    from agent_hub import routing
    cfg = routing.validate({"code_order": ["echo", "dsh"], "weights": {"echo": 2}})
    settings.home.mkdir(parents=True, exist_ok=True)
    (settings.home / "routing.json").write_text(json.dumps(cfg))
    chosen, reason = routing.choose("实现函数", settings, False, settings.allowed_roots[0])
    assert chosen == "echo" and "code_order" in reason  # 按 routing.json 选中外部 Worker，命令可用性经适配器判断
    adapter = agents.get("echo")
    adapter.model_field = "echo_model"  # 外部 Worker 的模型字段不在 Hub 配置中
    try:
        with pytest.raises(hub.HubError, match="echo 不支持按任务指定模型"):
            hub.delegate("echo", "x", str(settings.allowed_roots[0]), None, settings, source="web", model="m1")
    finally:
        del adapter.model_field

def test_plugin_registration_errors_are_reported(settings):
    from agent_hub.agents import registry
    with pytest.raises(agents.AgentError, match="与派发参数的特殊取值冲突"):
        agents.load_plugins("tests.echo_agent:RandomNamed")
    with pytest.raises(agents.AgentError, match="已注册"):
        agents.load_plugins("tests.echo_agent:DshClash")
    assert any("DshClash" in e for e in registry.PLUGIN_ERRORS)
    assert any("DshClash" in e for e in hub.check_workers(settings)["plugin_errors"])
    assert "dsh" in agents.names() and type(agents.get("dsh")).__name__ == "DshAdapter"
