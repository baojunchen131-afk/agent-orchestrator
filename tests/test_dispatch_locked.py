"""B2：派发锁内步骤在并发下的约束。并发名额不超、同一调度键只派一次、步骤顺序与依赖注入。"""
import json
import sys
import threading
from pathlib import Path
from unittest.mock import Mock

import pytest

from agent_hub import hub
from agent_hub.config import Settings
from agent_hub.orchestration import launch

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
    real = hub.subprocess.Popen

    def popen(argv, *a, **kw):
        if list(argv[1:3]) == ["-m", "agent_hub.runner"]:
            (Path(argv[-1]) / "runner.pid").write_text(str(__import__("os").getpid()))  # 视为存活的 Runner
            return Mock()
        return real(argv, *a, **kw)
    monkeypatch.setattr(hub.subprocess, "Popen", popen)
    return Settings(home=tmp_path / "home", allowed_roots=(work,), kiro_workspace=ws,
                    kiro_cmd=[sys.executable, str(TESTS / "fake_kiro.py")], dsh_cmd=[sys.executable, FAKE],
                    wb_cmd=[sys.executable, FAKE], kiro_sandbox=False, max_kiro_running=4, max_running=2)


def _race(n, call):
    ok, errors, gate = [], [], threading.Barrier(n)

    def run(i):
        gate.wait()
        try:
            ok.append(call(i))
        except hub.HubError as exc:
            errors.append(str(exc))
    threads = [threading.Thread(target=run, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    return ok, errors


def test_concurrent_dispatch_respects_running_limit(s):
    ok, errors = _race(6, lambda i: hub.delegate("dsh", f"任务 {i}", str(s.allowed_roots[0]), None, s, source="web"))
    assert len(ok) == 2 and len(errors) == 4 and all("上限 2" in e for e in errors)
    folders = [p for p in hub.tasks_dir(s).iterdir() if p.is_dir()]
    assert sorted(p.name for p in folders) == sorted(r["task_id"] for r in ok)  # 被拒绝的请求不留记录


def test_schedule_key_dispatched_once_under_race(s, monkeypatch):
    lead = hub.delegate("kiro", "主控", str(s.allowed_roots[0]), None, s, source="web")["task_id"]
    monkeypatch.setenv(hub.PARENT_ENV, lead)
    ok, errors = _race(4, lambda i: hub.delegate("dsh", "同一节点", str(s.allowed_roots[0]), None, s,
                                                 schedule_key="node-a"))
    assert len(ok) == 1 and len(errors) == 3 and all("已由子任务" in e for e in errors)
    meta = json.loads((hub.task_path(ok[0]["task_id"], s) / "meta.json").read_text())
    assert meta["schedule_key"] == "node-a" and meta["parent_id"] == lead


def test_steps_run_in_order(s, monkeypatch):
    calls = []
    for name in ("reserve", "check_budget", "check_parent", "check_isolation", "prepare_workspace",
                 "prepare_files", "publish", "start_runner"):
        real = getattr(launch, name)
        monkeypatch.setattr(launch, name, lambda *a, _n=name, _r=real: (calls.append(_n), _r(*a))[1])
    hub.delegate("dsh", "x", str(s.allowed_roots[0]), None, s, source="web")
    assert calls == ["reserve", "check_budget", "check_parent", "check_isolation",
                                     "prepare_workspace", "prepare_files", "publish", "start_runner"]


def test_deps_follow_hub_replacements(monkeypatch):
    marker = Mock()
    monkeypatch.setattr(hub, "_status", marker)
    assert launch.deps_of(vars(hub))._status is marker
    assert set(launch.DEPS) <= set(vars(hub))
