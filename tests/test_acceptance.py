"""用户验收清单：冻结、继承、修订、逐项取证、送审复核和调度完成检查。全部使用假 CLI，不调用模型。"""
import json
import subprocess
import sys
from pathlib import Path

import pytest

from agent_hub import acceptance, hub, lifecycle, review, runner, scheduler
from agent_hub.config import Settings

# 假 Kiro 主控：按控制文件决定本轮输出哪种 hub_acceptance
FAKE_KIRO = r'''
import json, sys
from pathlib import Path
store = Path(__file__).parent / "sessions.json"
sessions = json.loads(store.read_text()) if store.exists() else []
if "--list-sessions" in sys.argv:
    print(json.dumps([{"sessions": sessions}])); sys.exit(0)
if "--resume-id" not in sys.argv:
    sessions.append({"sessionId": f"sess-{len(sessions) + 1}", "title": sys.argv[-1][:120]})
    store.write_text(json.dumps(sessions))
mode = (Path(__file__).parent / "mode").read_text().strip()
resume = "--resume-id" in sys.argv
print("\x1b[32m> 正在处理\x1b[0m")
print("## 结论\n完成\n## 需要用户决定的事项\n无")
rows = {"pass": [{"id": "A1", "passed": True, "evidence": "pytest -q: 3 passed"},
                 {"id": "A2", "passed": True, "evidence": "README.md:3"}],
        "noevidence": [{"id": "A1", "passed": True, "evidence": "pytest -q: 3 passed"},
                       {"id": "A2", "passed": True, "evidence": ""}],
        "fail": [{"id": "A1", "passed": False, "evidence": "1 failed"}]}.get(mode)
if rows is not None:
    # 模拟 Kiro 渲染：围栏被去掉，只剩标记行和 JSON
    print("hub_acceptance\n" + json.dumps({"items": rows}, ensure_ascii=False))
'''


