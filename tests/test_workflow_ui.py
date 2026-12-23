"""C1/C5 界面接入：验收清单透传、主任务详情的验收证据与调度视图、优先级接口。后端缺失部分全部 mock。"""
import json
import sys
import types
from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient

from agent_hub import hub, main_detail, web

H = {"Authorization": "Bearer tok"}


@pytest.fixture
def settings(tmp_path, monkeypatch):
    s = SimpleNamespace(home=tmp_path)
    monkeypatch.setattr("agent_hub.config.load_settings", lambda: s)
    return s


@pytest.fixture
def client(settings):
    with TestClient(web.create_app("tok", 8765), base_url="http://127.0.0.1:8765") as c:
        yield c


@pytest.fixture
def fake_scheduler(monkeypatch):
    calls = []
    nodes = [{"id": "a", "prompt": "<b>x</b>", "priority": 0, "depends_on": [], "status": "succeeded", "task_id": "t1", "error": None},
             {"id": "b", "prompt": "p", "priority": 1, "depends_on": ["a"], "status": "queued", "task_id": None, "error": ""},
             {"id": "c", "prompt": "p", "priority": True, "depends_on": ["a"], "status": "weird", "task_id": None}]
    mod = types.ModuleType("agent_hub.scheduler")
    mod.view = lambda directory: calls.append(("view", directory)) or {"nodes": [dict(n) for n in nodes]}

    def prioritize(settings, owner, node_id, priority):
        calls.append(("prioritize", owner, node_id, priority))
        return {"nodes": [dict(n, priority=priority) if n["id"] == node_id else dict(n) for n in nodes]}
    mod.prioritize = prioritize
    monkeypatch.setitem(sys.modules, "agent_hub.scheduler", mod)
    import agent_hub
    monkeypatch.setattr(agent_hub, "scheduler", mod, raising=False)
    return calls


def test_create_passes_only_nonempty_acceptance(client, monkeypatch):
    seen = []
    monkeypatch.setattr(hub, "delegate", lambda *a, **k: seen.append(k) or {"task_id": "x"})
    body = {"worker": "kiro", "prompt": "p", "cwd": "/tmp"}
    assert client.post("/api/tasks", headers=H, json=body).status_code == 200
    assert client.post("/api/tasks", headers=H, json={**body, "acceptance": [" ", ""]}).status_code == 200
    assert client.post("/api/tasks", headers=H, json={**body, "acceptance": [" 一 ", "", "二"]}).status_code == 200
    assert "acceptance" not in seen[0] and "acceptance" not in seen[1]
    assert seen[2]["acceptance"] == ["一", "二"]
    assert client.post("/api/tasks", headers=H, json={**body, "acceptance": "a"}).status_code == 400
    assert client.post("/api/tasks", headers=H, json={**body, "acceptance": [1]}).status_code == 400
    assert len(seen) == 3


def test_continue_requires_reason_only_when_modified(client, monkeypatch):
    seen = []
    monkeypatch.setattr(hub, "continue_task", lambda *a, **k: seen.append((a, k)) or {"task_id": "y"})
    url = "/api/tasks/t1/continue"
    assert client.post(url, headers=H, json={"prompt": "go", "acceptance_reason": "ignored"}).status_code == 200
    assert seen[-1][1] == {}
    r = client.post(url, headers=H, json={"prompt": "go", "acceptance": ["a"]})
    assert r.status_code == 400 and "原因" in r.json()["error"]
    assert client.post(url, headers=H, json={"prompt": "go", "acceptance": ["a", " "], "acceptance_reason": " 改了 "}).status_code == 200
    assert seen[-1][1] == {"acceptance": ["a"], "acceptance_reason": "改了"}
    assert client.post(url, headers=H, json={"prompt": "", "acceptance": [], "acceptance_reason": "清空"}).status_code == 200
    assert seen[-1][1] == {"acceptance": [], "acceptance_reason": "清空"}
    assert len(seen) == 3


