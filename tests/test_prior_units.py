"""KB-026：普通续跑轮次收尾时核对之前轮次未解决的必需单元；按原编号重试成功才解除对应阻塞。"""
import json
import os
import time

import pytest

from agent_hub import runner
from agent_hub.config import Settings

L1, L2 = "20261224-100000-kiro-aaaaaa", "20261224-101000-kiro-bbbbbb"
C1, C2, C3 = "20261224-100100-kiro-cccccc", "20261224-101100-kiro-dddddd", "20261224-101200-kiro-eeeeee"
C4 = "20261224-100200-kiro-ffffff"


@pytest.fixture
def home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / "tasks").mkdir(parents=True)
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.setenv("AGENT_HUB_HOME", str(home))
    monkeypatch.setenv("AGENT_HUB_ALLOWED_ROOTS", str(work))
    monkeypatch.setenv("AGENT_HUB_ENV_FILE", "/nonexistent")
    return home


def record(home, tid, result=None, running=False, **meta):
    folder = home / "tasks" / tid
    folder.mkdir()
    body = {"id": tid, "worker": "kiro", "prompt": f"任务 {tid}", "cwd": str(home.parent / "work"), "timeout_s": 60,
            "created_at": time.time(), "main_id": L1, **meta}
    (folder / "meta.json").write_text(json.dumps(body))
    if running:
        (folder / "runner.pid").write_text(str(os.getpid()))
    elif result:
        (folder / "result.json").write_text(json.dumps({"finished_at": time.time(), "duration_s": 1, **result}))
    return folder


def _chain(home, *, retry=False):
    record(home, L1, {"status": "failed", "error": "必需子任务未成功"}, role="lead", agent_root=L1)
    record(home, C1, {"status": "cancelled"}, role="worker", parent_id=L1, budget_root=L1, unit_id=C1)
    record(home, L2, running=True, role="lead", agent_root=L1, continue_of=L1, source="web", recovery=None)
    record(home, C2, {"status": "succeeded"}, role="worker", parent_id=L2, budget_root=L1, unit_id=C2)
    if retry:
        record(home, C3, {"status": "succeeded"}, role="worker", parent_id=L2, budget_root=L1, unit_id=C1, retry_of=C1)


def test_plain_continuation_blocks_on_prior_unresolved_unit(home):
    _chain(home)
    assert runner._prior_units(home / "tasks" / L2) == [C1]


def test_retry_with_original_unit_clears_block(home):
    _chain(home, retry=True)
    assert runner._prior_units(home / "tasks" / L2) == []


def test_only_plain_continuations_are_checked(home):
    _chain(home)
    meta = json.loads((home / "tasks" / L2 / "meta.json").read_text())
    (home / "tasks" / L2 / "meta.json").write_text(json.dumps({**meta, "adopts": L1}))  # 接管上一轮子任务的续跑
    assert runner._prior_units(home / "tasks" / L2) == []
    assert runner._prior_units(home / "tasks" / L1) == []  # 非续跑轮次


def test_close_children_fails_round_with_prior_units(home, monkeypatch):
    from types import SimpleNamespace
    from agent_hub.execution import finish
    _chain(home)
    ctx = SimpleNamespace(lead=True, task_dir=home / "tasks" / L2, sup=SimpleNamespace(cancelled=False),
                          result={"status": "succeeded"})
    deps = SimpleNamespace(_finish_children=lambda d: {}, read_result=runner.read_result,
                           _prior_units=runner._prior_units, _schedule_incomplete=lambda d: [])
    finish.close_children(ctx, deps)
    assert ctx.result["status"] == "failed" and ctx.result["unresolved_units"] == [C1]
    assert "retry_of" in ctx.result["error"]
    # 本轮收尾已复核整合的历史隔离成果不再算作未解决
    ctx.result = {"status": "succeeded"}
    deps._finish_children = lambda d: {"reverified_children": [C1]}
    finish.close_children(ctx, deps)
    assert ctx.result["status"] == "succeeded" and "unresolved_units" not in ctx.result


def _set(home, tid, **fields):
    path = home / "tasks" / tid / "meta.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), **fields}))


@pytest.mark.parametrize("fields", [{"source": "autofix"}, {"recovery": {"U": {}}}, {"decision_batch": "b1"},
                                    {"source": "mcp"}])
def test_rework_and_recovery_rounds_are_not_checked(home, fields):
    """自动返工、决策恢复等轮次的范围外单元本来不允许重派，不能在这里判失败。"""
    _chain(home)
    _set(home, L2, **fields)
    assert runner._prior_units(home / "tasks" / L2) == []


def test_retry_clears_only_its_own_unit(home):
    _chain(home, retry=True)
    record(home, C4, {"status": "failed"}, role="worker", parent_id=L1, budget_root=L1, unit_id=C4)
    assert runner._prior_units(home / "tasks" / L2) == [C4]  # C1 已按原单元重试成功，C4 仍受阻


def test_optional_units_are_ignored(home):
    _chain(home)
    _set(home, C1, optional=True)
    assert runner._prior_units(home / "tasks" / L2) == []


def test_integrated_isolated_unit_of_failed_round_is_resolved(home):
    from agent_hub import workspace
    work = home.parent / "work"
    for args in (["init", "-q"], ["config", "user.email", "t@t"], ["config", "user.name", "t"]):
        workspace.git(work, *args)
    (work / "base.py").write_text("x = 1\n")
    workspace.git(work, "add", "-A")
    workspace.git(work, "commit", "-qm", "init")
    _chain(home)
    tree = workspace.create(work, C4, True)
    (tree / "c4.py").write_text("done\n")
    record(home, C4, {"status": "succeeded"}, role="worker", parent_id=L1, budget_root=L1, unit_id=C4,
           isolated_child=True, cwd=str(tree))
    assert runner._prior_units(home / "tasks" / L2) == [C1, C4]  # 上一轮失败，C4 尚未合入
    (work / "c4.py").write_text("done\n")  # 已整合到主工作区
    assert runner._prior_units(home / "tasks" / L2) == [C1]


def test_check_errors_do_not_break_finish(home):
    from types import SimpleNamespace
    from agent_hub.execution import finish
    _chain(home)

    def broken(*a):
        raise ValueError("归档记录格式无效")
    ctx = SimpleNamespace(lead=True, task_dir=home / "tasks" / L2, sup=SimpleNamespace(cancelled=False),
                          result={"status": "succeeded"})
    deps = SimpleNamespace(_finish_children=lambda d: {}, read_result=runner.read_result,
                           _prior_units=broken, _schedule_incomplete=lambda d: [])
    finish.close_children(ctx, deps)
    assert ctx.result["status"] == "succeeded" and "归档记录格式无效" in ctx.result["prior_units_skipped"]
