import json
from types import SimpleNamespace

from agent_hub import main_tasks


def key(i):
    return f"20261217-100000-codex-{i:06d}"


def record(home, i, role="worker", result=None, **fields):
    d = home / "tasks" / key(i)
    d.mkdir(parents=True)
    meta = {"worker": "codex", "role": role, "prompt": "相同需求", "cwd": "/same", "created_at": i, **fields}
    (d / "meta.json").write_text(json.dumps(meta))
    (d / "result.json").write_text(json.dumps({"status": "succeeded", **(result or {})}))
    return d


def test_legacy_chains_are_read_only_and_counted_once(tmp_path):
    s = SimpleNamespace(home=tmp_path)
    record(tmp_path, 1, "planner", {"supervisor_id": key(2)})
    record(tmp_path, 2, "lead", agent_root=key(2))
    record(tmp_path, 3, parent_id=key(2))
    for i in (4, 5, 6):
        record(tmp_path, i, parent_id=key(2), retry_of=key(i-1), prompt="重试目标")
    record(tmp_path, 7, "review", {"autofix_id": key(8)}, review_of=key(2))
    record(tmp_path, 8, "lead", continue_of=key(2))
    record(tmp_path, 9, "review", {"needs_human": True}, review_of=key(8), review_root=key(2))
    record(tmp_path, 10, "lead", continue_of=key(8), agent_root=key(2))
    record(tmp_path, 11)
    record(tmp_path, 12, "planner", {"status": "failed"})
    snapshot = lambda: {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in tmp_path.rglob("*") if p.is_file()}
    before = snapshot()
    index = main_tasks.rebuild(s)
    assert index == main_tasks.rebuild(s)
    assert before == snapshot()
    assert index["counts"] == dict(records=12, assigned=12, main=3, exceptions=0, flagged=1, archived=0)
    assert [r["main_id"] for r in index["tasks"]] == [key(12), key(11), key(1)]
    assert index["tasks"][1]["direct"]
    row, = main_tasks.query(s, q="重试目标", limit=1)["tasks"]
    assert row["main_id"] == key(1) and row["unit_count"] == 1
    assert [a["task_id"] for a in row["attempts"]] == [key(i) for i in range(1, 11)]
    assert {a["unit_id"] for a in row["attempts"] if a["role"] == "worker"} == {key(3)}
    assert [main_tasks.query(s, limit=1, offset=i)["tasks"][0] for i in range(3)] == index["tasks"]


def test_ambiguous_records_are_not_merged(tmp_path):
    record(tmp_path, 1, "lead")
    record(tmp_path, 2, "lead")
    record(tmp_path, 3, parent_id=key(1), budget_root=key(2))
    record(tmp_path, 4, parent_id=key(999))
    record(tmp_path, 5, continue_of=key(6))
    record(tmp_path, 6, continue_of=key(5))
    record(tmp_path, 7, parent_id=key(1), retry_of=key(3))
    record(tmp_path, 8, parent_id=key(1), main_id=key(2))
    (record(tmp_path, 9) / "meta.json").write_text("{")
    record(tmp_path, 10, "review")
    index = main_tasks.rebuild(SimpleNamespace(home=tmp_path))
    assert index["counts"]["assigned"] == index["counts"]["main"] == 2
    assert [e["task_id"] for e in index["exceptions"]] == [key(i) for i in range(3, 11)]
    assert "循环" in index["exceptions"][2]["reason"]


def test_full_text_and_project_filter_keep_global_counts(tmp_path):
    s = SimpleNamespace(home=tmp_path)
    record(tmp_path, 1, "lead", project="/a")
    record(tmp_path, 2, parent_id=key(1), prompt="x" * 200 + "NEEDLE")
    record(tmp_path, 3, project="/b")
    result = main_tasks.query(s, q="needle", project="/a")
    assert result["total"] == 1 and result["tasks"][0]["main_id"] == key(1)
    assert result["projects"] == ["/a", "/b"] and result["counts"]["main"] == 2
    assert main_tasks.query(s, q="needle", project="/b")["total"] == 0


