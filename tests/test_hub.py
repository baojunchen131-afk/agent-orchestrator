import sys
import time
from pathlib import Path

import pytest
from mcp import Client, StdioServerParameters

from agent_hub import hub
from agent_hub.config import Settings

FAKE = str(Path(__file__).with_name("fake_worker.py"))
ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def settings(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    return Settings(
        home=tmp_path / "home",
        allowed_roots=(work.resolve(),),
        dsh_cmd=[sys.executable, FAKE],
        wb_cmd=[sys.executable, FAKE],
        max_running=2,
    )


def workdir(settings) -> str:
    return str(settings.allowed_roots[0])


async def finish(task_id, settings, rounds=10):
    for _ in range(rounds):
        info = await hub.wait(task_id, 5, settings)
        if info["status"] != "running":
            return info
    raise AssertionError("任务没有结束")


async def test_dsh_success(settings):
    t = hub.delegate("dsh", "写一个 hello", workdir(settings), None, settings)
    info = await finish(t["task_id"], settings)
    assert info["status"] == "succeeded"
    assert info["output"].startswith(f"done in {workdir(settings)}: 写一个 hello")


async def test_workbuddy_json_parsed_and_prompt_via_stdin(settings):
    t = hub.delegate("workbuddy", "整理周报", workdir(settings), None, settings)
    info = await finish(t["task_id"], settings)
    assert info["status"] == "succeeded"
    assert info["output"].endswith("整理周报")
    assert info["session_id"] == "s1"


async def test_failure_reports_exit_code_and_stderr(settings):
    t = hub.delegate("dsh", "FAIL please", workdir(settings), None, settings)
    info = await finish(t["task_id"], settings)
    assert info["status"] == "failed"
    assert info["exit_code"] == 3
    assert "boom" in info["stderr_tail"]


async def test_auth_required_with_exit_0_is_failed(settings):
    t = hub.delegate("workbuddy", "NOAUTH", workdir(settings), None, settings)
    info = await finish(t["task_id"], settings)
    assert info["status"] == "failed"
    assert info["exit_code"] == 0
    assert "Authentication required" in info["stderr_tail"]
    assert "未登录" in info["error"]


async def test_timeout_kills_worker(settings):
    t = hub.delegate("dsh", "SLEEP", workdir(settings), 1, settings)
    info = await finish(t["task_id"], settings, rounds=6)
    assert info["status"] == "timeout"
    assert "1 秒上限" in info["error"]


async def test_cancel(settings):
    t = hub.delegate("dsh", "SLEEP", workdir(settings), None, settings)
    time.sleep(1)
    info = hub.cancel(t["task_id"], settings)
    assert info["status"] == "cancelled"


def test_cwd_outside_allowed_roots_rejected(settings, tmp_path):
    with pytest.raises(hub.HubError, match="不在允许的范围内"):
        hub.delegate("dsh", "x", str(tmp_path), None, settings)


def test_unknown_worker_and_bad_task_id(settings):
    with pytest.raises(hub.HubError, match="未知 worker"):
        hub.delegate("other", "x", workdir(settings), None, settings)
    with pytest.raises(hub.HubError, match="非法的 task_id"):
        hub.get("../../etc", settings)


async def test_max_running_limit(settings):
    ids = [hub.delegate("dsh", "SLEEP", workdir(settings), None, settings)["task_id"] for _ in range(2)]
    with pytest.raises(hub.HubError, match="上限"):
        hub.delegate("dsh", "SLEEP", workdir(settings), None, settings)
    for task_id in ids:
        hub.cancel(task_id, settings)
    assert {t["status"] for t in hub.list_tasks(settings)} == {"cancelled"}


async def test_mcp_server_lists_tools(tmp_path):
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "agent_hub.server"], cwd=str(ROOT),
        env={"AGENT_HUB_HOME": str(tmp_path), "AGENT_HUB_ENV_FILE": "/nonexistent"},
    )
    async with Client(params) as client:
        names = {t.name for t in (await client.list_tools()).tools}
        assert names == {"delegate_task", "release_worktree", "decision_exchange", "wait_task", "get_task", "cancel_task", "list_tasks", "check_workers", "list_models", "schedule_tasks", "create_workspace", "register_main_task", "update_main_task", "get_main_task", "complete_main_task", "fail_main_task", "request_review"}
        r = await client.call_tool("delegate_task", {"worker": "dsh", "prompt": "x", "cwd": "/"})
        assert "不在允许的范围内" in r.content[0].text


def test_workbuddy_parses_full_cli_message_array():
    from agent_hub.workers import parse_output
    stdout = '[\n  {"type": "message", "role": "assistant"},\n  {"type": "result", "result": "最终回答", "session_id": "s2", "num_turns": 6, "total_cost_usd": 0}\n]\n'
    parsed = parse_output("workbuddy", stdout)
    assert parsed["text"] == "最终回答"
    assert parsed["extra"] == {"session_id": "s2", "num_turns": 6, "total_cost_usd": 0}

def test_wb_model_passed_only_when_set(settings):
    from dataclasses import replace
    from agent_hub.workers import build_command
    argv, _ = build_command("workbuddy", "x", settings)
    assert "--model" not in argv
    argv, _ = build_command("workbuddy", "x", replace(settings, wb_model="glm-5.4"))
    assert argv[-2:] == ["--model", "glm-5.4"]


def test_dsh_model_uses_patch_file(settings):
    import json as _json
    from dataclasses import replace
    from agent_hub.workers import build_command
    argv, _ = build_command("dsh", "x", settings)
    assert "--patch" not in argv
    argv, _ = build_command("dsh", "x", replace(settings, dsh_model="bailian/qwen4-max"))
    assert argv.index("--patch") < argv.index("--json")  # launcher flags precede headless flags
    patch = Path(argv[argv.index("--patch") + 1])
    assert _json.loads(patch.read_text())[0]["config"] == {"provider": "bailian", "model": "qwen4-max"}


def test_parse_model_lists():
    from agent_hub.models import parse_dsh_dump, parse_wb_help
    dump = """# == base
- id: agent-default-model
  name: x
  config:
    provider: bailian
    model: m2
- id: sandbox-policy
  config:
    mode: !!js process.env.X ?? 'workspace-write'
- id: llm-pi-ai
  config:
    providers:
      bailian:
        models:
          - id: m1
          - id: m2
"""
    assert parse_dsh_dump(dump) == {"default": "bailian/m2", "choices": ["bailian/m1", "bailian/m2"]}
    help_text = "  --model <model>   Model. Currently supported: (hy4flash-free, glm-5.4)\n  --text-to-image-model <model>"
    assert parse_wb_help(help_text)["choices"] == ["hy4flash-free", "glm-5.4"]


@pytest.fixture
def kiro_settings(settings, tmp_path, monkeypatch):
    from dataclasses import replace
    ws = tmp_path / "ws"
    (ws / ".kiro/agents").mkdir(parents=True)
    (ws / ".kiro/agents/orchestrator.json").write_text("{}")
    monkeypatch.setenv("FAKE_HUB_HOME", str(settings.home))
    monkeypatch.setenv("FAKE_HUB_WORK", workdir(settings))
    monkeypatch.setenv("FAKE_WORKER", FAKE)
    return replace(settings, kiro_cmd=[sys.executable, str(Path(__file__).with_name("fake_kiro.py"))],
                   kiro_workspace=ws, max_kiro_running=1)


async def test_kiro_runs_in_workspace_and_report_parsed(kiro_settings):
    t = hub.delegate("kiro", "整理一下项目", workdir(kiro_settings), None, kiro_settings, source="web")
    info = await finish(t["task_id"], kiro_settings)
    assert info["status"] == "succeeded"
    assert info["output"].startswith("## 结论\n完成") and "\x1b" not in info["output"]
    d = hub.detail(t["task_id"], kiro_settings)
    assert d["run_dir"] == str(kiro_settings.kiro_workspace)
    assert d["argv"][d["argv"].index("--agent") + 1] == f"orchestrator-{t['task_id']}"
    assert f"目标项目目录：{workdir(kiro_settings)}" in d["argv"][-1]


def test_mcp_cannot_dispatch_kiro(kiro_settings):
    with pytest.raises(hub.HubError, match="未知 worker"):
        hub.delegate("kiro", "x", workdir(kiro_settings), None, kiro_settings, source="mcp")


async def test_kiro_limit_is_separate_from_worker_limit(kiro_settings):
    from dataclasses import replace
    s = replace(kiro_settings, max_running=1)
    dsh = hub.delegate("dsh", "SLEEP", workdir(s), None, s)["task_id"]
    with pytest.raises(hub.HubError, match="dsh / WorkBuddy"):
        hub.delegate("dsh", "SLEEP", workdir(s), None, s)
    kiro = hub.delegate("kiro", "SLEEP", workdir(s), None, s, source="web")["task_id"]  # 不受 worker 上限影响
    with pytest.raises(hub.HubError, match="Kiro 主控"):
        hub.delegate("kiro", "x", workdir(s), None, s, source="web")
    hub.cancel(dsh, s)
    hub.cancel(kiro, s)


async def test_kiro_children_linked_and_cancelled_with_parent(kiro_settings):
    parent = hub.delegate("kiro", "SPAWN", workdir(kiro_settings), None, kiro_settings, source="web")["task_id"]
    children = []
    for _ in range(50):
        children = hub.detail(parent, kiro_settings)["children"]
        if children:
            break
        time.sleep(0.2)
    assert len(children) == 1 and children[0]["parent_id"] == parent and children[0]["worker"] == "dsh"
    assert hub.cancel(parent, kiro_settings)["status"] == "cancelled"
    child = await finish(children[0]["task_id"], kiro_settings)
    assert child["status"] == "cancelled"


def test_read_log_strips_ansi_and_keeps_partial_escape(settings):
    t = hub.delegate("dsh", "x", workdir(settings), None, settings)
    task_dir = hub.task_path(t["task_id"], settings)
    time.sleep(1.5)
    (task_dir / "stdout.log").write_bytes(b"\x1b[38;5;10m ok \x1b[0mdone\x1b[38;5")
    r = hub.read_log(t["task_id"], "stdout", 0, settings)
    assert r["data"] == " ok done"
    (task_dir / "stdout.log").write_bytes(b"\x1b[38;5;10m ok \x1b[0mdone\x1b[38;5;9mred\x1b[0m")
    r2 = hub.read_log(t["task_id"], "stdout", r["offset"], settings)
    assert r2["data"] == "red"


def test_timeout_uses_wall_clock(settings, monkeypatch):
    """模拟睡眠：墙上时间跳过了截止时间，runner 应该立刻判定超时。"""
    import json as _json
    from agent_hub import runner
    task_dir = settings.home / "tasks" / "20260101-000000-dsh-abcdef"
    task_dir.mkdir(parents=True)
    (task_dir / "meta.json").write_text(_json.dumps({
        "worker": "dsh", "argv": [sys.executable, "-c", "import time; time.sleep(60)"],
        "cwd": workdir(settings), "timeout_s": 3600}))
    real_time = time.time
    start = real_time()
    monkeypatch.setattr(runner.time, "time", lambda: real_time() + (7200 if real_time() - start > 1 else 0))
    t0 = real_time()
    runner.run(task_dir)
    assert _json.loads((task_dir / "result.json").read_text())["status"] == "timeout"
    assert real_time() - t0 < 20


def test_kiro_task_agent_scopes_write_and_read_only(kiro_settings, tmp_path):
    import json as _json
    from dataclasses import replace
    ro = tmp_path / "ref"
    ro.mkdir()
    (kiro_settings.kiro_workspace / ".kiro/agents/orchestrator.json").write_text(_json.dumps({
        "prompt": "base", "toolsSettings": {"write": {"deniedPaths": ["**/.env"]}, "shell": {"deniedCommands": ["rm"]}}}))
    s = replace(kiro_settings, read_only_roots=(ro.resolve(),))
    t = hub.delegate("kiro", "x", workdir(s), None, s, source="web")
    meta = _json.loads((hub.task_path(t["task_id"], s) / "meta.json").read_text())
    agent = _json.loads(Path(meta["agent_file"]).read_text())
    assert agent["name"] == f"orchestrator-{t['task_id']}"
    assert meta["argv"][meta["argv"].index("--agent") + 1] == agent["name"]
    assert agent["toolsSettings"]["write"]["allowedPaths"] == [f"{workdir(s)}/**"]
    assert f"{ro.resolve()}/**" in agent["toolsSettings"]["write"]["deniedPaths"] and "**/.env" in agent["toolsSettings"]["write"]["deniedPaths"]
    assert "rm" in agent["toolsSettings"]["shell"]["deniedCommands"]
    import re as _re
    probe = f"sed -i s/a/b/ {ro.resolve()}/x.py"
    assert any(_re.fullmatch(p, probe) for p in agent["toolsSettings"]["shell"]["deniedCommands"])
    assert not any(_re.fullmatch(p, f"ls {workdir(s)}") for p in agent["toolsSettings"]["shell"]["deniedCommands"][1:])
    info = await_finish(t["task_id"], s)
    assert info["status"] == "succeeded"
    assert not Path(meta["agent_file"]).exists()           # 运行目录里的临时 agent 已删除
    assert (hub.task_path(t["task_id"], s) / "agent.json").exists()  # 任务目录保留副本


def test_kiro_write_scope_allowed_and_ro_target_rejected(kiro_settings, tmp_path):
    import json as _json
    from dataclasses import replace
    s = replace(kiro_settings, kiro_write_scope="allowed")
    t = hub.delegate("kiro", "x", workdir(s), None, s, source="web")
    meta = _json.loads((hub.task_path(t["task_id"], s) / "meta.json").read_text())
    assert _json.loads(Path(meta["agent_file"]).read_text())["toolsSettings"]["write"]["allowedPaths"] == \
        [f"{r}/**" for r in s.allowed_roots]
    await_finish(t["task_id"], s)
    s2 = replace(kiro_settings, read_only_roots=(Path(workdir(s)),))
    with pytest.raises(hub.HubError, match="只读参考目录"):
        hub.delegate("kiro", "x", workdir(s2), None, s2, source="web")


def await_finish(task_id, settings):
    import asyncio
    return asyncio.run(finish(task_id, settings))


def test_proxy_only_for_kiro(kiro_settings, monkeypatch):
    import json as _json
    from dataclasses import replace
    from agent_hub import config
    s = replace(kiro_settings, kiro_proxy="http://127.0.0.1:7897")
    env = config.merge_env({"all_proxy": "socks5://x", "PATH": "/bin"}, config.kiro_env(s))
    assert env["https_proxy"] == "http://127.0.0.1:7897" and "all_proxy" not in env and env["PATH"] == "/bin"
    # Kiro 拉起的 MCP server 继承了注入的代理，再派给 worker 时要去掉
    assert "https_proxy" not in config.worker_env(env) and "PATH" in config.worker_env(env)
    # 用户自己环境里的代理（没有注入标记）不动
    assert config.worker_env({"https_proxy": "http://own"}) == {"https_proxy": "http://own"}
    assert config.kiro_env(kiro_settings) == {}


def test_kiro_proxy_validation(settings):
    from agent_hub import config
    assert config.validate({"kiro_proxy": "http://127.0.0.1:7897/"}) == {"kiro_proxy": "http://127.0.0.1:7897"}
    assert config.validate({"kiro_proxy": ""}) == {"kiro_proxy": ""}
    with pytest.raises(config.ConfigError, match="socks5"):
        config.validate({"kiro_proxy": "socks5://127.0.0.1:7897"})


def test_delegate_with_model(settings, monkeypatch):
    import json as _json
    from dataclasses import replace
    from agent_hub import models
    settings = replace(settings, max_running=10)
    monkeypatch.setattr(models, "available_models", lambda s, refresh=False: {
        "dsh": {"choices": ["bailian/fast", "bailian/pro"]}, "workbuddy": {"choices": ["glm-5.4"]}, "kiro": {"choices": []}})
    t = hub.delegate("dsh", "x", workdir(settings), None, settings, model="bailian/fast")
    meta = _json.loads((hub.task_path(t["task_id"], settings) / "meta.json").read_text())
    assert meta["model"] == "bailian/fast" and t["model"] == "bailian/fast"
    patch = Path(meta["argv"][meta["argv"].index("--patch") + 1])
    assert _json.loads(patch.read_text())[0]["config"]["model"] == "fast"
    w = hub.delegate("workbuddy", "x", workdir(settings), None, settings, model="glm-5.4")
    wmeta = _json.loads((hub.task_path(w["task_id"], settings) / "meta.json").read_text())
    assert wmeta["argv"][-2:] == ["--model", "glm-5.4"]
    with pytest.raises(hub.HubError, match="不支持模型"):
        hub.delegate("dsh", "x", workdir(settings), None, settings, model="bailian/nope")
    d = hub.delegate("dsh", "x", workdir(settings), None, settings)  # 不传 model 用默认，不带 --patch
    dmeta = _json.loads((hub.task_path(d["task_id"], settings) / "meta.json").read_text())
    assert "--patch" not in dmeta["argv"] and dmeta["model"] == ""


