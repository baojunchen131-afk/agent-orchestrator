"""B3：进程监管的独立入口。启动前取消、无法启动、正常结束、超时、取消信号都有可核查结果。"""
import json
import os
import signal
import sys
import threading
import time
from pathlib import Path

import pytest

from agent_hub import runner
from agent_hub.execution import supervisor


def _task(tmp_path, argv, **extra):
    folder = tmp_path / "tasks" / "20261223-120000-dsh-aaaaaa"
    folder.mkdir(parents=True)
    meta = {"id": folder.name, "worker": "dsh", "argv": argv, "cwd": str(tmp_path), "timeout_s": 30, "prompt": "x",
            **extra}
    (folder / "meta.json").write_text(json.dumps(meta))
    return folder, meta


def _result(folder):
    return json.loads((folder / "result.json").read_text())


@pytest.fixture(autouse=True)
def keep_signal():
    old = signal.getsignal(signal.SIGTERM)
    yield
    signal.signal(signal.SIGTERM, old)


def test_cancel_before_start_writes_result(tmp_path):
    folder, meta = _task(tmp_path, [sys.executable, "-c", "pass"])
    (folder / "cancel_requested").touch()
    assert supervisor.supervise(supervisor.Supervisor(folder), folder, meta, False) == 0
    assert _result(folder)["status"] == "cancelled" and (folder / "runner.pid").read_text() == str(os.getpid())


def test_launch_failure_records_permission(tmp_path):
    exe = tmp_path / "no-exec"
    exe.write_text("#!/bin/sh\n")
    folder, meta = _task(tmp_path, [str(exe)])
    assert supervisor.supervise(supervisor.Supervisor(folder), folder, meta, False) == 1
    result = _result(folder)
    assert result["status"] == "failed" and result["launch_permission_denied"] is True


def test_normal_exit_returns_outcome(tmp_path):
    folder, meta = _task(tmp_path, [sys.executable, "-c", "print('hi')"])
    outcome = supervisor.supervise(supervisor.Supervisor(folder), folder, meta, False)
    assert (outcome.exit_code, outcome.timed_out, outcome.resumes, outcome.recovery_error) == (0, False, [], None)
    assert (folder / "stdout.log").read_text().strip() == "hi" and not (folder / "result.json").exists()


def test_timeout_stops_group(tmp_path, monkeypatch):
    monkeypatch.setattr(supervisor, "KILL_GRACE_S", 2)
    folder, meta = _task(tmp_path, [sys.executable, "-c", "import time; time.sleep(30)"], timeout_s=1)
    sup = supervisor.Supervisor(folder)
    outcome = supervisor.supervise(sup, folder, meta, False)
    assert outcome.timed_out and sup.proc.poll() is not None


def test_cancel_signal_stops_current_process(tmp_path):
    folder, meta = _task(tmp_path, [sys.executable, "-c", "import time; time.sleep(30)"])
    sup = supervisor.Supervisor(folder)
    threading.Timer(0.5, lambda: os.kill(os.getpid(), signal.SIGTERM)).start()
    started = time.monotonic()
    outcome = supervisor.supervise(sup, folder, meta, False)
    assert sup.cancelled and outcome.exit_code is not None and time.monotonic() - started < 20


def test_start_after_cancel_stops_immediately(tmp_path):
    folder, _ = _task(tmp_path, [sys.executable, "-c", "pass"])
    sup = supervisor.Supervisor(folder)
    sup.cancelled = True
    proc = sup.start([sys.executable, "-c", "import time; time.sleep(30)"], cwd=str(tmp_path))
    assert proc.poll() is not None and sup.proc is proc


def test_runner_keeps_compatible_names():
    for name in ("stop_group", "_wait", "_find_kiro_session", "revert_handover", "write_json", "KILL_GRACE_S",
                 "MAX_RESUMES", "MIN_RESUME_LEFT_S"):
        assert getattr(runner, name) is getattr(supervisor, name), name


def test_execution_does_not_import_entrypoints():
    import ast
    root = Path(supervisor.__file__).parent
    for path in root.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = []
            if isinstance(node, ast.ImportFrom):
                names = (node.module or "").split(".") + [a.name for a in node.names]
            elif isinstance(node, ast.Import):
                names = [p for a in node.names for p in a.name.split(".")]
            assert not {"hub", "runner", "server", "web"} & set(names), (path.name, ast.dump(node))