def test_autofix_delivery_stays_on_the_original_lead(tmp_path):
    record(tmp_path, 1, "lead", {"review_id": key(2), "validation": "passed"}, worker="kiro")
    record(tmp_path, 2, "review", {"verdict_value": "fail", "autofix_id": key(3)}, review_of=key(1))
    record(tmp_path, 3, "lead", {"validation": "passed", "review_skipped": "独立审查已关闭"},
           source="autofix", continue_of=key(1))
    record(tmp_path, 4, "lead", {"review_id": key(5)})
    record(tmp_path, 5, "review", {"verdict_value": "pass", "autofix_id": key(6)}, review_of=key(4))
    record(tmp_path, 6, "lead", {"validation": "passed", "review_skipped": "没有代码改动"},
           fix_round=1, continue_of=key(4))
    record(tmp_path, 7, "lead", {"review_id": key(8)})
    record(tmp_path, 8, "review", {"verdict_value": "fail", "autofix_id": key(9)}, review_of=key(7))
    record(tmp_path, 9, "lead", {"review_id": key(10), "validation": "passed"}, continue_of=key(7))
    record(tmp_path, 10, "review", {"verdict_value": "pass"}, review_of=key(9))
    rows = {r["main_id"]: r for r in main_tasks.rebuild(SimpleNamespace(home=tmp_path))["tasks"]}
    assert [(rows[i]["lead_id"], rows[i]["lead_created_at"], rows[i]["lead_worker"], rows[i]["delivery"])
            for i in (key(1), key(4), key(7))] == [
        (key(1), 1, "kiro", "unverified"), (key(4), 4, "codex", "unverified"), (key(7), 7, "codex", "passed")]


def test_manual_continue_replaces_autofix_as_delivery_entry(tmp_path):
    record(tmp_path, 1, "lead", {"status": "failed"})
    record(tmp_path, 2, "lead", {"validation": "passed", "review_skipped": "独立审查已关闭"},
           source="autofix", fix_round=1, continue_of=key(1))
    record(tmp_path, 3, "lead", {"status": "failed"}, source="web", continue_of=key(2), fix_round=0, worker="kiro")
    row, = main_tasks.rebuild(SimpleNamespace(home=tmp_path))["tasks"]
    assert (row["delivery"], row["lead_id"], row["lead_worker"], row["lead_created_at"]) == (
        "failed", key(3), "kiro", 3)


def test_direct_execution_and_planner_without_lead_have_no_delivery(tmp_path):
    record(tmp_path, 1, result={"validation": "passed"})
    record(tmp_path, 2, "planner", {"status": "failed"})
    rows = main_tasks.rebuild(SimpleNamespace(home=tmp_path))["tasks"]
    assert len(rows) == 2
    assert all(r["delivery"] is r["lead_id"] is r["lead_worker"] is r["lead_created_at"] is None for r in rows)


def test_missing_or_foreign_review_cannot_pass_delivery(tmp_path):
    record(tmp_path, 1, "lead", {"validation": "passed", "review_id": key(3)})
    record(tmp_path, 2, "lead", {"validation": "passed", "review_skipped": "没有代码改动"})
    record(tmp_path, 3, "review", {"verdict_value": "pass"}, review_of=key(2))
    record(tmp_path, 4, "lead", {"validation": "passed", "review_id": key(5)})
    record(tmp_path, 5, "review", {"verdict_value": "fail", "autofix_id": key(99)}, review_of=key(4))
    rows = {r["main_id"]: r for r in main_tasks.rebuild(SimpleNamespace(home=tmp_path))["tasks"]}
    assert set(rows) == {key(1), key(2), key(4)}
    assert rows[key(1)]["delivery"] == rows[key(4)]["delivery"] == "unverified"
    assert rows[key(1)]["lead_id"] == key(1) and rows[key(2)]["delivery"] == "passed"


def test_reverse_link_points_to_wrong_attempt(tmp_path):
    record(tmp_path, 1, "lead", {"review_id": key(3)})
    record(tmp_path, 2, "lead", continue_of=key(1))
    record(tmp_path, 3, "review", review_of=key(2))
    index = main_tasks.rebuild(SimpleNamespace(home=tmp_path))
    assert index["exceptions"] == [{"task_id": key(3), "reason": "双向关联指向不同执行"}]


