"""真实 Runner 异常退出后，只有原写入进程组释放才允许接管。"""
import json
from pathlib import Path
import signal
import subprocess
import sys
import time

import pytest

from agent_hub import hub, runner_guard
from agent_hub.config import Settings


def _wait_until(check):
    end = time.monotonic() + 8
    while time.monotonic() < end:
        if check():
            return
        time.sleep(.05)
    pytest.fail(f"等待超时 {check.__name__}")


def test_crashed_runner_requires_writer_exit_before_kiro_takeover(tmp_path, monkeypatch):
    work, ws, home = tmp_path / "work", tmp_path / "ws", tmp_path / "home"
    work.mkdir()
    (ws / ".kiro/agents").mkdir(parents=True)
    (ws / ".kiro/agents/orchestrator.json").write_text("{}")
    settings = Settings(home=home, allowed_roots=(work.resolve(),), kiro_workspace=ws,
                        kiro_cmd=[sys.executable, str(Path(__file__).with_name("fake_kiro.py"))],
                        kiro_sandbox=False, review_mode="off")
    monkeypatch.setenv("FAKE_HUB_HOME", str(home))
    monkeypatch.setenv("FAKE_HUB_WORK", str(work))
    monkeypatch.setenv("AGENT_HUB_HOME", str(home))
    monkeypatch.setenv("AGENT_HUB_REVIEW_MODE", "off")
    runners = []
    popen = subprocess.Popen

    def launch(args, *a, **kw):
        proc = popen(args, *a, **kw)
        if (args[:3] == [sys.executable, "-m", "agent_hub.runner"]
                and Path(args[3]).parent == home / "tasks"):
            runners.append(proc)
        return proc

    monkeypatch.setattr(subprocess, "Popen", launch)
    release = work / "finish-decision"
    try:
        owner = hub.delegate("kiro", "WAITDECISION", str(work), 30, settings, source="web")["task_id"]
        directory = home / "tasks" / owner
        runner, = runners
        _wait_until(lambda: (home / "fake_kiro_sessions.json").exists())

        def registered():
            path = directory / runner_guard.FILE
            if not path.exists():
                return False
            data = json.loads(path.read_text())
            return data["groups"] and not data["launching"]

        _wait_until(registered)
        # 只使用本测试创建并持有的 Popen，绝不从任务文件读取 PID 发送信号。
        assert runner.poll() is None
        runner.kill()
        assert runner.wait(timeout=5) == -signal.SIGKILL
        assert hub.get(owner, settings)["status"] == "lost"
        with pytest.raises(hub.HubError, match="进程组.*仍在运行"):
            hub.continue_task(owner, "继续", None, settings)
        with pytest.raises(hub.HubError, match="进程组.*仍在运行"):
            hub.delegate("kiro", "另一个同目录任务", str(work), 30, settings, source="web")
        assert len(runners) == 1

        def writers_released():
            try:
                runner_guard.ensure_released(directory)
            except hub.HubError:
                return False
            return True

        assert not writers_released()
        release.touch()
        _wait_until(writers_released)
        resumed = hub.continue_task(owner, "继续", None, settings)["task_id"]
        assert runners[-1].wait(timeout=10) == 0
        info = hub.get(resumed, settings)
        assert info["status"] == "succeeded" and info["main_id"] == owner
        assert "resumed sess-1 " in (home / "tasks" / resumed / "stdout.log").read_text()
        with pytest.raises(hub.HubError):
            hub.continue_task(owner, "重复接管", None, settings)
        assert len(runners) == 2
    finally:
        release.touch()
        for proc in runners:
            proc.wait(timeout=12)
