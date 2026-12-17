import json
from types import SimpleNamespace

from agent_hub import main_tasks, timeline


def key(n, worker="dsh"):
    return f"20261217-120000-{worker}-{n:06x}"


def record(home, tid, role="worker", result=None, *, write_result=True, **fields):
    folder = home / "tasks" / tid
    folder.mkdir(parents=True)
    meta = {"id": tid, "worker": tid.split("-")[2], "role": role, "prompt": "任务", "cwd": "/proj",
            "created_at": 1, **fields}
    (folder / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
    if write_result:
        body = {"status": "succeeded"}
        body.update(result or {})
        (folder / "result.json").write_text(json.dumps(body), encoding="utf-8")
    return folder


def files(home):
    return {path: (path.stat().st_mtime_ns, path.read_bytes()) for path in home.rglob("*") if path.is_file()}


def test_timeline_follows_plan_dispatch_retry_review_and_revision(tmp_path):
    planner, lead = key(1, "codex"), key(2, "kiro")
    done, failed, retry = key(3), key(4), key(5)
    review, fix, nxt, running = key(6, "claude"), key(7, "kiro"), key(8, "kiro"), key(9, "workbuddy")
    record(tmp_path, planner, "planner", {"finished_at": 110, "supervisor_id": lead, "execution_plan": {
        "summary": "先改价格表", "steps": [{"id": "S1"}]}}, created_at=100, prompt="规划价格表")
    record(tmp_path, lead, "lead", {"finished_at": 200, "validation": "passed", "review_id": review,
                                    "needs_human": True}, created_at=120, prompt="实现价格表",
           agent_root=lead, planner_id=planner)
    record(tmp_path, done, result={"finished_at": 150}, created_at=130, parent_id=lead, prompt="首页布局")
    record(tmp_path, failed, result={"status": "failed", "finished_at": 155, "error": "第一次失败"},
           created_at=140, parent_id=lead, prompt="导航栏")
    record(tmp_path, retry, result={"finished_at": 175}, created_at=165, parent_id=lead, retry_of=failed,
           isolated_child=True, prompt="重试导航")
    record(tmp_path, review, "review", {"finished_at": 210, "verdict_value": "fail", "autofix_id": fix,
                                        "needs_human": True}, created_at=201, review_of=lead, review_root=lead,
           prompt="审查价格表")
    record(tmp_path, fix, "lead", {"status": "failed", "finished_at": 230, "validation": "failed",
                                   "error": "验收未通过: pytest"}, created_at=211, source="autofix", fix_round=1,
           continue_of=lead, agent_root=lead, prompt="按审查修复")
    record(tmp_path, nxt, "lead", None, write_result=False, created_at=240, source="web", adopts=lead,
           continue_of=fix, agent_root=lead, prompt="接手未完成的子任务")
    record(tmp_path, running, None, write_result=False, created_at=245, parent_id=nxt, prompt="移动端适配")
    (tmp_path / "tasks" / lead / "handover").write_text(nxt + "\n", encoding="utf-8")
    plan = {"version": 1, "chain": lead, "revision": 4, "created_at": 120, "updated_at": 250,
            "goal": "实现价格表", "requirements": [{"text": "保留月付", "task_id": nxt, "at": 240}]}
    folder = tmp_path / "tasks" / lead / "plan"
    folder.mkdir()
    (folder / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
    state = {"version": 1, "chain": lead, "lead": lead, "config": {}, "started_at": 120, "stopped_at": None,
             "stop_reason": None, "last_tick": 198, "ticks": 2, "seq": 3, "delivered_seq": 0, "tasks": {},
             "open": {}, "notified": {}, "last_progress_at": 190, "last_check": None, "recovered": [],
             "events": [
                 {"seq": 1, "at": 121, "kind": "round_started", "message": "主控开始巡检", "task_id": lead,
                  "lead": lead, "suppressed": False},
                 {"seq": 2, "at": 190, "kind": "repeated_failures", "message": "已有 3 个子任务失败、超时或丢失",
                  "task_id": None, "lead": lead, "suppressed": False},
                 {"seq": 3, "at": 198, "kind": "all_children_done", "message": "2 个子任务都已结束，等待主控整合",
                  "task_id": None, "lead": lead, "suppressed": False}]}
    patrol_dir = tmp_path / "tasks" / lead / "patrol"
    patrol_dir.mkdir()
    (patrol_dir / "patrol.json").write_text(json.dumps(state), encoding="utf-8")
    (tmp_path / "tasks" / lead / "stdout.log").write_text("日志全文不应进入时间线\n" * 50, encoding="utf-8")

    settings = SimpleNamespace(home=tmp_path)
    row, = [item for item in main_tasks.rebuild(settings)["tasks"] if item["main_id"] == planner]
    row["attempts"].append({"task_id": key(99), "created_at": 0, "finished_at": 0, "role": "worker"})
    before = files(tmp_path)
    events = timeline.build(row, settings)
    assert events == timeline.build(row, settings)
    assert before == files(tmp_path)
    assert [set(item) for item in events] == [{"id", "at", "task_id", "kind", "title", "detail"}] * len(events)
    assert [(item["at"], item["kind"], item["title"], item["task_id"]) for item in events] == [
        (100, "plan", "开始规划", planner), (110, "plan", "规划完成", planner), (110, "finish", "执行完成", planner),
        (120, "dispatch", "派发主控", lead), (130, "dispatch", "派发执行", done), (140, "dispatch", "派发执行", failed),
        (150, "finish", "执行完成", done), (155, "finish", "执行失败", failed), (165, "retry", "重试执行", retry),
        (175, "finish", "执行完成", retry), (190, "patrol", "子任务反复失败", lead), (198, "integrate", "等待集成", lead),
        (200, "integrate", "已集成", retry), (200, "test", "测试通过", lead), (200, "finish", "执行完成", lead),
        (201, "dispatch", "派发审查", review), (210, "review", "审查驳回", review), (210, "finish", "执行完成", review),
        (211, "autofix", "自动返工", fix), (230, "test", "测试未通过", fix), (230, "finish", "执行失败", fix),
        (240, "dispatch", "续接主控", nxt), (240, "handover", "移交主控", nxt), (245, "dispatch", "派发执行", running),
        (250, "revision", "计划修订", lead)]
    by_id = {item["id"]: item for item in events}
    assert len(by_id) == len(events)
    assert by_id[f"plan:{planner}:done"]["detail"] == "先改价格表"
    assert "第一次失败" in by_id[f"finish:{failed}"]["detail"]
    assert by_id[f"autofix:{fix}"]["detail"] == "第 1 轮"
    assert by_id[f"revision:{lead}:4"]["detail"] == "当前可见 r4：实现价格表"
    assert by_id[f"handover:{lead}:{nxt}"]["detail"] == f"从 {lead} 接管子任务"
    assert all(item["at"] > 0 for item in events)
    assert all(item["kind"] != "decision" for item in events)
    assert not any("日志全文" in item["detail"] for item in events)


def test_timeline_records_failed_integration_and_skips_bad_sidecars(tmp_path):
    lead, child, other = key(1, "kiro"), key(2), key(3, "kiro")
    record(tmp_path, lead, "lead", {"status": "failed", "finished_at": 20, "review_skipped": "没有代码改动",
                                    "needs_human": True, "unintegrated_children": {child: "old.py 尚未整合到主工作区"}},
           created_at=10, agent_root=lead, prompt="整合结果")
    record(tmp_path, child, result={"finished_at": 15}, created_at=12, parent_id=lead, isolated_child=True)
    record(tmp_path, other, "lead", None, write_result=False, created_at=30, adopts=lead, agent_root=lead)
    (tmp_path / "tasks" / lead / "handover").write_text("不是任务编号", encoding="utf-8")
    (tmp_path / "tasks" / lead / "plan").mkdir()
    (tmp_path / "tasks" / lead / "patrol").mkdir()
    (tmp_path / "tasks" / lead / "plan" / "plan.json").write_text("{", encoding="utf-8")
    (tmp_path / "tasks" / lead / "patrol" / "patrol.json").write_text("{", encoding="utf-8")
    settings = SimpleNamespace(home=tmp_path)
    row, = main_tasks.rebuild(settings)["tasks"]
    before = files(tmp_path)
    events = timeline.build(row, settings)
    assert before == files(tmp_path)
    assert [(item["kind"], item["title"], item["task_id"]) for item in events] == [
        ("dispatch", "派发主控", lead), ("dispatch", "派发执行", child), ("finish", "执行完成", child),
        ("integrate", "集成未完成", child), ("review", "跳过审查", lead), ("finish", "执行失败", lead),
        ("dispatch", "派发主控", other)]
    failed = next(item for item in events if item["kind"] == "integrate")
    assert failed["at"] == 20 and "尚未整合" in failed["detail"]
    assert timeline.build({"attempts": [None, {"task_id": "bad"}]}, settings) == []
    assert timeline.build({}, settings) == []


def test_direct_execution_and_missing_times_add_nothing_invented(tmp_path):
    direct = key(1, "codex")
    broken = key(2, "dsh")
    record(tmp_path, direct, result={"finished_at": 8}, created_at=5, prompt="直接改文档")
    record(tmp_path, broken, result={"status": "succeeded", "finished_at": True}, created_at=None)
    settings = SimpleNamespace(home=tmp_path)
    rows = {item["main_id"]: item for item in main_tasks.rebuild(settings)["tasks"]}
    direct_events = timeline.build(rows[direct], settings)
    assert [(item["kind"], item["title"]) for item in direct_events] == [
        ("dispatch", "直接派发"), ("finish", "执行完成")]
    assert direct_events[0]["detail"] == "Codex：直接改文档"
    assert timeline.build(rows[broken], settings) == []
