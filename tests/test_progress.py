import json
from types import SimpleNamespace

from agent_hub import main_tasks
from agent_hub.progress import summarize


def _row(tid, *, role="worker", status="succeeded", unit=None, prompt="任务", parent="lead",
         created=1, worker="dsh", optional=False, isolated=False, retry_of=None, continue_of=None,
         needs_human=False, error=None, adopts=None, result=None):
    meta = {
        "worker": worker, "role": role, "prompt": prompt, "created_at": created, "parent_id": parent,
        "optional": optional, "isolated_child": isolated, "retry_of": retry_of,
        "continue_of": continue_of, "adopts": adopts,
    }
    attempt = {
        "task_id": tid,
        "unit_id": unit if unit is not None else (tid if role == "worker" and parent else None),
        "role": role, "worker": worker, "status": status, "created_at": created,
        "prompt": str(prompt or "").strip().splitlines()[0][:160] if str(prompt or "").strip() else "",
        "needs_human": needs_human,
        "links": {key: value for key, value in (("retry_of", retry_of), ("continue_of", continue_of)) if value},
    }
    body = {"status": status}
    if needs_human:
        body["needs_human"] = True
    if error:
        body["error"] = error
    if result:
        body.update(result)
    return attempt, meta, body


def _run(rows, results=None):
    attempts, metas, found = [], {}, {}
    for attempt, meta, body in rows:
        attempts.append(attempt)
        metas[attempt["task_id"]] = meta
        found[attempt["task_id"]] = body
    if results:
        found.update(results)
    return summarize(attempts, metas, found)


def test_same_second_chain_keeps_original_title_and_optional():
    # 时间正序在同一秒退化为 task_id 序：成功的续跑 id 最小，会排在失败的原任务前面。
    original, retry, continued = (
        "20261217-100000-dsh-fff001", "20261217-100000-dsh-fff002", "20261217-100000-dsh-0000c0")
    view = _run([
        _row("lead", role="lead", parent=None, worker="kiro", prompt="主控"),
        _row(continued, unit=original, prompt="又续了一次", created=10, worker="codex",
             continue_of=retry, status="succeeded"),
        _row(original, prompt="价格表\n保留月付", created=10, optional=True, status="failed", error="第一次失败"),
        _row(retry, unit=original, prompt="重试目标", created=10, optional=False, retry_of=original,
             status="failed", worker="workbuddy"),
        _row("review", role="review", parent=None, prompt="审查", status="succeeded"),
        _row("direct", parent=None, prompt="直接执行"),
    ])
    assert [unit["unit_id"] for unit in view["units"]] == [original]
    unit = view["units"][0]
    assert unit == {
        "unit_id": original, "title": "价格表", "optional": True, "task_id": continued,
        "worker": "codex", "status": "succeeded", "attempt_count": 3, "error": None,
        "needs_human": False, "done": True,
    }
    assert view["progress"] == {"required": 0, "done": 0, "running": 0, "blocked": 0, "percent": None}


def test_later_failure_is_current_and_running_optional_stays_visible():
    done_id, running_id = "req", "opt"
    view = _run([
        _row(done_id, prompt="导航", status="succeeded", created=1),
        _row("req-retry", unit=done_id, prompt="重试目标", retry_of=done_id, status="failed",
             created=1, error="仍然失败"),
        _row(running_id, prompt="附录", optional=True, status="running", created=2),
        _row("human", prompt="价格确认", status="succeeded", needs_human=True, created=3),
    ])
    by_id = {unit["unit_id"]: unit for unit in view["units"]}
    assert by_id[done_id]["task_id"] == "req-retry"
    assert by_id[done_id]["status"] == "failed" and by_id[done_id]["done"] is False
    assert by_id[done_id]["title"] == "导航" and by_id[done_id]["error"] == "仍然失败"
    assert by_id["human"]["status"] == "succeeded" and by_id["human"]["needs_human"] is True
    assert by_id["human"]["done"] is False and by_id[running_id]["done"] is False
    assert view["progress"] == {"required": 2, "done": 0, "running": 1, "blocked": 2, "percent": 0}


