"""自动巡检：用可控时间直接驱动 tick，另用真实 Runner 验证定时触发和取消后停止。"""
import json
import os
import subprocess
import sys
import threading
import time
from dataclasses import replace
from pathlib import Path

import pytest

from agent_hub import config, hub, patrol, server

LEAD = "20261217-100000-kiro-aaaaaa"
CFG = {"interval_s": 10, "stall_s": 100, "fail_threshold": 2, "cooldown_s": 300, "notify": True}
T0 = 1_000_000.0


def _task(root: Path, task_id: str, meta: dict, *, alive: bool = True, result: dict | None = None) -> Path:
    folder = root / task_id
    folder.mkdir(parents=True)
    (folder / "meta.json").write_text(json.dumps({"id": task_id, "prompt": "x", "cwd": "/tmp", "argv": ["x"],
                                                 "timeout_s": 1800, "created_at": T0, **meta}), encoding="utf-8")
    (folder / "runner.pid").write_text(str(os.getpid() if alive else _dead_pid()))
    if result is not None:
        (folder / "result.json").write_text(json.dumps(result), encoding="utf-8")
    return folder


def _dead_pid() -> int:
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    return proc.pid


def _child(root: Path, n: int, lead: str = LEAD, **kw) -> str:
    task_id = f"20261217-1000{n:02d}-dsh-bbbb{n:02d}"
    _task(root, task_id, {"worker": "dsh", "role": "worker", "parent_id": lead, "budget_root": LEAD}, **kw)
    return task_id


def _grow(folder: Path, text: str = "more\n") -> None:
    with (folder / "stdout.log").open("a") as fh:
        fh.write(text)


@pytest.fixture
def root(tmp_path):
    r = tmp_path / "tasks"
    _task(r, LEAD, {"worker": "kiro", "role": "lead", "agent_root": LEAD})
    return r


def _state(root: Path) -> dict:
    return json.loads((root / LEAD / "patrol" / "patrol.json").read_text(encoding="utf-8"))


def _kinds(root: Path, level: str | None = None) -> list[str]:
    return [e["kind"] for e in _state(root)["events"] if level is None or e["level"] == level]


def test_normal_progress_has_no_anomaly_and_respects_interval(root):
    child = _child(root, 1)
    assert patrol.tick(root, LEAD, CFG, now=T0)["findings"] == []
    assert patrol.tick(root, LEAD, CFG, now=T0 + 5) is None  # 未到间隔
    for i in range(1, 30):
        _grow(root / child)
        _grow(root / LEAD)
        check = patrol.tick(root, LEAD, CFG, now=T0 + 10 * i)
        assert check["findings"] == []
    assert _state(root)["ticks"] == 30
    assert _kinds(root, "anomaly") == []
    assert {t["task_id"]: t["status"] for t in check["tasks"]} == {LEAD: "running", child: "running"}


def test_stall_is_recorded_deduped_and_never_kills_or_dispatches(root):
    child = _child(root, 1)
    before = sorted(p.name for p in root.iterdir())
    patrol.tick(root, LEAD, CFG, now=T0)
    check = patrol.tick(root, LEAD, CFG, now=T0 + 100)
    assert set(check["findings"]) == {f"log_stalled:{child}", f"log_stalled:{LEAD}", "stalled"}
    anomalies = [e for e in _state(root)["events"] if e["level"] == "anomaly"]
    assert len(anomalies) == 3 and all(e["notify"] for e in anomalies)
    stalled = next(e for e in anomalies if e["key"] == f"log_stalled:{child}")
    assert stalled["evidence"] == {"task_id": child, "log_bytes": 0, "quiet_s": 100.0, "threshold_s": 100}
    # 冷却期内持续停滞：不再新增提醒
    for i in range(1, 20):
        patrol.tick(root, LEAD, CFG, now=T0 + 100 + 10 * i)
    assert len(_kinds(root, "anomaly")) == 3
    # 冷却期过后再提醒一次
    patrol.tick(root, LEAD, CFG, now=T0 + 400)
    assert len(_kinds(root, "anomaly")) == 6
    assert _state(root)["open"][f"log_stalled:{child}"]["count"] == 2
    # 只记录：子任务仍在运行，没有新任务目录，也没有取消标记
    assert hub._status(root / child)["status"] == "running"
    assert not (root / child / "cancel_requested").exists()
    assert sorted(p.name for p in root.iterdir()) == before


