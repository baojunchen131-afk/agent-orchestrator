"""D2：参数错误、并发名额、预算不足、工作区冲突、模型不可用、审批拒绝可独立定位；对外格式不变并脱敏。"""
import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest
from starlette.testclient import TestClient

from agent_hub import errors, hub, intervention
from agent_hub.config import Settings

TESTS = Path(__file__).parent
FAKE = [sys.executable, str(TESTS / "fake_worker.py")]


@pytest.fixture
def s(tmp_path, monkeypatch):
    work = (tmp_path / "work").resolve()
    work.mkdir()
    ws = tmp_path / "ws"
    (ws / ".kiro/agents").mkdir(parents=True)
    (ws / ".kiro/agents/orchestrator.json").write_text("{}")
    monkeypatch.delenv(hub.PARENT_ENV, raising=False)
    real = hub.subprocess.Popen

    def popen(argv, *a, **kw):  # 不启动 Runner，任务在 30 秒宽限期内保持运行
        if list(argv[1:3]) == ["-m", "agent_hub.runner"]:
            return Mock()
        return real(argv, *a, **kw)
    monkeypatch.setattr(hub.subprocess, "Popen", popen)
    return Settings(home=tmp_path / "home", allowed_roots=(work,), kiro_workspace=ws, kiro_cmd=FAKE, dsh_cmd=FAKE,
                    wb_cmd=FAKE, kiro_sandbox=False, max_running=1, max_kiro_running=2)


def _work(s):
    return str(s.allowed_roots[0])


def _kind(call):
    with pytest.raises(hub.HubError) as info:
        call()
    return type(info.value), info.value.kind, info.value.retryable, str(info.value)


def test_invalid_request(s):
    cls, kind, retryable, _ = _kind(lambda: hub.delegate("dsh", "  ", _work(s), None, s, source="web"))
    assert (cls, kind, retryable) == (errors.InvalidRequest, "invalid", False)


def test_capacity(s):
    hub.delegate("dsh", "一", _work(s), None, s, source="web")
    cls, kind, retryable, msg = _kind(lambda: hub.delegate("dsh", "二", _work(s), None, s, source="web"))
    assert (cls, kind, retryable) == (errors.CapacityExceeded, "capacity", True) and "上限" in msg


def test_budget(s, monkeypatch):
    from dataclasses import replace
    s = replace(s, max_running=4)
    lead = hub.delegate("kiro", "主控", _work(s), None, s, source="web", economy=True)["task_id"]
    monkeypatch.setenv(hub.PARENT_ENV, lead)
    for n in range(2):
        hub.delegate("dsh", f"子任务 {n}", _work(s), None, s)
    cls, kind, _, msg = _kind(lambda: hub.delegate("dsh", "第三个", _work(s), None, s))
    assert (cls, kind) == (errors.BudgetExceeded, "budget") and "节省模式已派发两次" in msg


def test_workspace_conflict(s):
    from dataclasses import replace
    s = replace(s, max_running=4)
    root = Path(_work(s))
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    hub.delegate("dsh", "一", _work(s), None, s, source="web")
    cls, kind, retryable, msg = _kind(lambda: hub.delegate("workbuddy", "二", _work(s), None, s, source="web"))
    assert (cls, kind, retryable) == (errors.WorkspaceConflict, "workspace", True) and "Git 工作区正由" in msg


def test_model_unavailable(s):
    cls, kind, _, msg = _kind(lambda: hub.delegate("kiro-worker", "x", _work(s), None, s, source="web", model="m"))
    assert (cls, kind) == (errors.ModelUnavailable, "model") and "Kiro 的模型" in msg
    cls, kind, _, _ = _kind(lambda: hub.delegate("dsh", "x", _work(s), None, s, source="web", model="no-slash"))
    assert kind == "model"


def test_approval_denied():
    item = {"level": "L3", "state": "pending", "options": [], "recommendation": ""}
    cls, kind, _, msg = _kind(lambda: intervention._answer(item, {"action": "answer", "answer": "同意"}))
    assert (cls, kind) == (errors.ApprovalDenied, "approval") and "手写授权" in msg