def _git_repo(path):
    import subprocess as sp
    for args in (["init", "-q"], ["config", "user.email", "t@t"], ["config", "user.name", "t"]):
        sp.run(["git", "-C", str(path), *args], check=True)
    (Path(path) / "old.py").write_text("y = 2\n")
    sp.run(["git", "-C", str(path), "add", "-A"], check=True)
    sp.run(["git", "-C", str(path), "commit", "-qm", "init"], check=True)


def _review_settings(kiro_settings, monkeypatch):
    from dataclasses import replace
    s = replace(kiro_settings, claude_cmd=[sys.executable, str(Path(__file__).with_name("fake_claude.py"))],
                review_mode="changed", max_running=4)
    # runner 进程里通过 load_settings() 读配置；用环境变量把假命令和目录传进去
    monkeypatch.setenv("AGENT_HUB_HOME", str(s.home))
    monkeypatch.setenv("AGENT_HUB_CLAUDE_CMD", " ".join(s.claude_cmd))
    monkeypatch.setenv("AGENT_HUB_ALLOWED_ROOTS", workdir(s))
    monkeypatch.setenv("AGENT_HUB_REVIEW_MODE", "changed")
    monkeypatch.setenv("AGENT_HUB_ENV_FILE", "/nonexistent")
    return s


@pytest.mark.parametrize("bug, verdict", [(False, "pass"), (True, "fail")])
async def test_kiro_change_triggers_independent_review(kiro_settings, monkeypatch, bug, verdict):
    # 单独检查首轮结论，自动修复与复审由 test_review_fail_autofix_then_pass 验证。
    monkeypatch.setenv("AGENT_HUB_REVIEW_FIX_ROUNDS", "0")
    s = _review_settings(kiro_settings, monkeypatch)
    _git_repo(workdir(s))
    prompt = "WRITE 加一个文件" + (" BUGGY" if bug else "")
    t = hub.delegate("kiro", prompt, workdir(s), None, s, source="web")
    info = await finish(t["task_id"], s)
    assert info["status"] == "succeeded" and info.get("review_id"), info
    assert info["review_files"] == ["new_file.py"]
    r = await finish(info["review_id"], s)
    assert r["status"] == "succeeded" and r["verdict"]["verdict"] == verdict and r["models"] == ["qwen4-max"]
    prompt_sent = (hub.task_path(info["review_id"], s) / "stdin.txt").read_text()
    assert "new_file.py" in prompt_sent and "## 结论" not in prompt_sent  # 看不到 Kiro 的汇报
    assert hub.detail(t["task_id"], s)["review"]["verdict"]["verdict"] == verdict


async def test_review_skipped_without_git_or_changes(kiro_settings, monkeypatch):
    s = _review_settings(kiro_settings, monkeypatch)
    t = hub.delegate("kiro", "WRITE x", workdir(s), None, s, source="web")
    assert "git" in (await finish(t["task_id"], s))["review_skipped"]
    _git_repo(workdir(s))
    t2 = hub.delegate("kiro", "只读", workdir(s), None, s, source="web")
    assert (await finish(t2["task_id"], s))["review_skipped"] == "没有代码改动"


def test_claude_role_boundaries_and_verdict_rules(settings):
    from agent_hub.workers import parse_verdict
    with pytest.raises(hub.HubError, match="未知 worker"):
        hub.delegate("claude-lead", "x", workdir(settings), None, settings, source="mcp")
    with pytest.raises(hub.HubError, match="原任务"):
        hub.delegate("claude", "x", workdir(settings), None, settings, source="review")
    v = parse_verdict('x\n```json\n{"verdict": "pass", "issues": [{"severity": "high", "problem": "p"}]}\n```')
    assert v["verdict"] == "fail"  # 有 high 问题不能算通过
    assert parse_verdict("没有 json") is None


async def test_kiro_network_error_auto_resumes(kiro_settings, monkeypatch):
    monkeypatch.setenv("AGENT_HUB_RESUME_DELAY_S", "0")  # runner 是子进程，靠环境变量去掉等待
    t = hub.delegate("kiro", "FLAKY 做点事", workdir(kiro_settings), None, kiro_settings, source="web")
    info = await finish(t["task_id"], kiro_settings)
    assert info["status"] == "succeeded", info
    assert info["kiro_session_id"] == "sess-1" and len(info["resumes"]) == 1
    assert info["resumes"][0]["reason"]  # 记录了匹配到的网络错误
    assert info["output"].startswith("## 结论")


async def test_continue_task_resumes_same_session_and_agent(kiro_settings):
    import json as _json
    t = hub.delegate("kiro", "第一轮", workdir(kiro_settings), None, kiro_settings, source="web")
    first = await finish(t["task_id"], kiro_settings)
    assert first["kiro_session_id"] == "sess-1"
    d = hub.detail(t["task_id"], kiro_settings)
    assert d["can_continue"]
    c = hub.continue_task(t["task_id"], "再加个测试", None, kiro_settings)
    second = await finish(c["task_id"], kiro_settings)
    assert second["status"] == "succeeded"
    meta = _json.loads((hub.task_path(c["task_id"], kiro_settings) / "meta.json").read_text())
    argv = meta["argv"]
    assert argv[argv.index("--resume-id") + 1] == "sess-1"
    assert argv[argv.index("--agent") + 1] == f"orchestrator-{t['task_id']}"  # 沿用原 agent 名
    assert "再加个测试" in argv[-1] and meta["continue_of"] == t["task_id"]
    assert "再加个测试" in meta["original_prompt"] and "第一轮" in meta["original_prompt"]
    assert c["task_id"] in hub.detail(t["task_id"], kiro_settings)["continued_by"]


def test_continue_rejects_non_kiro_and_missing_session(settings):
    t = hub.delegate("dsh", "x", workdir(settings), None, settings)
    time.sleep(1.5)
    with pytest.raises(hub.HubError, match="只有 Kiro"):
        hub.continue_task(t["task_id"], "", None, settings)


def test_protected_dirs_rejected_as_workdir(settings, kiro_settings):
    from dataclasses import replace
    from agent_hub.config import HUB_ROOT
    s = replace(settings, allowed_roots=(HUB_ROOT.parent,), kiro_workspace=HUB_ROOT.parent)
    for target in (HUB_ROOT.parent, HUB_ROOT, HUB_ROOT / "agent_hub"):
        for worker in ("dsh", "workbuddy"):
            with pytest.raises(hub.HubError, match="Kiro 运行目录|受保护目录"):
                hub.delegate(worker, "x", str(target), None, s)
    # Kiro 运行目录下的 .kiro 也受保护
    ws = kiro_settings.kiro_workspace
    s2 = replace(kiro_settings, allowed_roots=(ws,))
    with pytest.raises(hub.HubError, match="受保护目录"):
        hub.delegate("kiro", "x", str(ws / ".kiro"), None, s2, source="web")
    with pytest.raises(hub.HubError, match="Kiro 运行目录"):
        hub.delegate("kiro", "x", str(ws), None, s2, source="web")


def test_task_agent_denies_protected_dirs(kiro_settings):
    import json as _json
    import re as _re
    from agent_hub.config import HUB_ROOT
    t = hub.delegate("kiro", "x", workdir(kiro_settings), None, kiro_settings, source="web")
    meta = _json.loads((hub.task_path(t["task_id"], kiro_settings) / "meta.json").read_text())
    agent = _json.loads(Path(meta["agent_file"]).read_text())
    denied = agent["toolsSettings"]["write"]["deniedPaths"]
    assert f"{HUB_ROOT}/**" in denied and f"{kiro_settings.kiro_workspace / '.kiro'}/**" in denied
    cmds = agent["toolsSettings"]["shell"]["deniedCommands"]
    assert any(_re.fullmatch(p, f"sed -i s/a/b/ {HUB_ROOT}/agent_hub/workers.py") for p in cmds)
    if str(HUB_ROOT).startswith(str(Path.home())):
        rel = str(HUB_ROOT)[len(str(Path.home())) + 1:]
        assert any(_re.fullmatch(p, f"echo x > ~/{rel}/a") for p in cmds)
    assert not any(_re.fullmatch(p, f"ls {workdir(kiro_settings)}") for p in cmds)
    asyncio_finish = __import__("asyncio").run(finish(t["task_id"], kiro_settings))
    assert asyncio_finish["status"] == "succeeded"


def test_dsh_json_events_parsed():
    from agent_hub.workers import parse_output, dsh_event_text
    out = "\n".join([
        '{"type":"session","sessionId":"session-abc","cwd":"/tmp"}',
        '{"type":"status","phase":"turn_start","turn":1}',
        '{"type":"text","text":"你好"}',
        '{"type":"status","phase":"turn_end","turn":1,"reason":{"kind":"completed"}}',
        '{"type":"final","sessionId":"session-abc","reason":{"kind":"completed"},"text":"你好"}'])
    p = parse_output("dsh", out)
    assert p == {"text": "你好", "extra": {"session_id": "session-abc"}}
    assert parse_output("dsh", "旧的纯文本输出")["text"] == "旧的纯文本输出"
    assert dsh_event_text({"type": "text", "text": "x"}) == "x" and dsh_event_text({"type": "final", "text": "x"}) == ""


def test_worktree_git_dir_added_for_workers(settings, tmp_path):
    import subprocess as sp
    from dataclasses import replace
    from agent_hub.workers import build_command
    main, wt = tmp_path / "work" / "repo", tmp_path / "work" / "repo-wt"
    main.mkdir(parents=True)
    _git_repo(main)
    sp.run(["git", "-C", str(main), "worktree", "add", "-q", str(wt), "-b", "agent/x"], check=True)
    s = replace(settings, wb_cmd=["codebuddy"], claude_cmd=["claude"])
    common = str((main / ".git").resolve())
    for worker in ("dsh", "workbuddy", "claude"):
        argv, _ = build_command(worker, "x", s, cwd=wt)
        assert argv[argv.index("--add-dir") + 1] == common, (worker, argv)
    argv, _ = build_command("dsh", "x", s, cwd=main)  # 普通仓库根目录：.git 在 cwd 内，不需要
    assert "--add-dir" not in argv
    argv, _ = build_command("dsh", "x", s, cwd=tmp_path)  # 不是 git 仓库
    assert "--add-dir" not in argv


async def test_protection_configurable(kiro_settings, tmp_path):
    import json as _json
    from dataclasses import replace
    ws = kiro_settings.kiro_workspace
    s = replace(kiro_settings, allowed_roots=(ws,))
    with pytest.raises(hub.HubError, match="Kiro 运行目录"):
        hub.delegate("kiro", "x", str(ws), None, s, source="web")
    # 打开开关：Kiro 可以用运行目录作为目标，受保护目录仍写进权限配置；dsh 仍被拒绝
    s2 = replace(s, allow_workspace_target=True, max_running=4)
    t = hub.delegate("kiro", "x", str(ws), None, s2, source="web")
    meta = _json.loads((hub.task_path(t["task_id"], s2) / "meta.json").read_text())
    assert f"{ws / '.kiro'}/**" in _json.loads(Path(meta["agent_file"]).read_text())["toolsSettings"]["write"]["deniedPaths"]
    await finish(t["task_id"], s2)
    with pytest.raises(hub.HubError, match="Kiro 运行目录"):
        hub.delegate("dsh", "x", str(ws), None, s2)
    with pytest.raises(hub.HubError, match="位于受保护目录"):
        hub.delegate("kiro", "x", str(ws / ".kiro"), None, s2, source="web")
    # 自定义受保护目录；清空后不再保护
    extra = ws / "secret-proj"
    extra.mkdir()
    s3 = replace(s, protected_roots=(extra.resolve(),))
    with pytest.raises(hub.HubError, match="位于受保护目录"):
        hub.delegate("dsh", "x", str(extra), None, s3)
    s4 = replace(s, protected_roots=(), allow_workspace_target=False)
    hub.cancel(hub.delegate("dsh", "SLEEP", str(ws / ".kiro"), None, s4)["task_id"], s4)


def test_bool_and_protected_validation():
    from agent_hub import config
    assert config.validate({"allow_workspace_target": "true"}) == {"allow_workspace_target": True}
    assert config.validate({"allow_workspace_target": False}) == {"allow_workspace_target": False}
    assert config.validate({"protected_roots": []}) == {"protected_roots": []}
    with pytest.raises(config.ConfigError):
        config.validate({"allow_workspace_target": "maybe"})


def test_review_model_passed(settings):
    from dataclasses import replace
    from agent_hub.workers import build_command
    argv, _ = build_command("claude", "x", replace(settings, claude_cmd=["claude"], review_model="qwen4-max"))
    assert argv[argv.index("--model") + 1] == "qwen4-max"
    argv, _ = build_command("claude", "x", replace(settings, claude_cmd=["claude"], review_model=""))
    assert "--model" not in argv


async def _finish_chain(task_id, s, rounds=40):
    return await finish(task_id, s, rounds=rounds)


async def test_review_fail_autofix_then_pass(kiro_settings, monkeypatch):
    from dataclasses import replace
    s = replace(_review_settings(kiro_settings, monkeypatch), review_fix_rounds=2)
    monkeypatch.setenv("AGENT_HUB_KIRO_CMD", " ".join(s.kiro_cmd))
    monkeypatch.setenv("AGENT_HUB_KIRO_WORKSPACE", str(s.kiro_workspace))
    _git_repo(workdir(s))
    t = hub.delegate("kiro", "WRITE 加文件 BUGGY", workdir(s), None, s, source="web")
    k1 = await finish(t["task_id"], s)
    r1 = await finish(k1["review_id"], s)
    assert r1["verdict"]["verdict"] == "fail" and r1.get("autofix_id"), r1
    k2 = await finish(r1["autofix_id"], s)          # Kiro 续接原会话修复
    assert k2["status"] == "succeeded" and k2.get("review_id")
    d2 = hub.detail(r1["autofix_id"], s)
    assert d2["fix_round"] == 1 and d2["source"] == "autofix" and d2["continue_of"] == t["task_id"]
    assert "--resume-id" in d2["argv"]
    r2 = await finish(k2["review_id"], s)          # 再次审查：已修复，通过
    assert hub.get(t["task_id"], s)["delivery"] == "reviewed"
    assert r2["verdict"]["verdict"] == "pass" and not r2.get("autofix_id")
    assert {a["main_id"] for a in (k1, r1, k2, r2)} == {t["task_id"]}
    group, = hub.main_tasks.rebuild(s)["tasks"]
    assert len(group["attempts"]) == 4
    final = hub.detail(t["task_id"], s)
    assert final["review"]["verdict"]["verdict"] == "pass"
    assert final["review_history"][0]["verdict"]["verdict"] == "fail"
    rp = (hub.task_path(k2["review_id"], s) / "stdin.txt").read_text()
    assert "独立审查" not in rp.split("## 目标目录")[0]  # 审查问题没有混进“原始任务”


async def test_needs_human_recorded_and_skipped(kiro_settings, monkeypatch):
    from dataclasses import replace
    s = replace(_review_settings(kiro_settings, monkeypatch), review_fix_rounds=2)
    monkeypatch.setenv("AGENT_HUB_KIRO_CMD", " ".join(s.kiro_cmd))
    monkeypatch.setenv("AGENT_HUB_KIRO_WORKSPACE", str(s.kiro_workspace))
    _git_repo(workdir(s))
    # 只有需要人决定的问题：不自动修复，记录下来
    t = hub.delegate("kiro", "WRITE 加文件 HUMANQ", workdir(s), None, s, source="web")
    k = await finish(t["task_id"], s)
    r = await finish(k["review_id"], s)
    assert r["verdict"]["verdict"] == "fail" and not r.get("autofix_id") and "需要你决定" in r["autofix_skipped"]
    items = hub.detail(t["task_id"], s)["human_items"]
    assert any(x["source"] == "独立审查" and "方案" in x["text"] for x in items)
    assert any(x["task_id"] == k["review_id"] and x["needs_human"] for x in hub.list_tasks(s, limit=20))