@pytest.fixture
def s(tmp_path, monkeypatch):
    work = (tmp_path / "work").resolve()
    work.mkdir()
    ws = tmp_path / "ws"
    (ws / ".kiro/agents").mkdir(parents=True)
    (ws / ".kiro/agents/orchestrator.json").write_text("{}")
    fake = tmp_path / "bin" / "kiro.py"
    fake.parent.mkdir()
    fake.write_text(FAKE_KIRO)
    (fake.parent / "mode").write_text("pass")
    monkeypatch.delenv(hub.PARENT_ENV, raising=False)
    monkeypatch.setenv("AGENT_HUB_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("AGENT_HUB_REVIEW_MODE", "off")
    monkeypatch.setenv("AGENT_HUB_ENV_FILE", "/nonexistent")
    return Settings(home=tmp_path / "home", allowed_roots=(work,), kiro_cmd=[sys.executable, str(fake)],
                    kiro_workspace=ws, kiro_sandbox=False, review_mode="off", max_kiro_running=2)


def _mode(s, value):
    (Path(s.kiro_cmd[1]).parent / "mode").write_text(value)


def _meta(task_id, s):
    return json.loads((hub.task_path(task_id, s) / "meta.json").read_text(encoding="utf-8"))


async def _finish(task_id, s):
    for _ in range(12):
        info = await hub.wait(task_id, 5, s)
        if info["status"] != "running":
            return info
    raise AssertionError("任务没有结束")


ITEMS = ["pytest 全部通过", "README 写明用法"]


# ---------- 纯函数 ----------

def test_freeze_and_revise_rules():
    assert acceptance.freeze(None) is None and acceptance.freeze([" ", ""]) is None
    acc = acceptance.freeze([" pytest  全部通过 ", "README 写明用法", "pytest 全部通过"])
    assert acc == {"version": 1, "reason": "", "items": [{"id": "A1", "text": "pytest 全部通过"},
                                                         {"id": "A2", "text": "README 写明用法"}]}
    with pytest.raises(acceptance.AcceptanceError):
        acceptance.freeze("pytest")
    # 不传表示继承；内容不变不算修订
    assert acceptance.revise(acc, None) == (acc, False)
    assert acceptance.revise(acc, ITEMS) == (acc, False)
    # 删减或改写都必须写理由
    with pytest.raises(acceptance.AcceptanceError, match="理由"):
        acceptance.revise(acc, ["pytest 全部通过"])
    new, changed = acceptance.revise(acc, ["README 写明用法", "新增 lint 通过"], "用户改为 lint")
    assert changed and new["version"] == 2 and new["reason"] == "用户改为 lint"
    assert new["items"] == [{"id": "A2", "text": "README 写明用法"}, {"id": "A3", "text": "新增 lint 通过"}]


def test_merge_plan_keeps_user_items():
    acc = acceptance.freeze(ITEMS)
    plan = {"steps": [{"id": "S1", "title": "实现", "acceptance": "pytest -q"}], "acceptance": ["pytest 全部通过", "ruff"]}
    merged = acceptance.merge_plan(acc, plan)
    assert merged["items"][:2] == acc["items"] and merged["version"] == 1
    assert [i["id"] for i in merged["items"][2:]] == ["P-S1", "P-G2"]  # 与用户项重复的全局项不重复加入
    # 用户没有填清单时，双阶段也按计划强制冻结每步和全局验收
    forced = acceptance.merge_plan(None, plan)
    assert forced["version"] == 1 and forced["reason"] == ""
    assert [i["id"] for i in forced["items"]] == ["P-S1", "P-G1", "P-G2"]
    assert forced["items"][0]["text"] == "[S1] 实现：pytest -q" and forced["items"][2]["text"] == "ruff"
    assert acceptance.merge_plan(None, {"steps": [], "acceptance": []}) is None


def test_merge_plan_avoids_id_conflict_between_step_and_global():
    # 规划步骤 id 恰好是 G1 时，全局项跳过 P-G1，不会互相覆盖或静默丢项
    plan = {"steps": [{"id": "G1", "title": "a", "acceptance": "x"}, {"id": "G3", "title": "b", "acceptance": "y"}],
            "acceptance": ["g-one", "g-two", "g-three"]}
    merged = acceptance.merge_plan(None, plan)
    ids = [i["id"] for i in merged["items"]]
    assert ids == ["P-G1", "P-G3", "P-G2", "P-G4", "P-G5"] and len(set(ids)) == len(ids)
    assert [i["text"] for i in merged["items"][2:]] == ["g-one", "g-two", "g-three"]


def test_duplicate_evidence_id_cannot_pass():
    acc = acceptance.freeze(ITEMS)
    rows = [{"id": "A1", "passed": False, "evidence": "1 failed"}, {"id": "A1", "passed": True, "evidence": "ok"},
            {"id": "A2", "passed": True, "evidence": "README:1"}]
    out, err = acceptance.evaluate(acc, "```hub_acceptance\n" + json.dumps({"items": rows}) + "\n```")
    assert "证据 id 重复：A1" in err and out["items"][0]["passed"] is False and out["items"][1]["passed"] is True
    rows[0]["passed"] = True  # 两条都声称通过也不行
    assert "证据 id 重复：A1" in acceptance.evaluate(acc, "```hub_acceptance\n" + json.dumps({"items": rows}) + "\n```")[1]


def test_evaluate_requires_every_item_with_evidence():
    acc = acceptance.freeze(ITEMS)
    ok = "## 结论\n```hub_acceptance\n" + json.dumps({"items": [
        {"id": "A1", "passed": True, "evidence": "pytest: ok"}, {"id": "A2", "passed": True, "evidence": "README:1"}]}) + "\n```"
    out, err = acceptance.evaluate(acc, ok)
    assert err == "" and all(i["passed"] for i in out["items"]) and out["items"][0]["evidence"] == "pytest: ok"
    # 缺证据、缺项、未通过、没有块都不能完成
    out, err = acceptance.evaluate(acc, ok.replace('"README:1"', '"  "'))
    assert "缺少证据：A2" in err and out["items"][1]["passed"] is False
    _, err = acceptance.evaluate(acc, '```hub_acceptance\n{"items": [{"id": "A1", "passed": false, "evidence": "x"}]}\n```')
    assert "未通过：A1；缺少证据：A2" in err
    _, err = acceptance.evaluate(acc, "## 结论\n全部完成")
    assert "hub_acceptance" in err
    # 只认最后一个块：前面通过、最后未通过时不能完成
    _, err = acceptance.evaluate(acc, ok + '\n```hub_acceptance\n{"items": []}\n```')
    assert err
    # Kiro 渲染去掉围栏
    bare = "## 结论\nhub_acceptance\n" + json.dumps({"items": [
        {"id": "A1", "passed": True, "evidence": "e"}, {"id": "A2", "passed": True, "evidence": "e"}]})
    assert acceptance.evaluate(acc, bare)[1] == ""
    assert acceptance.evaluate(acc, bare.replace("hub_acceptance","hub_acceptance JSON"))[1] == ""
    assert acceptance.evaluate(acc, bare.replace("hub_acceptance","hub_acceptance example"))[1]


def test_review_prompt_includes_checklist_and_evidence(tmp_path):
    acc = acceptance.freeze(ITEMS)
    evidence, _ = acceptance.evaluate(acc, '```hub_acceptance\n{"items": [{"id": "A1", "passed": true, "evidence": "pytest ok"}]}\n```')
    text = review.build_prompt("任务", tmp_path, {"head": "abc"}, {"untracked": [], "truncated": False, "diff": "x"},
                               acc, evidence)
    assert "用户验收清单（第 1 版）" in text and "pytest ok" in text and "A2：README 写明用法" in text
    assert "无记录" not in text and "未通过" in text  # A2 没有证据
    assert "用户验收清单" not in review.build_prompt("任务", tmp_path, {"head": "abc"},
                                                     {"untracked": [], "truncated": False, "diff": "x"})


def test_delivery_blocks_failed_acceptance_stale_review_and_incomplete_schedule(tmp_path):
    lead = tmp_path / "lead"
    base = {"status": "succeeded", "validation": "passed"}
    read = lambda d: {"status": "succeeded", "verdict_value": "pass", "review_stale": "送审后代码已变更"}
    assert lifecycle.delivery(lead, {**base, "review_id": "r"}, read) == "unverified"
    acc = {"version": 1, "reason": "", "items": [{"id": "A1", "text": "t", "passed": True, "evidence": ""}]}
    assert lifecycle.delivery(lead, {**base, "acceptance": acc}, read) == "failed"
    acc["items"][0]["evidence"] = "ok"
    assert lifecycle.delivery(lead, {**base, "acceptance": acc}, read) == "passed"
    assert lifecycle.delivery(lead, {**base, "incomplete_nodes": ["N2"]}, read) == "failed"


def test_schedule_incomplete(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(scheduler, "incomplete", lambda d: calls.append(d) or ["N2", "N3"])
    assert runner._schedule_incomplete(tmp_path) == [] and calls == []  # 没有 schedule.json 不调用
    (tmp_path / "schedule.json").write_text("{}")
    assert runner._schedule_incomplete(tmp_path) == ["N2", "N3"] and calls == [tmp_path]
    monkeypatch.setattr(scheduler, "incomplete", lambda d: [])
    assert runner._schedule_incomplete(tmp_path) == []
    monkeypatch.setattr(scheduler, "incomplete", lambda d: 1 / 0)
    assert runner._schedule_incomplete(tmp_path)[0].startswith("无法读取调度状态")


def test_review_stale_detects_code_change_after_submission(s, monkeypatch):
    work = s.allowed_roots[0]
    for args in (["init", "-q"], ["config", "user.email", "t@t"], ["config", "user.name", "t"]):
        subprocess.run(["git", "-C", str(work), *args], check=True)
    (work / "a.py").write_text("x = 1\n")
    subprocess.run(["git", "-C", str(work), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(work), "commit", "-qm", "init"], check=True)
    base = review.baseline(work)
    (work / "a.py").write_text("x = 2\n")
    digest = review.collect_changes(work, base)["digest"]
    root = hub.tasks_dir(s)
    for name, meta in (("20260101-000000-kiro-aaaaaa", {"cwd": str(work), "git_base": base}),
                       ("20260101-000001-claude-bbbbbb", {"review_of": "20260101-000000-kiro-aaaaaa", "review_digest": digest})):
        (root / name).mkdir(parents=True)
        (root / name / "meta.json").write_text(json.dumps(meta))
    assert hub.review_stale("20260101-000001-claude-bbbbbb", s) == ""
    (work / "a.py").write_text("x = 3\n")
    assert "已阻断交付" in hub.review_stale("20260101-000001-claude-bbbbbb", s)
    # 复核异常不能默认通过：原任务缺基线、原任务不存在、计算摘要出错
    meta_file = root / "20260101-000000-kiro-aaaaaa" / "meta.json"
    meta_file.write_text(json.dumps({"cwd": str(work)}))
    assert "无法复核" in hub.review_stale("20260101-000001-claude-bbbbbb", s)
    meta_file.write_text(json.dumps({"cwd": str(work), "git_base": base}))
    monkeypatch.setattr(review, "collect_changes", lambda *a: 1 / 0)
    assert "ZeroDivisionError" in hub.review_stale("20260101-000001-claude-bbbbbb", s)
    (root / "20260101-000001-claude-bbbbbb" / "meta.json").write_text(json.dumps(
        {"review_of": "20260101-000009-kiro-ffffff", "review_digest": digest}))
    assert "无法复核" in hub.review_stale("20260101-000001-claude-bbbbbb", s)
    # 旧记录没有送审摘要：保持原行为
    (root / "20260101-000001-claude-bbbbbb" / "meta.json").write_text(json.dumps({"review_of": "x"}))
    assert hub.review_stale("20260101-000001-claude-bbbbbb", s) == ""


# ---------- 端到端：派发、取证、续跑 ----------

async def test_acceptance_only_from_web_controller(s):
    cwd = str(s.allowed_roots[0])
    with pytest.raises(hub.HubError, match="验收清单"):
        hub.delegate("dsh", "x", cwd, None, s, source="mcp", acceptance=ITEMS)
    with pytest.raises(hub.HubError, match="验收清单"):
        hub.delegate("kiro", "x", cwd, None, s, source="autofix", acceptance=ITEMS)
    with pytest.raises(hub.HubError, match="字符串数组"):
        hub.delegate("kiro", "x", cwd, None, s, source="web", acceptance="pytest")


async def test_no_checklist_keeps_single_stage_behaviour(s):
    _mode(s, "none")
    t = hub.delegate("kiro", "普通任务", str(s.allowed_roots[0]), None, s, source="web")
    meta = _meta(t["task_id"], s)
    assert "acceptance" not in meta and "hub_acceptance" not in meta["argv"][-1]
    r = await _finish(t["task_id"], s)
    assert r["status"] == "succeeded" and "acceptance" not in r


async def test_missing_evidence_fails_then_continue_inherits_and_regathers(s):
    _mode(s, "noevidence")
    t = hub.delegate("kiro", "实现功能", str(s.allowed_roots[0]), None, s, source="web", acceptance=ITEMS)
    meta = _meta(t["task_id"], s)
    assert meta["acceptance"] == acceptance.freeze(ITEMS)
    assert "hub_acceptance" in meta["argv"][-1] and "A2：README 写明用法" in meta["argv"][-1]
    r = await _finish(t["task_id"], s)
    assert r["status"] == "failed" and "缺少证据：A2" in r["error"]
    assert r["acceptance"]["items"][1] == {"id": "A2", "text": "README 写明用法", "passed": False, "evidence": ""}
    assert "review_id" not in r

    # 续跑：不能自动降低；不带理由的修订被拒绝
    with pytest.raises(hub.HubError, match="理由"):
        hub.continue_task(t["task_id"], "继续", None, s, acceptance=["pytest 全部通过"])
    with pytest.raises(hub.HubError, match="修订验收清单"):
        hub.continue_task(t["task_id"], "继续", None, s, source="autofix", acceptance=["pytest 全部通过"])
    # 直接伪造续跑信息也不能降级
    with pytest.raises(hub.HubError, match="不能自动降低"):
        hub.delegate("kiro", "x", str(s.allowed_roots[0]), None, s, source="autofix",
                     continue_info={"task_id": t["task_id"], "session_id": "s", "agent_root": t["task_id"],
                                    "acceptance": None})

    _mode(s, "pass")
    again = hub.continue_task(t["task_id"], "补齐证据", None, s)
    ameta = _meta(again["task_id"], s)
    assert ameta["acceptance"] == meta["acceptance"] and "acceptance_history" not in ameta
    assert "hub_acceptance" in ameta["argv"][-1] and "重新取证" in ameta["argv"][-1]
    r2 = await _finish(again["task_id"], s)
    assert r2["status"] == "succeeded", r2
    assert all(i["passed"] and i["evidence"] for i in r2["acceptance"]["items"])


async def test_user_revision_bumps_version_and_keeps_history(s):
    _mode(s, "fail")
    t = hub.delegate("kiro", "实现功能", str(s.allowed_roots[0]), None, s, source="web", acceptance=ITEMS)
    r = await _finish(t["task_id"], s)
    assert r["status"] == "failed" and "未通过：A1；缺少证据：A2" in r["error"]

    _mode(s, "pass")
    again = hub.continue_task(t["task_id"], "继续", None, s, acceptance=["pytest 全部通过", "README 写明用法", "补 changelog"],
                              acceptance_reason="用户追加 changelog")
    meta = _meta(again["task_id"], s)
    assert meta["acceptance"]["version"] == 2 and meta["acceptance"]["reason"] == "用户追加 changelog"
    assert [i["id"] for i in meta["acceptance"]["items"]] == ["A1", "A2", "A3"]
    assert meta["acceptance_history"] == [acceptance.freeze(ITEMS)]
    r2 = await _finish(again["task_id"], s)
    # 新增的 A3 本轮没有取证，不能完成
    assert r2["status"] == "failed" and "A3" in r2["error"]
    third = hub.continue_task(again["task_id"], "继续", None, s)  # 继承第 2 版，历史保留
    tmeta = _meta(third["task_id"], s)
    assert tmeta["acceptance"]["version"] == 2 and tmeta["acceptance_history"] == [acceptance.freeze(ITEMS)]
    await _finish(third["task_id"], s)


async def test_two_stage_freezes_before_planning_and_merges_plan(s):
    work = s.allowed_roots[0]
    # 规划前冻结：用户清单写进规划者参数；监工合并执行计划每步和全局验收，用户项保持不变
    planner_id = "20260101-000000-codex-cccccc"
    pdir = hub.tasks_dir(s) / planner_id
    pdir.mkdir(parents=True)
    frozen = acceptance.freeze(ITEMS)
    (pdir / "meta.json").write_text(json.dumps({
        "id": planner_id, "worker": "codex", "prompt": "实现功能", "cwd": str(work), "role": "planner",
        "created_at": 0, "stage": {"worker": "kiro", "preferred_worker": "auto", "reviewer": "auto",
                                   "economy": False, "timeout_s": 600, "acceptance": frozen}}))
    (pdir / "result.json").write_text(json.dumps({"status": "succeeded"}))
    plan = {"summary": "", "steps": [{"id": "S1", "title": "实现", "owner": "auto", "files": [], "depends_on": [],
                                      "acceptance": "pytest -q"}], "acceptance": ["ruff check"], "risks": []}
    started = hub.start_supervisor(planner_id, plan, s)
    assert "supervisor_id" in started, started
    meta = _meta(started["supervisor_id"], s)
    assert meta["acceptance"]["items"][:2] == frozen["items"] and meta["acceptance"]["version"] == 1
    assert [i["id"] for i in meta["acceptance"]["items"][2:]] == ["P-S1", "P-G1"]
    assert "P-S1" in meta["argv"][-1] and "hub_acceptance" in meta["argv"][-1]
    await _finish(started["supervisor_id"], s)


async def test_two_stage_without_user_checklist_still_freezes_plan(s):
    planner_id = "20260101-000000-codex-dddddd"
    pdir = hub.tasks_dir(s) / planner_id
    pdir.mkdir(parents=True)
    (pdir / "meta.json").write_text(json.dumps({
        "id": planner_id, "worker": "codex", "prompt": "实现功能", "cwd": str(s.allowed_roots[0]), "role": "planner",
        "created_at": 0, "stage": {"worker": "kiro", "preferred_worker": "auto", "reviewer": "auto",
                                   "economy": False, "timeout_s": 600}}))
    (pdir / "result.json").write_text(json.dumps({"status": "succeeded"}))
    plan = {"summary": "", "steps": [{"id": "S1", "title": "实现", "owner": "auto", "files": [], "depends_on": [],
                                      "acceptance": "pytest -q"}], "acceptance": ["ruff check"], "risks": []}
    started = hub.start_supervisor(planner_id, plan, s)
    meta = _meta(started["supervisor_id"], s)
    assert [i["id"] for i in meta["acceptance"]["items"]] == ["P-S1", "P-G1"] and meta["acceptance"]["version"] == 1
    assert "hub_acceptance" in meta["argv"][-1]
    r = await _finish(started["supervisor_id"], s)
    # 假主控只报了 A1/A2，计划项没有取证，不能完成
    assert r["status"] == "failed" and "P-S1" in r["error"] and "P-G1" in r["error"]
    d = hub.detail(started["supervisor_id"], s)
    assert d["acceptance"] == meta["acceptance"] and d["acceptance_result"]["items"][0]["passed"] is False


async def test_detail_returns_full_checklist_even_on_failure(s):
    _mode(s, "fail")
    t = hub.delegate("kiro", "实现功能", str(s.allowed_roots[0]), None, s, source="web", acceptance=ITEMS)
    r = await _finish(t["task_id"], s)
    assert r["status"] == "failed"
    d = hub.detail(t["task_id"], s)
    assert d["acceptance"] == acceptance.freeze(ITEMS)  # 冻结的原始完整清单
    assert [i["id"] for i in d["acceptance_result"]["items"]] == ["A1", "A2"]
    assert d["acceptance_result"]["items"][0]["evidence"] == "1 failed"
    # 单阶段无清单：字段为空，行为不变
    _mode(s, "none")
    plain = hub.delegate("kiro", "普通任务", str(s.allowed_roots[0]), None, s, source="web")
    await _finish(plain["task_id"], s)
    d = hub.detail(plain["task_id"], s)
    assert d["acceptance"] is None and d["acceptance_result"] is None


async def test_detail_does_not_show_stale_pass_as_final_verdict(s):
    _mode(s, "pass")
    t = hub.delegate("kiro", "实现功能", str(s.allowed_roots[0]), None, s, source="web", acceptance=ITEMS)
    r = await _finish(t["task_id"], s)
    assert r["status"] == "succeeded", r
    review_id = "20990101-000000-claude-eeeeee"
    rdir = hub.tasks_dir(s) / review_id
    rdir.mkdir()
    verdict = '```json\n{"verdict": "pass", "summary": "ok", "issues": []}\n```'
    (rdir / "stdout.log").write_text(json.dumps({"type": "result", "is_error": False, "result": verdict}))
    (rdir / "meta.json").write_text(json.dumps({"id": review_id, "worker": "claude", "cwd": str(s.allowed_roots[0]),
                                                "review_of": t["task_id"], "prompt": "审查", "argv": [],
                                                "timeout_s": 60, "created_at": 0, "source": "review"}))
    (rdir / "result.json").write_text(json.dumps({"status": "succeeded", "verdict_value": "pass",
                                                  "review_stale": "送审后代码已变更，裁判结论已过期，已阻断交付"}))
    result_file = hub.task_path(t["task_id"], s) / "result.json"
    result_file.write_text(json.dumps({**json.loads(result_file.read_text()), "review_id": review_id,
                                       "validation": "passed"}))
    d = hub.detail(t["task_id"], s)
    assert d["delivery"] == "unverified" and "已过期" in d["review_stale"]
    assert d["review"]["verdict"] is None and "已过期" in d["review"]["review_stale"]
    assert d["review"]["stale_verdict"]["verdict"] == "pass"
    # 复核正常时仍显示原结论
    (rdir / "result.json").write_text(json.dumps({"status": "succeeded", "verdict_value": "pass"}))
    d = hub.detail(t["task_id"], s)
    assert d["delivery"] == "passed" and d["review"]["verdict"]["verdict"] == "pass" and "review_stale" not in d["review"]


async def test_schedule_key_only_for_mcp_children_and_unique_per_parent(s, monkeypatch):
    from dataclasses import replace
    s = replace(s, dsh_cmd=[sys.executable, str(Path(__file__).with_name("fake_worker.py"))], max_running=5)
    cwd = str(s.allowed_roots[0])
    with pytest.raises(hub.HubError, match="schedule_key"):
        hub.delegate("kiro", "x", cwd, None, s, source="web", schedule_key="N1")
    with pytest.raises(hub.HubError, match="schedule_key"):
        hub.delegate("dsh", "x", cwd, None, s, source="mcp", schedule_key="N1")  # 没有主控
    parent = "20261221-110000-codex-abcdef"
    other = "20261221-110001-codex-abcdee"
    for name in (parent, other):
        d = hub.tasks_dir(s) / name
        d.mkdir(parents=True)
        (d / "meta.json").write_text(json.dumps({"worker": "codex", "role": "lead", "cwd": cwd, "agent_root": name}))
    monkeypatch.setenv(hub.PARENT_ENV, parent)
    with pytest.raises(hub.HubError, match="schedule_key"):
        hub.delegate("dsh", "x", cwd, None, s, source="mcp", schedule_key=3)
    with pytest.raises(hub.HubError, match="控制字符"):
        hub.delegate("dsh", "x", cwd, None, s, source="mcp", schedule_key="N\n1")
    plain = hub.delegate("dsh", "x", cwd, None, s, source="mcp", schedule_key="  ")  # 空键等于不传
    assert "schedule_key" not in _meta(plain["task_id"], s)
    t = hub.delegate("dsh", "x", cwd, None, s, source="mcp", schedule_key=" N1 ")
    assert _meta(t["task_id"], s)["schedule_key"] == "N1"
    await _finish(t["task_id"], s)
    with pytest.raises(hub.HubError, match="已由子任务 " + t["task_id"]):
        hub.delegate("dsh", "y", cwd, None, s, source="mcp", schedule_key="N1")
    t2 = hub.delegate("dsh", "y", cwd, None, s, source="mcp", schedule_key="N2")
    assert _meta(t2["task_id"], s)["schedule_key"] == "N2"
    # 另一个主控可以用同名键
    monkeypatch.setenv(hub.PARENT_ENV, other)
    t3 = hub.delegate("dsh", "x", cwd, None, s, source="mcp", schedule_key="N1")
    assert _meta(t3["task_id"], s)["schedule_key"] == "N1"
    for tid in (plain["task_id"], t2["task_id"], t3["task_id"]):
        await _finish(tid, s)


def test_kiro_rendered_acceptance_preserves_other_text():
    from agent_hub import workers, decisions
    raw = '待确认事项\n> hub_acceptance JSON\n\033[0m{"items":[{"id":"A1","passed":true,"evidence":"检查完成"}]}\n'
    report = workers.parse_output("kiro", raw)["text"]
    assert not acceptance.evaluate(acceptance.freeze(["检查"]), report)[1]
    assert decisions._strip_acceptance(report).strip() == "待确认事项"
    assert not acceptance.parse(workers.parse_output("kiro",raw+"未完成")["text"])