def test_web_keeps_body_and_adds_headers(s, monkeypatch, tmp_path):
    from agent_hub import web
    for key, value in {"HOME": str(s.home), "ALLOWED_ROOTS": _work(s), "ENV_FILE": "/nonexistent"}.items():
        monkeypatch.setenv("AGENT_HUB_" + key, value)
    with TestClient(web.create_app("tok", 8768), base_url="http://127.0.0.1:8768",
                    headers={"Authorization": "Bearer tok"}) as client:
        reply = client.post("/api/tasks", json={"worker": "dsh", "prompt": " ", "cwd": _work(s)})
    assert reply.status_code == 400 and set(reply.json()) == {"error"}
    assert reply.headers["X-Hub-Error-Kind"] == "invalid" and reply.headers["X-Hub-Retryable"] == "false"


def test_secrets_are_redacted(monkeypatch):
    monkeypatch.setenv("BAILIAN_API_KEY", "sk-very-secret-value-123")
    text = errors.redact("调用失败：key=sk-very-secret-value-123；Authorization: Bearer abcdefghijkl；api_key=zzzzzzzzzz")
    assert "sk-very-secret" not in text and "abcdefghijkl" not in text and "zzzzzzzzzz" not in text
    assert errors.describe(errors.BudgetExceeded("超出 sk-very-secret-value-123")) == {
        "error": "超出 ***", "kind": "budget", "retryable": False}


async def test_mcp_keeps_error_format(monkeypatch, tmp_path):
    from agent_hub import server
    monkeypatch.setenv("AGENT_HUB_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("AGENT_HUB_ALLOWED_ROOTS", str(tmp_path))
    monkeypatch.setenv("AGENT_HUB_ENV_FILE", "/nonexistent")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-mcp-secret-0000")
    reply = await server.mcp.call_tool("delegate_task", {"worker": "dsh", "prompt": "x", "cwd": "/sk-mcp-secret-0000"})
    data = json.loads(reply.content[0].text)
    assert set(data) == {"error"} and "sk-mcp-secret-0000" not in data["error"]


def test_redact_keeps_normal_messages(monkeypatch):
    monkeypatch.setenv("CODEBUDDY_INTERNET_ENVIRONMENT", "internal")  # 不是密钥
    for text in ("工作目录 /Users/x/internal/project 不在允许的范围内", "任务不存在: 20261224-100000-kiro-aaaaaa",
                 "调度键 owner:58f438944965351f:sales 已由子任务认领", "token 用量未知", "依赖任务 secretary 尚未成功"):
        assert errors.redact(text) == text


def test_launch_failure_keeps_or_assigns_category(s, monkeypatch):
    from agent_hub import agents

    def broken_popen(argv, *a, **kw):
        raise OSError("mock launch")
    monkeypatch.setattr(hub.subprocess, "Popen", broken_popen)
    cls, kind, retryable, msg = _kind(lambda: hub.delegate("dsh", "x", _work(s), None, s, source="web"))
    assert (cls, kind, retryable) == (errors.LaunchFailed, "launch", True) and msg.startswith("Runner 启动失败")
    adapter = agents.get("dsh")

    def unavailable(*a):
        raise agents.AgentUnavailable("DSH 命令不可用")
    monkeypatch.setattr(adapter, "environment", unavailable)
    cls, kind, _, _ = _kind(lambda: hub.delegate("dsh", "y", _work(s), None, s, source="web"))
    assert (cls, kind) == (agents.AgentUnavailable, "agent_unavailable")


def test_result_errors_are_redacted(tmp_path, monkeypatch):
    from agent_hub.tasks import repository
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-stored-secret-1111")
    folder = tmp_path / "20261224-120000-dsh-aaaaaa"
    folder.mkdir()
    repository.write_result(folder, {"status": "failed", "error": "命令失败：sk-stored-secret-1111"})
    assert "sk-stored-secret" not in (folder / "result.json").read_text()


def test_cancel_endpoint_has_error_headers(s, monkeypatch):
    from agent_hub import web
    for key, value in {"HOME": str(s.home), "ALLOWED_ROOTS": _work(s), "ENV_FILE": "/nonexistent"}.items():
        monkeypatch.setenv("AGENT_HUB_" + key, value)
    with TestClient(web.create_app("tok", 8769), base_url="http://127.0.0.1:8769",
                    headers={"Authorization": "Bearer tok"}) as client:
        reply = client.post("/api/tasks/bad-id/cancel")
    assert reply.status_code == 400 and set(reply.json()) == {"error"} and "X-Hub-Error-Kind" in reply.headers
