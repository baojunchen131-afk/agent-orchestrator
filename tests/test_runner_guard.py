import json
import os
import subprocess
import sys

import pytest

from agent_hub import hub, runner, runner_guard as guard


@pytest.mark.parametrize("data", [None, "{", "null", "{}", "[]", '{"groups":[123]}',
                                  '{"launching":false,"groups":[]}', '{"launching":false,"groups":[true]}',
                                  '{"launching":false,"groups":[0]}', '{"launching":false,"groups":[-1]}',
                                  '{"launching":false,"groups":[999999999999999999999]}'])
def test_missing_or_corrupt_groups_block_takeover(tmp_path, data):
    if data is not None:
        (tmp_path / guard.FILE).write_text(data)
    with pytest.raises(hub.HubError):
        guard.ensure_released(tmp_path)


def test_launch_window_fails_closed(tmp_path, monkeypatch):
    groups = guard.RunnerGroups(tmp_path)
    first = groups.start([sys.executable, "-c", "pass"])
    assert first.wait(timeout=5) == 0
    guard.ensure_released(tmp_path)

    def interrupted(*args, **kwargs):
        assert json.loads((tmp_path / guard.FILE).read_text()) == dict(launching=True, groups=[first.pid])
        raise OSError("interrupted")

    monkeypatch.setattr(subprocess, "Popen", interrupted)
    with pytest.raises(OSError, match="interrupted"):
        groups.start(["unused"])
    with pytest.raises(hub.HubError, match="启动状态"):
        guard.ensure_released(tmp_path)


def test_history_detects_surviving_descendant(tmp_path):
    groups = guard.RunnerGroups(tmp_path)
    first = groups.start([sys.executable, "-c", "import subprocess; subprocess.Popen(['sleep', '2'])"])
    assert first.wait(timeout=5) == 0
    second = groups.start([sys.executable, "-c", "pass"])
    assert second.wait(timeout=5) == 0
    assert json.loads((tmp_path / guard.FILE).read_text()) == dict(launching=False, groups=[first.pid, second.pid])
    with pytest.raises(hub.HubError, match=str(first.pid)):
        guard.ensure_released(tmp_path)
    os.killpg(first.pid, 0)  # 安全检查不应杀死遗留进程


def test_no_access_blocks_takeover(tmp_path, monkeypatch):
    (tmp_path / guard.FILE).write_text(json.dumps(dict(launching=False, groups=[12345])))

    def denied(group, sig):
        assert group == 12345 and sig == 0
        raise PermissionError

    monkeypatch.setattr(os, "killpg", denied)
    with pytest.raises(hub.HubError, match="无法确认"):
        guard.ensure_released(tmp_path)


def test_strict_kiro_session_requires_unique_task_tag(monkeypatch):
    meta = dict(id="current", agent_root="old", argv=["kiro-cli", "chat"], cwd="/project", prompt="example")
    sessions = [dict(title="目标项目目录：/project example", sessionId="fallback"),
                dict(title="【agent-hub 任务 old2】", sessionId="prefix")]
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: subprocess.CompletedProcess(
        args, 0, stdout=json.dumps([dict(sessions=sessions)])))
    assert runner._find_kiro_session(meta, strict=True) is None
    sessions.append(dict(title="【agent-hub 任务 old】 example", sessionId="exact"))
    assert runner._find_kiro_session(meta, strict=True) == "exact"
    sessions.append(dict(title="【agent-hub 任务 old】 other", sessionId="duplicate"))
    assert runner._find_kiro_session(meta, strict=True) is None
