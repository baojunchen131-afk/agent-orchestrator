"""B2 前置：派发锁内各步骤的故障注入。失败后不能留下没有 Runner 却显示运行中的任务，现场可直接重试。"""
import json
import sys
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

import pytest

from agent_hub import hub, manual, workspace
from agent_hub.config import Settings

TESTS = Path(__file__).parent
FAKE = str(TESTS / "fake_worker.py")


@pytest.fixture
def s(tmp_path, monkeypatch):
    work = (tmp_path / "work").resolve()
    work.mkdir()
    ws = tmp_path / "ws"
    (ws / ".kiro/agents").mkdir(parents=True)
    (ws / ".kiro/agents/orchestrator.json").write_text("{}")
    monkeypatch.delenv(hub.PARENT_ENV, raising=False)
    return Settings(home=tmp_path / "home", allowed_roots=(work,), kiro_workspace=ws,
                    kiro_cmd=[sys.executable, str(TESTS / "fake_kiro.py")], dsh_cmd=[sys.executable, FAKE],
                    wb_cmd=[sys.executable, FAKE], codex_cmd=[sys.executable, str(TESTS / "fake_codex.py")],
                    kiro_sandbox=False, max_kiro_running=4, max_running=4)


@pytest.fixture
def runner(monkeypatch):
    """替换 Runner 启动：fail 为真时抛错，否则记录启动并返回假进程。"""
    state = {"fail": False, "launched": []}
    real = hub.subprocess.Popen

    def popen(argv, *a, **kw):
        if list(argv[1:3]) == ["-m", "agent_hub.runner"]:
            if state["fail"]:
                raise OSError("mock launch")
            state["launched"].append(Path(argv[-1]).name)
            return Mock()
        return real(argv, *a, **kw)
    monkeypatch.setattr(hub.subprocess, "Popen", popen)
    return state


def _interrupted_lead(s, runner):
    lead = hub.delegate("kiro", "实现登录", str(s.allowed_roots[0]), None, s, source="web")["task_id"]
    (hub.task_path(lead, s) / "result.json").write_text(json.dumps(
        {"status": "failed", "resumable": True, "kiro_session_id": "sess-1", "error": "Kiro 网络中断"}))
    runner["launched"].clear()
    return lead


def _others(s, *known):
    return {p.name: hub._status(p) for p in hub.tasks_dir(s).iterdir()
            if p.is_dir() and hub.TASK_ID_RE.fullmatch(p.name) and p.name not in known}


def _assert_failed(s, lead):
    others = _others(s, lead)
    assert others and all(v["status"] == "failed" and v["error"].startswith("Runner 启动失败")
                          for v in others.values()), others


def _assert_retry_works(s, lead, runner):
    reply = hub.continue_task(lead, "继续", None, s)
    assert runner["launched"] == [reply["task_id"]]
    assert hub._read_meta(hub.task_path(reply["task_id"], s))["adopts"] == lead
    assert (hub.task_path(lead, s) / hub.HANDOVER).read_text() == reply["task_id"]


def test_handover_write_failure_leaves_no_running_task(s, runner, monkeypatch):
    lead = _interrupted_lead(s, runner)
    real = hub.atomic_write

    def broken(path, *a, **kw):
        if Path(path).name == hub.HANDOVER:
            raise OSError("mock handover")
        return real(path, *a, **kw)
    monkeypatch.setattr(hub, "atomic_write", broken)
    with pytest.raises(hub.HubError, match="mock handover"):
        hub.continue_task(lead, "继续", None, s)
    _assert_failed(s, lead)
    assert not (hub.task_path(lead, s) / hub.HANDOVER).exists() and runner["launched"] == []
    monkeypatch.setattr(hub, "atomic_write", real)
    _assert_retry_works(s, lead, runner)