def _row(**kw):
    row = {"main_id": "m", "lead_id": "L1", "current_id": "L2", "attempts": [
        {"task_id": "L1", "role": "lead"}, {"task_id": "W1", "role": "worker"}, {"task_id": "L2", "role": "lead"}]}
    row.update(kw)
    return row


def test_acceptance_versions_with_evidence():
    items = [{"id": "1", "text": "列表可筛选"}, {"id": "2", "text": "<script>"}]
    records = {
        "L1": ({"acceptance": {"version": 1, "reason": "", "items": items[:1]}},
               {"acceptance": {"items": [{"id": "1", "passed": False, "evidence": "无"}]}}),
        "W1": ({}, {}),
        "L2": ({"acceptance": {"version": 2, "reason": "加一项", "items": items}},
               {"acceptance": {"version": 2, "items": [{"id": "1", "passed": True, "evidence": "pytest ok"}]}}),
    }
    acc = main_detail._acceptance(_row(), records)
    cur = acc["current"]
    assert cur["task_id"] == "L2" and cur["version"] == 2 and cur["reason"] == "加一项" and cur["reported"]
    assert cur["items"] == [{"id": "1", "text": "列表可筛选", "passed": True, "evidence": "pytest ok"},
                            {"id": "2", "text": "<script>", "passed": None, "evidence": ""}]
    assert [v["version"] for v in acc["history"]] == [1]
    assert acc["history"][0]["items"][0]["passed"] is False
    assert main_detail._acceptance(_row(), {"L1": ({}, {}), "L2": ({"acceptance": "bad"}, {})}) is None


def test_schedule_absent_does_not_import(settings, monkeypatch):
    monkeypatch.delitem(sys.modules, "agent_hub.scheduler", raising=False)
    assert main_detail._schedule(settings.home / "tasks", _row()) is None
    assert "agent_hub.scheduler" not in sys.modules


def test_schedule_view_and_prioritize(settings, client, fake_scheduler, monkeypatch):
    root = settings.home / "tasks"
    (root / "L2").mkdir(parents=True)
    (root / "L2" / "schedule.json").write_text(json.dumps({}))
    view = main_detail._schedule(root, _row())
    assert view["owner"] == "L2" and [n["id"] for n in view["nodes"]] == ["a", "b", "c"]
    assert view["nodes"][2]["priority"] == 0 and view["nodes"][2]["status"] == "blocked"
    assert fake_scheduler[0] == ("view", root / "L2")

    monkeypatch.setattr(main_detail, "find", lambda s, mid: _row())
    url = "/api/main-tasks/m/schedule/{}/priority"
    r = client.post(url.format("b"), headers=H, json={"priority": 9})
    assert r.status_code == 200 and r.json()["nodes"][1]["priority"] == 9
    assert ("prioritize", "L2", "b", 9) in fake_scheduler
    assert client.post(url.format("a"), headers=H, json={"priority": 9}).status_code == 400  # 非 queued
    assert client.post(url.format("zz"), headers=H, json={"priority": 9}).status_code == 400
    for bad in ("9", 1.5, True, None, 10**9):
        assert client.post(url.format("b"), headers=H, json={"priority": bad}).status_code == 400
    assert client.post(url.format("b"), json={"priority": 1}).status_code == 401
    assert sum(c[0] == "prioritize" for c in fake_scheduler) == 1


def test_prioritize_without_schedule(settings, client, monkeypatch):
    monkeypatch.setattr(main_detail, "find", lambda s, mid: _row(current_id="W1"))
    r = client.post("/api/main-tasks/m/schedule/b/priority", headers=H, json={"priority": 1})
    assert r.status_code == 400 and "调度图" in r.json()["error"]


def test_schedule_error_is_contained(settings, monkeypatch):
    root = settings.home / "tasks"
    (root / "L2").mkdir(parents=True)
    (root / "L2" / "schedule.json").write_text("{}")
    mod = types.ModuleType("agent_hub.scheduler")

    def boom(directory):
        raise RuntimeError("坏了")
    mod.view = boom
    monkeypatch.setitem(sys.modules, "agent_hub.scheduler", mod)
    import agent_hub
    monkeypatch.setattr(agent_hub, "scheduler", mod, raising=False)
    view = main_detail._schedule(root, _row())
    assert view["nodes"] == [] and "坏了" in view["error"]