def test_center_separates_decisions_from_execution_and_retry(tmp_path):
    s = SimpleNamespace(home=tmp_path)
    record(tmp_path, 1, "lead", {"needs_human": True})
    record(tmp_path, 2, result={"status": "failed"}, parent_id=key(1))
    record(tmp_path, 3, parent_id=key(1), retry_of=key(2))
    record(tmp_path, 4, result={"status": "running"}, parent_id=key(1))
    record(tmp_path, 5, result={"status": "failed"}, parent_id=key(1), optional=True)
    record(tmp_path, 6, "lead", {"status": "running"})
    record(tmp_path, 7, result={"needs_human": True}, parent_id=key(6))
    tasks = main_tasks.query(s, state="attention")
    row, = tasks["tasks"]
    assert row["main_id"] == key(1)
    assert tasks["facets"]["running"] == 2 and tasks["facets"]["attention"] == 1
    assert row["is_running"] and row["needs_attention"]
    assert row["progress"]["required"] == 2 and row["progress"]["done"] == 1
    assert row["progress"]["percent"] == 50 and len(row["units"]) == 3
    assert row["units"][0]["attempt_count"] == 2


def test_center_requires_review_for_completion_and_ignores_old_flags(tmp_path):
    s = SimpleNamespace(home=tmp_path)
    record(tmp_path, 1, "lead", {"needs_human": True})
    record(tmp_path, 2, "lead", {"review_id": key(3), "validation": "passed"}, continue_of=key(1))
    record(tmp_path, 3, "review", {"verdict_value": "pass"}, review_of=key(2))
    record(tmp_path, 4, "lead", {"validation": "passed", "review_skipped": "独立审查已关闭"})
    record(tmp_path, 5)
    data = main_tasks.query(s)
    assert data["facets"]["attention"] == 0 and data["counts"]["flagged"] == 1
    assert data["facets"]["completed"] == 1 and data["facets"]["unverified"] == 1 and data["facets"]["succeeded"] == 1
    assert all(row["progress"]["percent"] is None for row in data["tasks"])


def test_center_direct_request_for_input_is_not_completed(tmp_path):
    record(tmp_path, 1, result={"needs_human": True})
    data = main_tasks.query(SimpleNamespace(home=tmp_path), state="attention")
    task, = data["tasks"]
    assert task["direct"] and task["current_id"] == key(1) and task["state"] == "attention"


def test_child_report_waits_for_lead_and_retains_evidence(tmp_path):
    from agent_hub import intervention, main_detail
    s = SimpleNamespace(home=tmp_path)
    lead = record(tmp_path, 1, "lead")
    report = dict(action="report", question="上线？", level="L3", evidence="生产环境")
    record(tmp_path, 2, parent_id=key(1), result=dict(hub_issues=[report], blocked_by_issue=True))
    assert not intervention.inbox(s)
    assert main_detail.build(s, key(1))["progress"]["blocked"] == 1
    question = dict(question="上线？", action="user", level="L2", unit_ids=["foreign"])
    (lead / "result.json").write_text(json.dumps(dict(status="succeeded", needs_human=True, hub_issues=[question])))
    item, = intervention.inbox(s)
    assert item["sources"] == item["unit_ids"] == [key(2)]
    assert item["evidence"] == "生产环境" and item["level"] == "L3"


def test_unintegrated_result_never_becomes_completed(tmp_path):
    record(tmp_path, 1, "lead", {"review_id": key(2), "validation": "passed",
                                 "unintegrated_children": {key(3): "未合入"}})
    record(tmp_path, 2, "review", {"verdict_value": "pass"}, review_of=key(1))
    row, = main_tasks.rebuild(SimpleNamespace(home=tmp_path))["tasks"]
    assert row["state"] == "abnormal" and row["delivery"] == "failed"


