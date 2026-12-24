"""C1：适配器能力表与现有实现一致；未注册、不可用、不支持的角色、模型和续跑都给出明确错误。"""
import ast
import inspect
import json
import subprocess
import sys
from pathlib import Path

import pytest

from agent_hub import agents, codex, codex_recovery, hub, routing, stages, web, workers
from agent_hub.agents import base
from agent_hub.config import Settings
from agent_hub.errors import HubError

ROOT = Path(__file__).resolve().parents[1]
TESTS = ROOT / "tests"
FAKE = [sys.executable, str(TESTS / "fake_worker.py")]


@pytest.fixture
def settings(tmp_path):
    ws = tmp_path / "ws"
    (ws / ".kiro/agents").mkdir(parents=True)
    (ws / ".kiro/agents/orchestrator.json").write_text("{}")
    return Settings(home=tmp_path / "home", allowed_roots=(tmp_path,), kiro_workspace=ws, kiro_cmd=FAKE,
                    dsh_cmd=FAKE, wb_cmd=FAKE, codex_cmd=[sys.executable, str(TESTS / "fake_codex.py")],
                    claude_cmd=[sys.executable, str(TESTS / "fake_claude.py")])


def _with(role):
    return {n for n, c in agents.capability_table().items() if c[role]}


def _literal_tuples(module, name):
    """模块中某个函数里的字面量元组和列表（从源头取取值范围，避免测试里另写一份）。"""
    tree = next(n for n in ast.walk(ast.parse(Path(module.__file__).read_text(encoding="utf-8")))
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name)
    return [ast.literal_eval(n) for n in ast.walk(tree) if isinstance(n, (ast.Tuple, ast.List))
            and n.elts and all(isinstance(e, ast.Constant) and isinstance(e.value, str) for e in n.elts)]


def test_registry_matches_existing_roles():
    assert agents.names() == workers.WORKERS
    assert _with("planner") == set(stages.PLANNERS)
    assert _with("worker") == set(workers.SUB_WORKERS)
    controllers = next(t for t in _literal_tuples(web, "task_create") if "claude-bailian" in t)
    assert _with("lead") == {aliases for aliases in controllers if aliases in workers.WORKERS}
    candidates = next(t for t in _literal_tuples(routing, "reviewer") if set(t) <= set(workers.WORKERS) and len(t) > 1)
    assert _with("reviewer") == set(candidates)


def test_resume_roles_match_continue_rules():
    caps = {n: agents.get(n).capabilities for n in agents.names()}
    assert caps["kiro"].resume_roles == ("lead",)  # Kiro 只有主控续跑原会话，执行者超时重跑原命令
    assert set(caps["codex"].resume_roles) == set(caps["claude"].resume_roles) == {"lead", "worker"}
    assert not caps["dsh"].resume and not caps["workbuddy"].resume
    source = inspect.getsource(sys.modules["agent_hub.tasks.query"].detail)
    assert 'meta["worker"] in ("codex", "claude")' in source and 'meta["worker"] == "kiro"' in source


def test_model_per_task_matches_resolve_model(settings):
    refusal = "只有 claude-bailian、Codex、dsh 和 workbuddy 支持按任务指定模型"
    for name in agents.names():
        supported = agents.get(name).capabilities.model_per_task
        try:
            hub.resolve_model(name, "any-model", settings)
            refused = False
        except HubError as exc:
            refused = refusal in str(exc)
        assert refused is not supported, name


SAMPLES = {
    "codex": "\n".join(json.dumps(e) for e in (
        {"type": "thread.started", "thread_id": "01a27dd3-2b7c-7793-b6ca-ea9d6a5ca061"},
        {"type": "item.completed", "item": {"type": "agent_message", "text": "完成"}},
        {"type": "turn.completed", "usage": {"input_tokens": 3, "output_tokens": 2}})),
    "dsh": "\n".join(json.dumps(e) for e in (
        {"type": "session", "sessionId": "d1"}, {"type": "text", "text": "完成"},
        {"type": "status", "phase": "step_end", "usage": {"inputTokens": 3, "outputTokens": 2}}, {"type": "final", "text": "完成"})),
    "workbuddy": json.dumps({"result": "完成", "session_id": "w1", "is_error": False,
                             "usage": {"input_tokens": 3, "output_tokens": 2}}),
    "claude": json.dumps({"result": "完成", "session_id": "c1", "is_error": False,
                          "usage": {"input_tokens": 3, "output_tokens": 2}}),
    "kiro": "工具调用\n## 结论\n完成",
}


@pytest.mark.parametrize("name", workers.WORKERS)
def test_parse_and_capabilities_agree(name):
    adapter = agents.get(name)
    for sample in ("纯文本", SAMPLES[name]):
        parsed = adapter.parse_result(sample)
        assert (parsed.text, parsed.extra) == tuple(workers.parse_output(name, sample).values())
    parsed = adapter.parse_result(SAMPLES[name])
    assert bool(parsed.session_id) is adapter.capabilities.session_ids, name
    assert bool(parsed.usage) is adapter.capabilities.reports_usage, name


def _codex_review(settings):
    """迁移前派发步骤的做法：执行者命令改为 read-only 沙箱，审查提示原样走 stdin。"""
    argv, _ = workers.build_command("codex", "写 hello", settings)
    argv[argv.index("--sandbox") + 1] = "read-only"
    return argv, "写 hello"


