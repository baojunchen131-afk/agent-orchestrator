"""E2：从任意一条任务编号定位主控、最新执行、子任务与工作树、决策批次和终审证据。"""
import json
import time

from agent_hub import config, hub
from scripts.locate_task import locate

LEAD, NEXT = "20261224-100000-kiro-aaaaaa", "20261224-100500-kiro-bbbbbb"
CHILD, REVIEW = "20261224-100100-dsh-cccccc", "20261224-100600-claude-dddddd"


def test_locate_from_any_task(tmp_path, monkeypatch):
    work = tmp_path / "work"
    work.mkdir()
    for key, value in {"HOME": str(tmp_path / "home"), "ALLOWED_ROOTS": str(work), "ENV_FILE": "/nonexistent"}.items():
        monkeypatch.setenv("AGENT_HUB_" + key, value)
    monkeypatch.delenv(hub.PARENT_ENV, raising=False)
    s = config.load_settings()

    def record(tid, result, **meta):
        folder = s.home / "tasks" / tid
        folder.mkdir(parents=True)
        body = {"id": tid, "worker": tid.split("-")[2], "prompt": tid, "cwd": str(work), "timeout_s": 60,
                "created_at": time.time(), "main_id": LEAD, **meta}
        (folder / "meta.json").write_text(json.dumps(body))
        (folder / "result.json").write_text(json.dumps({"finished_at": time.time(), **result}))

    record(LEAD, {"status": "failed"}, role="lead", agent_root=LEAD)
    record(CHILD, {"status": "succeeded"}, role="worker", parent_id=LEAD, budget_root=LEAD, unit_id=CHILD,
           isolated_child=True)
    record(NEXT, {"status": "succeeded", "review_id": REVIEW, "validation": "passed"}, role="lead", agent_root=LEAD,
           continue_of=LEAD)
    record(REVIEW, {"status": "succeeded", "verdict_value": "pass"}, role="review", review_of=NEXT, review_root=LEAD)
    for tid in (LEAD, NEXT, CHILD, REVIEW):
        info = locate(tid, s)
        assert info["main_id"] == LEAD and info["lead_rounds"] == [LEAD, NEXT] and info["current_id"] == NEXT
        assert info["review_id"] == REVIEW and info["review_verdict"] == "pass"
        unit, = info["units"]
        assert unit["task_id"] == CHILD and unit["branch"] == f"agent/{CHILD}"
        assert info["web"] == f"#/main/{LEAD}/report"


def _env(tmp_path, monkeypatch):
    work = tmp_path / "work"
    work.mkdir()
    for key, value in {"HOME": str(tmp_path / "home"), "ALLOWED_ROOTS": str(work), "ENV_FILE": "/nonexistent"}.items():
        monkeypatch.setenv("AGENT_HUB_" + key, value)
    monkeypatch.delenv(hub.PARENT_ENV, raising=False)
    return config.load_settings(), work


def _write(s, work, tid, result, **meta):
    folder = s.home / "tasks" / tid
    folder.mkdir(parents=True)
    body = {"id": tid, "worker": tid.split("-")[2], "prompt": tid, "cwd": str(work), "timeout_s": 60,
            "created_at": time.time(), **meta}
    (folder / "meta.json").write_text(json.dumps(body))
    (folder / "result.json").write_text(json.dumps({"finished_at": time.time(), **result}))


def test_legacy_records_without_identity(tmp_path, monkeypatch):
    s, work = _env(tmp_path, monkeypatch)
    _write(s, work, LEAD, {"status": "succeeded"}, role="lead")  # 旧记录：没有 main_id、unit_id、agent_root
    _write(s, work, CHILD, {"status": "failed"}, parent_id=LEAD)  # 非隔离子任务
    info = locate(CHILD, s)
    assert info["main_id"] == LEAD and info["units"][0]["branch"] is None
    assert info["review_id"] is None and info["plan"].endswith("（尚未生成）")


def test_two_stage_plan_path_and_bad_id(tmp_path, monkeypatch):
    s, work = _env(tmp_path, monkeypatch)
    planner = "20261224-095900-codex-eeeeee"
    _write(s, work, planner, {"status": "succeeded", "supervisor_id": LEAD}, role="planner", main_id=planner,
           stage={"worker": "kiro"})
    _write(s, work, LEAD, {"status": "succeeded"}, role="lead", main_id=planner, agent_root=LEAD, planner_id=planner)
    (s.home / "tasks" / LEAD / "plan").mkdir()
    (s.home / "tasks" / LEAD / "plan" / "PLAN.md").write_text("# 计划")
    info = locate(LEAD, s)
    assert info["main_id"] == planner and info["plan"] == str(s.home / "tasks" / LEAD / "plan" / "PLAN.md")
    assert "非法" in locate("../x", s)["error"] and "不存在" in locate("20261224-000000-dsh-ffffff", s)["error"]