def test_recovery_and_flapping_within_cooldown_is_suppressed(root):
    child = _child(root, 1)
    patrol.tick(root, LEAD, CFG, now=T0)
    _grow(root / LEAD)
    patrol.tick(root, LEAD, CFG, now=T0 + 50)
    patrol.tick(root, LEAD, CFG, now=T0 + 100)
    key = f"log_stalled:{child}"
    assert key in _state(root)["open"]
    _grow(root / child)
    check = patrol.tick(root, LEAD, CFG, now=T0 + 110)
    assert key not in check["findings"] and key not in _state(root)["open"]
    recovered = [e for e in _state(root)["events"] if e["kind"] == "recovered" and e["key"] == key]
    assert len(recovered) == 1 and not recovered[0]["notify"]
    # 冷却期内再次停滞：记录但不提醒
    patrol.tick(root, LEAD, CFG, now=T0 + 210)
    again = [e for e in _state(root)["events"] if e["key"] == key and e["level"] == "anomaly"]
    assert len(again) == 2 and again[-1]["suppressed"] and not again[-1]["notify"]


def test_repeated_failures_lost_and_milestones(root):
    a, b = _child(root, 1), _child(root, 2)
    patrol.tick(root, LEAD, CFG, now=T0)
    (root / a / "result.json").write_text(json.dumps({"status": "failed"}))
    _grow(root / LEAD)
    patrol.tick(root, LEAD, CFG, now=T0 + 10)
    assert "child_finished" in _kinds(root, "milestone")
    assert "repeated_failures" not in _kinds(root)
    (root / b / "runner.pid").write_text(str(_dead_pid()))  # Runner 被强杀，没有写结果
    check = patrol.tick(root, LEAD, CFG, now=T0 + 20)
    assert {f"lost:{b}", "repeated_failures"} <= set(check["findings"])
    milestones = [e for e in _state(root)["events"] if e["level"] == "milestone"]
    assert [e["kind"] for e in milestones] == ["child_finished", "child_finished", "all_children_done"]
    failures = next(e for e in _state(root)["events"] if e["kind"] == "repeated_failures")
    assert failures["evidence"] == {"failed": sorted([a, b]), "threshold": 2}
    # 丢失只提醒一次；失败数不变时冷却后也不重复
    patrol.tick(root, LEAD, CFG, now=T0 + 1000)
    assert _kinds(root).count("lost") == 1 and _kinds(root).count("repeated_failures") == 1
    # 新增失败且过了冷却期时再提醒
    _child(root, 3, result={"status": "timeout"})
    patrol.tick(root, LEAD, CFG, now=T0 + 1400)
    assert _kinds(root).count("repeated_failures") == 2


def test_overdue_child_is_liveness_anomaly(root):
    child = _child(root, 1)
    patrol.tick(root, LEAD, CFG, now=T0)
    check = patrol.tick(root, LEAD, {**CFG, "stall_s": 10**6}, now=T0 + 1800 + 61)
    assert check["findings"] == [f"overdue:{child}"]


def test_cancel_and_finish_stop_patrol(root):
    _child(root, 1)
    patrol.tick(root, LEAD, CFG, now=T0)
    (root / LEAD / "cancel_requested").touch()
    assert patrol.tick(root, LEAD, CFG, now=T0 + 100) is None
    (root / LEAD / "cancel_requested").unlink()
    patrol.stop(root, LEAD, "cancelled", now=T0 + 101)
    assert patrol.tick(root, LEAD, CFG, now=T0 + 200) is None
    state = _state(root)
    assert state["ticks"] == 1 and state["stop_reason"] == "cancelled" and _kinds(root)[-1] == "stopped"
    assert patrol.view(root, LEAD)["next_due"] is None
    # 结果已写出的主控也不再巡检
    other = "20261217-100001-kiro-cccccc"
    _task(root, other, {"worker": "kiro", "role": "lead", "agent_root": other}, result={"status": "succeeded"})
    assert patrol.tick(root, other, CFG, now=T0) is None


