"""B4：Runner 收尾步骤。顺序固定，规划者、主控、执行者、裁判各自走对应分支；缺证据、未合入、
审查过期不能完成；追加需求在结果发布后投递且只投递一次。"""
import ast
import inspect
import json
import signal
import sys
from pathlib import Path

import pytest

from agent_hub import runner
from agent_hub.execution import finish

LEAD = "20261223-130000-kiro-aaaaaa"


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """临时数据目录；不送审，避免触碰真实 Hub。"""
    monkeypatch.setenv("AGENT_HUB_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("AGENT_HUB_ENV_FILE", "/nonexistent")
    monkeypatch.delenv("AGENT_HUB_PARENT_TASK", raising=False)
    monkeypatch.setattr(runner, "_start_review", lambda *a: {"review_skipped": "测试不送审"})
    old = signal.getsignal(signal.SIGTERM)
    yield
    signal.signal(signal.SIGTERM, old)


def _task(tmp_path, tid=LEAD, code="print('done')", **extra):
    folder = tmp_path / "home" / "tasks" / tid
    folder.mkdir(parents=True)
    meta = {"id": tid, "worker": tid.split("-")[2], "argv": [sys.executable, "-c", code], "cwd": str(tmp_path),
            "timeout_s": 30, "prompt": "x", **extra}
    (folder / "meta.json").write_text(json.dumps(meta))
    return folder


def _result(folder):
    return json.loads((folder / "result.json").read_text())


def test_run_calls_every_step_in_declared_order():
    tree = ast.parse(inspect.getsource(runner.run))
    calls = [n.func.attr for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
             and isinstance(n.func.value, ast.Name) and n.func.value.id == "finish" and n.func.attr != "context"]
    assert calls == [f.__name__ for f in finish.STEPS]


@pytest.mark.parametrize("role", ["worker", "planner", "lead", "review"])
def test_each_role_runs_all_steps_once(tmp_path, monkeypatch, role):
    seen = []
    for step in finish.STEPS:
        monkeypatch.setattr(finish, step.__name__, lambda ctx, deps, _s=step: (seen.append(_s.__name__), _s(ctx, deps)))
    monkeypatch.setattr(runner, "_finish_planning", lambda d, m, r: {"planned": True})
    monkeypatch.setattr(runner, "_finish_children", lambda d: {})
    extra = {"worker": {"role": "worker", "parent_id": LEAD}, "planner": {"role": "planner"}, "lead": {"role": "lead"},
             "review": {"role": "review", "review_of": "20261223-120000-kiro-bbbbbb"}}[role]
    tid = "20261223-130000-dsh-dddddd" if role == "worker" else LEAD  # 无 role 的 kiro 记录按主控处理
    folder = _task(tmp_path, tid=tid, **extra)
    assert runner.run(folder) == 0
    assert seen == [f.__name__ for f in finish.STEPS]
    result = _result(folder)
    if role == "planner":
        assert result["planned"] is True
    elif role == "review":  # 输出不是审查结论：不能当作通过
        assert result["status"] == "failed" and "审查结论格式无效" in result["error"]
    else:
        assert result["status"] == "succeeded"


def test_lead_without_acceptance_evidence_fails(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "_finish_children", lambda d: {})
    folder = _task(tmp_path, role="lead", acceptance={"version": 1, "reason": "", "items": [{"id": "A1", "text": "x"}]})
    runner.run(folder)
    result = _result(folder)
    assert result["status"] == "failed" and result["acceptance"]


def test_lead_with_unintegrated_child_fails(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "_finish_children", lambda d: {"unintegrated_children": {"c1": "未合入"}})
    folder = _task(tmp_path, role="lead")
    runner.run(folder)
    result = _result(folder)
    assert result["status"] == "failed" and "无法确认子任务已整合" in result["error"]


def test_stale_review_does_not_trigger_rework(tmp_path, monkeypatch):
    from agent_hub import workers
    verdict = {"verdict": "pass", "issues": []}
    monkeypatch.setattr(workers, "parse_output", lambda w, t: {"text": "ok", "extra": {"verdict": verdict, "is_error": False}})
    monkeypatch.setattr(runner, "_review_stale", lambda tid, s: "src/a.py 在审查后被修改")
    monkeypatch.setattr(runner, "_after_review", lambda tid, s: pytest.fail("过期审查不能返工或交付"))
    folder = _task(tmp_path, tid="20261223-130000-claude-cccccc", role="review", review_of=LEAD)
    runner.run(folder)
    result = _result(folder)
    assert "review_stale" in result, result
    assert result["review_stale"] == "src/a.py 在审查后被修改" and result["verdict_value"] == "pass"


def test_change_delivered_once_after_publish(tmp_path, monkeypatch):
    from agent_hub import changes
    monkeypatch.setattr(runner, "_finish_children", lambda d: {})
    monkeypatch.setattr(runner, "_start_review", lambda *a: pytest.fail("追加需求待续接时跳过本轮终审"))
    calls = []
    folder = _task(tmp_path, role="lead", main_id=LEAD)
    pending = tmp_path / "home" / "changes" / LEAD / "changes.json"
    pending.parent.mkdir(parents=True)
    pending.write_text("{}")
    monkeypatch.setattr(changes, "queued", lambda path: path == pending)
    monkeypatch.setattr(changes, "deliver", lambda s, main, tid: calls.append((main, tid, (folder / "result.json").exists())))
    runner.run(folder)
    assert calls == [(LEAD, LEAD, True)]
    assert _result(folder)["review_skipped"].startswith("已确认追加需求")


def test_deps_cover_runner_names_and_hub_hooks(monkeypatch):
    deps = runner._finish_deps()
    assert set(vars(deps)) == set(finish.DEPS) | set(finish.HOOKS)
    marker = lambda d: {"marker": True}  # noqa: E731
    monkeypatch.setattr(runner, "_finish_children", marker)
    assert runner._finish_deps()._finish_children is marker


def test_finish_does_not_import_entrypoints():
    tree = ast.parse(Path(finish.__file__).read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        names = []
        if isinstance(node, ast.ImportFrom):
            names = (node.module or "").split(".") + [a.name for a in node.names]
        elif isinstance(node, ast.Import):
            names = [p for a in node.names for p in a.name.split(".")]
        assert not {"hub", "runner", "server", "web"} & set(names), ast.dump(node)


def test_result_records_phase_timing(tmp_path):
    """F4：结果记录排队、准备、执行、收尾的分界时间，真实验收据此计算实际并发。"""
    folder = _task(tmp_path, tid="20261223-130000-dsh-eeeeee", code="import time; time.sleep(0.3)",
                   role="worker", created_at=__import__("time").time())
    runner.run(folder)
    result = _result(folder)
    t = result["timing"]
    assert t["runner_started_at"] <= t["worker_started_at"] < t["worker_exited_at"] <= result["finished_at"]
    assert t["worker_exited_at"] - t["worker_started_at"] >= 0.3


def test_change_delivery_failure_does_not_rewrite_result(tmp_path, monkeypatch):
    """Plan3 C7：追加需求续接失败时不改写已发布的 result.json，失败单独记入 deliveries.json，主任务上可见。"""
    from types import SimpleNamespace
    from agent_hub import changes, main_tasks
    monkeypatch.setattr(runner, "_finish_children", lambda d: {})
    folder = _task(tmp_path, role="lead", main_id=LEAD, created_at=1)
    pending = tmp_path / "home" / "changes" / LEAD / "changes.json"
    pending.parent.mkdir(parents=True)
    pending.write_text("{}")
    monkeypatch.setattr(changes, "queued", lambda path: path == pending)
    snapshots = []

    def broken(s, main, tid):
        snapshots.append((folder / "result.json").read_bytes())
        raise ValueError("变更记录损坏（注入）")
    monkeypatch.setattr(changes, "deliver", broken)
    runner.run(folder)
    assert (folder / "result.json").read_bytes() == snapshots[0]  # 已发布结果保持不变
    events = json.loads((folder / "deliveries.json").read_text())
    assert events[-1]["kind"] == "change" and "注入" in events[-1]["error"]
    row, = main_tasks.rebuild(SimpleNamespace(home=tmp_path / "home"))["tasks"]
    assert "注入" in row["delivery_error"] and row["state"] != "completed"
    finish.record_delivery(folder, "change", "第二次失败")  # 重复投递失败只追加记录
    assert len(json.loads((folder / "deliveries.json").read_text())) == 2
