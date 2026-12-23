"""KB-021：组长先退出、组员延迟退出时，stop_group 必须等整个进程组结束。"""
import os
import subprocess
import sys
import time

import pytest

from agent_hub import runner
from agent_hub.execution import supervisor

# 组长收到 SIGTERM 立即退出；组员收到 SIGTERM 后再拖 1 秒才退出。
LEADER = r"""
import signal, subprocess, sys, time
member = subprocess.Popen([sys.executable, "-c", '''
import signal, sys, time
signal.signal(signal.SIGTERM, lambda *a: (time.sleep(1), sys.exit(0)))
print("ready", flush=True)
while True:
    time.sleep(0.05)
'''], stdout=subprocess.PIPE)
member.stdout.readline()
print("ready", flush=True)
signal.signal(signal.SIGTERM, lambda *a: sys.exit(0))
while True:
    time.sleep(0.05)
"""

STUBBORN = r"""
import signal, subprocess, sys, time
member = subprocess.Popen([sys.executable, "-c", '''
import signal, time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
print("ready", flush=True)
while True:
    time.sleep(0.05)
'''], stdout=subprocess.PIPE)
member.stdout.readline()
print("ready", flush=True)
signal.signal(signal.SIGTERM, lambda *a: sys.exit(0))
while True:
    time.sleep(0.05)
"""


def _group_alive(pgid):
    try:
        os.killpg(pgid, 0)
        return True
    except ProcessLookupError:
        return False


def _start(code):
    proc = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, start_new_session=True)
    assert proc.stdout.readline().strip() == b"ready"
    return proc


@pytest.mark.parametrize("code", [LEADER, STUBBORN], ids=["slow-member", "ignores-term"])
def test_stop_group_waits_for_members(code, monkeypatch):
    monkeypatch.setattr(supervisor, "KILL_GRACE_S", 3)
    proc = _start(code)
    started = time.monotonic()
    try:
        runner.stop_group(proc)
        assert not _group_alive(proc.pid), "stop_group 返回时进程组仍有成员"
        assert time.monotonic() - started < 3 + 5 + 1
    finally:
        try:
            os.killpg(proc.pid, 9)
        except ProcessLookupError:
            pass


def test_stop_group_returns_quickly_when_group_exits(monkeypatch):
    monkeypatch.setattr(supervisor, "KILL_GRACE_S", 3)
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True)
    started = time.monotonic()
    runner.stop_group(proc)
    assert not _group_alive(proc.pid) and time.monotonic() - started < 2


def test_stop_group_tolerates_eperm(monkeypatch):
    """KB-022：macOS 对只剩僵尸进程的组发信号返回 EPERM，不能抛出到取消信号处理器之外。"""
    monkeypatch.setattr(supervisor, "KILL_GRACE_S", 3)
    real = os.killpg

    def killpg(pgid, sig):
        real(pgid, sig)
        if sig != 0:
            raise PermissionError(1, "Operation not permitted")
    monkeypatch.setattr(runner.os, "killpg", killpg)
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True)
    runner.stop_group(proc)
    assert proc.returncode is not None and not _group_alive(proc.pid)