def test_runner_launch_failure_reverts_handover_and_can_retry(s, runner):
    lead = _interrupted_lead(s, runner)
    runner["fail"] = True
    with pytest.raises(hub.HubError, match="Runner 启动失败"):
        hub.continue_task(lead, "继续", None, s)
    others = _others(s, lead)
    assert len(others) == 1 and next(iter(others.values()))["status"] == "failed"
    assert not (hub.task_path(lead, s) / hub.HANDOVER).exists()
    runner["fail"] = False
    _assert_retry_works(s, lead, runner)


@pytest.mark.parametrize("step", ["unlink", "launch"])
def test_return_ticket_failure_restores_ticket(s, runner, monkeypatch, tmp_path, step):
    lead = _interrupted_lead(s, runner)
    ticket = tmp_path / "ticket"
    ticket.write_text("manual-hold")

    class Ticket(type(ticket)):
        def unlink(self, *a, **kw):
            if step == "unlink":
                raise OSError("mock ticket")
            return super().unlink(*a, **kw)
    held = Ticket(ticket)
    real = manual.check
    monkeypatch.setattr(manual, "check", lambda st, cwd, root, info: held if info else real(st, cwd, root, info))
    runner["fail"] = step == "launch"
    with pytest.raises(hub.HubError, match="mock"):
        hub.continue_task(lead, "继续", None, s)
    assert ticket.read_text() == "manual-hold"
    if step == "launch":
        assert ticket.stat().st_mode & 0o777 == 0o600  # 恢复的接管记录仍为私有文件
    _assert_failed(s, lead)
    assert not (hub.task_path(lead, s) / hub.HANDOVER).exists()
    monkeypatch.setattr(manual, "check", real)
    runner["fail"] = False
    _assert_retry_works(s, lead, runner)


def _worktree_project(s):
    project = s.allowed_roots[0] / "project"
    project.mkdir()
    for args in (["init", "-q"], ["config", "user.email", "t@t"], ["config", "user.name", "t"]):
        workspace.git(project, *args)
    (project / "old.py").write_text("y = 2\n")
    workspace.git(project, "add", "-A")
    workspace.git(project, "commit", "-qm", "init")
    s.home.mkdir(exist_ok=True)
    (s.home / "projects.json").write_text(json.dumps({str(project): {"worktree": True}}))
    return project


@pytest.mark.parametrize("step", ["create", "agent"])
def test_workspace_preparation_failure_leaves_nothing(s, runner, monkeypatch, step):
    project = _worktree_project(s)
    target, name = (workspace, "create") if step == "create" else (hub, "write_task_agent")
    original = getattr(target, name)
    monkeypatch.setattr(target, name, Mock(side_effect=OSError(f"mock {step}")))
    with pytest.raises(hub.HubError, match="mock"):
        hub.delegate("kiro", "实现登录", str(project), None, s, source="web")
    assert _others(s) == {} and runner["launched"] == []
    assert not list(project.parent.glob("agent-*")) and not workspace.git(project, "branch", "--list", "agent/*")
    assert not list((s.kiro_workspace / ".kiro/agents").glob("orchestrator-*.json"))
    monkeypatch.setattr(target, name, original)
    reply = hub.delegate("kiro", "实现登录", str(project), None, replace(s), source="web")
    assert reply["status"] == "running"


def test_kiro_worker_agent_failure_cleans_task_dir(s, runner, monkeypatch):
    """Kiro 执行者的 Agent 配置写在任务目录内；发布前失败时整个未发布目录都要清理。"""
    real = hub.snapshot.take
    monkeypatch.setattr(hub.sandbox, "available", lambda: True)
    monkeypatch.setattr(hub, "protected_dirs", Mock(side_effect=OSError("mock sandbox")))
    s2 = replace(s, kiro_sandbox=True)
    with pytest.raises(hub.HubError, match="mock sandbox"):
        hub.delegate("kiro-worker", "写 hello", str(s.allowed_roots[0]), None, s2, source="web")
    assert _others(s) == {} and real is hub.snapshot.take