async def test_kiro_report_human_items(kiro_settings):
    t = hub.delegate("kiro", "只读 ASKHUMAN", workdir(kiro_settings), None, kiro_settings, source="web")
    await finish(t["task_id"], kiro_settings)
    d = hub.detail(t["task_id"], kiro_settings)
    assert [(x["source"], x["text"]) for x in d["human_items"]] == [("Kiro 汇报", "默认端口用 80 还是 8080 需要你定")]
    assert [x["needs_human"] for x in hub.list_tasks(kiro_settings, limit=1)] == [True]
    assert hub.report_human_items("## 需要用户决定的事项\n无") == []


async def test_autofix_round_limit(kiro_settings, monkeypatch):
    from dataclasses import replace
    s = replace(_review_settings(kiro_settings, monkeypatch), review_fix_rounds=0)
    monkeypatch.setenv("AGENT_HUB_KIRO_CMD", " ".join(s.kiro_cmd))
    monkeypatch.setenv("AGENT_HUB_KIRO_WORKSPACE", str(s.kiro_workspace))
    monkeypatch.setenv("AGENT_HUB_REVIEW_FIX_ROUNDS", "0")
    _git_repo(workdir(s))
    t = hub.delegate("kiro", "WRITE BUGGY", workdir(s), None, s, source="web")
    r = await finish((await finish(t["task_id"], s))["review_id"], s)
    assert not r.get("autofix_id") and "已关闭" in r["autofix_skipped"]


def test_report_human_items_groups_sub_options():
    rep = "## 需要用户决定的事项\n1. avg([]) 怎么处理。可选：\n   - 返回 0\n   - 抛异常\n2. 要不要删 __pycache__\n"
    assert hub.report_human_items(rep) == ["avg([]) 怎么处理。可选：\n- 返回 0\n- 抛异常"]  # __pycache__ 不算决策


@pytest.mark.skipif(not Path("/usr/bin/sandbox-exec").exists(), reason="需要 macOS sandbox-exec")
async def test_kiro_sandbox_blocks_shell_redirect(kiro_settings, tmp_path):
    import json as _json
    from dataclasses import replace
    outside = Path.home() / ".agent-hub-sbx-test"   # 不在临时目录（临时目录对 CLI 是放行的）
    outside.mkdir(exist_ok=True)
    try:
        s = replace(kiro_settings, protected_roots=(outside.resolve(),))
        t = hub.delegate("kiro", f"WRITE 然后 SHELLWRITE {outside}/x", workdir(s), None, s, source="web")
        meta = _json.loads((hub.task_path(t["task_id"], s) / "meta.json").read_text())
        assert meta["sandboxed"] and meta["argv"][0] == "/usr/bin/sandbox-exec"
        info = await finish(t["task_id"], s)
        assert info["status"] == "succeeded"
        assert (Path(workdir(s)) / "new_file.py").exists()   # 目标目录可写
        assert not (outside / "x").exists()                  # 沙箱挡住了目标目录外的写入
        assert "shellwrite=denied" in (hub.task_path(t["task_id"], s) / "stdout.log").read_text()
        t2 = hub.delegate("kiro", "x", workdir(s), None, replace(s, kiro_sandbox=False), source="web")
        assert "sandbox-exec" not in _json.loads((hub.task_path(t2["task_id"], s) / "meta.json").read_text())["argv"][0]
        await finish(t2["task_id"], s)
    finally:
        import shutil
        shutil.rmtree(outside, ignore_errors=True)


def test_review_incremental_dirty_and_unicode(settings):
    from agent_hub import review
    root = settings.allowed_roots[0]
    _git_repo(root)
    (root / "old.py").write_text("before\n")
    (root / "中文 文件").write_text("before")
    base = review.baseline(root)
    assert not review.collect_changes(root, base)["files"]
    (root / "old.py").write_text("after\n")
    (root / "中文 文件").write_text("after")
    changes = review.collect_changes(root, base)
    assert changes["files"] == ["old.py", "中文 文件"]
    assert "-before" in changes["diff"] and "+after" in changes["diff"]


async def test_git_exclusive(settings):
    _git_repo(workdir(settings))
    task = hub.delegate("dsh", "SLEEP", workdir(settings), None, settings)
    try:
        with pytest.raises(hub.HubError, match="工作区"):
            hub.delegate("dsh", "other", workdir(settings), None, settings)
    finally:
        hub.cancel(task["task_id"], settings)


@pytest.mark.parametrize("exit_code", [0, 2])
async def test_isolated_validation(kiro_settings, monkeypatch, exit_code):
    import json
    s = _review_settings(kiro_settings, monkeypatch)
    parent = s.allowed_roots[0]
    project = parent / "demo"
    project.mkdir()
    _git_repo(project)
    s.home.mkdir(exist_ok=True)
    config = {"worktree": True, "tests": [[sys.executable, "-c", f"print('checked');exit({exit_code})"]]}
    (s.home / "projects.json").write_text(json.dumps({str(project): config}))
    t = hub.delegate("kiro", "WRITE", str(project), None, s, source="web")
    info = await finish(t["task_id"], s)
    assert (Path(t["cwd"]) / "new_file.py").exists(), info
    assert not (project / "new_file.py").exists()
    assert "checked" in info["validation_tail"]
    if exit_code:
        assert info["delivery"] == "failed" and not info.get("review_id")
    else:
        await finish(info["review_id"], s)
        assert hub.get(t["task_id"], s)["delivery"] == "passed"


async def test_parallel_hub_worktrees(settings, monkeypatch):
    import json
    from agent_hub import workspace
    base = settings.allowed_roots[0] / "repo"
    base.mkdir()
    _git_repo(base)
    root = workspace.create(base, "integration", False)
    parent = "20261216-110000-kiro-abcdef"
    directory = hub.tasks_dir(settings) / parent
    directory.mkdir()
    (directory / "meta.json").write_text(json.dumps({
        "worker": "kiro", "cwd": str(root), "project": str(base), "git_root": str(root)
    }))
    with pytest.raises(hub.HubError, match="主控"):
        hub.delegate("dsh", "x", str(root), None, settings, isolate=True)
    monkeypatch.setenv(hub.PARENT_ENV, parent)
    jobs = [hub.delegate(w, "PARALLEL_WRITE", str(root), None, settings, isolate=True)
            for w in ("dsh", "workbuddy")]
    assert jobs[0]["cwd"] != jobs[1]["cwd"]
    for job in jobs:
        info = await finish(job["task_id"], settings)
        assert info["status"] == "succeeded", info
        assert (Path(job["cwd"]) / "old.py").read_text() == job["branch"].split("/")[1]
    assert (root / "old.py").read_text() == "y = 2\n"
    assert not workspace.git(root, "status", "--porcelain")
    child = Path(jobs[0]["cwd"])
    task = jobs[0]["task_id"]
    with pytest.raises(hub.HubError, match="遗留"):
        hub.release_worktree(task, settings)
    workspace.git(child, "commit", "-am", "done")
    with pytest.raises(hub.HubError, match="尚未合入"):
        hub.release_worktree(task, settings)
    workspace.git(root, "merge", "--ff-only", jobs[0]["branch"])
    assert hub.release_worktree(task, settings)["released"]
    assert not child.exists() and Path(jobs[1]["cwd"]).exists()
    assert (base / "old.py").read_text() == "y = 2\n"


async def test_snapshot_detects_repo_changes(kiro_settings):
    import subprocess as sp
    from dataclasses import replace
    s = replace(kiro_settings, kiro_sandbox=False)
    _git_repo(workdir(s))
    Path(workdir(s), "mine.txt").write_text("我没提交的改动\n")
    # 正常任务：只新增文件，不报变化；快照不改动工作区
    t1 = hub.delegate("kiro", "WRITE 加文件", workdir(s), None, s, source="web")
    i1 = await finish(t1["task_id"], s)
    assert not i1.get("repo_changes"), i1.get("repo_changes")
    assert Path(workdir(s), "mine.txt").read_text() == "我没提交的改动\n"
    ref = hub.detail(t1["task_id"], s)["snapshot"]["ref"]
    assert sp.run(["git", "-C", workdir(s), "rev-parse", "--verify", ref], capture_output=True).returncode == 0
    # 切分支 + 覆盖用户的未提交改动：都报出来，并给出恢复命令
    t2 = hub.delegate("kiro", "MESSREPO", workdir(s), None, s, source="web")
    rc = (await finish(t2["task_id"], s))["repo_changes"]
    assert any("分支" in w for w in rc["warnings"]) and any("mine.txt" in w for w in rc["warnings"])
    restore = next(c for c in rc["restore"] if "restore --source" in c)
    sp.run(["git", "-C", workdir(s), "switch", "-q", "-"], check=True)
    sp.run(restore.split(" -- ")[0].split() + ["--", "mine.txt"], check=True)
    assert Path(workdir(s), "mine.txt").read_text() == "我没提交的改动\n"   # 能恢复


async def test_snapshot_skipped_for_non_git(kiro_settings):
    t = hub.delegate("kiro", "只读", workdir(kiro_settings), None, kiro_settings, source="web")
    await finish(t["task_id"], kiro_settings)
    assert hub.detail(t["task_id"], kiro_settings)["snapshot"] is None


@pytest.mark.parametrize("prompt", ["code", "FAIL", "EMPTY"])
async def test_codex_cli(settings, prompt):
    from dataclasses import replace
    s = replace(settings, codex_cmd=[sys.executable, str(Path(FAKE).with_name("fake_codex.py"))],
                codex_effort="high")
    _git_repo(workdir(s))
    t = hub.delegate("codex", prompt, workdir(s), None, s, source="web", model="test-model")
    result = await finish(t["task_id"], s)
    if prompt != "code":
        assert result["status"] == "failed" and result["error"]
        return
    assert result["status"] == "succeeded" and result["usage"]["output_tokens"] == 4
    assert result["output"] == prompt
    detail = hub.detail(t["task_id"], s)
    assert 'model_reasoning_effort="high"' in detail["argv"] and "test-model" in detail["argv"]
    assert detail["can_continue"] and detail["session_id"]
    resumed = hub.continue_task(t["task_id"], "followup", None, s)
    again = await finish(resumed["task_id"], s)
    assert again["output"] == "followup" and again["session_id"] == result["session_id"]


def test_codex_environment(tmp_path, monkeypatch):
    from agent_hub import codex
    monkeypatch.setenv("BAILIAN_API_KEY", "test")
    env = codex.environment(tmp_path, "http://localhost:7897")
    assert "BAILIAN_API_KEY" not in env and env["HTTPS_PROXY"] == "http://localhost:7897"


async def test_auto_controller_and_cross_review(kiro_settings, monkeypatch):
    from dataclasses import replace
    s = replace(_review_settings(kiro_settings, monkeypatch),
                codex_cmd=[sys.executable, str(Path(FAKE).with_name("fake_codex.py"))])
    root = workdir(s)
    _git_repo(root)
    s = replace(s, kiro_cmd=["/no/such/kiro"])
    task = hub.delegate("auto", "重构 WRITE_DEMO", root, None, s, source="web", economy=True)
    result = await finish(task["task_id"], s)
    assert result["worker"] == "codex" and result["role"] == "lead"
    assert result["review_worker"] == "claude" and "代码" in result["route_reason"]
    assert 'model_reasoning_effort="low"' in hub.detail(task["task_id"], s)["argv"]
    await finish(result["review_id"], s)
    assert hub.get(task["task_id"], s)["delivery"] == "reviewed"


async def test_kiro_reviewed_by_codex(kiro_settings, monkeypatch):
    from dataclasses import replace
    s = replace(_review_settings(kiro_settings, monkeypatch),
                codex_cmd=[sys.executable, str(Path(FAKE).with_name("fake_codex.py"))])
    monkeypatch.setenv("AGENT_HUB_CODEX_CMD", " ".join(s.codex_cmd))
    _git_repo(workdir(s))
    task = hub.delegate("kiro", "WRITE", workdir(s), None, s, source="web", reviewer="codex")
    r = await finish(task["task_id"], s)
    check = await finish(r["review_id"], s)
    detail = hub.detail(check["task_id"], s)
    assert check["role"] == "review" and check["worker"] == "codex"
    assert "read-only" in detail["argv"] and not detail["can_continue"]
    assert check["verdict"]["verdict"] == "pass"
    assert hub.get(task["task_id"], s)["delivery"] == "reviewed"


def test_route_rules(kiro_settings):
    from agent_hub import routing
    s = kiro_settings
    root = s.allowed_roots[0]
    assert routing.choose("文档任务，不要执行 Python", s, False, root)[0] == "workbuddy"
    assert routing.choose("多项目进度分析", s, True, root)[0] == "kiro"
    assert routing.choose("修复接口", s, False, root)[0] == "kiro"
    assert routing.choose("重构接口", s, True, root)[0] == "kiro"
    with pytest.raises(ValueError):
        routing.reviewer({"worker":"codex", "reviewer":"codex"}, s)


async def test_economy_budget(settings, monkeypatch):
    import json
    parent = "20261216-110000-codex-abcdef"
    directory = hub.tasks_dir(settings) / parent
    directory.mkdir()
    (directory / "meta.json").write_text(json.dumps({
        "worker":"codex", "role":"lead", "economy":True, "cwd":workdir(settings), "agent_root":parent
    }))
    monkeypatch.setenv(hub.PARENT_ENV, parent)
    for _ in range(2):
        t = hub.delegate("auto", "函数实现", workdir(settings), None, settings)
        assert (await finish(t["task_id"], settings))["status"] == "succeeded"
    with pytest.raises(hub.HubError, match="节省模式"):
        hub.delegate("dsh", "more", workdir(settings), None, settings)


def test_empty_commit_baseline(settings):
    from agent_hub import workspace, review
    root = settings.allowed_roots[0]
    workspace.git(root, "init", "-q")
    workspace.git(root, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                  "commit", "-qm", "empty", "--allow-empty")
    base = review.baseline(root)
    (root / "new.py").write_text("pass")
    assert review.collect_changes(root, base)["files"] == ["new.py"]


async def test_bailian_roles_and_resume(settings, monkeypatch):
    import json
    from dataclasses import replace
    s = replace(settings, claude_cmd=[sys.executable, str(Path(FAKE).with_name("fake_claude.py"))],
                claude_model="qwen-exec", codex_cmd=[sys.executable], review_model="qwen-review", kiro_sandbox=False)
    monkeypatch.setenv("AGENT_HUB_HOME", str(s.home))
    monkeypatch.setenv("AGENT_HUB_ENV_FILE", "/nonexistent")
    monkeypatch.setenv("AGENT_HUB_REVIEW_MODE", "off")
    t = hub.delegate("claude-bailian-lead", "role", workdir(s), None, s, source="web",
                     preferred_worker="claude-bailian", reviewer="codex")
    await finish(t["task_id"], s)
    lead = hub.detail(t["task_id"], s)
    assert lead["role"] == "lead" and lead["model"] == "qwen-exec"
    assert "mcp__agent_hub__delegate_task" in lead["argv"]
    assert lead["preferred_worker"] == "claude" and lead["reviewer"] == "codex"
    assert lead["can_continue"]
    again = hub.continue_task(t["task_id"], "more", None, s)
    await finish(again["task_id"], s)
    d = hub.detail(again["task_id"], s)
    assert "--resume" in d["argv"] and d["preferred_worker"] == "claude"
    assert d["reviewer"] == "codex" and d["role"] == "lead"
    owner = "20261216-111111-kiro-abcdef"
    folder = hub.tasks_dir(s) / owner
    folder.mkdir()
    (folder / "meta.json").write_text(json.dumps({"worker":"kiro", "preferred_worker":"claude",
                                                 "cwd":workdir(s), "project":workdir(s)}))
    monkeypatch.setenv(hub.PARENT_ENV, owner)
    child = hub.delegate("dsh", "work", workdir(s), None, s, model="other/provider")
    await finish(child["task_id"], s)
    w = hub.detail(child["task_id"], s)
    assert (w["worker"], w["role"], w["model"]) == ("claude", "worker", "qwen-exec")
    assert "mcp__agent_hub__delegate_task" not in w["argv"] and not w["can_continue"]
    assert "Write" in w["argv"] and "Bash" not in w["argv"]


