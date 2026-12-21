import json
from agent_hub import feedback, saver


def test_three_different_failures_stop_only_saver(tmp_path):
    previous = None
    for i in range(3):
        folder = tmp_path / f"20261221-123456-kiro-00000{i}"
        folder.mkdir()
        meta = dict(parent_id="p", retry_of=previous, saver=True)
        result = dict(status="failed", error=f"failure {i}")
        feedback.child_failure(folder, meta, result)
        assert ("retry_pause" in result) == (i == 2)
        (folder / "meta.json").write_text(json.dumps(meta))
        (folder / "result.json").write_text(json.dumps(result))
        previous = folder.name
    assert "KB-" in saver.knowledge("修复 MCP 初始化失败")
    report = dict(completed=False, test="未确认", review="未终审")
    saver.brief(dict(current_id="p",main_id="p",prompt="修复"), {"p":({"saver":True},{}),"child":(meta,result)},report)
    assert "三次执行失败" in report["brief"]


def test_handoff_includes_latest_review_issues():
    report = dict(test="通过", review="驳回", completed=False)
    saver.brief(dict(current_id="p", main_id="p", prompt="修复", review_id="r"),
                {"p": ({"saver": True}, {}), "r": ({}, {"review_issues": [
                    {"severity": "high", "file": "app.py", "line": 42, "problem": "验收遗漏"}]})}, report)
    assert "[high] app.py:42 验收遗漏" in report["brief"]
