"""异常退出接管使用原会话，不允许旧写入者和重复投递。"""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import sys
import time

import pytest

from agent_hub import hub, intervention, live_decisions, takeover
from agent_hub.config import Settings


@pytest.fixture
def settings(tmp_path, monkeypatch):
    work, ws = tmp_path / "work", tmp_path / "ws"
    work.mkdir()
    (ws / ".kiro/agents").mkdir(parents=True)
    (ws / ".kiro/agents/orchestrator.json").write_text("{}")
    monkeypatch.setattr(hub, "refresh_plan", lambda *args: None)
    return Settings(home=tmp_path / "home", allowed_roots=(work.resolve(),),
                    kiro_workspace=ws, kiro_sandbox=False, kiro_cmd=[sys.executable, "fake_kiro.py"])


def record(s, number, role="lead", **extra):
    worker = "kiro" if role == "lead" else "dsh"
    d = hub.tasks_dir(s) / f"20261216-151515-{worker}-{number:06d}"
    d.mkdir()
    data = dict(id=d.name, role=role, worker=worker, cwd=str(s.allowed_roots[0]), prompt="test",
                kiro_session_id="session-one", argv=[], created_at=time.time(), timeout_s=10, **extra)
    (d / "meta.json").write_text(json.dumps(data))
    return d


def lose(d, group=2147483646):
    (d / "runner.pid").write_text("2147483646")
    (d / "runner-groups.json").write_text(json.dumps({"groups": [group], "launching": False}))


@pytest.fixture
def launches(monkeypatch):
    import subprocess
    original = subprocess.Popen
    calls = []

    def spawn(argv, *args, **kw):
        if "agent_hub.runner" in argv:
            calls.append(argv)
            return None
        return original(argv, *args, **kw)
    monkeypatch.setattr(subprocess, "Popen", spawn)
    return calls


def test_takeover_once_with_children(settings, launches):
    old = record(settings, 1)
    child = record(settings, 2, "worker", parent_id=old.name)
    (child / "result.json").write_text(json.dumps(dict(status="succeeded")))
    lose(old)

    def attempt(_):
        try:
            return hub.continue_task(old.name, "继续", None, settings)["task_id"]
        except hub.HubError:
            return None

    with ThreadPoolExecutor(2) as pool:
        new, = filter(None, pool.map(attempt, range(2)))
    assert len(launches) == 1
    assert hub._handover_target(old) == new
    assert child.name in hub.owned_children(new, old.parent)
    meta = hub._safe_meta(old.parent / new)
    assert meta["kiro_session_id"] == "session-one" and child.name in meta["argv"][-1]
    (old.parent / new / "result.json").write_text('{"status":"succeeded"}')
    assert attempt(None) is None


@pytest.mark.parametrize("reason", ["child", "review", "cancel", "lost-child", "unknown"])
def test_reject_unsafe(settings, launches, reason):
    old = record(settings, 1)
    lose(old)
    if reason in ("child", "lost-child"):
        child = record(settings, 2, "worker", parent_id=old.name)
        if reason == "lost-child":
            lose(child, os.getpgrp())
    elif reason == "review":
        record(settings, 2, "review", review_of=old.name)
    elif reason == "cancel":
        (old / "cancel_requested").touch()
    else:
        (old / "runner-groups.json").unlink()
    with pytest.raises(hub.HubError):
        hub.continue_task(old.name, "继续", None, settings)
    assert not launches


def test_workspace_held_after_lost(settings, launches):
    old = record(settings, 1)
    lose(old, os.getpgrp())
    with pytest.raises(hub.HubError, match="进程组"):
        hub.delegate("kiro", "新需求", str(settings.allowed_roots[0]), None, settings, source="web")
    assert not launches


def test_lost_answer_requires_explicit_retry(settings, launches, monkeypatch):
    old = record(settings, 1)
    monkeypatch.setenv(hub.PARENT_ENV, old.name)
    live_decisions.exchange(settings, [dict(question="选项？", level="L2", action="user", evidence="e", reason="r")])
    lose(old)
    item, = intervention.inbox(settings)
    body = dict(main_id=old.name, revision=1, request_id="a", action="answer", answer="绿色")
    reply = intervention.respond(settings, item["decision_id"], body)
    assert reply["state"] == "failed" and not launches
    with pytest.raises(hub.HubError, match="重投"):
        hub.continue_task(old.name, "继续", None, settings)
    body.update(revision=reply["revision"], request_id="b", action="retry", answer="")
    sent = intervention.respond(settings, item["decision_id"], body)
    assert sent["state"] == "dispatched", sent
    assert len(launches) == 1
    assert intervention.respond(settings, item["decision_id"], body)["state"] == "dispatched"
    assert len(launches) == 1


def test_codex_session_requires_consistency(tmp_path):
    a, b = "00000000-0000-0000-0000-000000000001", "00000000-0000-0000-0000-000000000002"
    (tmp_path / "stdout.log").write_text(json.dumps(dict(type="thread.started", thread_id=a)) + "\n")
    assert takeover.session(tmp_path, {"worker": "codex"}) == a
    with pytest.raises(hub.HubError):
        takeover.session(tmp_path, {"worker": "codex", "session_id": b})


@pytest.mark.parametrize("modern", [False, True])
def test_missing_groups_only_legacy_allows_new_work(settings, launches, modern):
    old = record(settings, 1, **({"runner_guard_version": 1} if modern else {}))
    lose(old)
    (old / "runner-groups.json").unlink()
    with pytest.raises(hub.HubError):
        hub.continue_task(old.name, "继续", None, settings)
    if modern:
        with pytest.raises(hub.HubError):
            hub.delegate("kiro", "新任务", str(settings.allowed_roots[0]), None, settings, source="web")
    else:
        new = hub.delegate("kiro", "新任务", str(settings.allowed_roots[0]), None, settings, source="web")
        assert hub._safe_meta(old.parent / new["task_id"])["runner_guard_version"] == 1


@pytest.mark.parametrize("data", [b'{', b'[]', b'{}', b'\xff'])
def test_damaged_result_does_not_bypass_group_check(settings, launches, data):
    old = record(settings, 1)
    lose(old, os.getpgrp())
    (old / "result.json").write_bytes(data)
    with pytest.raises(hub.HubError, match="进程组"):
        hub.delegate("kiro", "新任务", str(settings.allowed_roots[0]), None, settings, source="web")
    assert not launches


def test_auto_delivery_rechecks_lost_inside_dispatch_lock(settings, launches, monkeypatch):
    old = record(settings, 1)
    monkeypatch.setenv(hub.PARENT_ENV, old.name)
    live_decisions.exchange(settings, [dict(question="选项？", level="L2", action="user", evidence="e", reason="r")])
    item, = intervention.inbox(settings)
    body = dict(main_id=old.name, revision=1, request_id="a", action="answer", answer="绿色")
    queued = intervention.respond(settings, item["decision_id"], body)
    lose(old)
    with pytest.raises(hub.HubError, match="手动重投"):
        hub.continue_task(old.name, "继续", None, settings, decision_batch=queued["batch"])
    assert not launches