def test_restart_and_continuation_reuse_state_without_duplicate_alerts(root):
    child = _child(root, 1)
    patrol.tick(root, LEAD, CFG, now=T0)
    patrol.tick(root, LEAD, CFG, now=T0 + 100)
    assert [a["task_id"] for a in patrol.notices(root, LEAD) if a["kind"] == "log_stalled"] == sorted([LEAD, child])
    # 同一主控的巡检进程重启：按持久化的上次检查时间判断是否到期，不重复提醒
    assert patrol.tick(root, LEAD, CFG, now=T0 + 105) is None
    patrol.tick(root, LEAD, CFG, now=T0 + 110)
    assert patrol.notices(root, LEAD) == []
    patrol.stop(root, LEAD, "failed", now=T0 + 120)
    # 续跑主控接管同一条链：沿用子任务基线和冷却，主控自身的异常随上一轮结束
    nxt = "20261217-100100-kiro-dddddd"
    _task(root, nxt, {"worker": "kiro", "role": "lead", "agent_root": LEAD, "continue_of": LEAD})
    check = patrol.tick(root, nxt, CFG, now=T0 + 130)
    state = _state(root)
    assert state["lead"] == nxt and not state["stopped_at"] and "round_started" in _kinds(root)
    assert f"log_stalled:{child}" in check["findings"]
    assert patrol.notices(root, LEAD) == []  # 旧轮次不再消费提醒
    assert [a for a in patrol.notices(root, nxt) if a["level"] == "anomaly"] == []  # 冷却期内不重复
    assert (root / LEAD / "patrol" / "patrol.json").exists() and not (root / nxt / "patrol").exists()


