"""显式依赖派发校验：按逻辑子任务当前执行和传递前置判断。"""
import json
import sys
import time
from pathlib import Path

import pytest

from agent_hub import dependencies, hub
from agent_hub.config import Settings

FAKE = str(Path(__file__).with_name("fake_worker.py"))
OK = {"status": "succeeded"}
FAIL = {"status": "failed"}


@pytest.fixture
def s(tmp_path, monkeypatch):
    work = tmp_path / "work"
    work.mkdir()
    settings = Settings(home=tmp_path / "home", allowed_roots=(work.resolve(),),
                        dsh_cmd=[sys.executable, FAKE], wb_cmd=[sys.executable, FAKE], max_running=4)
    return settings


def cwd(s):
    return str(s.allowed_roots[0])


def record(s, number, worker="dsh", result=None, **extra):
    directory = hub.tasks_dir(s) / f"20261218-101010-{worker}-{number:06d}"
    directory.mkdir()
    meta = dict(id=directory.name, worker=worker, created_at=time.time() + number * 1e-3, cwd=cwd(s),
                prompt="sample", timeout_s=10, argv=[sys.executable, "-c", "pass"], **extra)
    (directory / "meta.json").write_text(json.dumps(meta))
    if result:
        (directory / "result.json").write_text(json.dumps(result))
    return directory.name


def lead(s, monkeypatch, number=1, **extra):
    owner = record(s, number, "kiro", **extra)
    monkeypatch.setenv(hub.PARENT_ENV, owner)
    return owner


def new(s, depends_on):
    return hub.delegate("dsh", "ok", cwd(s), None, s, depends_on=depends_on)


def test_history_success_not_enough_when_current_failed(s, monkeypatch):
    owner = lead(s, monkeypatch)
    a = record(s, 2, parent_id=owner, result=OK)
    failed = record(s, 3, parent_id=owner, retry_of=a, unit_id=a, result=FAIL)
    with pytest.raises(hub.HubError, match="尚未成功"):
        new(s, [a])
    record(s, 4, parent_id=owner, retry_of=failed, unit_id=a, result=OK)
    assert new(s, [a])["task_id"]


def test_transitive_prerequisite_blocks_and_independent_runs(s, monkeypatch):
    owner = lead(s, monkeypatch)
    a = record(s, 2, parent_id=owner, result=FAIL)
    b = record(s, 3, parent_id=owner, depends_on=[a], result=OK)
    with pytest.raises(hub.HubError, match=a):
        new(s, [b])
    assert hub.delegate("dsh", "ok", cwd(s), None, s)["task_id"]  # 无关任务不受影响
    record(s, 4, parent_id=owner, retry_of=a, unit_id=a, result=OK)
    assert new(s, [b])["task_id"]


def test_running_prerequisite_blocks(s, monkeypatch):
    owner = lead(s, monkeypatch)
    a = record(s, 2, parent_id=owner, result=OK)
    record(s, 3, parent_id=owner, retry_of=a, unit_id=a, result={"status": "running"})
    with pytest.raises(hub.HubError, match="尚未成功"):
        new(s, [a])