def test_auto_judge_prefers_bailian_unless_involved(settings):
    from dataclasses import replace
    from agent_hub import routing
    s = replace(settings, claude_cmd=[sys.executable], codex_cmd=[sys.executable], review_model="qwen4-max")
    author = {"worker":"kiro", "model":"claude-opus"}
    assert routing.reviewer(author, s)[0] == "claude"
    assert routing.reviewer(author, s, [{"worker":"claude","model":"qwen4-max"}])[0] == "codex"
    with pytest.raises(ValueError):
        routing.reviewer({"worker":"claude", "reviewer":"claude", "model":"qwen4-max"}, s)


@pytest.mark.parametrize("worker", ["workbuddy", "dsh"])
async def test_zero_exit_structured_error(settings, worker):
    task = hub.delegate(worker, "STRUCTURED_ERROR", workdir(settings), None, settings)
    info = await finish(task["task_id"], settings)
    assert info["exit_code"] == 0
    assert info["status"] == "failed"
    assert "worker failure" in info["error"]
    assert "validation" not in info


@pytest.mark.parametrize("working", ["y = 2\n", "working\n"])
def test_review_index_independent_of_working_tree(settings, working):
    from agent_hub import review, workspace
    root = settings.allowed_roots[0]
    _git_repo(root)
    path = root / "old.py"
    path.write_text("prior\n")
    workspace.git(root, "add", "old.py")
    path.write_text("y = 2\n")
    base = review.baseline(root)
    assert not review.collect_changes(root, base)["files"]
    path.write_text("staged\n")
    workspace.git(root, "add", "old.py")
    path.write_text(working)
    changes = review.collect_changes(root, base)
    assert changes["files"] == ["old.py"]
    assert "-prior" in changes["diff"] and "+staged" in changes["diff"]
    assert "+prior" not in changes["diff"]
    if working == "working\n":
        assert "+working" in changes["diff"]
    assert workspace.git(root, "show", ":old.py").strip() == "staged"


def _record(settings, number, worker="dsh", result=None, **extra):
    import json
    directory = hub.tasks_dir(settings) / f"20261216-151515-{worker}-{number:06d}"
    directory.mkdir()
    meta = dict(id=directory.name, worker=worker, created_at=time.time(), cwd=workdir(settings),
                prompt="sample", timeout_s=10, argv=[sys.executable, "-c", "pass"], **extra)
    (directory / "meta.json").write_text(json.dumps(meta))
    if result:
        (directory / "result.json").write_text(json.dumps(result))
    return directory


def _live_lead(settings, number, worker="kiro", **extra):
    """模拟运行中的主控：测试进程充当它的 Runner（runner.pid 指向存活进程）。

    只有记录、没有 PID 的任务只在 30 秒启动宽限期内算运行中（KB-029），测试较慢时会变为失联，
    子任务派发随即报“父任务已结束”。需要父任务一直存活的用例用这个夹具。
    """
    import os
    directory = _record(settings, number, worker, **extra)
    (directory / "runner.pid").write_text(str(os.getpid()))
    return directory


async def test_required_optional_and_retry(settings, monkeypatch):
    from agent_hub import runner
    parent = _live_lead(settings, 1)
    monkeypatch.setenv(hub.PARENT_ENV, parent.name)
    async def dispatch(prompt, **kw):
        task = hub.delegate("dsh", prompt, workdir(settings), None, settings, **kw)
        return await finish(task["task_id"], settings)

    failed = await dispatch("FAIL")
    await dispatch("FAIL", optional=True)
    retry = await dispatch("FAIL", retry_of=failed["task_id"])
    last = await dispatch("ok", retry_of=retry["task_id"])
    assert last["unit_id"] == retry["unit_id"] == failed["task_id"]
    assert last["main_id"] == parent.name
    assert not runner._finish_children(parent)
    with pytest.raises(hub.HubError, match="正在退出"):
        await dispatch("late")


@pytest.mark.parametrize("live", [False, True])
def test_parent_after_startup_grace(settings, monkeypatch, live):
    """KB-029：超过 30 秒启动宽限期后，没有 PID 的父任务判为失联并拒绝派发；有存活 Runner 的父任务不受影响。"""
    import os
    parent = (_live_lead if live else lambda s, n: _record(s, n, "kiro"))(settings, 1)
    old = time.time() - 31  # 确定性地模拟“已超过宽限期”，不依赖测试运行快慢
    os.utime(parent, (old, old))
    monkeypatch.setenv(hub.PARENT_ENV, parent.name)
    assert hub._status(parent)["status"] == ("running" if live else "lost")
    if live:
        child = hub.delegate("dsh", "ok", workdir(settings), None, settings)
        assert hub._read_meta(hub.task_path(child["task_id"], settings))["parent_id"] == parent.name
    else:
        with pytest.raises(hub.HubError, match="父任务已结束"):
            hub.delegate("dsh", "ok", workdir(settings), None, settings)


@pytest.mark.parametrize("unintegrated", [False, True])
def test_failed_child_blocks_validation(settings, unintegrated):
    import subprocess
    parent = _record(settings, 1, "codex", role="lead", tests=[[sys.executable, "-c", "pass"]])
    (parent / "stdin.txt").write_text("ok")
    import json
    meta = json.loads((parent / "meta.json").read_text())
    meta["argv"] = [sys.executable, str(ROOT / "tests/fake_codex.py"), "exec", "--json", "--sandbox", "workspace-write", "-"]
    (parent / "meta.json").write_text(json.dumps(meta))
    if unintegrated:
        from agent_hub import workspace
        root = settings.allowed_roots[0]
        _git_repo(root)
        child = _record(settings, 2, result={"status": "succeeded"}, parent_id=parent.name, isolated_child=True)
        path = workspace.create(root, child.name, True)
        (path / "old.py").write_text("child only")
        (child / "meta.json").write_text(json.dumps({**hub._read_meta(child), "cwd": str(path)}))
    else:
        child = _record(settings, 2, result={"status": "failed"}, parent_id=parent.name)
    subprocess.run([sys.executable, "-m", "agent_hub.runner", str(parent)], check=True)
    info = hub.get(parent.name, settings)
    assert info["codex_completed"]
    if unintegrated:
        assert child.name in info["unintegrated_children"] and "old.py" in info["error"]
        assert (path / "old.py").read_text() == "child only"
    else:
        assert "必需子任务" in info["error"]
        assert info["failed_children"] == [child.name]
    assert info["delivery"] == "failed" and "validation" not in info


def test_child_cancel_before_pid(settings):
    import subprocess
    from concurrent.futures import ThreadPoolExecutor
    from agent_hub import runner
    parent = _record(settings, 1, "kiro")
    child = _record(settings, 2, parent_id=parent.name)
    with ThreadPoolExecutor() as pool:
        finished = pool.submit(runner._finish_children, parent)
        for _ in range(100):
            if (child / "cancel_requested").exists():
                break
            time.sleep(.02)
        assert not finished.done()
        subprocess.run([sys.executable, "-m", "agent_hub.runner", str(child)], check=True)
        assert finished.result()["cancelled_children"] == [child.name]
    assert hub.get(child.name, settings)["status"] == "cancelled"
    assert not (child / "stdout.log").exists()


def test_delivery_stats_and_missing_review(settings):
    review = _record(settings, 1, "claude", result={"status": "succeeded", "verdict_value": "fail"})
    parent = _record(settings, 2, "kiro", result={"status": "succeeded", "review_id": review.name})
    assert not hub.list_tasks(settings, worker="kiro", status="succeeded")
    assert hub.list_tasks(settings, status="rejected")[0]["task_id"] == parent.name
    stats = hub.stats(settings)["workers"]["kiro"]
    assert stats["success_rate"] == 1 and stats["delivery_rate"] == 0
    review.rename(settings.home / "removed")
    info = hub.detail(parent.name, settings)
    assert info["delivery"] == "unverified" and info["missing_task"] == review.name
    assert hub.list_tasks(settings, status="unverified")


def test_long_dsh_log(settings):
    import json
    task = _record(settings, 1)
    content = "字" * 30000
    path = task / "stdout.log"
    path.write_text(json.dumps({"type": "text", "text": content}, ensure_ascii=False))
    assert hub.read_log(task.name, "stdout", 0, settings)["offset"] == 0
    with path.open("a") as f:
        f.write('\n{"type":"text","text":"tail"}')
    first = hub.read_log(task.name, "stdout", 0, settings)
    assert first["data"] == content
    (task / "result.json").write_text('{"status":"succeeded"}')
    last = hub.read_log(task.name, "stdout", first["offset"], settings)
    assert last["data"] == "tail" and last["offset"] == last["size"]


@pytest.mark.parametrize("stage", ["baseline", "launch", "dirty"])
def test_dispatch_rollback(settings, monkeypatch, stage):
    import json
    from agent_hub import workspace
    project = settings.allowed_roots[0] / "project"
    project.mkdir()
    _git_repo(project)
    settings.home.mkdir()
    (settings.home / "projects.json").write_text(json.dumps({str(project): {"worktree": True}}))
    original = hub.subprocess.Popen
    def launch(argv, *args, **kwargs):
        if "agent_hub.runner" in argv:
            raise OSError("mock launch")
        return original(argv, *args, **kwargs)
    def baseline(path):
        if stage == "dirty":
            (path / "new").write_text("keep")
        raise OSError("mock baseline")
    if stage == "launch":
        monkeypatch.setattr(hub.subprocess, "Popen", launch)
    else:
        monkeypatch.setattr(hub.review, "baseline", baseline)
    with pytest.raises(hub.HubError, match="mock|保留"):
        hub.delegate("codex-lead", "test", str(project), None, settings, source="web")
    trees = list(project.parent.glob("agent-*"))
    if stage == "dirty":
        assert (trees[0] / "new").read_text() == "keep"
    else:
        assert not trees and not workspace.git(project, "branch", "--list", "agent/*")
    if stage == "launch":
        assert hub.list_tasks(settings)[0]["status"] == "failed"


def test_unborn_baseline(settings):
    from agent_hub import review, workspace
    root = settings.allowed_roots[0]
    workspace.git(root, "init", "-q")
    empty = review.baseline(root)
    assert empty["head"] is None
    path = root / "first.py"
    path.write_text("before\n")
    assert review.collect_changes(root, empty)["files"] == ["first.py"]
    workspace.git(root, "add", "first.py")
    base = review.baseline(root)
    assert not review.collect_changes(root, base)["files"]
    path.write_text("after\n")
    workspace.git(root, "add", "first.py")
    path.write_text("before\n")
    assert "+after" in review.collect_changes(root, base)["diff"]
    assert workspace.git(root, "show", ":first.py") == "after"


def test_unborn_worktree_requires_commit(settings):
    import json
    from agent_hub import workspace
    project = settings.allowed_roots[0] / "demo"
    project.mkdir()
    workspace.git(project, "init", "-q")
    settings.home.mkdir()
    (settings.home / "projects.json").write_text(json.dumps({str(project): {"worktree": True}}))
    with pytest.raises(hub.HubError, match="首次提交"):
        hub.delegate("codex-lead", "test", str(project), None, settings, source="web")
    assert not list(project.parent.glob("agent-*"))
    assert not hub.list_tasks(settings)


def test_zero_timeout_rejected(settings, monkeypatch):
    from unittest.mock import Mock
    original = hub.subprocess.Popen
    launch = Mock(side_effect=AssertionError("unexpected runner"))
    def guarded(argv, *args, **kwargs):
        if "agent_hub.runner" in argv:
            return launch(argv)
        return original(argv, *args, **kwargs)
    monkeypatch.setattr(hub.subprocess, "Popen", guarded)
    for value in (0, -1, settings.max_timeout_s + 1):
        with pytest.raises(hub.HubError, match="timeout_s"):
            hub.delegate("dsh", "test", workdir(settings), value, settings)
    for worker in ("codex", "claude"):
        with pytest.raises(hub.HubError, match="timeout_s"):
            hub.delegate(worker, "test", workdir(settings), 0, settings, source="review", review_of="demo")
    prior = _record(settings, 1, "codex", result={"status": "succeeded", "session_id": "a" * 36})
    with pytest.raises(hub.HubError, match="timeout_s"):
        hub.continue_task(prior.name, "more", 0, settings)
    launch.assert_not_called()


@pytest.mark.parametrize("value", [None, 1, "max"])
async def test_timeout_boundaries(settings, value):
    timeout = settings.max_timeout_s if value == "max" else value
    task = hub.delegate("dsh", "test", workdir(settings), timeout, settings)
    assert task["timeout_s"] == (settings.default_timeout_s if value is None else timeout)
    assert (await finish(task["task_id"], settings))["status"] == "succeeded"


async def test_unborn_kiro_review(kiro_settings, monkeypatch):
    from agent_hub import workspace
    s = _review_settings(kiro_settings, monkeypatch)
    root = s.allowed_roots[0]
    workspace.git(root, "init", "-q")
    task = hub.delegate("kiro", "WRITE 加一个文件", str(root), None, s, source="web")
    info = await finish(task["task_id"], s)
    assert info["review_files"] == ["new_file.py"]
    check = await finish(info["review_id"], s)
    assert check["verdict"]["verdict"] == "pass"
    assert workspace.current_commit(root) is None


@pytest.mark.parametrize("case", ["dirty", "untracked", "staged_only", "unmerged", "missing",
                                  "readonly", "copied", "merged", "released"])
def test_required_worktree_integration(settings, case):
    import json
    from agent_hub import workspace, runner
    root = settings.allowed_roots[0]
    _git_repo(root)
    parent = _record(settings, 1, role="lead")
    child = _record(settings, 2, result={"status": "succeeded"}, parent_id=parent.name, isolated_child=True)
    path = workspace.destination(root, child.name, True)
    meta = hub._read_meta(child)
    meta["cwd"] = str(path)
    (child / "meta.json").write_text(json.dumps(meta))
    if case != "missing":
        workspace.create(root, child.name, True)
    if case in ("dirty", "staged_only", "unmerged", "merged", "released", "copied"):
        (path / "old.py").write_text("new")
    if case in ("untracked", "copied"):
        (path / "new.py").write_text("added")
    if case == "copied":
        (root / "old.py").write_text("new")
        (root / "new.py").write_text("added")
    if case == "staged_only":
        workspace.git(path, "add", "old.py")
        (path / "old.py").write_text("y = 2\n")
    if case in ("unmerged", "merged", "released"):
        workspace.git(path, "commit", "-am", "child")
    if case in ("merged", "released"):
        workspace.git(root, "merge", "--ff-only", "agent/" + child.name)
    if case == "released":
        from unittest.mock import patch
        with patch.dict("os.environ", {hub.PARENT_ENV: parent.name}):
            hub.release_worktree(child.name, settings)
    result = runner._finish_children(parent)
    if case in ("readonly", "copied", "merged", "released"):
        assert result == {}
    else:
        assert child.name in result["unintegrated_children"]
        if case == "dirty":
            assert (path / "old.py").read_text() == "new"


@pytest.mark.parametrize("issues, expected", [
    ([], "pass"), ([{"severity": " Medium "}], "fail"), ([{"severity": "HIGH"}], "fail"),
    ({"severity": "high"}, None), (1, None), ([None], None), ([{"severity": "other"}], None),
    (None, None),
])
def test_strict_review_verdict(issues, expected):
    import json
    from agent_hub.workers import parse_verdict
    text = "```json\n" + json.dumps({"verdict": "pass", "issues": issues}) + "\n```"
    verdict = parse_verdict(text)
    assert (verdict and verdict["verdict"]) == expected


def test_invalid_review_not_lost_or_accepted(settings):
    import json
    import subprocess
    check = _record(settings, 1, "claude", role="review", review_of="parent")
    parent = _record(settings, 2, "kiro", result={"status": "succeeded", "validation": "passed",
                                               "review_id": check.name})
    output = json.dumps({"is_error": False, "result": '```json\n{"verdict":"pass","issues":1}\n```'})
    meta = hub._read_meta(check)
    meta.update(argv=[sys.executable, "-c", f"print({output!r})"], review_of=parent.name)
    (check / "meta.json").write_text(json.dumps(meta))
    subprocess.run([sys.executable, "-m", "agent_hub.runner", str(check)], check=True)
    result = hub.get(check.name, settings)
    assert result["status"] == "failed" and "审查" in result["error"]
    assert "issues" in result["output"] and "autofix_id" not in result
    assert hub.get(parent.name, settings)["delivery"] == "unverified"


# ---- B14 / B15：会话连续性和续跑互斥 ----