def test_stale_normalization():
    assert main_detail.stale({}) == "" and main_detail.stale({"review_stale": ""}) == ""
    assert main_detail.stale({"review_stale": None}) == "" and main_detail.stale(None) == ""
    assert main_detail.stale({"review_stale": "a.py 已改"}) == "a.py 已改"
    assert main_detail.stale({"review_stale": True}) == "代码已变更"
    assert main_detail.stale({"review_stale": {"reason": "HEAD 变化"}}) == "HEAD 变化"
    assert "abc" in main_detail.stale({"review_stale": {"head": "abc"}})


def _build(settings, monkeypatch, review_result, state="completed"):
    from agent_hub import intervention, timeline
    row = _row(review_id="R", state=state, delivery="passed", prompt="p", units=[], needs_attention=False, error="",
               progress={"required": 0, "done": 0, "blocked": 0},
               attempts=[{"task_id": "L2", "role": "lead", "worker": "kiro", "status": "succeeded"},
                         {"task_id": "R", "role": "review", "worker": "codex", "status": "succeeded"}])
    results = {"L2": {"validation": "passed"}, "R": review_result}
    monkeypatch.setattr(main_detail, "find", lambda s, mid: dict(row))
    from agent_hub.tasks import query
    monkeypatch.setattr(query, "safe_meta", lambda p: {"worker": "codex"})
    monkeypatch.setattr(query, "status", lambda p: results[p.name])
    monkeypatch.setattr(intervention, "view", lambda r, s: ([], []))
    monkeypatch.setattr(timeline, "build", lambda r, s: [])
    monkeypatch.setattr(main_detail, "_plan", lambda *a: None)
    monkeypatch.setattr(main_detail, "_schedule", lambda *a: None)
    return main_detail.build(settings, "m")


def test_stale_review_blocks_completion(settings, monkeypatch):
    out = _build(settings, monkeypatch, {"verdict_value": "pass", "review_stale": "src/a.py 在审查后被修改"})
    assert out["review_stale"] == "src/a.py 在审查后被修改"
    assert out["state"] == "abnormal" and out["delivery"] == "unverified"
    rep = out["report"]
    assert rep["completed"] is False and rep["title"] == "当前交付进展"
    assert "过期" in rep["review"] and "src/a.py" in rep["review"] and rep["review"] != "通过"
    assert "src/a.py" in rep["summary"] and "独立审查通过" not in rep["summary"]
    ev = next(e for e in out["evidence"] if e["role"] == "review")
    assert ev["stale"] == "src/a.py 在审查后被修改" and ev["verdict"] == "pass"


def test_no_stale_keeps_completion(settings, monkeypatch):
    out = _build(settings, monkeypatch, {"verdict_value": "pass"})
    assert "review_stale" not in out and out["state"] == "completed"
    assert out["report"]["completed"] is True and out["report"]["review"] == "通过"
    assert next(e for e in out["evidence"] if e["role"] == "review")["stale"] == ""


def test_acceptance_version_mismatch_and_no_truncation():
    long = "长" * 1800
    meta = {"acceptance": {"version": 3, "reason": "r" * 1500, "items": [{"id": "1", "text": long}]}}
    v = main_detail._acceptance_version("L", meta, {"acceptance": {"version": 2, "items": [{"id": "1", "passed": True, "evidence": "旧"}]}})
    assert v["items"][0]["text"] == long and len(v["reason"]) == 1500
    assert v["items"][0]["passed"] is None and v["items"][0]["evidence"] == ""
    assert v["evidence_version"] == 2 and v["reported"] is False
    same = main_detail._acceptance_version("L", meta, {"acceptance": {"version": 3, "items": [{"id": "1", "passed": True, "evidence": "新"}]}})
    assert same["items"][0]["passed"] is True and same["evidence_version"] is None and same["reported"]