def test_live_decision_and_denied_block_only_dependents(s, monkeypatch):
    owner = lead(s, monkeypatch)
    a = record(s, 2, parent_id=owner, result=OK)
    c = record(s, 3, parent_id=owner, result=OK)
    live = hub.task_path(owner, s) / "live-decisions.json"
    live.write_text(json.dumps([{"question": "选？", "unit_ids": [a]}]))
    with pytest.raises(hub.HubError, match="待确认"):
        new(s, [a])
    assert new(s, [c])["task_id"]
    assert hub.delegate("dsh", "ok", cwd(s), None, s)["task_id"]
    live.unlink()
    path = s.home / "decisions" / (owner + ".json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"items": {}, "requests": {}, "events": [], "denied_units": {owner: [a]}}))
    with pytest.raises(hub.HubError, match="拒绝"):
        new(s, [a])
    assert new(s, [c])["task_id"]


def test_needs_human_prerequisite_blocks(s, monkeypatch):
    owner = lead(s, monkeypatch)
    a = record(s, 2, parent_id=owner, result=dict(OK, needs_human=True))
    with pytest.raises(hub.HubError, match="尚未成功"):
        new(s, [a])


def test_recovery_scope_blocks_transitive_until_recovered(s, monkeypatch):
    old = record(s, 1, "kiro", result=OK)
    a = record(s, 2, parent_id=old, result=OK)
    b = record(s, 3, parent_id=old, depends_on=[a], result=OK)
    spec = dict(retry_of=a, optional=False, isolate=False, depends_on=[])
    owner = lead(s, monkeypatch, 4, main_id=old, continue_of=old, recovery={a: spec})
    with pytest.raises(hub.HubError, match="尚未恢复"):
        dependencies.check(s, owner, hub._safe_meta(hub.task_path(owner, s)), [b])
    record(s, 5, parent_id=owner, retry_of=a, unit_id=a, result=OK)
    dependencies.check(s, owner, hub._safe_meta(hub.task_path(owner, s)), [b])


def test_plain_retry_inherits_and_checks_dependencies(s, monkeypatch):
    owner = lead(s, monkeypatch)
    a = record(s, 2, parent_id=owner, result=FAIL)
    b = record(s, 3, parent_id=owner, depends_on=[a], result=FAIL)
    with pytest.raises(hub.HubError, match="尚未成功"):
        hub.delegate("dsh", "ok", cwd(s), None, s, retry_of=b)
    record(s, 4, parent_id=owner, retry_of=a, unit_id=a, result=OK)
    task = hub.delegate("dsh", "ok", cwd(s), None, s, retry_of=b)
    assert hub._safe_meta(hub.task_path(task["task_id"], s))["depends_on"] == [a]


def test_cycle_and_missing_rejected(s, monkeypatch):
    owner = lead(s, monkeypatch)
    a = "20261218-101010-dsh-000002"
    b = record(s, 3, parent_id=owner, depends_on=[a], result=OK)
    record(s, 2, parent_id=owner, depends_on=[b], result=FAIL)
    with pytest.raises(hub.HubError, match="成环"):
        hub.delegate("dsh", "ok", cwd(s), None, s, retry_of=a)
    lost = record(s, 5, parent_id=owner, depends_on=["20261218-101010-dsh-999999"], result=FAIL)
    with pytest.raises(hub.HubError, match="不存在"):
        hub.delegate("dsh", "ok", cwd(s), None, s, retry_of=lost)


def test_cycle_inside_prerequisite_ancestors_rejected(s, monkeypatch):
    owner = lead(s, monkeypatch)
    a = "20261218-101010-dsh-000002"
    b = record(s, 3, parent_id=owner, depends_on=[a], result=OK)
    record(s, 2, parent_id=owner, depends_on=[b], result=OK)
    with pytest.raises(hub.HubError, match="成环"):
        new(s, [b])
    with pytest.raises(hub.HubError, match="成环"):
        new(s, [a, b])


def test_self_cycle_in_ancestor_rejected(s, monkeypatch):
    owner = lead(s, monkeypatch)
    a = "20261218-101010-dsh-000002"
    record(s, 2, parent_id=owner, depends_on=[a], result=OK)
    with pytest.raises(hub.HubError, match="成环"):
        new(s, [a])


def test_diamond_shared_ancestor_allowed(s, monkeypatch):
    owner = lead(s, monkeypatch)
    a = record(s, 2, parent_id=owner, result=OK)
    b = record(s, 3, parent_id=owner, depends_on=[a], result=OK)
    c = record(s, 4, parent_id=owner, depends_on=[a], result=OK)
    d = record(s, 5, parent_id=owner, depends_on=[b, c], result=OK)
    assert new(s, [d])["task_id"]
    assert new(s, [b, c, a])["task_id"]


def test_diamond_shared_ancestor_still_checked(s, monkeypatch):
    owner = lead(s, monkeypatch)
    a = record(s, 2, parent_id=owner, result=FAIL)
    b = record(s, 3, parent_id=owner, depends_on=[a], result=OK)
    c = record(s, 4, parent_id=owner, depends_on=[a], result=OK)
    with pytest.raises(hub.HubError, match=a):
        new(s, [b, c])


@pytest.mark.parametrize("broken", [[123], ["x", None], "abc", {"a": 1}])
def test_broken_ancestor_dependencies_rejected(s, monkeypatch, broken):
    owner = lead(s, monkeypatch)
    a = record(s, 2, parent_id=owner, result=OK)
    b = record(s, 3, parent_id=owner, depends_on=broken, result=OK)
    with pytest.raises(hub.HubError, match="损坏"):
        new(s, [b])
    assert new(s, [a])["task_id"]