def _hold_runner(monkeypatch, match="-kiro-", fail=False):
    """只替换匹配任务的 Runner 启动：不启动进程，任务在 30 秒内保持 running；fail=True 模拟启动失败。"""
    from unittest.mock import Mock
    original = hub.subprocess.Popen
    launched = []

    def launch(argv, *args, **kwargs):
        if "agent_hub.runner" in argv and match in argv[-1]:
            if fail:
                raise OSError("mock launch")
            launched.append(Path(argv[-1]).name)
            return Mock()
        return original(argv, *args, **kwargs)
    monkeypatch.setattr(hub.subprocess, "Popen", launch)
    return launched


SID = "01a27dd3-2b7c-7793-b6ca-ea9d6a5ca061"


@pytest.mark.parametrize("worker", ["codex", "claude", "kiro"])
def test_concurrent_continue_accepted_once(kiro_settings, monkeypatch, worker):
    import json
    from concurrent.futures import ThreadPoolExecutor
    from dataclasses import replace
    s = replace(kiro_settings, max_kiro_running=4, max_running=4,
                codex_cmd=[sys.executable, str(Path(FAKE).with_name("fake_codex.py"))],
                claude_cmd=[sys.executable, str(Path(FAKE).with_name("fake_claude.py"))])
    assert not (s.allowed_roots[0] / ".git").exists()  # 非 Git 目录
    key = "kiro_session_id" if worker == "kiro" else "session_id"
    extra = {"agent_root": None} if worker != "kiro" else {}
    first = _record(s, 1, worker, result={"status": "succeeded", key: SID}, **extra)
    other = _record(s, 2, worker, result={"status": "succeeded", key: SID.replace("a", "b")}, **extra)
    for d in (first, other):
        if worker == "kiro":
            m = hub._read_meta(d)
            (d / "meta.json").write_text(json.dumps({**m, "agent_root": d.name}))
    launched = _hold_runner(monkeypatch, f"-{worker}-")
    errors = []

    def attempt(_):
        try:
            return hub.continue_task(first.name, "继续", None, s)["task_id"]
        except hub.HubError as exc:
            errors.append(str(exc))
    with ThreadPoolExecutor(4) as pool:
        accepted = [t for t in pool.map(attempt, range(4)) if t]
    assert len(accepted) == 1 and len(errors) == 3, (accepted, errors)
    assert all("同一会话" in e for e in errors)
    # 不同会话不受影响
    assert hub.continue_task(other.name, "另一会话", None, s)["task_id"]
    # 首个续跑结束后可以再次续跑
    (hub.task_path(accepted[0], s) / "result.json").write_text(json.dumps({"status": "succeeded", key: SID}))
    again = hub.continue_task(first.name, "再继续", None, s)
    assert again["task_id"] not in accepted and len(launched) == 3
    # 续跑中的任务同样占用会话：从它续跑也被拒绝
    (hub.task_path(accepted[0], s) / "result.json").unlink()
    with pytest.raises(hub.HubError, match="同一会话|仍在运行|还在运行"):
        hub.continue_task(accepted[0], "x", None, s)


class _Sleeper:
    """给构造的任务记录一个存活的 runner.pid。"""
    def __init__(self):
        import subprocess
        self.proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])

    def attach(self, directory):
        (directory / "runner.pid").write_text(str(self.proc.pid))

    def stop(self):
        self.proc.kill()
        self.proc.wait()


def _interrupted_lead(settings, number, sleeper, **extra):
    """一个正在运行的 Kiro 主控记录，之后用 _interrupt 标为可续跑的网络中断。"""
    lead = _record(settings, number, "kiro", role="lead", **extra)
    import json
    meta = hub._read_meta(lead)
    (lead / "meta.json").write_text(json.dumps({**meta, "agent_root": meta.get("agent_root") or lead.name}))
    sleeper.attach(lead)
    return lead


def _interrupt(lead, resumable=True):
    import json
    result = {"status": "failed", "error": "Kiro 网络中断", "kiro_session_id": "sess-9"}
    if resumable:
        result["resumable"] = True
    (lead / "result.json").write_text(json.dumps(result))


@pytest.mark.parametrize("retry", [True, False])
async def test_resumed_lead_takes_over_children(kiro_settings, monkeypatch, retry):
    from dataclasses import replace
    from agent_hub import runner, server
    s = replace(kiro_settings, max_kiro_running=4, max_running=4)
    sleeper = _Sleeper()
    try:
        old = _interrupted_lead(s, 1, sleeper)
        stranger = _interrupted_lead(s, 2, sleeper)
        monkeypatch.setenv(hub.PARENT_ENV, stranger.name)
        foreign = hub.delegate("dsh", "FAIL other", workdir(s), None, s)["task_id"]
        monkeypatch.setenv(hub.PARENT_ENV, old.name)
        failed = hub.delegate("dsh", "FAIL mine", workdir(s), None, s)["task_id"]
        running = hub.delegate("dsh", "SLEEP mine", workdir(s), None, s)["task_id"]
        await finish(failed, s)
        await finish(foreign, s)
        _interrupt(old)
        _interrupt(stranger, resumable=False)
        monkeypatch.delenv(hub.PARENT_ENV)
        _hold_runner(monkeypatch)
        new = hub.continue_task(old.name, "继续", None, s)["task_id"]
        new_dir = hub.task_path(new, s)
        assert hub._read_meta(new_dir)["adopts"] == old.name
        # 只有当前有效主控可查询；保留来源 parent_id
        monkeypatch.setenv(hub.PARENT_ENV, new)
        for child in (failed, running):
            server._check_task(child, s)
            assert hub.get(child, s)["parent_id"] == old.name
        with pytest.raises(hub.HubError, match="自己的子任务"):
            server._check_task(foreign, s)
        monkeypatch.setenv(hub.PARENT_ENV, old.name)
        with pytest.raises(hub.HubError, match="自己的子任务"):
            server._check_task(running, s)
        # 展示：子任务出现在续跑主控下，原主控显示已移交
        new_detail, old_detail = hub.detail(new, s), hub.detail(old.name, s)
        assert {c["task_id"] for c in new_detail["children"]} == {failed, running}
        assert new_detail["adopts"] == old.name and old_detail["handed_over_to"] == new
        assert not old_detail["children"]
        monkeypatch.setenv(hub.PARENT_ENV, new)
        # 等待、取消运行中的接管子任务
        assert (await hub.wait(running, 0, s))["status"] == "running"
        assert hub.cancel(running, s)["status"] == "cancelled"
        # 跨链重试被拒绝
        with pytest.raises(hub.HubError, match="同一主控"):
            hub.delegate("dsh", "ok", workdir(s), None, s, retry_of=foreign)
        if retry:
            fixed = hub.delegate("dsh", "ok", workdir(s), None, s, retry_of=failed)
            assert (await finish(fixed["task_id"], s))["status"] == "succeeded"
        result = runner._finish_children(new_dir)
        blocked = [running] + ([] if retry else [failed])
        assert result["failed_children"] == sorted(blocked)
        assert foreign not in str(result)
        # 其他链的子任务仍由其主控收尾
        assert runner._finish_children(stranger)["failed_children"] == [foreign]
    finally:
        sleeper.stop()


def test_takeover_rules_rollback_and_shared_lock(kiro_settings, monkeypatch):
    import json
    from dataclasses import replace
    from agent_hub import workspace
    s = replace(kiro_settings, max_kiro_running=4, max_running=4)
    root = s.allowed_roots[0]
    _git_repo(root)
    sleeper = _Sleeper()
    try:
        old = _interrupted_lead(s, 1, sleeper, git_root=str(root))
        normal = _interrupted_lead(s, 2, sleeper)
        writer = _record(s, 3, parent_id=old.name, git_root=str(root))
        sleeper.attach(writer)  # 共享目录里运行中的子任务
        done = _record(s, 4, result={"status": "failed"}, parent_id=normal.name)
        iso = _record(s, 5, result={"status": "succeeded"}, parent_id=old.name, isolated_child=True)
        path = workspace.create(root, iso.name, True)
        (iso / "meta.json").write_text(json.dumps({**hub._read_meta(iso), "cwd": str(path)}))
        _interrupt(old)
        (normal / "result.json").write_text(json.dumps({"status": "succeeded", "kiro_session_id": "sess-2"}))
        # 启动失败：回滚移交记录，子任务仍归原主控
        _hold_runner(monkeypatch, fail=True)
        with pytest.raises(hub.HubError, match="mock launch"):
            hub.continue_task(old.name, "继续", None, s)
        assert not (old / hub.HANDOVER).exists()
        assert hub.check_owner(writer.name, old.name, s)
        failed_launch = [d for d in hub.tasks_dir(s).iterdir() if d.is_dir() and hub._safe_meta(d).get("adopts")]
        assert all(hub._status(d)["status"] == "failed" for d in failed_launch)
        # 合法接管：共享目录锁放行原主控保留的写入
        _hold_runner(monkeypatch)
        new = hub.continue_task(old.name, "继续", None, s)["task_id"]
        assert hub.check_owner(writer.name, new, s)
        # 其他写入仍互斥
        monkeypatch.setenv(hub.PARENT_ENV, new)
        with pytest.raises(hub.HubError, match="Git 工作区正由"):
            hub.delegate("dsh", "x", str(root), None, s)
        # 原主控和其他主控不能释放；续跑主控可以
        monkeypatch.setenv(hub.PARENT_ENV, old.name)
        with pytest.raises(hub.HubError, match="当前主控"):
            hub.release_worktree(iso.name, s)
        monkeypatch.setenv(hub.PARENT_ENV, new)
        assert hub.release_worktree(iso.name, s)["released"] and not path.exists()
        # 同一中断只移交一次：再次从原轮次续跑不会重复接管
        (hub.task_path(new, s) / "result.json").write_text(json.dumps({"status": "succeeded"}))
        with pytest.raises(hub.HubError, match="Git 工作区正由"):  # 不再接管时，保留的写入仍互斥
            hub.continue_task(old.name, "再来", None, s)
        (writer / "result.json").write_text(json.dumps({"status": "cancelled"}))
        again = hub.continue_task(old.name, "再来", None, s)["task_id"]
        assert hub._read_meta(hub.task_path(again, s))["adopts"] is None
        assert hub.check_owner(writer.name, new, s)
        # 普通已结束轮次不移交
        monkeypatch.delenv(hub.PARENT_ENV)
        (hub.task_path(again, s) / "result.json").write_text(json.dumps({"status": "succeeded"}))
        follow = hub.continue_task(normal.name, "继续", None, s)["task_id"]
        assert hub._read_meta(hub.task_path(follow, s))["adopts"] is None
        assert hub.check_owner(done.name, normal.name, s)
        with pytest.raises(hub.HubError):
            hub.check_owner(done.name, follow, s)
    finally:
        sleeper.stop()


@pytest.mark.parametrize("stage", ["worker_missing", "cancelled_early"])
async def test_runner_start_failure_reverts_handover(kiro_settings, monkeypatch, stage):
    """Runner 已启动但 Kiro 没能运行时，撤销移交，子任务归还原主控，可再次续跑接管。"""
    from dataclasses import replace
    s = replace(kiro_settings, max_kiro_running=4, max_running=4, kiro_sandbox=False,
                kiro_cmd=["/nonexistent/kiro-cli"])
    sleeper = _Sleeper()
    try:
        old = _interrupted_lead(s, 1, sleeper)
        child = _record(s, 2, parent_id=old.name)
        sleeper.attach(child)
        _interrupt(old)
        if stage == "cancelled_early":
            original = hub.subprocess.Popen

            def launch(argv, *args, **kwargs):  # Runner 启动前已收到取消请求
                if "agent_hub.runner" in argv:
                    (Path(argv[-1]) / "cancel_requested").touch()
                return original(argv, *args, **kwargs)
            monkeypatch.setattr(hub.subprocess, "Popen", launch)
        new = hub.continue_task(old.name, "继续", None, s)["task_id"]
        info = await finish(new, s)
        assert info["status"] == ("failed" if stage == "worker_missing" else "cancelled"), info
        assert not (old / hub.HANDOVER).exists()
        assert hub.check_owner(child.name, old.name, s)
        with pytest.raises(hub.HubError):
            hub.check_owner(child.name, new, s)
        _hold_runner(monkeypatch)
        again = hub.continue_task(old.name, "再来", None, s)["task_id"]
        assert hub._read_meta(hub.task_path(again, s))["adopts"] == old.name
        assert hub.check_owner(child.name, again, s)
    finally:
        sleeper.stop()


# ---- 阶段 2：持久化规划 ----

def _plan_settings(kiro_settings):
    from dataclasses import replace
    return replace(kiro_settings, max_kiro_running=4, max_running=4, kiro_sandbox=False)


def _plan_file(s, chain):
    import json
    return json.loads((hub.tasks_dir(s) / chain / "plan" / "plan.json").read_text(encoding="utf-8"))


def _wait_plan(s, chain, check, rounds=50):
    for _ in range(rounds):  # runner 写完结果后才刷新计划
        try:
            data = _plan_file(s, chain)
            if check(data):
                return data
        except (FileNotFoundError, ValueError):
            pass
        time.sleep(0.1)
    raise AssertionError("计划没有按任务记录刷新")


async def test_plan_tracks_chain_continue_and_restart(kiro_settings, monkeypatch):
    import json
    import subprocess
    from agent_hub import review
    s = _plan_settings(kiro_settings)
    root = s.allowed_roots[0]
    _git_repo(root)
    _hold_runner(monkeypatch)
    lead = hub.delegate("kiro", "目标：实现登录\n细节见文档", str(root), None, s, source="web")["task_id"]
    first = _plan_file(s, lead)
    assert first["goal"].startswith("目标：实现登录") and first["revision"] == 1 and first["chain"] == lead
    # 子任务：失败、成功、重试（依赖原失败任务）；runner 结束后计划按真实记录更新
    monkeypatch.setenv(hub.PARENT_ENV, lead)
    failed = hub.delegate("dsh", "FAIL 写接口", str(root), None, s)["task_id"]
    await finish(failed, s)
    ok = hub.delegate("dsh", "写页面", str(root), None, s, optional=True)["task_id"]
    await finish(ok, s)
    retry = hub.delegate("dsh", "写接口（重试）", str(root), None, s, retry_of=failed)["task_id"]
    await finish(retry, s)
    data = _wait_plan(s, lead, lambda d: {x["status"] for x in d["subtasks"]} == {"failed", "succeeded"}
                      and len(d["subtasks"]) == 3)
    subs = {x["task_id"]: x for x in data["subtasks"]}
    assert subs[retry]["depends_on"] == [failed] and subs[failed]["superseded_by"] == [retry]
    assert subs[failed]["resolved"] and subs[ok]["optional"]
    assert all(x["owner"] == lead and x["source_lead"] == lead for x in subs.values())
    assert data["progress"]["required"] == 1 and data["progress"]["required_done"] == 1
    assert data["progress"]["blocking"] == [] and data["handover"]["current_lead"] == lead
    # 内部文件不进项目，也不进审查 diff
    status = subprocess.run(["git", "-C", str(root), "status", "--porcelain", "--ignored"],
                            capture_output=True, text=True, check=True).stdout
    assert "plan" not in status.lower() and not list(root.rglob("PLAN.md"))
    assert not any("plan" in f.lower() for f in review.collect_changes(root, hub._read_meta(
        hub.task_path(lead, s))["git_base"])["files"])
    # 中断后续跑：复用同一计划，补充需求保留，记录移交
    monkeypatch.delenv(hub.PARENT_ENV)
    (hub.task_path(lead, s) / "result.json").write_text(json.dumps(
        {"status": "failed", "resumable": True, "kiro_session_id": "sess-9", "error": "Kiro 网络中断"}))
    second = hub.continue_task(lead, "补充：登录要支持短信", None, s)["task_id"]
    data = hub.detail(second, s)["plan"]
    assert data["chain"] == lead and data["revision"] > first["revision"] and data["created_at"] == first["created_at"]
    assert [r["text"] for r in data["requirements"]] == ["补充：登录要支持短信"]
    assert data["requirements"][0]["task_id"] == second
    assert data["handover"]["handovers"] == [{"from": lead, "to": second}]
    assert {x["owner"] for x in data["subtasks"]} == {second}
    assert [r["task_id"] for r in data["rounds"]] == [lead, second]
    md = data["markdown"]
    for part in ("## 目标", "## 补充需求", "补充：登录要支持短信", "## 子任务", failed, "## 验收", "## 交接", f"{lead} → {second}"):
        assert part in md, part
    assert hub.detail(lead, s)["plan"]["revision"] == data["revision"]  # 同一条链只有一份计划
    # 重启：新进程读取同一计划，修订号延续，需求不丢
    (hub.task_path(second, s) / "result.json").write_text(json.dumps({"status": "succeeded", "kiro_session_id": "sess-9"}))
    # 只读视图标出待保存的更新但不改写；新进程经显式刷新落盘
    pending = hub.detail(lead, s)["plan"]
    assert pending["pending_refresh"] and pending["revision"] == data["revision"]
    assert pending["handover"]["status"] == "succeeded" and _plan_file(s, lead)["revision"] == data["revision"]
    code = ("import json, sys; from pathlib import Path; from agent_hub import plan;"
            "print(json.dumps(plan.update(Path(sys.argv[1]), sys.argv[2])))")
    out = subprocess.run([sys.executable, "-c", code, str(hub.tasks_dir(s)), lead], cwd=str(ROOT),
                         capture_output=True, text=True, check=True).stdout
    restarted = json.loads(out)
    assert restarted["revision"] == data["revision"] + 1 and restarted["created_at"] == first["created_at"]
    assert restarted["handover"]["status"] == "succeeded"
    third = hub.continue_task(second, "再补充：记录审计日志", None, s)["task_id"]
    data = hub.detail(third, s)["plan"]
    assert [r["text"] for r in data["requirements"]] == ["补充：登录要支持短信", "再补充：记录审计日志"]
    assert hub._read_meta(hub.task_path(third, s))["requirement"] == "再补充：记录审计日志"


