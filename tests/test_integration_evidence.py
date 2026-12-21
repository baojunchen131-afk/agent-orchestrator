import json
from types import SimpleNamespace

from agent_hub import main_detail


def key(i):
    return f"20261221-100000-codex-{i:06d}"


def record(home, i, role="worker", result=None, **fields):
    d = home / "tasks" / key(i)
    d.mkdir(parents=True)
    meta = {"worker": "codex", "role": role, "prompt": "集成需求", "cwd": "/same", "created_at": i, **fields}
    (d / "meta.json").write_text(json.dumps(meta))
    (d / "result.json").write_text(json.dumps({"status": "succeeded", **(result or {})}))
    return d


def passed_chain(home, intg):
    record(home, 1, "lead", {"review_id": key(2), "validation": "passed", "integration": intg})
    record(home, 2, "review", {"verdict_value": "pass"}, review_of=key(1))
    return main_detail.build(SimpleNamespace(home=home), key(1))


def test_passed_integration_is_exposed(tmp_path):
    intg = {"status": "passed", "branch": "agent/x", "files": ["a.py", "/etc/passwd", "../up", 3],
            "checks": [{"name": "冲突检查", "status": "passed", "detail": "无冲突"}], "error": ""}
    d = passed_chain(tmp_path, intg)
    assert d["state"] == "completed" and d["report"]["completed"]
    assert d["integration"]["files"] == ["a.py"] and d["integration"]["branch"] == "agent/x"
    assert d["evidence"][0]["integration"]["checks"][0]["name"] == "冲突检查"
    assert "当前轮集成检查通过，分支 agent/x，差异文件 1 个" in d["report"]["summary"]
    assert d["report"]["review"] == "通过" and d["report"]["test"] == "通过"


def test_failed_integration_blocks_completion(tmp_path):
    intg = {"status": "failed", "branch": "agent/x", "files": ["a.py"],
            "checks": [{"name": "合并检查", "status": "failed", "detail": "存在冲突"}], "error": "合并冲突"}
    d = passed_chain(tmp_path, intg)
    assert d["state"] == "abnormal" and d["delivery"] == "failed"
    assert not d["report"]["completed"] and "合并冲突" in d["error"]
    assert "未通过的检查：合并检查：存在冲突" in d["report"]["summary"]


def test_failed_check_overrides_passed_status(tmp_path):
    intg = {"status": "passed", "checks": [{"name": "单测", "status": "failed"}]}
    d = passed_chain(tmp_path, intg)
    assert d["integration"]["status"] == "failed" and not d["report"]["completed"]
    assert "单测未通过" in d["error"]


def test_legacy_and_malformed_records(tmp_path):
    record(tmp_path, 1, "lead", {"validation": "passed", "review_skipped": "独立审查已关闭"})
    d = main_detail.build(SimpleNamespace(home=tmp_path), key(1))
    assert d["integration"] is None and d["evidence"][0]["integration"] is None
    assert "独立审查未终审（独立审查已关闭）" in d["report"]["summary"]
    assert "测试通过" in d["report"]["summary"] and not d["report"]["completed"]
    assert main_detail.integration({"integration": {"status": "bogus"}}) is None
    assert main_detail.integration({"integration": "passed"}) is None
    norm = main_detail.integration({"integration": {"status": "skipped", "files": "a", "checks": [1, {"name": "x", "status": "?"}]}})
    assert norm == {"status": "skipped", "branch": "", "files": [], "checks": [{"name": "x", "status": None, "detail": ""}], "error": ""}


def test_missing_review_is_explicitly_unreviewed(tmp_path):
    record(tmp_path, 1, "lead", {"validation": "passed", "integration": {"status": "passed"}})
    d = main_detail.build(SimpleNamespace(home=tmp_path), key(1))
    assert d["report"]["review"].startswith("未终审") and not d["report"]["completed"]