def test_isolated_child_counts_only_after_controller_check():
    child, other = "iso", "plain"
    base = [
        _row("lead", role="lead", parent=None, worker="kiro", status="running"),
        _row(child, prompt="隔离改动", isolated=True, status="succeeded"),
        _row(other, prompt="直接改动", status="succeeded"),
    ]
    running = _run(base)
    assert {unit["unit_id"]: unit["done"] for unit in running["units"]} == {child: False, other: True}
    assert running["units"][0]["status"] == "succeeded"
    assert running["progress"] == {"required": 2, "done": 1, "running": 0, "blocked": 1, "percent": 50}

    checked = _run(base, {"lead": {"status": "succeeded"}})
    assert [unit["done"] for unit in checked["units"]] == [True, True]
    assert checked["progress"]["percent"] == 100

    rejected = _run(base, {"lead": {
        "status": "failed", "unintegrated_children": {child: "old.py 尚未整合到主工作区"}}})
    isolated = rejected["units"][0]
    assert isolated["done"] is False and isolated["status"] == "succeeded"
    assert isolated["error"] == "old.py 尚未整合到主工作区"
    assert "passed" not in isolated.values()

    # KB-032：同一轮里其他隔离子任务已通过核对，主控失败只因 iso 未整合
    base.append(_row("iso2", prompt="另一个隔离改动", isolated=True, status="succeeded"))
    partial = _run(base, {"lead": {"status": "failed", "unintegrated_children": {child: "old.py 尚未整合到主工作区"}}})
    assert {u["unit_id"]: u["done"] for u in partial["units"]} == {child: False, "iso2": True, other: True}
    crashed = _run(base, {"lead": {"status": "failed"}})  # 没有核对结果时不能算已整合
    assert {u["unit_id"]: u["done"] for u in crashed["units"]}["iso2"] is False


def test_handover_uses_latest_finished_controller_and_skips_unverified_optional():
    child = "iso"
    rows = [
        _row("lead-a", role="lead", parent=None, worker="kiro", status="failed",
             result={"resumable": True}),
        _row("lead-b", role="lead", parent=None, worker="kiro", status="running", adopts="lead-a"),
        _row(child, prompt="隔离改动", parent="lead-a", isolated=True, status="succeeded"),
        _row("maybe", prompt="可选隔离", parent="lead-a", isolated=True, optional=True, status="succeeded"),
    ]
    pending = _run(rows)
    assert pending["units"][0]["done"] is False and pending["progress"]["blocked"] == 1
    assert pending["units"][1]["done"] is False and pending["progress"]["percent"] == 0

    rows[1][2]["status"] = "succeeded"
    finished = _run(rows)
    assert finished["units"][0]["done"] is True
    assert finished["units"][1]["optional"] is True and finished["units"][1]["done"] is False
    assert finished["progress"] == {"required": 1, "done": 1, "running": 0, "blocked": 0, "percent": 100}


def test_ambiguous_same_second_tips_are_not_treated_as_done():
    failed, succeeded = "tip-b", "tip-a"
    view = _run([
        _row("root", status="failed", created=4),
        _row(succeeded, unit="root", retry_of="root", status="succeeded", created=5),
        _row(failed, unit="root", retry_of="root", status="failed", created=5, error="分叉失败"),
    ])
    unit = view["units"][0]
    assert unit["task_id"] == failed and unit["status"] == "failed" and unit["done"] is False
    assert unit["attempt_count"] == 3 and view["progress"]["blocked"] == 1


def test_projection_retry_does_not_grow_the_denominator(tmp_path):
    lead, failed, retry = (
        "20261217-100000-kiro-aaaaaa", "20261217-100000-dsh-ffffff", "20261217-100000-dsh-0000aa")

    def write(tid, role="worker", result=None, **fields):
        folder = tmp_path / "tasks" / tid
        folder.mkdir(parents=True)
        meta = {"worker": "dsh", "role": role, "prompt": "任务", "cwd": "/repo", "created_at": 1, **fields}
        (folder / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
        (folder / "result.json").write_text(json.dumps({"status": "succeeded", **(result or {})}), encoding="utf-8")

    write(lead, "lead", worker="kiro", prompt="官网改版")
    write(failed, prompt="价格表\n细节", created_at=10, result={"status": "failed", "needs_human": True},
          parent_id=lead)
    write(retry, prompt="重试目标", created_at=10, optional=True, retry_of=failed, parent_id=lead, worker="codex")
    write("20261217-100000-dsh-0000bb", prompt="附录", created_at=11, optional=True, parent_id=lead,
          result={"status": "running"})
    row, = [item for item in main_tasks.rebuild(SimpleNamespace(home=tmp_path))["tasks"] if item["main_id"] == lead]
    assert row["unit_count"] == 2
    unit = row["units"][0]
    assert unit["unit_id"] == failed and unit["task_id"] == retry
    assert unit["title"] == "价格表" and unit["optional"] is False and unit["attempt_count"] == 2
    assert unit["worker"] == "codex" and unit["status"] == "succeeded" and unit["done"] is True
    assert unit["needs_human"] is False
    assert row["progress"] == {"required": 1, "done": 1, "running": 1, "blocked": 0, "percent": 100}
    assert summarize([], {}, {})["progress"]["percent"] is None


def test_failed_controller_without_integration_evidence_and_link_only_retry():
    rows = [_row("root", status="failed"), _row("next", isolated=True)]
    rows[1][0].update(unit_id=None, links={"retry_of": "root"})
    for state in ("failed", "timeout", "cancelled", "succeeded"):
        result = _run(rows, {"lead": {"status": state}})
        assert result["progress"]["required"] == 1
        assert result["progress"]["done"] == int(state == "succeeded")