def test_plan_corruption_rebuilt_from_records(kiro_settings, monkeypatch):
    import json
    s = _plan_settings(kiro_settings)
    _hold_runner(monkeypatch)
    lead = hub.delegate("kiro", "目标 A", workdir(s), None, s, source="web")["task_id"]
    (hub.task_path(lead, s) / "result.json").write_text(json.dumps({"status": "succeeded", "kiro_session_id": "sess-1"}))
    nxt = hub.continue_task(lead, "需求 B", None, s)["task_id"]
    folder = hub.tasks_dir(s) / lead / "plan"
    before = _plan_file(s, lead)
    for garbage in ("{not json", json.dumps({"version": 1, "chain": "other", "revision": 1, "requirements": []}),
                    json.dumps({**before, "requirements": [{"text": 3}]})):
        (folder / "plan.json").write_text(garbage)
        (folder / "PLAN.md").write_text("broken")
        files = sorted(p.name for p in folder.iterdir())
        seen = hub.detail(nxt, s)["plan"]  # 只读：标出损坏，不备份、不重写
        assert seen["damaged"] == ["plan.json"] and "尚未修复" in seen["markdown"] and seen["goal"] == "目标 A"
        assert sorted(p.name for p in folder.iterdir()) == files and (folder / "plan.json").read_text() == garbage
        hub.refresh_plan(nxt, None, s)  # 显式修复
        data = hub.detail(nxt, s)["plan"]
        assert [r["text"] for r in data["requirements"]] == ["需求 B"] and data["goal"] == "目标 A"
        assert data["recovered"][-1]["backup"] and "损坏" in data["markdown"]
        assert (folder / data["recovered"][-1]["backup"]).read_text() == garbage
        assert _plan_file(s, lead)["chain"] == lead
    assert len(list(folder.glob("plan.json.corrupt-*"))) == 3  # 每份损坏的原文件都保留备份
    # 恢复记录随计划保存，后续正常刷新仍会展示
    assert _plan_file(s, lead)["recovered"] and hub.detail(lead, s)["plan"]["recovered"]


def test_plan_concurrent_updates_not_lost(kiro_settings, monkeypatch):
    import subprocess
    from concurrent.futures import ThreadPoolExecutor
    from agent_hub import plan
    s = _plan_settings(kiro_settings)
    _hold_runner(monkeypatch)
    lead = hub.delegate("kiro", "并发目标", workdir(s), None, s, source="web")["task_id"]
    root = hub.tasks_dir(s)
    code = ("import sys; from pathlib import Path; from agent_hub import plan\n"
            "for i in range(5): plan.update(Path(sys.argv[1]), sys.argv[2], {'text': f'p{sys.argv[3]}-{i}', 'at': 1})")
    procs = [subprocess.Popen([sys.executable, "-c", code, str(root), lead, str(n)], cwd=str(ROOT)) for n in range(3)]
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(lambda i: plan.update(root, lead, {"text": f"t{i}", "at": 1}), range(16)))
        list(pool.map(lambda _: plan.update(root, lead), range(8)))  # 纯刷新与写入交错
    assert all(p.wait(60) == 0 for p in procs)
    data = _plan_file(s, lead)
    texts = {r["text"] for r in data["requirements"]}
    assert texts == {f"t{i}" for i in range(16)} | {f"p{n}-{i}" for n in range(3) for i in range(5)}
    assert data["revision"] == 1 + 16 + 15  # 每次新增需求恰好一次修订，纯刷新不改写
    assert not [f for f in (root / lead / "plan").iterdir() if f.name.endswith(".tmp")]


def test_plan_for_legacy_records(settings):
    import json
    from agent_hub import plan
    def legacy(number, prompt, **extra):
        d = _record(settings, number, "kiro", result={"status": "succeeded"}, agent_root=lead.name, **extra)
        (d / "meta.json").write_text(json.dumps({**hub._read_meta(d), "prompt": prompt}))
        return d
    lead = _record(settings, 1, "kiro", result={"status": "succeeded"})  # 旧记录：没有 agent_root、计划和 requirement
    web = legacy(2, "旧需求：加分页", continue_of=lead.name, source="web")
    legacy(3, "审查问题：修空指针", continue_of=web.name, source="autofix")
    legacy(4, "继续完成上一轮未完成的工作。", continue_of=web.name, source="web")
    child = _record(settings, 5, result={"status": "failed"}, parent_id=web.name)  # 没有 budget_root
    lost = _record(settings, 6, parent_id=lead.name, budget_root=lead.name)
    import os
    os.utime(lost, (time.time() - 60, time.time() - 60))  # 没有 runner.pid 的丢失任务
    mtime = lost.stat().st_mtime
    other = _record(settings, 7, "dsh", result={"status": "succeeded"})
    data = hub.detail(lead.name, settings)["plan"]
    assert [r["text"] for r in data["requirements"]] == ["旧需求：加分页"]
    assert {x["task_id"]: x["status"] for x in data["subtasks"]} == {child.name: "failed", lost.name: "lost"}
    assert data["progress"]["blocking"] == sorted([child.name, lost.name])
    assert "必需子任务未成功" in data["handover"]["next_step"]
    assert lost.stat().st_mtime == mtime and hub._status(lost)["status"] == "lost"
    assert plan.refresh_task(hub.tasks_dir(settings), other.name) is None
    assert not (other / "plan").exists()
    # 同链的其他轮次看到同一份计划
    assert hub.detail(web.name, settings)["plan"]["chain"] == lead.name
    # 链根缺失时详情仍可用，只提示计划不可用
    orphan = _record(settings, 8, "kiro", result={"status": "succeeded"}, agent_root="20261216-151515-kiro-ffffff")
    assert "计划不可用" in hub.detail(orphan.name, settings)["plan"]["error"]
    assert not (lead / "plan").exists()  # 详情只读，不为旧记录建计划目录
    plan.refresh_task(hub.tasks_dir(settings), lead.name)
    assert json.loads((lead / "plan" / "plan.json").read_text())["revision"] >= 1


def test_plan_acceptance_follows_review(settings):
    review = _record(settings, 2, "claude", result={"status": "succeeded", "verdict_value": "fail"})
    lead = _record(settings, 1, "kiro", role="lead", tests=[["make", "test"]],
                   result={"status": "succeeded", "validation": "passed", "review_id": review.name})
    import json
    (review / "meta.json").write_text(json.dumps({**hub._read_meta(review), "review_of": lead.name,
                                                  "review_root": lead.name, "role": "review"}))
    data = hub.detail(lead.name, settings)["plan"]
    acc = data["acceptance"]
    assert acc["tests"] == [["make", "test"]] and acc["validation"] == "passed"
    assert acc["review"] == {"task_id": review.name, "worker": "claude", "review_of": lead.name,
                             "status": "succeeded", "verdict": "fail"}
    assert acc["delivery"] == "rejected" and [r["task_id"] for r in data["rounds"]] == [lead.name]
    assert "make test" in data["markdown"] and f"{review.name}（succeeded，结论 fail）" in data["markdown"]


@pytest.mark.parametrize("bad", [5, True, "x", {"a": 1}, [5], [{"at": "x"}]])
def test_plan_invalid_recovered_rebuilt(settings, bad):
    import json
    from agent_hub import plan
    lead = _record(settings, 1, "kiro", result={"status": "succeeded"})
    plan.refresh_task(hub.tasks_dir(settings), lead.name)
    path = lead / "plan" / "plan.json"
    good = json.loads(path.read_text())
    path.write_text(json.dumps({**good, "recovered": bad}))
    seen = hub.detail(lead.name, settings)["plan"]  # 不抛异常，只读提示损坏
    assert "error" not in seen and seen["damaged"] == ["plan.json"] and json.loads(path.read_text())["recovered"] == bad
    plan.refresh_task(hub.tasks_dir(settings), lead.name)
    data = hub.detail(lead.name, settings)["plan"]
    assert "error" not in data and data["recovered"][-1]["file"] == "plan.json"
    assert "损坏" in data["markdown"] and json.loads(path.read_text())["recovered"] == data["recovered"]


@pytest.mark.parametrize("damage", ["corrupt", "stale", "missing"])
def test_plan_markdown_repaired_when_json_valid(settings, damage):
    import json
    from agent_hub import plan
    lead = _record(settings, 1, "kiro", result={"status": "succeeded"})
    plan.refresh_task(hub.tasks_dir(settings), lead.name)
    first = hub.detail(lead.name, settings)["plan"]
    md = lead / "plan" / "PLAN.md"
    if damage == "corrupt":
        md.write_bytes(b"\xff\xfe broken")
    elif damage == "stale":  # 两次原子写之间崩溃：PLAN.md 停在上一修订
        md.write_text(first["markdown"].replace(f"r{first['revision']}", "r0"))
    else:
        md.unlink()
    before = md.read_bytes() if md.exists() else None
    seen = hub.detail(lead.name, settings)["plan"]  # 只读：不修复 PLAN.md
    assert seen["revision"] == first["revision"] and (md.read_bytes() if md.exists() else None) == before
    assert seen.get("damaged") == (None if damage == "missing" else ["PLAN.md"])
    plan.refresh_task(hub.tasks_dir(settings), lead.name)
    data = hub.detail(lead.name, settings)["plan"]
    assert md.read_text(encoding="utf-8") == data["markdown"] and data["revision"] == first["revision"] + 1
    assert data["markdown"] == plan.render(json.loads((lead / "plan" / "plan.json").read_text()))
    if damage == "missing":
        assert "recovered" not in data
    else:
        assert data["recovered"][-1]["file"] == "PLAN.md" and "PLAN.md 损坏" in data["markdown"]
        assert (lead / "plan" / data["recovered"][-1]["backup"]).exists()
    assert hub.detail(lead.name, settings)["plan"]["revision"] == data["revision"]  # 修复后不再改写


def test_plan_view_uses_same_revision(settings, monkeypatch):
    from agent_hub import plan
    root = hub.tasks_dir(settings)
    lead = _record(settings, 1, "kiro", role="lead")
    snapshot = plan.update(root, lead.name)

    reads = []
    real = plan._markdown

    def interleaved(folder):  # 第一次读取时另一进程正在写入下一修订
        reads.append(1)
        return "next revision" if len(reads) == 1 else real(folder)

    monkeypatch.setattr(plan, "_markdown", interleaved)
    data = plan.view(root, lead.name)
    assert data["markdown"] == plan.render(snapshot) and "damaged" not in data and len(reads) == 2


@pytest.mark.parametrize("selection", ["auto", "random", "kiro"])
async def test_kiro_worker_is_not_a_controller(kiro_settings, monkeypatch, selection):
    import json
    from agent_hub import routing
    s = kiro_settings
    lead = _record(s, 1, "kiro", role="lead", preferred_worker=selection)
    monkeypatch.setenv(hub.PARENT_ENV, lead.name)
    monkeypatch.setattr(routing.secrets, "choice", lambda candidates: "kiro" if "kiro" in candidates else candidates[0])
    task = hub.delegate("auto" if selection == "auto" else "dsh", "修复代码", workdir(s), None, s)
    assert task["worker"] == "kiro" and task["role"] == "worker"
    info = await finish(task["task_id"], s)
    assert info["status"] == "succeeded" and "delivery" not in info
    assert not hub.detail(task["task_id"], s)["can_continue"]
    config = json.loads((hub.task_path(task["task_id"], s) / "agent.json").read_text())
    assert config["mcpServers"] == {} and "@agent-hub" not in config["tools"]
    assert not routing.lead(hub._read_meta(hub.task_path(task["task_id"], s)))


async def test_random_controller_and_direct_worker(kiro_settings, monkeypatch):
    from agent_hub import routing
    s = kiro_settings
    monkeypatch.setattr(routing.secrets, "choice", lambda options: options[0])
    for request, role in [("random", "lead"), ("random-worker", "worker"), ("kiro-worker", "worker")]:
        task = hub.delegate(request, "编码", workdir(s), None, s, source="web")
        assert task["role"] == role and task["worker"] == "kiro"
        info = await finish(task["task_id"], s)
        assert info["status"] == "succeeded"
        if request.startswith("random"):
            assert "随机" in info["route_reason"]


def test_not_decision_filtered():
    assert not hub.is_decision("需要你手动删除仓库根目录下未跟踪的 __pycache__/")
    assert not hub.is_decision("审查环境无法实际运行回归：pytest 被权限模式拒绝")
    assert hub.is_decision("实际部署前需确定区域和节点规格")
    assert hub.report_human_items("## 需要用户决定的事项\n1. 删除 __pycache__\n2. 端口用 80 还是 8080") == ["端口用 80 还是 8080"]
    assert hub.report_human_items("## 需要用户决定的事项\n- 删除 __pycache__/") == []


def test_codex_state_dir_in_sandbox():
    from agent_hub import sandbox
    assert Path.home() / ".codex" in sandbox.state_dirs()


@pytest.mark.parametrize("stdout", ["", "incomplete {", "没有结构化结论"])
def test_web_startup_preserves_pending_review(settings, monkeypatch, stdout):
    import json
    from agent_hub import web

    directory = hub.tasks_dir(settings) / "20261217-123456-claude-123456"
    directory.mkdir()
    (directory / "meta.json").write_text(json.dumps({"worker": "claude", "review_of": "parent"}))
    (directory / "stdout.log").write_text(stdout)
    result = directory / "result.json"
    original = json.dumps({"status": "succeeded", "verdict_value": "pass", "needs_human": True})
    result.write_text(original)
    monkeypatch.setattr(sys, "argv", ["agent-hub-web"])
    monkeypatch.setattr(web.config, "load_settings", lambda: settings)
    monkeypatch.setattr(web, "load_or_create_token", lambda **kwargs: "test")
    monkeypatch.setattr(web.uvicorn, "run", lambda *args, **kwargs: None)
    web.main()
    assert result.read_text() == original
    parent = {"status": "succeeded", "validation": "passed", "review_id": directory.name}
    assert hub.lifecycle.delivery(directory.parent / "parent", parent, hub._status) == "needs_human"


@pytest.mark.parametrize("final,expected", [("pass", "passed"), ("fail", "rejected"),
                                            ("running", "fixing"), ("failed", "failed")])
def test_delivery_chain_latest_and_counted_once(settings, final, expected):
    import json

    def finish_record(directory, **fields):
        (directory / "result.json").write_text(json.dumps({"status": "succeeded", **fields}))

    def review(number, lead, verdict):
        directory = _record(settings, number, "claude", role="review", review_of=lead.name)
        issues = [] if verdict == "pass" else [dict(severity="high", problem=f"bug {number}")]
        data = json.dumps(dict(verdict=verdict, issues=issues))
        (directory / "stdout.log").write_text(json.dumps({"is_error": False, "result": "```json\n" + data + "\n```"}))
        finish_record(lead, validation="passed", review_id=directory.name, total_cost_usd=0.25)
        return directory

    first = _record(settings, 1, "kiro", role="lead")
    initial = review(2, first, "fail")
    fix = _record(settings, 3, "kiro", role="lead", source="autofix", fix_round=1, continue_of=first.name)
    finish_record(initial, verdict_value="fail", autofix_id=fix.name, total_cost_usd=0.1)
    if final in ("pass", "fail"):
        latest = review(4, fix, final)
        finish_record(latest, verdict_value=final, total_cost_usd=0.2)
    else:
        finish_record(fix, status=final)
    _record(settings, 5, "kiro", role="lead", result={"status": "failed"})
    info = hub.detail(first.name, settings)
    assert info["delivery"] == expected and info["latest_lead_id"] == fix.name
    assert info["review_id"] == initial.name
    assert [r["task_id"] for r in info["review_history"]] == [initial.name]
    workers = hub.stats(settings)["workers"]
    stats = workers["kiro"]
    assert stats["total"] == 3
    assert stats["deliveries"] == (1 if final == "running" else 2)
    assert stats["delivery_rate"] == (0.5 if final == "pass" else 0)
    if final in ("pass", "fail"):
        assert info["review"]["task_id"] == info["latest_review_id"] == latest.name
        assert info["review"]["verdict"]["verdict"] == final
        assert workers["claude"]["cost_usd"] == 0.3
        assert stats["cost_usd"] == 0.5
    else:
        assert info["review"] is info["latest_review_id"] is None


