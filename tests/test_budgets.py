import json
import sys
import time
from dataclasses import replace
from pathlib import Path

import pytest

from agent_hub import budgets, hub
from agent_hub.config import Settings

FAKE = str(Path(__file__).with_name("fake_worker.py"))


@pytest.fixture
def settings(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    return Settings(home=home, allowed_roots=(work.resolve(),), dsh_cmd=[sys.executable, FAKE],
                    wb_cmd=[sys.executable, FAKE], max_running=5)


def cwd(s):
    return str(s.allowed_roots[0])


async def finish(task_id, s):
    for _ in range(10):
        info = await hub.wait(task_id, 5, s)
        if info["status"] != "running":
            return info
    raise AssertionError("任务没有结束")


def test_snapshot_default_override_and_compat(tmp_path):
    assert budgets.snapshot(tmp_path, tmp_path)["limits"] == {}  # 无配置时不限，兼容旧行为
    (tmp_path / "budgets.json").write_text(json.dumps({
        "default": {"max_children": 5, "max_autofix": 2, "max_per_worker": {"dsh": 1, "codex": 3}},
        "projects": {str(tmp_path): {"max_children": None, "max_parallel": 1, "max_per_worker": {"codex": None}}}}))
    limits = budgets.snapshot(tmp_path, tmp_path)["limits"]
    assert limits == {"max_autofix": 2, "max_parallel": 1, "max_per_worker": {"dsh": 1}}
    assert budgets.effective({"limits": limits}, True)["max_children"] == 2  # 节省模式更严
    assert budgets.effective({"limits": {"max_autofix": 0}}, True)["max_autofix"] == 0
    for bad in ({"default": {"max_cost": 1}}, {"default": {"max_children": -1}}, {"other": {}}):
        (tmp_path / "budgets.json").write_text(json.dumps(bad))
        with pytest.raises(ValueError):
            budgets.snapshot(tmp_path, tmp_path)


def test_limits_stop_with_options():
    budget = {"limits": {"max_children": 3, "max_parallel": 1, "max_per_worker": {"dsh": 1},
                         "max_duration_s": 100, "max_autofix": 1}, "started_at": time.time()}
    done = [{"worker": "dsh", "status": "succeeded"}]
    budgets.check_dispatch(budget, False, [], "dsh")
    with pytest.raises(ValueError, match="dsh 派发数.*可选"):
        budgets.check_dispatch(budget, False, done, "dsh")
    with pytest.raises(ValueError, match="并行子任务数"):
        budgets.check_dispatch(budget, False, [{"worker": "x", "status": "running"}], "dsh")
    with pytest.raises(ValueError, match="子任务总次数"):
        budgets.check_dispatch(budget, False, done * 3, "workbuddy")
    budgets.check_autofix(budget, False, 0)  # 参数是整链已派出的自动返工次数
    with pytest.raises(ValueError, match="自动返工次数 已用 1 / 限额 1"):
        budgets.check_autofix(budget, False, 1)
    with pytest.raises(ValueError, match="整链耗时"):
        budgets.check_duration({**budget, "started_at": time.time() - 200}, False)
    with pytest.raises(ValueError, match="未知"):  # 缺少起点不当作未超限
        budgets.check_duration({"limits": {"max_duration_s": 10}}, False)
    view = budgets.view(budget, False, done, 1)
    assert view["limits"]["max_children"] == 3 and view["used"]["children"] == 1 and view["used"]["autofix"] == 1


def make_lead(s, budget, economy=False):
    parent = "20261221-110000-codex-abcdef"
    d = hub.tasks_dir(s) / parent
    d.mkdir(parents=True)
    (d / "meta.json").write_text(json.dumps({"worker": "codex", "role": "lead", "economy": economy, "cwd": cwd(s),
                                             "agent_root": parent, "budget": budget}))
    return parent


async def test_child_dispatch_limits(settings, monkeypatch):
    parent = make_lead(settings, {"limits": {"max_children": 2, "max_per_worker": {"dsh": 1}},
                                  "started_at": time.time()})
    monkeypatch.setenv(hub.PARENT_ENV, parent)
    t = hub.delegate("dsh", "one", cwd(settings), None, settings)
    assert (await finish(t["task_id"], settings))["status"] == "succeeded"
    with pytest.raises(hub.HubError, match="dsh 派发数"):
        hub.delegate("dsh", "two", cwd(settings), None, settings)
    t = hub.delegate("workbuddy", "two", cwd(settings), None, settings)
    await finish(t["task_id"], settings)
    with pytest.raises(hub.HubError, match="子任务总次数"):
        hub.delegate("workbuddy", "three", cwd(settings), None, settings)


async def test_duration_limit_and_legacy(settings, monkeypatch):
    parent = make_lead(settings, {"limits": {"max_duration_s": 5}, "started_at": time.time() - 10})
    monkeypatch.setenv(hub.PARENT_ENV, parent)
    with pytest.raises(hub.HubError, match="整链耗时"):
        hub.delegate("dsh", "one", cwd(settings), None, settings)


async def test_legacy_lead_without_snapshot_unlimited(settings, monkeypatch):
    parent = make_lead(settings, None)
    monkeypatch.setenv(hub.PARENT_ENV, parent)
    for _ in range(3):
        await finish(hub.delegate("dsh", "x", cwd(settings), None, settings)["task_id"], settings)


async def test_root_snapshot_kept_on_continue_and_detail(settings, monkeypatch):
    s = replace(settings, claude_cmd=[sys.executable, str(Path(FAKE).with_name("fake_claude.py"))],
                claude_model="qwen-exec", codex_cmd=[sys.executable], review_model="qwen-review", kiro_sandbox=False)
    monkeypatch.setenv("AGENT_HUB_HOME", str(s.home))
    monkeypatch.setenv("AGENT_HUB_ENV_FILE", "/nonexistent")
    monkeypatch.setenv("AGENT_HUB_REVIEW_MODE", "off")
    (s.home / "budgets.json").write_text(json.dumps({"default": {"max_children": 4}}))
    t = hub.delegate("claude-bailian-lead", "role", cwd(s), None, s, source="web", reviewer="codex")
    await finish(t["task_id"], s)
    first = hub._read_meta(hub.task_path(t["task_id"], s))["budget"]
    assert first["limits"] == {"max_children": 4}
    (s.home / "budgets.json").write_text(json.dumps({"default": {"max_children": 1}}))
    d = hub.detail(t["task_id"], s)
    assert d["budget"]["limits"] == {"max_children": 4} and d["budget"]["used"]["children"] == 0
    assert "unpriced" in d["budget"] and "usd_complete" in d["budget"]
    try:
        c = hub.continue_task(t["task_id"], "继续", None, s)
    except hub.HubError as exc:
        pytest.skip(f"假 worker 不支持续跑: {exc}")
    assert hub._read_meta(hub.task_path(c["task_id"], s))["budget"] == first  # 续跑不重置
    await finish(c["task_id"], s)


def test_invalid_config_blocks_root(settings, monkeypatch):
    s = replace(settings, claude_cmd=[sys.executable, str(Path(FAKE).with_name("fake_claude.py"))],
                claude_model="qwen-exec", codex_cmd=[sys.executable], kiro_sandbox=False)
    monkeypatch.setenv("AGENT_HUB_REVIEW_MODE", "off")
    (s.home / "budgets.json").write_text("{bad")
    with pytest.raises(hub.HubError, match="预算配置无效"):
        hub.delegate("claude-bailian-lead", "role", cwd(s), None, s, source="web", reviewer="codex")


def test_per_worker_rejects_unknown_name(tmp_path):
    (tmp_path / "budgets.json").write_text(json.dumps({"default": {"max_per_worker": {"cdex": 1}}}))
    with pytest.raises(ValueError, match="未知 Worker: cdex"):
        budgets.snapshot(tmp_path, tmp_path)
    (tmp_path / "budgets.json").write_text(json.dumps({"projects": {str(tmp_path): {"max_per_worker": {"Codex": None}}}}))
    with pytest.raises(ValueError, match="未知 Worker"):
        budgets.snapshot(tmp_path, tmp_path)


def test_duration_message_explicit():
    with pytest.raises(ValueError, match="整链已超时，拒绝续跑（已启动的任务继续运行）.*整链耗时"):
        budgets.check_duration({"limits": {"max_duration_s": 1}, "started_at": time.time() - 5}, False, "续跑")
    with pytest.raises(ValueError, match="拒绝自动返工"):
        budgets.check_autofix({"limits": {"max_duration_s": 1}, "started_at": time.time() - 5}, False, 0)


def write_task(s, task_id, meta, result=None):
    d = hub.tasks_dir(s) / task_id
    d.mkdir(parents=True, exist_ok=True)
    (d / "meta.json").write_text(json.dumps({"cwd": cwd(s), "prompt": "p", "argv": [], "timeout_s": 60,
                                             "created_at": time.time(), **meta}))
    if result is not None:
        (d / "result.json").write_text(json.dumps(result))
    return d


def test_review_blocked_after_duration(settings):
    lead = "20261221-110000-kiro-aaaaaa"
    write_task(settings, lead, {"worker": "kiro", "role": "lead", "agent_root": lead,
                                "budget": {"limits": {"max_duration_s": 5}, "started_at": time.time() - 10}},
               {"status": "succeeded"})
    with pytest.raises(hub.HubError, match="拒绝独立审查"):
        hub.delegate("codex", "review", cwd(settings), None, settings, source="review", review_of=lead)


def test_autofix_counted_across_chain(settings):
    root = "20261221-110000-kiro-bbbbbb"
    budget = {"limits": {"max_autofix": 1}, "started_at": time.time()}
    base = {"worker": "kiro", "role": "lead", "agent_root": root, "budget": budget}
    write_task(settings, root, base, {"status": "succeeded"})
    assert hub._autofix_dispatched(settings, root) == 0
    # Runner 没启动起来的不算实际派出
    write_task(settings, "20261221-110001-kiro-cccccc", {**base, "source": "autofix", "fix_round": 1},
               {"status": "failed", "error": "Runner 启动失败：x"})
    assert hub._autofix_dispatched(settings, root) == 0
    write_task(settings, "20261221-110002-kiro-dddddd", {**base, "source": "autofix", "fix_round": 1},
               {"status": "succeeded"})
    # 手动续跑把 fix_round 归零，但整链仍已有 1 次自动返工
    last = "20261221-110003-kiro-eeeeee"
    write_task(settings, last, {**base, "source": "web", "fix_round": 0}, {"status": "succeeded"})
    write_task(settings, "20261221-110004-kiro-ffffff", {**base, "agent_root": "other", "source": "autofix"}, {"status": "succeeded"})
    assert hub._autofix_dispatched(settings, root) == 1
    with pytest.raises(ValueError, match="自动返工次数 已用 1 / 限额 1"):
        budgets.check_autofix(budget, False, hub._autofix_dispatched(settings, root))
    d = hub.detail(last, settings)
    assert d["budget"]["used"]["autofix"] == 1 and d["budget"]["limits"]["max_autofix"] == 1


async def test_continue_blocked_by_duration_and_autofix(settings, monkeypatch):
    s = replace(settings, claude_cmd=[sys.executable, str(Path(FAKE).with_name("fake_claude.py"))],
                claude_model="qwen-exec", codex_cmd=[sys.executable], review_model="qwen-review", kiro_sandbox=False)
    monkeypatch.setenv("AGENT_HUB_HOME", str(s.home))
    monkeypatch.setenv("AGENT_HUB_ENV_FILE", "/nonexistent")
    monkeypatch.setenv("AGENT_HUB_REVIEW_MODE", "off")
    (s.home / "budgets.json").write_text(json.dumps({"default": {"max_autofix": 0}}))
    t = hub.delegate("claude-bailian-lead", "role", cwd(s), None, s, source="web", reviewer="codex")
    await finish(t["task_id"], s)
    with pytest.raises(hub.HubError, match="自动返工次数 已用 0 / 限额 0"):
        hub.continue_task(t["task_id"], "修", None, s, source="autofix", as_requirement=False, fix_round=1)
    path = hub.task_path(t["task_id"], s) / "meta.json"
    meta = json.loads(path.read_text())
    meta["budget"] = {"limits": {"max_duration_s": 5}, "started_at": time.time() - 10}
    path.write_text(json.dumps(meta))
    with pytest.raises(hub.HubError, match="整链已超时，拒绝续跑"):
        hub.continue_task(t["task_id"], "继续", None, s)
    with pytest.raises(hub.HubError, match="整链已超时"):  # 决策续跑同样受限
        hub.continue_task(t["task_id"], "继续", None, s, manual_retry=True)
