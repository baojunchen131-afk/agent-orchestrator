"""A1 兼容性验证。锁由独立解释器探测，避免同一进程的锁语义掩盖问题。"""
import json
import os
import stat
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_hub import checkpoints, config, hub, intervention, plan, policy_api, runner, scheduler
from agent_hub.infrastructure import locking, storage


ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("private,sync", [(True, False), (False, False), (True, True), (False, True)])
def test_atomic_modes_and_sync_order(tmp_path, monkeypatch, private, sync):
    target = tmp_path / "data"
    target.write_text("old")
    events = []
    replace = os.replace

    def publish(src, dst):
        assert Path(src).parent == tmp_path and Path(dst) == target
        assert target.read_text() == "old"
        assert Path(src).read_bytes() == b"new\x00"
        events.append("publish")
        replace(src, dst)

    monkeypatch.setattr(os, "replace", publish)
    monkeypatch.setattr(os, "fsync", lambda fd: events.append(("sync", os.fstat(fd).st_size)))
    old = os.umask(0o027)
    try:
        storage.atomic_write(target, b"new\x00", private=private, sync=sync)
    finally:
        os.umask(old)
    assert events == ([("sync", 4), "publish"] if sync else ["publish"])
    assert stat.S_IMODE(target.stat().st_mode) == (0o600 if private else 0o640)
    assert list(tmp_path.iterdir()) == [target]


@pytest.mark.parametrize("failure", ["fsync", "replace"])
def test_publish_error_keeps_old_file_and_other_writers(tmp_path, monkeypatch, failure):
    target = tmp_path / "config.json"
    target.write_text("old")
    foreign = tmp_path / ".config.json.other.tmp"
    foreign.write_text("other")

    def fail(*args):
        raise OSError("injected")

    monkeypatch.setattr(os, failure, fail)
    with pytest.raises(OSError, match="injected"):
        storage.atomic_write(target, "更新", private=True, sync=True)
    assert {p.name: p.read_text() for p in tmp_path.iterdir()} == {target.name: "old", foreign.name: "other"}


def test_same_target_writers_never_share_staging_file(tmp_path, monkeypatch):
    target = tmp_path / "config.json"
    target.write_text("before")
    contents = {str(n) + "文" * 65536 for n in range(5)}
    barrier = threading.Barrier(len(contents), timeout=10)
    replace = os.replace
    staged = []

    def publish(src, dst):
        staged.append(Path(src))
        assert target.read_text() == "before"
        barrier.wait()
        replace(src, dst)

    monkeypatch.setattr(os, "replace", publish)
    with ThreadPoolExecutor(len(contents)) as pool:
        list(pool.map(lambda value: config._atomic_write(target, value), contents))
    assert len(set(staged)) == len(contents)
    assert target.read_text() in contents
    assert list(tmp_path.iterdir()) == [target]


def test_legacy_publishers(tmp_path, monkeypatch):
    synced = []
    monkeypatch.setattr(os, "fsync", lambda fd: synced.append(os.fstat(fd).st_size))
    config._atomic_write(tmp_path / "config", "私有")
    checkpoints._write_json(tmp_path / "preview", {"key": "值"})
    runner.write_json(tmp_path / "result", {"key": "值"})
    assert not synced
    policy_api._atomic_write(tmp_path / "policy", b"abc")
    plan._atomic_write(tmp_path / "plan", "中文")
    assert synced == [3, 6]
    for name in ("policy", "preview", "config"):
        assert stat.S_IMODE((tmp_path / name).stat().st_mode) == 0o600
    assert json.loads((tmp_path / "preview").read_text()) == {"key": "值"}
    assert (tmp_path / "result").read_text() == json.dumps({"key": "值"}, ensure_ascii=False, indent=2)


def test_no_follow_and_missing_directory(tmp_path):
    destination = tmp_path / "existing"
    destination.write_text("unchanged")
    (tmp_path / ".previews").mkdir()
    (tmp_path / ".previews" / ".lock").symlink_to(destination)
    with pytest.raises(OSError), checkpoints._locked(tmp_path):
        pytest.fail("锁跟随了符号链接")
    (tmp_path / "config.tmp").symlink_to(destination)
    config._atomic_write(tmp_path / "config", "new")
    assert destination.read_text() == "unchanged"
    with pytest.raises(FileNotFoundError):
        storage.atomic_write(tmp_path / "missing" / "data", "value")


PROBE = """
import fcntl, sys
with open(sys.argv[1], 'r') as f:
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print('busy')
    else:
        print('free')
"""


def probe(path):
    return subprocess.check_output([sys.executable, "-c", PROBE, str(path)], timeout=10, text=True).strip()


