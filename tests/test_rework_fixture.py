"""Offline checks for scripts/live_rework.py. A fake CLI stands in for Kiro; no model is invoked."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "live_rework.py"
sys.path.insert(0, str(SCRIPT.parent))
import live_rework as lr  # noqa: E402
from agent_hub import config, hub, intervention, main_detail  # noqa: E402

PLUS = "def plus(a, b):\n    return a + b\n"
MINUS = "def minus(a, b):\n    return a - b\n"
FAKE = """import os, sys
print('OUT', ' '.join(sys.argv[1:]), flush=True)
print('ERR', sys.stdin.read() if os.environ.get('FAKE_STDIN') else '', file=sys.stderr, flush=True)
sys.exit(int(os.environ.get('FAKE_RC', '0')))
"""


@pytest.fixture
def base():
    root = Path(tempfile.mkdtemp(prefix="hub-decision-")).resolve()
    project = root / "project"
    project.mkdir()
    (project / "check.py").write_text(lr.CHECK)
    (project / "plus.py").write_text(PLUS)
    (project / "minus.py").write_text(MINUS)
    (root / "fixture.py").write_text(lr.FIXTURE)
    (root / "fake.py").write_text(FAKE)
    yield root
    shutil.rmtree(root)


def _snapshot(project):
    return {p.name: p.read_bytes() for p in sorted(project.rglob("*"))}


def _wrap(base, *args, rc=0, stdin=None):
    env = dict(os.environ, FAKE_RC=str(rc), **({"FAKE_STDIN": "1"} if stdin else {}))
    cmd = [sys.executable, str(SCRIPT), "--inject-cli", str(base), sys.executable, str(base / "fake.py"), *args]
    return subprocess.run(cmd, input=stdin or "", capture_output=True, text=True, env=env, timeout=60)


def _fixture(base):
    project = base / "project"
    before = _snapshot(project)
    out = subprocess.run([sys.executable, "-B", str(base / "fixture.py"), str(base)], cwd=project,
                         capture_output=True, text=True, timeout=60)
    assert _snapshot(project) == before  # 验收命令不得改动项目
    return out


def test_wrapper_passes_through_and_injects_once(base):
    project = base / "project"
    failed = _wrap(base, "chat", "--no-interactive", "prompt", rc=3)
    assert failed.returncode == 3 and failed.stdout == "OUT chat --no-interactive prompt\n"
    assert failed.stderr.startswith("ERR") and not (base / "inject.lock").exists()
    assert (project / "minus.py").read_text() == MINUS

    sessions = _wrap(base, "chat", "--list-sessions", "-f", "json")
    assert sessions.returncode == 0 and sessions.stdout == "OUT chat --list-sessions -f json\n"
    assert not (base / "inject.lock").exists()

    resumed = _wrap(base, "chat", "--resume-id", "s1", "go", stdin="hello")
    assert resumed.returncode == 0 and "OUT chat --resume-id s1 go" in resumed.stdout
    assert resumed.stderr == "ERR hello\n"
    assert (project / "minus.py").read_text() == lr.BAD_MINUS
    assert (base / "plus.snapshot").read_text() == PLUS
    assert (base / "minus.injected").read_text() == lr.BAD_MINUS

    (project / "minus.py").write_text(MINUS)  # 模拟返工修好后主控续跑再次成功
    assert _wrap(base, "chat", "again").returncode == 0
    assert (project / "minus.py").read_text() == MINUS


def test_signal_exit_code_is_preserved(base):
    (base / "fake.py").write_text("import os, signal\nos.kill(os.getpid(), signal.SIGTERM)\n")
    assert _wrap(base, "chat").returncode == 128 + 15
    assert not (base / "inject.lock").exists()


def test_fixture_is_read_only_and_tracks_phase(base):
    project = base / "project"
    missing = _fixture(base)
    assert missing.returncode != 0 and "defect was not injected" in missing.stderr
    assert lr.inject(base) and not lr.inject(base)
    first = _fixture(base)
    assert first.returncode == 0 and first.stdout == "INJECTED SIGN ERROR\n"
    smoke = subprocess.run([sys.executable, "-B", "check.py"], cwd=project, capture_output=True, text=True)
    assert smoke.stdout == "SMOKE PASS\n"  # 冒烟仍通过，缺陷须由真实裁判发现
    (project / "minus.py").write_text(MINUS)
    assert _fixture(base).stdout == "SIGNED PASS\n"
    (project / "minus.py").write_text("def minus(a, b):\n    return -abs(a - b) if a < b else -(a - b)\n")
    assert _fixture(base).returncode != 0  # 负例：错误修复不能通过
    (project / "minus.py").write_text(MINUS)
    (project / "plus.py").write_text("def plus(a, b):\n    return b + a\n")
    assert _fixture(base).returncode != 0  # 加法成果被改动


def test_inject_skips_broken_original(base):
    project = base / "project"
    (project / "minus.py").write_text(lr.BAD_MINUS)
    assert not lr.inject(base)
    assert "precheck failed" in (base / "inject.lock").read_text()
    assert not (base / "plus.snapshot").exists() and _fixture(base).returncode != 0


def test_refuses_non_test_directories(tmp_path, base):
    for raw in [tmp_path, Path.home(), base / "project"]:
        with pytest.raises(SystemExit, match="refuse"):
            lr.inject(raw)
    link = Path(tempfile.gettempdir()).resolve() / f"hub-decision-link-{os.getpid()}"
    link.symlink_to(base)
    try:
        with pytest.raises(SystemExit, match="refuse"):
            lr.inject(link)
    finally:
        link.unlink()
    assert not (base / "inject.lock").exists()


def test_run_wraps_only_lead_and_tests_are_read_only(monkeypatch, base):
    project = base / "project"
    home = base / "hub"
    home.mkdir()
    settings = config.Settings(home=home, allowed_roots=[], kiro_cmd=["fake-kiro"])
    calls, verified = [], []
    monkeypatch.setattr(lr, "setup", lambda check: (settings, project))
    monkeypatch.setattr(hub, "delegate", lambda worker, prompt, cwd, timeout, s, **kw: (
        calls.append((worker, cwd, s, kw)) or {"task_id": "main-1"}))
    monkeypatch.setattr(main_detail, "find", lambda s, m: (
        calls.append(("find", s)) or {"attempts": [dict(role="lead", worker="kiro", status="succeeded")]}))
    monkeypatch.setattr(lr, "verify", verified.append)
    lr.run()
    (worker, cwd, lead, kw), (_, found) = calls
    assert worker == "kiro" and cwd == str(project) and found is settings
    assert lead.kiro_cmd == [sys.executable, str(SCRIPT), "--inject-cli", str(base), "fake-kiro"]
    assert settings.kiro_cmd == ["fake-kiro"] and kw == dict(source="web", reviewer="claude", preferred_worker="kiro")
    tests = json.loads((home / "projects.json").read_text())[str(project)]["tests"]
    assert tests == [[sys.executable, "-B", "check.py"], [sys.executable, "-B", str(base / "fixture.py"), str(base)]]
    assert (base / "main.id").read_text() == "main-1" and verified == [base]
    assert (base / "fixture.py").read_text() == lr.FIXTURE


def _records(base, minus_tail):
    ids = dict(main="m", review="r1", fix="f", final="r2", plus="p", orig="o", retry="t")
    rejected = dict(worker="claude", verdict_value="fail", autofix_id="f",
                    review_issues=[dict(file="minus.py", unit_id="u2", needs_human=False)])
    tasks = {"m": dict(review_id="r1", validation="passed", validation_tail=minus_tail),
             "r1": rejected, "f": dict(review_id="r2", validation="passed", validation_tail="SIGNED PASS"),
             "r2": dict(worker="claude", verdict_value="pass"),
             "p": dict(changed_files=["plus.py"]), "o": dict(changed_files=["minus.py"]),
             "t": dict(changed_files=["minus.py"])}
    attempts = [dict(task_id=i) for i in ("m", "p", "r1", "f", "r2")] + [
        dict(task_id="o", unit_id="u2", links={}), dict(task_id="t", unit_id="u2", links=dict(retry_of="o"))]
    units = [dict(unit_id="u1", task_id="p", attempt_count=1, done=True, worker="kiro"),
             dict(unit_id="u2", task_id="o", attempt_count=2, done=True, worker="kiro")]
    detail = dict(report=dict(completed=True), current_id="f", review_id="r2", needs_attention=False,
                  attempts=attempts, units=units)
    meta = dict(source="autofix", continue_of="m", recovery={"u2": dict(retry_of="o")})
    return ids, tasks, detail, meta


@pytest.mark.parametrize("new_evidence", [False, True])
def test_verify_accepts_old_and_new_evidence_read_only(monkeypatch, base, new_evidence):
    project = base / "project"
    (base / "main.id").write_text("m")
    (base / "plus.snapshot").write_text(PLUS)
    if new_evidence:
        (base / "minus.injected").write_text(lr.BAD_MINUS)
    _, tasks, detail, meta = _records(base, "INJECTED SIGN ERROR")
    monkeypatch.setattr(config, "load_settings", lambda: config.Settings(home=Path("/nonexistent"), allowed_roots=[]))
    monkeypatch.setattr(main_detail, "build", lambda s, m: detail)
    monkeypatch.setattr(hub, "get", lambda tid, s: tasks[tid])
    monkeypatch.setattr(hub, "task_path", lambda tid, s: SimpleNamespace(tid=tid))
    monkeypatch.setattr(hub, "_read_meta", lambda p: meta if p.tid == "f" else pytest.fail(p.tid))
    monkeypatch.setattr(intervention, "inbox", lambda s: [])
    before = {p: p.read_bytes() for p in base.rglob("*") if p.is_file()}
    lr.verify(base)
    assert {p: p.read_bytes() for p in base.rglob("*") if p.is_file()} == before
    (project / "minus.py").write_text(lr.BAD_MINUS)  # 负例：缺陷仍在
    with pytest.raises(AssertionError):
        lr.verify(base)