def test_concurrent_ticks_run_once_per_interval(root):
    _child(root, 1)
    patrol.tick(root, LEAD, CFG, now=T0)
    results, errors = [], []

    def run():
        try:
            results.append(patrol.tick(root, LEAD, CFG, now=T0 + 100))
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)
    threads = [threading.Thread(target=run) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    assert sum(r is not None for r in results) == 1
    state = _state(root)
    assert state["ticks"] == 2 and len(_kinds(root, "anomaly")) == 3
    assert [e["seq"] for e in state["events"]] == list(range(1, state["seq"] + 1))


def test_corrupt_state_is_backed_up(root):
    patrol.tick(root, LEAD, CFG, now=T0)
    (root / LEAD / "patrol" / "patrol.json").write_text("{bad")
    assert patrol.tick(root, LEAD, CFG, now=T0 + 10) is not None
    view = patrol.view(root, LEAD)
    assert view["recovered"] and view["recovered"][0]["backup"].startswith("patrol.json.corrupt-")


def test_corrupt_state_view_is_read_only_and_notices_persist(root):
    patrol.tick(root, LEAD, CFG, now=T0)
    patrol.stop(root, LEAD, "cancelled", now=T0 + 1)
    (root / LEAD / "result.json").write_text(json.dumps({"status": "cancelled", "finished_at": T0 + 1}))
    path = root / LEAD / "patrol" / "patrol.json"
    path.write_text("{bad")
    files = sorted(p.name for p in path.parent.iterdir())
    first = patrol.view(root, LEAD)  # A3.1：详情只读，按任务记录在内存中重建并标出损坏
    assert first["damaged"] and path.read_text() == "{bad" and sorted(p.name for p in path.parent.iterdir()) == files
    assert (first["lead"], first["stop_reason"], first["stopped_at"]) == (LEAD, "cancelled", T0 + 1)
    assert patrol.notices(root, LEAD) == []  # 写操作负责备份与重建落盘
    second = patrol.view(root, LEAD)
    assert "damaged" not in second and len(second["recovered"]) == 1 and second["stop_reason"] == "cancelled"
    path.write_text("{bad")
    assert patrol.notices(root, LEAD) == []
    # 上一次的恢复记录在被损坏的文件里，无法找回；两份损坏文件的备份都在
    assert len(patrol.view(root, LEAD)["recovered"]) == 1
    assert len(list(path.parent.glob("patrol.json.corrupt-*"))) == 2


def test_corrupt_state_of_running_lead_keeps_round_and_backup(root):
    meta = json.loads((root / LEAD / "meta.json").read_text())
    (root / LEAD / "meta.json").write_text(json.dumps({**meta, "patrol": CFG}))
    _child(root, 1)
    patrol.tick(root, LEAD, CFG, now=T0)
    (root / LEAD / "patrol" / "patrol.json").write_text("{bad")
    view = patrol.view(root, LEAD)
    assert view["lead"] == LEAD and not view["stopped_at"] and view["config"] == CFG
    patrol.tick(root, LEAD, CFG, now=T0 + 10)
    state = _state(root)
    assert len(state["recovered"]) == 1 and "round_started" not in _kinds(root)


def test_notify_off_records_without_alerts(root):
    _child(root, 1)
    cfg = {**CFG, "notify": False}
    patrol.tick(root, LEAD, cfg, now=T0)
    patrol.tick(root, LEAD, cfg, now=T0 + 100)
    assert len(_kinds(root, "anomaly")) == 3
    assert patrol.notices(root, LEAD) == []


def test_mcp_tools_attach_alerts_once(tmp_path, monkeypatch):
    settings = config.Settings(home=tmp_path / "home", allowed_roots=(tmp_path,))
    root = hub.tasks_dir(settings)
    _task(root, LEAD, {"worker": "kiro", "role": "lead", "agent_root": LEAD})
    child = _child(root, 1)
    patrol.tick(root, LEAD, CFG, now=T0)
    patrol.tick(root, LEAD, CFG, now=T0 + 100)
    monkeypatch.setattr(server, "load_settings", lambda: settings)
    monkeypatch.setenv(hub.PARENT_ENV, LEAD)
    first = json.loads(server.get_task(child))
    assert {a["kind"] for a in first["patrol_alerts"]} == {"log_stalled", "stalled"}
    assert "不要仅因日志安静" in first["patrol_hint"]
    assert "patrol_alerts" not in json.loads(server.get_task(child))
    # 别的主控不能取走这条链的提醒
    monkeypatch.setenv(hub.PARENT_ENV, "20261217-100001-kiro-cccccc")
    assert "patrol_alerts" not in json.loads(server.get_task(child))


def test_config_fields_and_meta(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_HUB_HOME", str(tmp_path))
    monkeypatch.setenv("AGENT_HUB_ENV_FILE", "/nonexistent")
    monkeypatch.setenv("AGENT_HUB_PATROL_INTERVAL_S", "30")
    s = config.load_settings()
    assert (s.patrol_interval_s, s.patrol_stall_s, s.patrol_fail_threshold, s.patrol_cooldown_s, s.patrol_notify) == (30, 600, 3, 600, True)
    assert config.validate({"patrol_interval_s": 0, "patrol_notify": "false"}) == {"patrol_interval_s": 0, "patrol_notify": False}
    with pytest.raises(config.ConfigError):
        config.validate({"patrol_stall_s": 5})
    assert patrol.config_of(s) == {"interval_s": 30, "stall_s": 600, "fail_threshold": 3, "cooldown_s": 600, "notify": True}


FAKE = str(Path(__file__).with_name("fake_worker.py"))
FAKE_KIRO = str(Path(__file__).with_name("fake_kiro.py"))


@pytest.fixture
def kiro_settings(tmp_path, monkeypatch):
    work = tmp_path / "work"
    work.mkdir()
    ws = tmp_path / "ws"
    (ws / ".kiro/agents").mkdir(parents=True)
    (ws / ".kiro/agents/orchestrator.json").write_text("{}")
    s = config.Settings(home=tmp_path / "home", allowed_roots=(work.resolve(),), dsh_cmd=[sys.executable, FAKE],
                        kiro_cmd=[sys.executable, FAKE_KIRO], kiro_workspace=ws, max_kiro_running=1, kiro_sandbox=False,
                        patrol_interval_s=1, patrol_stall_s=2, patrol_cooldown_s=3600)
    monkeypatch.setenv("FAKE_HUB_HOME", str(s.home))
    monkeypatch.setenv("FAKE_HUB_WORK", str(work.resolve()))
    monkeypatch.setenv("FAKE_WORKER", FAKE)
    monkeypatch.delenv(hub.PARENT_ENV, raising=False)
    # Runner 收尾时用 load_settings()：指向临时目录，不读写真实用户配置
    monkeypatch.setenv("AGENT_HUB_HOME", str(s.home))
    monkeypatch.setenv("AGENT_HUB_ENV_FILE", "/nonexistent")
    monkeypatch.setenv("AGENT_HUB_REVIEW_MODE", "off")
    monkeypatch.setenv("AGENT_HUB_ALLOWED_ROOTS", str(work.resolve()))
    return s


def _wait_for(pred, timeout=20.0):
    end = time.time() + timeout
    while time.time() < end:
        value = pred()
        if value:
            return value
        time.sleep(0.2)
    raise AssertionError("条件没有满足")


def test_runner_ticks_on_schedule_and_stops_after_cancel(kiro_settings):
    t = hub.delegate("kiro", "SPAWN 子任务", str(kiro_settings.allowed_roots[0]), 120, kiro_settings, source="web")
    lead = t["task_id"]
    root = hub.tasks_dir(kiro_settings)
    assert hub._read_meta(root / lead)["patrol"]["interval_s"] == 1
    try:
        child = _wait_for(lambda: next((c for c in hub.owned_children(lead, root)), None))
        view = _wait_for(lambda: (v := hub.detail(lead, kiro_settings)["patrol"]) and
                         any(o["key"] == f"log_stalled:{child}" for o in v["open"]) and v)
        assert view["ticks"] >= 3 and view["last_check"]["tasks"][0]["task_id"] == lead
        # 只因日志安静不杀进程、不重复派发
        assert hub.get(child, kiro_settings)["status"] == "running"
        assert hub.get(lead, kiro_settings)["status"] == "running"
        assert len([d for d in root.iterdir() if d.is_dir()]) == 2
        assert not (root / lead / "patrol_error.log").exists()
    finally:
        hub.cancel(lead, kiro_settings)
    view = _wait_for(lambda: (v := hub.detail(lead, kiro_settings)["patrol"])["stopped_at"] and v)
    assert view["stop_reason"] == "cancelled"
    ticks = view["ticks"]
    time.sleep(2.5)
    assert hub.detail(lead, kiro_settings)["patrol"]["ticks"] == ticks
    assert hub.get(child, kiro_settings)["status"] == "cancelled"


def test_non_lead_and_disabled_patrol_do_not_tick(kiro_settings):
    work = str(kiro_settings.allowed_roots[0])
    t = hub.delegate("dsh", "SLEEP", work, None, kiro_settings)
    root = hub.tasks_dir(kiro_settings)
    assert hub._read_meta(root / t["task_id"])["patrol"] is None
    hub.cancel(t["task_id"], kiro_settings)
    off = replace(kiro_settings, patrol_interval_s=0)
    lead = hub.delegate("kiro", "整理一下项目", work, None, off, source="web")["task_id"]
    _wait_for(lambda: hub.get(lead, off)["status"] != "running")
    assert not (root / lead / "patrol").exists()
    assert hub.detail(lead, off)["patrol"] is None


def test_patrol_notice_batches(root):
    _child(root, 1)
    patrol.tick(root, LEAD, CFG, now=T0)
    patrol.tick(root, LEAD, CFG, now=T0 + 100)
    expected = [e["message"] for e in _state(root)["events"] if e["notify"]]
    assert len(expected) > 1
    pages = [patrol.notices(root, LEAD, limit=1) for _ in range(len(expected))]
    assert [page[0]["message"] for page in pages] == expected
    assert not patrol.notices(root, LEAD)


def test_patrol_legacy_child_after_continue(root):
    nxt = "20261217-100100-kiro-dddddd"
    _task(root, nxt, {"worker": "kiro", "role": "lead", "agent_root": LEAD})
    child = "20261217-100101-dsh-cccccc"
    _task(root, child, {"worker": "dsh", "parent_id": nxt})
    patrol.tick(root, nxt, CFG, now=T0)
    assert child in _state(root)["tasks"]


def test_patrol_rebuilds_invalid_timestamp(root):
    patrol.tick(root, LEAD, CFG, now=T0)
    data = _state(root)
    data["last_tick"] = "broken"
    (root / LEAD / "patrol" / "patrol.json").write_text(json.dumps(data))
    assert patrol.view(root, LEAD)["damaged"]
    assert patrol.tick(root, LEAD, CFG, now=T0 + 20)
    assert patrol.view(root, LEAD)["recovered"] and "damaged" not in patrol.view(root, LEAD)


def test_overdue_uses_active_timeout_retry_deadline(root):
    child = _child(root, 1)
    (root / child / "resumes.json").write_text(json.dumps([{"kind": "timeout", "deadline": T0 + 3600}]))
    cfg = {**CFG, "stall_s": 10**6}
    patrol.tick(root, LEAD, cfg, now=T0)
    assert not patrol.tick(root, LEAD, cfg, now=T0 + 1861)["findings"]
    assert patrol.tick(root, LEAD, cfg, now=T0 + 3661)["findings"] == [f"overdue:{child}"]