@pytest.mark.parametrize("name", workers.WORKERS)
def test_prepare_matches_workers_for_covered_roles(settings, tmp_path, name):
    from agent_hub import bailian
    adapter = agents.get(name)
    legacy = {  # 迁移前各角色的命令入口（仍作为兼容入口保留）
        ("claude", "lead"): lambda: bailian.command(settings, "写 hello", tmp_path, "T1", True, None),
        ("claude", "worker"): lambda: bailian.command(settings, "写 hello", tmp_path, "T1", False, None),
        ("claude", "planner"): lambda: stages.command("claude", settings, "写 hello"),
        ("codex", "lead"): lambda: codex.lead_command(settings, "写 hello", tmp_path, "T1", False),
        ("codex", "planner"): lambda: stages.command("codex", settings, "写 hello"),
        ("codex", "reviewer"): lambda: _codex_review(settings),
    }
    for role in adapter.prepare_roles:
        extra = {"task_id": "T1"} if name in ("claude", "codex") else {}
        prepared = adapter.prepare("写 hello", settings, role=role, cwd=tmp_path, **extra)
        expected = legacy.get((name, role), lambda: workers.build_command(name, "写 hello", settings, cwd=tmp_path))()
        assert (prepared.argv, prepared.stdin) == expected, role
    legacy = isinstance(adapter, base.LegacyAdapter)
    for role in set(base.ROLES) - set(adapter.prepare_roles):
        expected = (NotImplementedError, "C2") if legacy else (agents.RoleNotSupported, "不支持作为")
        with pytest.raises(expected[0], match=expected[1]):
            adapter.prepare("写 hello", settings, role=role, cwd=tmp_path)


def test_resume_matches_existing_rules_and_is_idempotent():
    kiro = ["kiro-cli", "chat", "--no-interactive", "--agent", "a", "old prompt"]
    first = agents.get("kiro").resume(kiro, "s1", "继续")
    assert first.argv == workers.kiro_resume_argv(kiro, "s1", "继续") and first.stdin is None
    again = agents.get("kiro").resume(first.argv, "s2", "再继续")
    assert again.argv.count("--resume-id") == 1 and again.argv[again.argv.index("--resume-id") + 1] == "s2"
    codex = ["codex", "exec", "--json", "-"]
    resumed = agents.get("codex").resume(codex, "s1", "继续")
    assert (resumed.argv, resumed.stdin) == (codex_recovery.resume_argv(codex, "s1"), "继续")
    assert agents.get("codex").resume(resumed.argv, "s2", "继续").argv.count("resume") == 1
    claude = agents.get("claude").resume(["claude", "-p"], "s1", "继续")
    assert (claude.argv, claude.stdin) == (["claude", "-p", "--resume", "s1"], "继续")
    assert agents.get("claude").resume(claude.argv, "s1", "继续").argv.count("--resume") == 1
    for name in ("dsh", "workbuddy"):
        with pytest.raises(agents.ResumeNotSupported, match="不支持续跑"):
            agents.get(name).resume(["x"], "s1", "继续")
    with pytest.raises(agents.ResumeNotSupported, match="没有可续跑的会话标识"):
        agents.get("kiro").resume(kiro, "", "继续")


def test_require_gives_explicit_errors(settings, tmp_path):
    from dataclasses import replace
    with pytest.raises(agents.AgentNotRegistered, match="未注册的 Agent: nope"):
        agents.require("nope", "worker")
    with pytest.raises(agents.RoleNotSupported, match="DSH 不支持作为裁判"):
        agents.require("dsh", "reviewer")
    with pytest.raises(agents.RoleNotSupported, match="未知角色"):
        agents.require("dsh", "owner")
    with pytest.raises(agents.ModelNotSupported, match="Kiro 的模型在配置页设置"):
        agents.require("kiro", "lead", model="m")
    assert agents.require("kiro", "lead", model="  ").name == "kiro"  # 空白与 resolve_model 一样视为未指定
    with pytest.raises(agents.ResumeNotSupported, match="WorkBuddy 的执行者不支持续跑"):
        agents.require("workbuddy", "worker", resume=True)
    with pytest.raises(agents.ResumeNotSupported, match="Kiro 的执行者不支持续跑"):
        agents.require("kiro", "worker", resume=True)
    assert agents.require("kiro", "lead", resume=True).name == "kiro"
    missing = replace(settings, dsh_cmd=[str(tmp_path / "missing-dsh")])
    with pytest.raises(agents.AgentUnavailable, match="命令不可用"):
        agents.require("dsh", "worker", missing)
    assert agents.require("codex", "planner", settings, model="m").name == "codex"
    for error in (agents.AgentNotRegistered, agents.AgentUnavailable, agents.RoleNotSupported,
                  agents.ModelNotSupported, agents.ResumeNotSupported):
        assert issubclass(error, HubError)


def test_test_only_adapter_can_register(settings):
    class Echo(base.Adapter):
        name, label, command_field = "echo-test", "Echo", "dsh_cmd"
        capabilities = base.Capabilities(worker=True)

        def prepare(self, prompt, settings, *, role="worker", cwd=None, **options):
            return base.Prepared(argv=[*self.command(settings), prompt])

        def parse_result(self, stdout):
            return base.Parsed(text=stdout.strip(), extra={"session_id": "e1"})

    agents.register(Echo())
    try:
        adapter = agents.require("echo-test", "worker", settings)
        assert adapter.prepare("hi", settings).argv[-1] == "hi"
        assert adapter.parse_result(" ok\n").session_id == "e1"
        with pytest.raises(ValueError, match="已注册"):
            agents.register(Echo())
    finally:
        agents.unregister("echo-test")
    assert "echo-test" not in agents.names()


def test_agents_package_does_not_load_entrypoints():
    code = ("import sys, agent_hub.agents as a; a.capability_table(); "
            "print(sorted(m for m in ('agent_hub.hub', 'agent_hub.runner', 'agent_hub.server', 'agent_hub.web')"
            " if m in sys.modules))")
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    assert out.strip() == "[]"  # 含传递导入