@pytest.mark.parametrize("cycle", [True, False])
def test_unfinished_review_chain_does_not_restore_old_rejection(settings, cycle):
    import json
    first = _record(settings, 1, "kiro", role="lead")
    target = first.name if cycle else "20261217-123456-kiro-000000"
    review = _record(settings, 2, "claude", role="review", review_of=first.name,
                     result={"status": "succeeded", "verdict_value": "fail", "autofix_id": target})
    (first / "result.json").write_text(json.dumps({"status": "succeeded", "review_id": review.name}))
    info = hub.detail(first.name, settings)
    assert info["delivery"] == ("failed" if cycle else "unverified")
    assert info["latest_review_id"] is None and info["review"] is None
    assert [r["task_id"] for r in info["review_history"]] == [review.name]


def test_manual_continuation_supersedes_old_repair_action(settings):
    review = _record(settings, 2, "claude", result={"status": "succeeded", "verdict_value": "fail"})
    first = _record(settings, 1, "kiro", role="lead", result={"status": "succeeded", "review_id": review.name})
    latest = _record(settings, 3, "kiro", role="lead", continue_of=first.name,
                     result={"status": "succeeded", "validation": "passed"})
    historical = hub.detail(first.name, settings)
    assert historical["delivery"] == "rejected" and historical["main_delivery"] == "passed"
    assert historical["superseded_by"] == latest.name
    assert not hub.detail(latest.name, settings).get("superseded_by")
    stats = hub.stats(settings)["workers"]["kiro"]
    assert stats["deliveries"] == stats["passed"] == 1


async def test_decision_resumes_original_kiro_once(kiro_settings):
    from agent_hub import intervention, main_detail
    task = hub.delegate("kiro", "只读 ASKHUMAN", workdir(kiro_settings), None, kiro_settings, source="web")
    main = task["task_id"]
    await finish(main, kiro_settings)
    item, = intervention.inbox(kiro_settings)
    assert "8080" in item["question"]
    from agent_hub import main_tasks
    main_tasks.set_archived(kiro_settings, main, True)
    assert not intervention.inbox(kiro_settings)
    main_tasks.set_archived(kiro_settings, main, False)
    assert intervention.inbox(kiro_settings)[0]["decision_id"] == item["decision_id"]
    body = dict(main_id=main, revision=1, request_id="first", action="answer", answer="用 8080")
    receipt = intervention.respond(kiro_settings, item["decision_id"], body)
    assert receipt["state"] == "dispatched", receipt
    resume = receipt["resume_id"]
    await finish(resume, kiro_settings)
    assert intervention.respond(kiro_settings, item["decision_id"], body) == receipt
    assert not intervention.inbox(kiro_settings)
    detail = main_detail.build(kiro_settings, main)
    assert detail["current_id"] == resume
    assert detail["decisions"] == [receipt]
    assert len([a for a in detail["attempts"] if a["role"] == "lead"]) == 2


async def test_structured_decision_concurrent_resume_and_review(kiro_settings, monkeypatch):
    import json
    from concurrent.futures import ThreadPoolExecutor
    from agent_hub import intervention, main_detail
    s = _review_settings(kiro_settings, monkeypatch)
    _git_repo(workdir(s))
    s.home.mkdir(exist_ok=True)
    policy = {"tests": [[sys.executable, "-c", "print('checked')"]]}
    (s.home / "projects.json").write_text(json.dumps({workdir(s): policy}))
    main = hub.delegate("kiro", "PORTQUESTION", workdir(s), None, s, source="web")["task_id"]
    await finish(main, s)
    item, = intervention.inbox(s)
    assert item["question"] == "使用哪个端口？"
    body = dict(main_id=main, revision=1, request_id="same", action="answer", answer="确认端口8080")

    with ThreadPoolExecutor(2) as pool:
        a, b = list(pool.map(lambda _: intervention.respond(s, item["decision_id"], body), range(2)))
    assert a == b and a["state"] == "dispatched", a
    resumed = await finish(a["resume_id"], s)
    review = await finish(resumed["review_id"], s)
    assert review["verdict"]["verdict"] == "pass"
    detail = main_detail.build(s, main)
    assert detail["report"]["completed"] and not intervention.inbox(s)
    assert {e["kind"] for e in detail["events"]} >= {"dispatch", "decision", "review", "test"}
    assert len([a for a in detail["attempts"] if a["role"] == "lead"]) == 2


@pytest.mark.parametrize("ack", [True, False])
async def test_live_decision_receipt_or_exit_resume(kiro_settings, monkeypatch, ack):
    import json
    from agent_hub import intervention, live_decisions, main_detail
    s = _review_settings(kiro_settings, monkeypatch)
    monkeypatch.setenv("AGENT_HUB_KIRO_CMD", " ".join(s.kiro_cmd))
    monkeypatch.setenv("AGENT_HUB_KIRO_WORKSPACE", str(s.kiro_workspace))
    task = hub.delegate("kiro", "WAITDECISION", workdir(s), None, s, source="web")
    owner = task["task_id"]
    monkeypatch.setenv(hub.PARENT_ENV, owner)
    question = dict(question="是否使用端口 8080？", level="L2", action="user",
                    evidence="配置为空", reason="用户选择端口")
    assert live_decisions.exchange(s, [question])["state"] == "pending"
    assert live_decisions.exchange(s, [question])["state"] == "pending"
    item, = intervention.inbox(s)
    body = dict(main_id=owner, revision=1, request_id="r", action="answer", answer="8080")
    assert intervention.respond(s, item["decision_id"], body)["state"] == "queued"
    reply = live_decisions.exchange(s)
    assert reply["answers"][0]["answer"] == "8080"
    assert live_decisions.exchange(s) == reply
    with pytest.raises(hub.HubError):
        live_decisions.exchange(s, ack_batch="other")
    if ack:
        for _ in range(2):
            assert live_decisions.exchange(s, ack_batch=reply["batch"])["state"] == "acknowledged"
        assert not main_detail.find(s, owner)["needs_attention"]
    (Path(workdir(s)) / "finish-decision").touch()
    result = await finish(owner, s)
    assert result["status"] == "succeeded", result
    if not ack:
        import asyncio
        for _ in range(100):
            if main_detail.find(s, owner)["current_id"] != owner:
                break
            await asyncio.sleep(.1)
        current = main_detail.find(s, owner)["current_id"]
        assert current != owner, main_detail.build(s, owner)["decisions"]
        await finish(current, s)
    detail = main_detail.build(s, owner)
    assert len([a for a in detail["attempts"] if a["role"] == "lead"]) == (1 if ack else 2)
    assert not intervention.inbox(s)
    assert detail["decisions"][0]["state"] == "dispatched"
    assert json.loads((s.home / "decisions" / (owner + ".json")).read_text())["requests"]


def test_live_decision_only_for_active_lead(settings, monkeypatch):
    from agent_hub import live_decisions
    lead = _record(settings, 1, "kiro")
    child = _record(settings, 2, parent_id=lead.name)
    monkeypatch.setenv(hub.PARENT_ENV, child.name)
    with pytest.raises(hub.HubError):
        live_decisions.exchange(settings)
    monkeypatch.setenv(hub.PARENT_ENV, lead.name)
    for level, uid in [("L1", child.name), ("L2", "foreign")]:
        with pytest.raises(hub.HubError):
            live_decisions.exchange(settings, [dict(question="选择？", level=level, evidence="e",
                                                     action="user", reason="r", unit_ids=[uid])])
    (lead / "cancel_requested").touch()
    with pytest.raises(hub.HubError):
        live_decisions.exchange(settings)


async def test_decision_recovery_two_of_six(settings, monkeypatch):
    from agent_hub import main_detail, recovery, runner
    old = _record(settings, 1, "kiro", result={"status": "succeeded"})
    units = [_record(settings, i, parent_id=old.name, result={"status": "succeeded"}) for i in range(2, 8)]
    row = main_detail.find(settings, old.name)
    selected = [units[1].name, units[4].name]
    scope = recovery.scope(row, [{"unit_ids": selected, "response": "answer"}])
    assert sorted(scope) == selected
    owner = _record(settings, 8, "kiro", continue_of=old.name, main_id=old.name,
                    recovery=scope, preferred_worker="dsh")
    monkeypatch.setenv(hub.PARENT_ENV, owner.name)

    def dispatch(prior):
        return hub.delegate("workbuddy", "恢复测试", workdir(settings), None, settings,
                            retry_of=prior, source="mcp")

    for wrong in (None, units[0].name):
        with pytest.raises(hub.HubError, match="受影响"):
            dispatch(wrong)
    for prior in selected:
        task = dispatch(prior)
        assert task["worker"] == "dsh"
        result = await finish(task["task_id"], settings)
        assert result["status"] == "succeeded" and result["unit_id"] == prior
        with pytest.raises(hub.HubError):
            dispatch(prior)
        with pytest.raises(hub.HubError):
            dispatch(task["task_id"])
    assert not runner._finish_children(owner).get("failed_children")
    final = main_detail.find(settings, old.name)
    assert final["progress"]["done"] == final["progress"]["required"] == 6
    assert {u["unit_id"] for u in final["units"] if u["attempt_count"] == 2} == set(selected)


async def test_recovery_blocks_dependents_until_upstream_passes(settings, monkeypatch):
    from agent_hub import main_detail, recovery, runner
    old = _record(settings, 1, "kiro", result={"status": "succeeded"})
    first = _record(settings, 2, parent_id=old.name, result={"status": "succeeded"})
    second = _record(settings, 3, parent_id=old.name, depends_on=[first.name], result={"status": "failed"})
    row = main_detail.find(settings, old.name)
    assert recovery.scope(row, [{"unit_ids": [first.name], "response": "reject"}]) == {}
    scope = recovery.scope(row, [{"unit_ids": [first.name], "response": "choose"}])
    assert set(scope) == {first.name, second.name}
    owner = _record(settings, 4, "kiro", main_id=old.name, continue_of=old.name, recovery=scope)
    monkeypatch.setenv(hub.PARENT_ENV, owner.name)
    with pytest.raises(hub.HubError, match="依赖任务"):
        hub.delegate("dsh", "依赖", workdir(settings), None, settings, retry_of=second.name)
    task = hub.delegate("dsh", "恢复", workdir(settings), None, settings, retry_of=first.name)
    await finish(task["task_id"], settings)
    assert runner._finish_children(owner)["failed_children"] == [second.name]


def test_queued_decision_cancelled_before_delivery(settings, monkeypatch):
    import json
    from agent_hub import intervention, live_decisions
    owner = _record(settings, 1, "kiro")
    monkeypatch.setenv(hub.PARENT_ENV, owner.name)
    live_decisions.exchange(settings, [dict(question="确认？", evidence="e", level="L2", action="user", reason="r")])
    item, = intervention.inbox(settings)
    body = dict(main_id=owner.name, revision=1, request_id="answer", action="answer", answer="ok")
    assert intervention.respond(settings, item["decision_id"], body)["state"] == "queued"
    (owner / "result.json").write_text(json.dumps(dict(status="cancelled", needs_human=True)))
    monkeypatch.setattr(hub, "continue_task", lambda *a, **kw: pytest.fail("取消后不能恢复"))
    intervention.drain(settings, owner.name)
    assert intervention.inbox(settings) == []


async def test_mcp_live_decision_round_trip(settings):
    import json
    from agent_hub import intervention
    owner = _record(settings, 1, "kiro")
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "agent_hub.server"], cwd=str(ROOT),
        env={"AGENT_HUB_HOME": str(settings.home), "AGENT_HUB_ENV_FILE": "/nonexistent",
             hub.PARENT_ENV: owner.name})
    question = dict(question="选择端口？", level="L2", action="user", evidence="未配置", reason="用户选择")
    async with Client(params) as client:
        async def exchange(**args):
            result = await client.call_tool("decision_exchange", args)
            return json.loads(result.content[0].text)

        assert await exchange(questions=[question]) == {"state": "pending"}
        item, = intervention.inbox(settings)
        intervention.respond(settings, item["decision_id"], dict(main_id=owner.name, revision=1,
                             request_id="mcp", action="answer", answer="8080"))
        reply = await exchange()
        assert reply["answers"][0]["answer"] == "8080"
        assert (await exchange(ack_batch=reply["batch"]))["state"] == "acknowledged"
        assert (await exchange())["state"] == "idle"


async def test_child_repeated_failure_stops_only_its_own_retries(settings, monkeypatch):
    from agent_hub import main_detail
    lead = _live_lead(settings, 1)
    monkeypatch.setenv(hub.PARENT_ENV, lead.name)
    chain = []
    for index in range(3):
        task = hub.delegate("dsh", "FAIL", workdir(settings), None, settings,
                            retry_of=chain[-1] if chain else None)
        chain.append(task["task_id"])
        info = await finish(chain[-1], settings)
        assert bool(info.get("retry_pause")) == (index == 2)
    assert info["retry_pause"]["attempts"] == chain[::-1]
    with pytest.raises(hub.HubError, match="暂停重试"):
        hub.delegate("dsh", "another", workdir(settings), None, settings, retry_of=chain[-1])
    with pytest.raises(hub.HubError, match="最新一次"):
        hub.delegate("dsh", "another", workdir(settings), None, settings, retry_of=chain[0])
    independent = hub.delegate("dsh", "ok", workdir(settings), None, settings)
    assert (await finish(independent["task_id"], settings))["status"] == "succeeded"
    events = main_detail.build(settings, lead.name)["events"]
    assert [e["task_id"] for e in events if e["kind"] == "pause"] == [chain[-1]]


def test_review_uses_verified_files_and_recovery_scope(settings, monkeypatch):
    import json
    from agent_hub import main_detail
    lead = _record(settings, 1, "kiro")
    one = _record(settings, 2, parent_id=lead.name, result=dict(status="succeeded", changed_files=["x", "shared"]))
    two = _record(settings, 3, parent_id=lead.name, result=dict(status="succeeded", changed_files=["y", "shared"]))
    review = _record(settings, 4, "claude", review_of=lead.name, role="review")
    result = dict(status="succeeded", review_id=review.name, review_files=["x", "shared"])
    (lead / "result.json").write_text(json.dumps(result))
    findings = [dict(file=f, severity="high", problem="bug", unit_id=two.name,
                     acceptance="检查缺省值", needs_human=False) for f in ("x", "shared", "y")]
    verdict = dict(verdict="fail", issues=findings)
    text = "```json\n" + json.dumps(verdict) + "\n```"
    (review / "stdout.log").write_text(json.dumps(dict(type="result", result=text, is_error=False)))
    calls = []
    monkeypatch.setattr(hub, "continue_task", lambda *a, **kw: calls.append(kw) or {"task_id": "new"})
    feedback = hub.after_review(review.name, settings)
    assert [i["unit_id"] for i in feedback["review_issues"]] == [one.name, None, None]
    assert set(calls[0]["repair_scope"]) == {one.name}
    feedback.pop("autofix_id")
    (review / "result.json").write_text(json.dumps(dict(status="succeeded", verdict_value="fail", **feedback)))
    evidence = main_detail.build(settings, lead.name)["evidence"][-1]
    assert evidence["issues"][0]["acceptance"] == "检查缺省值"


