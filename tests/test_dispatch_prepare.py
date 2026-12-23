"""B1：派发锁外步骤可单独调用，依赖经注入，模块不反向导入入口。"""
import ast
import sys
from pathlib import Path

import pytest

from agent_hub import hub
from agent_hub.config import Settings
from agent_hub.errors import HubError
from agent_hub.orchestration import dispatch

ROOT = Path(__file__).resolve().parents[1]
TESTS = ROOT / "tests"


@pytest.fixture
def settings(tmp_path, monkeypatch):
    work = (tmp_path / "work").resolve()
    work.mkdir()
    ws = tmp_path / "ws"
    (ws / ".kiro/agents").mkdir(parents=True)
    (ws / ".kiro/agents/orchestrator.json").write_text("{}")
    monkeypatch.delenv(hub.PARENT_ENV, raising=False)
    fake = [sys.executable, str(TESTS / "fake_worker.py")]
    return Settings(home=tmp_path / "home", allowed_roots=(work,), kiro_workspace=ws, kiro_cmd=fake,
                    dsh_cmd=fake, wb_cmd=fake, codex_cmd=[sys.executable, str(TESTS / "fake_codex.py")],
                    claude_cmd=[sys.executable, str(TESTS / "fake_claude.py")], kiro_sandbox=False)


def ctx_of(settings, worker, source="web", **kw):
    return dispatch.DispatchContext(worker=worker, prompt="x", cwd=str(settings.allowed_roots[0]), timeout_s=None,
                                    settings=settings, source=source, **kw)


def deps(**over):
    base = dict(task_path=hub.task_path, status=hub._status, safe_meta=hub._safe_meta, check_owner=hub.check_owner)
    return dispatch.deps_of(**{**base, **over})


def test_normalize_aliases_suffix_and_saver(settings):
    c = ctx_of(settings, "claude-bailian-lead", reviewer="auto")
    dispatch.normalize(c)
    assert (c.worker, c.controller, c.requested) == ("claude-lead", True, "claude-lead")
    c = ctx_of(settings, "kiro-worker")
    dispatch.normalize(c)
    assert (c.worker, c.controller) == ("kiro", False)
    c = ctx_of(settings, "auto", saver=True, reviewer="codex", model="m", economy=True)
    dispatch.normalize(c)
    assert (c.worker, c.model, c.preferred_worker, c.reviewer, c.planner, c.economy) == (
        "kiro", None, "kiro", "claude", "none", False)


@pytest.mark.parametrize("kw, message", [
    (dict(worker=1), "角色必须是字符串"),
    (dict(worker="kiro", preferred_worker="x"), "无效的执行者"),
    (dict(worker="dsh", saver=True), "极致省额模式需要主控任务"),
    (dict(worker="dsh", acceptance=["a"]), "验收清单只能在网页"),
])
def test_normalize_errors(settings, kw, message):
    worker = kw.pop("worker")
    with pytest.raises(HubError, match=message):
        dispatch.normalize(ctx_of(settings, worker, **kw))


def test_precheck_child_only_options(settings):
    for kw, message in ((dict(depends_on=["a"]), "只有新子任务可以指定依赖"),
                        (dict(optional=True), "只有子任务可设置 optional"),
                        (dict(schedule_key="k"), "schedule_key 只能用于主控通过 MCP")):
        c = ctx_of(settings, "dsh", source="mcp", **kw)
        dispatch.normalize(c)
        dispatch.freeze_acceptance(c, deps())
        dispatch.select_worker(c, deps())
        with pytest.raises(HubError, match=message):
            dispatch.precheck(c, deps())


def test_planner_request_returns_recursive_arguments(settings):
    c = dispatch.prepare(ctx_of(settings, "kiro", planner="auto", reviewer="claude", acceptance=["A"]), deps())
    plan = dispatch.planner_request(c)
    assert plan["worker"] == "codex" and plan["source"] == "web" and plan["settings"] is c.settings
    assert plan["stage"]["worker"] == "kiro" and plan["stage"]["acceptance"]["items"][0]["text"] == "A"
    assert dispatch.planner_request(dispatch.prepare(ctx_of(settings, "kiro"), deps())) is None


def test_owner_meta_inherits_preferred_worker(settings, monkeypatch):
    lead = "20261223-100000-kiro-aaaaaa"
    seen = []
    monkeypatch.setenv(hub.PARENT_ENV, lead)
    fake = deps(task_path=lambda tid, s: seen.append(tid) or Path("/nonexistent") / tid,
                safe_meta=lambda p: {"preferred_worker": "dsh", "saver": True, "economy": False})
    c = ctx_of(settings, "auto", source="mcp", model="m")
    dispatch.normalize(c)
    dispatch.select_worker(c, fake)
    assert seen == [lead] and (c.worker, c.model, c.saver, c.reason) == ("dsh", None, True, "主控任务指定执行者")


def test_hub_injects_current_functions(monkeypatch):
    calls = []
    monkeypatch.setattr(hub, "_safe_meta", lambda p: calls.append(p) or {})
    hub._dispatch_deps().safe_meta("x")
    assert calls == ["x"]


def test_request_fields_match_delegate_signature():
    import inspect
    params = inspect.signature(hub.delegate).parameters
    fields = dispatch.DispatchRequest.__dataclass_fields__
    assert list(params) == list(fields)
    for name, p in params.items():
        if p.default is not inspect.Parameter.empty:
            assert fields[name].default == p.default, name


def test_hub_aliases_are_shared():
    assert hub.resolve_cwd is dispatch.resolve_cwd and hub.check_not_protected is dispatch.check_not_protected
    assert hub.resolve_model is dispatch.resolve_model and hub._choose_planner is dispatch._choose_planner


def test_orchestration_does_not_import_entrypoints():
    forbidden = {"hub", "runner", "server", "web"}
    for path in (ROOT / "agent_hub/orchestration").glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom):
                parts = (node.module or "").split(".")
                assert not forbidden & set(parts), (path.name, node.module)
                if node.level and not node.module or parts == ["agent_hub"]:
                    assert not forbidden & {a.name for a in node.names}, (path.name, ast.unparse(node))
            elif isinstance(node, ast.Import):
                assert not any(forbidden & set(a.name.split(".")) for a in node.names), path.name