def test_template_delivery_counts_main_once_and_all_attempts(tmp_path, monkeypatch):
    from agent_hub import template_stats
    monkeypatch.setattr(template_stats.time, "time", lambda: 100)
    s = SimpleNamespace(home=tmp_path)
    record(tmp_path, 1, "lead", {"status":"failed"}, template="daily-coding", saver=True)
    record(tmp_path, 2, "lead", {"review_id":key(3), "validation":"passed", "total_cost_usd":0.2},
           continue_of=key(1), retry_of=key(1))
    record(tmp_path, 3, "review", {"verdict_value":"pass"}, review_of=key(2))
    stats = template_stats.template_stats(s)
    for group in (stats["templates"]["daily-coding"], stats["saver"]):
        assert group["total"] == group["passed"] == group["rework_count"] == 1
        assert group["executions"] == 3 and group["failure_rate"] == 0.333
        assert group["cost_usd_known"] == 0.2 and group["cost_unknown_count"] == 2


def test_undelivered_change_blocks_completion(tmp_path):
    s = SimpleNamespace(home=tmp_path)
    record(tmp_path, 1, "lead", {"review_id":key(2), "validation":"passed"})
    record(tmp_path, 2, "review", {"verdict_value":"pass"}, review_of=key(1))
    folder = tmp_path / "changes" / key(1)
    folder.mkdir(parents=True)
    for delivery in ("queued", "failed", "dispatched"):
        (folder / "changes.json").write_text(json.dumps({"version":1,"changes":[{"delivery":delivery}]}))
        row, = main_tasks.rebuild(s)["tasks"]
        assert (row["state"] == "completed") == (delivery == "dispatched")


def test_report_fields_merge_once_and_keep_approval(tmp_path, monkeypatch):
    import pytest
    from agent_hub import intervention, hub
    from agent_hub.errors import ApprovalDenied
    s = SimpleNamespace(home=tmp_path)
    issue = dict(question="是否批准清理/归档测试目录？", level="L3", action="approval",
                 options=["A: 打包后删除", "B: 暂不处理"])
    record(tmp_path, 1, "lead", dict(needs_human=True, hub_issues=[issue]))
    original, = intervention.inbox(s)
    report = "## 需要用户决定的事项\n- **是什么：** 要不要清理或归档这批测试目录？\n- **为什么要你定：** 无法撤销\n- **选项：**\n  - A：打包归档\n  - B：暂时不处理\n- **建议：** B"
    monkeypatch.setattr(hub, "get", lambda *a, **k: dict(worker="kiro", role="lead", output=report, hub_issues=[issue]))
    item, = intervention.inbox(s)
    assert item["decision_id"] == original["decision_id"] and item["level"] == "L3"
    assert item["reason"] == "无法撤销" and item["recommendation"] == "B"
    path = tmp_path / "decisions" / (key(1) + ".json")
    path.parent.mkdir()
    old = dict(original, state="answered", answer="A", revision=2)
    path.write_text(json.dumps(dict(items={old["decision_id"]: old}, events=[], requests={})))
    before = path.read_bytes()
    pending, = intervention.inbox(s)
    assert pending["state"] == "pending" and pending["answer"] == "A"
    assert path.read_bytes() == before
    with pytest.raises(ApprovalDenied):
        intervention._answer(pending, dict(action="choose", answer="A"))
    old.update(state="dispatched", batch="existing")
    path.write_text(json.dumps(dict(items={old["decision_id"]: old}, events=[], requests={})))
    assert not intervention.inbox(s)


def test_direct_worker_success_is_executed_not_unverified(tmp_path):
    """Plan3 C4：直接派发的 Worker 无验收要求时显示执行成功；有验收要求显示待验收；不等同交付通过。"""
    s = SimpleNamespace(home=tmp_path)
    record(tmp_path, 1, "worker", worker="dsh")
    record(tmp_path, 2, "worker", worker="dsh", acceptance={"items": [{"id": "1", "text": "t"}]})
    record(tmp_path, 3, "worker", {"status": "failed"}, worker="dsh")
    states = {r["main_id"]: r["state"] for r in main_tasks.rebuild(s)["tasks"]}
    assert states == {key(1): "succeeded", key(2): "unverified", key(3): "abnormal"}
