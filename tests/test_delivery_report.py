import json
from types import SimpleNamespace

from agent_hub import delivery_report, main_detail


def key(i):
    return f"20261221-100000-codex-{i:06d}"


def record(home, i, role="worker", result=None, meta=True, **fields):
    d = home / "tasks" / key(i)
    d.mkdir(parents=True)
    data = {"worker": "codex", "role": role, "prompt": "交付需求", "cwd": "/same", "created_at": 1000 + i, **fields}
    (d / "meta.json").write_text(json.dumps(data))
    (d / "result.json").write_text(json.dumps({"status": "succeeded", **(result or {})}))
    return d


def build(home, i=1):
    return main_detail.build(SimpleNamespace(home=home), key(i))


def test_full_report_with_parallel_rework_and_review(tmp_path):
    # 主控 1001–1101；两个并行子任务 1002–1052、1003–1033；首审驳回，自动返工后终审通过
    record(tmp_path, 1, "lead", {"finished_at": 1101, "validation": "failed", "review_id": key(4), "changed_files": ["a.py"],
                                 "usage": {"input_tokens": 10, "output_tokens": 5}, "total_cost_usd": 0.5},
           model="gpt-x", acceptance={"version": 1, "items": [{"id": "A1", "text": "可用"}]})
    record(tmp_path, 2, "worker", {"finished_at": 1052, "usage": {"input_tokens": 7, "output_tokens": 3}},
           parent_id=key(1), worker="kiro", model="opus")
    record(tmp_path, 3, "worker", {"duration_s": 30}, parent_id=key(1))
    record(tmp_path, 4, "review", {"verdict_value": "fail", "finished_at": 1110, "autofix_id": key(5)}, review_of=key(1))
    record(tmp_path, 5, "lead", {"finished_at": 1150, "validation": "passed", "review_id": key(6),
                                 "integration": {"status": "passed", "branch": "agent/x", "files": ["a.py", "b.py"]},
                                 "acceptance": {"version": 2, "items": [{"id": "A1", "passed": True, "evidence": "e"}, {"id": "A2", "passed": True, "evidence": "e"}]}},
           source="autofix", fix_round=1, continue_of=key(1),
           acceptance={"version": 2, "reason": "补充", "items": [{"id": "A1", "text": "可用"}, {"id": "A2", "text": "快"}]})
    record(tmp_path, 6, "review", {"verdict_value": "pass", "finished_at": 1160}, review_of=key(5))
    d = build(tmp_path)
    m = d["report"]["metrics"]
    assert m["latest_round"] == {"lead_id": key(5), "review_id": key(6)}
    # 并行区间只算一次：1001–1110 连续，1105–1160 并入，共 159 秒
    assert m["duration"]["wall_s"] == 159 and m["duration"]["agent_s"] > m["duration"]["wall_s"]
    assert m["duration"]["unknown"] == [] and not m["duration"]["running"]
    assert m["calls"]["total"] == 6 and m["calls"]["by_worker"] == {"codex": 5, "kiro": 1}
    assert m["calls"]["models"] == {"gpt-x": 1, "opus": 1} and m["calls"]["model_unknown"] == 4
    assert m["calls"]["usage"]["known"] == 2 and m["calls"]["usage"]["unknown"] == 4
    assert m["calls"]["usage"]["tokens"]["input_tokens"] == 17 and m["calls"]["usage"]["cost_usd"] == 0.5
    assert m["rework"] == {"lead_rounds": 2, "autofix": 1, "review_rounds": 2, "review_rejected": 1, "unit_retries": 0}
    assert m["changes"]["latest"] == ["a.py", "b.py"] and m["changes"]["all_count"] == 2
    assert m["acceptance"] == {"version": 2, "task_id": key(5), "reported": True, "total": 2, "passed": 2,
                               "failed": 0, "unknown": 0, "history": 1}
    assert m["tests"]["current"] == "passed" and [r["validation"] for r in m["tests"]["rounds"]] == ["failed", "passed"]
    assert m["review"]["verdict"] == "pass" and m["review"]["text"] == "通过"
    s = d["report"]["summary"]
    assert s.startswith("交付需求") and "【交付报告】" in s
    assert "实际经过 2 分 39 秒（并行时段只计一次）" in s
    assert "4 次用量未知，合计不完整，不能视为免费" in s and "4 次未记录模型" in s
    assert "自动返工 1 次" in s and "驳回 1 次" in s
    assert "变更文件（最新轮）：a.py、b.py" in s and "通过 2，未通过 0" in s
    assert "各轮依次 未通过 → 通过" in s and "最终审查：通过。" in s


def test_legacy_incomplete_records_marked_unknown(tmp_path):
    record(tmp_path, 1, "lead", {"status": "failed", "validation": "passed"}, created_at=None)
    d = build(tmp_path)
    m = d["report"]["metrics"]
    assert m["duration"]["wall_s"] is None and m["duration"]["unknown"] == [key(1)]
    assert m["calls"]["usage"]["tokens"] is None and m["calls"]["models"] == {}
    assert m["acceptance"] is None and m["decisions"]["total"] == 0
    s = d["report"]["summary"]
    assert "实际经过 未知" in s and "缺少时间记录" in s
    assert "模型：全部未知" in s and "用量：全部未知（执行未上报），不能视为免费" in s
    assert "验收项：无验收清单" in s and "最终审查：未终审" in s and "变更文件（最新轮）：未记录" in s


def test_running_attempt_counts_to_now_and_decisions():
    row = {"attempts": [{"task_id": "a", "role": "lead", "worker": "kiro", "status": "running", "links": {}}],
           "current_id": "a", "review_id": None, "units": []}
    records = {"a": ({"created_at": 100.0}, {"status": "running"})}
    items = [{"state": "pending"}, {"state": "dispatched"}, {"state": "deferred"}]
    m = delivery_report.metrics(row, records, decisions=items, now=160.0)
    assert m["duration"]["wall_s"] == 60 and m["duration"]["running"]
    assert m["decisions"] == {"total": 3, "open": 2, "by_state": {"pending": 1, "dispatched": 1, "deferred": 1}}
    s = delivery_report.summary(m)
    assert "仍在进行" in s and "决策：共 3 项" in s and "未处理 2 项" in s


def test_stale_review_reported(tmp_path):
    record(tmp_path, 1, "lead", {"validation": "passed", "review_id": key(2), "finished_at": 1010})
    record(tmp_path, 2, "review", {"verdict_value": "pass", "review_stale": "代码已改", "finished_at": 1020}, review_of=key(1))
    d = build(tmp_path)
    assert d["report"]["metrics"]["review"]["stale"] == "代码已改"
    assert "最终审查：结论已过期（代码已改），需重新审查" in d["report"]["summary"]
    assert d["report"]["metrics"]["review"]["verdict"] is None