def test_legacy_lock_paths_and_exception_release(tmp_path):
    settings = SimpleNamespace(home=tmp_path)
    (tmp_path / ".previews").mkdir()
    task = tmp_path / "task"
    task.mkdir()
    original = task.stat().st_mtime_ns
    for context, path in [
        (hub._lock(settings), tmp_path / "tasks/.lock"),
        (scheduler._locked(task), task / ".schedule.lock"),
        (policy_api._lock(settings, "budgets"), tmp_path / ".budgets.json.lock"),
        (intervention.locked(tmp_path / "decisions/id.json"), tmp_path / "decisions/id.lock"),
        (checkpoints._locked(tmp_path), tmp_path / ".previews/.lock"),
    ]:
        with pytest.raises(RuntimeError, match="release"), context:
            assert probe(path) == "busy"
            raise RuntimeError("release")
        assert probe(path) == "free"
    assert stat.S_IMODE((tmp_path / ".previews/.lock").stat().st_mode) == 0o600
    os.utime(task, ns=(original, original))
    with plan._locked(task / "plan"):
        assert probe(task / "plan/.lock") == "busy"
    assert task.stat().st_mtime_ns == original


def test_process_exit_before_replace_preserves_target_and_releases_lock(tmp_path):
    target = tmp_path / "data"
    target.write_text("old")
    script = """
import os, sys
from pathlib import Path
from agent_hub.infrastructure import locking, storage
root = Path(sys.argv[1])
def interrupt(src, dst):
    os._exit(37)
with locking.exclusive_lock(root / '.lock'):
    os.replace = interrupt
    storage.atomic_write(root / 'data', 'partial', private=True)
"""
    child = subprocess.run([sys.executable, "-c", script, str(tmp_path)], cwd=ROOT, timeout=10)
    assert child.returncode == 37 and target.read_text() == "old"
    assert probe(tmp_path / ".lock") == "free"
    with locking.exclusive_lock(tmp_path / ".lock"):
        storage.atomic_write(target, "recovered", private=True)
    assert target.read_text() == "recovered"


def test_concurrent_processes_serialize_read_modify_write(tmp_path):
    counter = tmp_path / "counter"
    counter.write_text("0")
    script = """
from pathlib import Path
import sys, time
from agent_hub.infrastructure import locking, storage
root = Path(sys.argv[1])
for _ in range(12):
    with locking.exclusive_lock(root / '.lock'):
        current = int((root / 'counter').read_text())
        time.sleep(.002)
        storage.atomic_write(root / 'counter', str(current + 1))
"""
    processes = []
    try:
        for _ in range(4):
            processes.append(subprocess.Popen([sys.executable, "-c", script, str(tmp_path)], cwd=ROOT))
        for process in processes:
            assert process.wait(timeout=15) == 0
    finally:
        for process in processes:
            if process.poll() is None:
                process.kill()
                process.wait()
    assert counter.read_text() == "48"
    assert sorted(p.name for p in tmp_path.iterdir()) == [".lock", "counter"]


def test_failed_text_encoding_leaves_no_artifact(tmp_path):
    path = tmp_path / "previous"
    path.write_text("stable")
    with pytest.raises(UnicodeEncodeError):
        storage.atomic_write(path, chr(0xD800))
    assert path.read_text() == "stable"
    assert list(tmp_path.iterdir()) == [path]


def test_staging_collision_preserves_other_writer(tmp_path, monkeypatch):
    target = tmp_path / "target"
    target.write_text("old")
    original = os.open
    staged = []

    def collide(path, flags, mode):
        other = Path(path)
        other.write_text("another writer")
        staged.append(other)
        return original(path, flags, mode)

    monkeypatch.setattr(storage.os, "open", collide)
    with pytest.raises(FileExistsError):
        storage.atomic_write(target, "new")
    assert staged[0].read_text() == "another writer"
    assert target.read_text() == "old"


def test_private_mode_under_restrictive_umask(tmp_path):
    target = tmp_path / "private"
    mask = os.umask(0o777)
    try:
        storage.atomic_write(target, "value", private=True)
    finally:
        os.umask(mask)
    assert stat.S_IMODE(target.stat().st_mode) == 0o600


def test_web_token_stays_private_on_creation_and_rotation(tmp_path, monkeypatch):
    from agent_hub import web

    path = tmp_path / "web-token"
    monkeypatch.setattr(web, "token_file", lambda: path)
    mask = os.umask(0)
    try:
        for rotate in (False, True):
            token = web.load_or_create_token(rotate=rotate)
            assert path.read_text() == token + "\n"
            assert stat.S_IMODE(path.stat().st_mode) == 0o600
    finally:
        os.umask(mask)