def test_rejection_history_and_manual_boundary(settings):
    import json
    from agent_hub import feedback
    root = hub.tasks_dir(settings)
    lead = _record(settings, 1, "kiro")
    first = _record(settings, 2, "claude", review_of=lead.name)
    issue = [{"file": "x", "problem": "missing test"}]
    key = feedback.rejection(root, lead.name, first.name, issue)["rejection_key"]
    fix = _record(settings, 3, "kiro", continue_of=lead.name, source="autofix")
    second = _record(settings, 4, "claude", review_of=fix.name)
    def write(directory, **kwargs):
        (directory / "result.json").write_text(json.dumps(dict(status="succeeded", **kwargs)))
    write(lead, review_digest="A", review_id=first.name)
    write(first, verdict_value="fail", rejection_key=key, autofix_id=fix.name)
    write(fix, review_digest="A", review_id=second.name)
    assert "未变化" in feedback.rejection(root, fix.name, second.name, issue)["retry_pause"]["reason"]
    write(fix, review_digest="B", review_id=second.name)
    assert "相同驳回" in feedback.rejection(root, fix.name, second.name, issue)["retry_pause"]["reason"]
    different = [{"problem": "new defect"}]
    assert "retry_pause" not in feedback.rejection(root, fix.name, second.name, different)
    again = _record(settings, 5, "kiro", continue_of=fix.name, source="autofix")
    write(second, verdict_value="fail", autofix_id=again.name)
    write(again, review_digest="A")
    assert "回退" in feedback.rejection(root, again.name, "current", different)["retry_pause"]["reason"]
    manual = _record(settings, 6, "kiro", continue_of=again.name, source="web")
    write(manual, review_digest="A")
    assert "retry_pause" not in feedback.rejection(root, manual.name, "manual", issue)


async def test_child_change_record_preserves_prior_user_files(settings, monkeypatch):
    work = Path(workdir(settings))
    _git_repo(work)
    (work / "mine.txt").write_text("already here")
    parent = _record(settings, 1, "kiro")
    monkeypatch.setenv(hub.PARENT_ENV, parent.name)
    child = hub.delegate("dsh", "PARALLEL_WRITE", str(work), None, settings)
    result = await finish(child["task_id"], settings)
    assert result["changed_files"] == ["old.py"]
    assert (work / "mine.txt").read_text() == "already here"


def test_digest_detects_new_file_contents_and_revert(settings):
    from agent_hub import review
    work = Path(workdir(settings))
    _git_repo(work)
    base = review.baseline(work)
    path = work / "new.py"
    path.write_text("a")
    original = review.collect_changes(work, base)["digest"]
    path.write_text("b")
    assert review.collect_changes(work, base)["digest"] != original
    path.write_text("a")
    assert review.collect_changes(work, base)["digest"] == original


def test_bailian_native_npm_path_fallback(tmp_path, monkeypatch):
    import platform
    import shutil
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(platform, "machine", lambda: "arm64")
    monkeypatch.setattr(platform, "system", lambda: "Darwin")
    binary = (tmp_path / ".nvm/versions/node/v24/lib/node_modules/@anthropic-ai/claude-code"
              / "node_modules/@anthropic-ai/claude-code-darwin-arm64/claude")
    binary.parent.mkdir(parents=True)
    binary.write_text("#!/bin/sh\n")
    binary.chmod(0o700)
    assert shutil.which("claude", path=hub._claude_path_env({"PATH": "/nonexistent"})["PATH"]) == str(binary)


def test_review_requirement_keeps_acknowledged_answers_private_to_owner(settings):
    import json
    from agent_hub import intervention
    lead = _record(settings, 1, "kiro")
    path = intervention._path(settings, lead.name)
    path.parent.mkdir()
    answer = dict(question="选择？", unit_ids=[], level="L2", response="choose",
                  answer="绿色", state="dispatched", received_by=lead.name)
    path.write_text(json.dumps({"items": {"1": answer, "2": dict(answer, received_by="other", answer="不可见"),
                                         "3": dict(answer, state="queued", answer="未确认")}}))
    requirement = hub._review_requirement(settings, hub._safe_meta(lead))
    assert "绿色" in requirement and "不可见" not in requirement and "未确认" not in requirement


@pytest.mark.parametrize("mode,timeout,count", [
    ("exit", 180, 1), ("hang", 180, 1), ("always", 180, 2), ("quota", 180, 0), ("exit", 30, 0),
    ("wrong", 180, 1),
])
async def test_codex_lead_recovery(settings, monkeypatch, mode, timeout, count):
    from dataclasses import replace
    from agent_hub import main_detail
    s = replace(settings, codex_cmd=[sys.executable, str(Path(FAKE).with_name("fake_codex.py"))])
    monkeypatch.setenv("FAKE_CODEX_DISCONNECT", mode)
    monkeypatch.setenv("AGENT_HUB_RESUME_DELAY_S", "0")
    _git_repo(workdir(s))
    task = hub.delegate("codex-lead", "code", workdir(s), timeout, s, source="web")["task_id"]
    result = await finish(task, s)
    assert len(result.get("resumes", [])) == count, result
    detail = main_detail.build(s, task)
    assert len(detail["attempts"]) == 1
    assert len([e for e in detail["events"] if e["kind"] == "resume"]) == count
    if mode == "wrong":
        assert result["status"] == "failed" and "原会话" in result["error"]
    elif count == 1:
        assert result["status"] == "succeeded" and result["output"] == "restored"
        assert result["session_id"] == "01a27dd3-2b7c-7793-b6ca-ea9d6a5ca061"
    else:
        assert result["status"] == "failed"


async def test_codex_cancel_during_backoff(settings, monkeypatch):
    import asyncio
    from dataclasses import replace
    s = replace(settings, codex_cmd=[sys.executable, str(Path(FAKE).with_name("fake_codex.py"))])
    monkeypatch.setenv("FAKE_CODEX_DISCONNECT", "exit")
    monkeypatch.setenv("AGENT_HUB_RESUME_DELAY_S", "10")
    _git_repo(workdir(s))
    task = hub.delegate("codex-lead", "code", workdir(s), 180, s, source="web")["task_id"]
    path = hub.task_path(task, s) / "stdout.log"
    for _ in range(100):
        if path.exists() and "Reconnecting" in path.read_text():
            break
        await asyncio.sleep(.05)
    assert "Reconnecting" in path.read_text()
    hub.cancel(task, s)
    outcome = await finish(task, s)
    assert outcome["status"] == "cancelled" and not outcome.get("resumes")


def test_codex_reconnect_requires_unambiguous_idle_session(tmp_path):
    from agent_hub.codex_recovery import Stream, resume_argv
    stream = Stream(tmp_path / "log")
    stream.path.touch()
    sid = "01a27dd3-2b7c-7793-b6ca-ea9d6a5ca061"
    def errors():
        for n in (2, 3):
            stream.feed({"type": "error", "message": f"Reconnecting... {n}/5 (request timed out)"})
    errors()
    assert not stream.stalled(150)
    stream.feed({"type": "thread.started", "thread_id": sid})
    stream.feed({"type": "item.started", "item": {"id": "active"}})
    errors()
    assert not stream.stalled(150)
    stream.feed({"type": "item.completed", "item": {"id": "active"}})
    errors()
    assert not stream.stalled(500) and stream.stalled(150)
    stream.feed({"type": "turn.completed"})
    assert not stream.stalled(150) and not stream.reason
    argv = ["codex", "exec", "--json", "resume", sid, "-"]
    assert resume_argv(argv, sid) == argv


def test_codex_resume_reuses_existing_child(settings, monkeypatch):
    from agent_hub.codex_recovery import prompt
    lead = _record(settings, 1, "codex", role="lead")
    child = _record(settings, 2, parent_id=lead.name, result={"status": "succeeded"})
    (lead / "resumes.json").write_text("[]")
    monkeypatch.setenv(hub.PARENT_ENV, lead.name)
    assert child.name in prompt(lead, hub._safe_meta(lead))
    with pytest.raises(hub.HubError, match=child.name):
        hub.delegate("dsh", "sample", workdir(settings), None, settings)


def test_live_batches_preserve_receipts_and_pending_on_exit(settings, monkeypatch):
    from agent_hub import intervention, live_decisions, recovery
    owner = _record(settings, 1, "kiro")
    monkeypatch.setenv(hub.PARENT_ENV, owner.name)
    children = [_record(settings, i, parent_id=owner.name, result={"status": "succeeded"}) for i in (2, 3)]
    batches = []
    for index, child in enumerate(children):
        question = dict(question=f"端口 {index}？", level="L2", action="user", evidence="配置为空",
                        reason="用户选择", unit_ids=[child.name])
        assert live_decisions.exchange(settings, [question])["state"] == "pending"
        if index:
            assert live_decisions.exchange(settings, ack_batch=batches[0])["state"] == "acknowledged"
            assert live_decisions.exchange(settings, [first])["batch"] == batches[0]
            assert live_decisions.exchange(settings)["state"] == "pending"
        else:
            first = question
        item, = intervention.inbox(settings)
        intervention.respond(settings, item["decision_id"], dict(main_id=owner.name, revision=1,
                             request_id=str(index), action="answer", answer=str(8080 + index)))
        reply = live_decisions.exchange(settings)
        assert set(reply["recovery"]) == {child.name}
        assert [a["answer"] for a in reply["answers"]] == [str(8080 + index)]
        batches.append(reply["batch"])
        live_decisions.exchange(settings, ack_batch=reply["batch"])
    assert batches[0] != batches[1]
    assert set(recovery.for_lead(owner, {})) == {c.name for c in children}
    assert len(intervention.received(settings, {"id": owner.name})) == 2
    assert live_decisions.exchange(settings, [dict(first, question="新增选项？")])["state"] == "pending"
    for batch in batches:
        assert live_decisions.exchange(settings, ack_batch=batch)["state"] == "acknowledged"
    result = {"status": "succeeded"}
    live_decisions.close(owner, {}, result)
    assert result["needs_human"] and [i["question"] for i in result["hub_issues"]] == ["新增选项？"]


def test_empty_kiro_decisions_followed_by_no_issues_comment():
    from agent_hub.workers import parse_output
    raw = ("## 结论\n已完成\n## 需要用户决定的事项\n无\n\nhub_issue\n[]\n"
           "本轮重派任务的 wait_task 结果里没有 hub_issues，执行者没有上报问题，所以这里没有需要分类的条目。")
    report = parse_output("kiro", raw)["text"]
    assert hub.report_human_items(report) == []
    assert "授权" in hub.report_human_items(report + "是否授权发布？")[0]
    assert hub.report_human_items(report + "\n- 选择端口？") == ["选择端口？"]


def test_live_reject_blocks_previous_recovery_grant(settings, monkeypatch):
    from agent_hub import intervention, live_decisions, recovery
    prior = _record(settings, 1, "kiro", result={"status": "succeeded"})
    child = _record(settings, 2, parent_id=prior.name, result={"status": "succeeded"})
    spec = dict(retry_of=child.name, optional=False, isolate=False, depends_on=[])
    owner = _record(settings, 3, "kiro", main_id=prior.name, continue_of=prior.name, recovery={child.name: spec})
    monkeypatch.setenv(hub.PARENT_ENV, owner.name)
    for action in ("answer", "reject"):
        question = dict(question=f"操作 {action}？", level="L2", action="user",
                        evidence="配置为空", reason="用户选择", unit_ids=[child.name])
        live_decisions.exchange(settings, [question])
        item, = intervention.inbox(settings)
        intervention.respond(settings, item["decision_id"], dict(main_id=prior.name, revision=1,
                             request_id=action, action=action, answer="确认" if action == "answer" else ""))
        live_decisions.exchange(settings, ack_batch=live_decisions.exchange(settings)["batch"])
    with pytest.raises(hub.HubError, match="拒绝"):
        recovery.check_retry(settings, owner.name, hub._safe_meta(owner), child.name, False, workdir(settings))


def test_continuation_checks_previous_unmerged_worktree(settings):
    import json
    from agent_hub import runner, workspace, main_tasks
    root = settings.allowed_roots[0]
    _git_repo(root)
    first = _record(settings, 1, "kiro", role="lead")
    child = _record(settings, 2, result={"status":"succeeded"}, parent_id=first.name, isolated_child=True)
    tree = workspace.create(root,child.name,True)
    (child/"meta.json").write_text(json.dumps(dict(hub._read_meta(child),cwd=str(tree))))
    (tree/"new.py").write_text("complete")
    (first/"result.json").write_text(json.dumps(dict(status="failed",**runner._finish_children(first))))
    second = _record(settings, 3, "kiro", role="lead", continue_of=first.name, result={"status":"succeeded"})
    assert child.name in runner._finish_children(second)["unintegrated_children"]
    assert main_tasks.rebuild(settings)["tasks"][0]["progress"]["blocked"] == 1
    (root/"new.py").write_text("complete")
    third = _record(settings, 4, "kiro", role="lead",continue_of=second.name)
    verified = runner._finish_children(third)
    assert verified == {"reverified_children":[child.name]}
    (third/"result.json").write_text(json.dumps(dict(status="succeeded",**verified)))
    assert main_tasks.rebuild(settings)["tasks"][0]["progress"]["done"] == 1


async def test_unintegrated_child_redone_in_continuation(settings, monkeypatch):
    """KB-031：上一轮判为未整合的成功子任务，续跑主控可用 retry_of 按原隔离方式重做；
    重做成功后旧成果不再阻断，同一编号不能重做两次，未被阻断的成功子任务不能重派。"""
    import json
    from agent_hub import runner, workspace
    root = settings.allowed_roots[0]
    _git_repo(root)
    first = _record(settings, 1, "kiro", role="lead")
    (first / "meta.json").write_text(json.dumps(dict(hub._read_meta(first), main_id=first.name)))
    child = _record(settings, 2, result={"status": "succeeded"}, parent_id=first.name, isolated_child=True,
                    budget_root=first.name)
    other = _record(settings, 3, result={"status": "succeeded"}, parent_id=first.name, budget_root=first.name)
    tree = workspace.create(root, child.name, True)
    (child / "meta.json").write_text(json.dumps(dict(hub._read_meta(child), cwd=str(tree))))
    (tree / "c.py").write_text("wrong\n")
    (root / "c.py").write_text("fixed\n")  # 主控在主仓库改过并提交，子任务成果有误
    import subprocess
    subprocess.run(["git", "-C", str(root), "add", "c.py"], check=True)
    subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "c"], check=True)
    (first / "result.json").write_text(json.dumps(dict(status="failed", **runner._finish_children(first))))
    assert child.name in hub._status(first)["unintegrated_children"]
    second = _live_lead(settings, 4, role="lead", main_id=first.name, continue_of=first.name, agent_root=first.name)
    assert child.name in dict(runner._pending_integrations(second))
    monkeypatch.setenv(hub.PARENT_ENV, second.name)
    with pytest.raises(hub.HubError, match="只能重试"):
        hub.delegate("dsh", "重做 other", str(root), None, settings, retry_of=other.name)
    redo = hub.delegate("dsh", "ok 重做 c.py", str(root), None, settings, retry_of=child.name, isolate=True)
    meta = hub._read_meta(hub.task_path(redo["task_id"], settings))
    assert meta["retry_of"] == child.name and meta.get("unit_id") == child.name and meta["isolated_child"] and meta["cwd"] != str(root)
    with pytest.raises(hub.HubError, match="只能重试"):
        hub.delegate("dsh", "再次重做", str(root), None, settings, retry_of=child.name, isolate=True)
    await finish(redo["task_id"], settings)
    assert child.name not in dict(runner._pending_integrations(second))


def test_empty_successful_child_can_be_redone(settings, monkeypatch):
    """Plan3（真实验收发现）：隔离子任务成功但没有任何改动（例如写入被拒后只上报了问题），主控可用 retry_of 重做；有改动的成功子任务仍不能重派。"""
    import json
    import subprocess
    root = settings.allowed_roots[0]
    _git_repo(root)
    lead = _live_lead(settings, 1, role="lead")
    empty = _record(settings, 2, result={"status": "succeeded", "changed_files": []}, parent_id=lead.name,
                    isolated_child=True, budget_root=lead.name)
    full = _record(settings, 3, result={"status": "succeeded", "changed_files": ["a.py"]}, parent_id=lead.name,
                   isolated_child=True, budget_root=lead.name)
    monkeypatch.setenv(hub.PARENT_ENV, lead.name)
    with pytest.raises(hub.HubError, match="只能重试"):
        hub.delegate("dsh", "重做", str(root), None, settings, retry_of=full.name, isolate=True)
    redo = hub.delegate("dsh", "ok 重做", str(root), None, settings, retry_of=empty.name, isolate=True)
    assert hub._read_meta(hub.task_path(redo["task_id"], settings))["retry_of"] == empty.name
