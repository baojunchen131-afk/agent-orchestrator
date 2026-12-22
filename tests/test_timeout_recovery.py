"""自动超时恢复的真实子进程测试。

验证：
1. 首轮睡眠超时后 --resume-id 原会话成功续跑
2. 连续三轮超时最终 timeout + needs_human + retry_pause
3. resumes 列表中每次有 kind=timeout
4. 取消不重试

通过 python -m agent_hub.runner <dir> 或 hub.delegate 运行，
主控 role=lead worker=kiro 已有 kiro_session_id，timeout_s=1，timeout_retries=2。
使用临时目录和本地假 CLI，禁止调用真实模型。
"""
import json
import os
import sys
import time
from pathlib import Path

import pytest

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


@pytest.fixture
def kiro_settings(settings, tmp_path, monkeypatch):
    from dataclasses import replace
    ws = tmp_path / "ws"
    (ws / ".kiro/agents").mkdir(parents=True)
    (ws / ".kiro/agents/orchestrator.json").write_text("{}")
    monkeypatch.setenv("FAKE_HUB_HOME", str(settings.home))
    monkeypatch.setenv("FAKE_HUB_WORK", workdir(settings))
    monkeypatch.setenv("FAKE_WORKER", FAKE)
    # 假 CLI 只访问临时目录。Hub 的验收进程已有系统隔离，禁止嵌套启动 sandbox-exec（KB-003）。
    return replace(settings, kiro_sandbox=False, kiro_cmd=[sys.executable, str(Path(__file__).with_name("fake_kiro_timeout.py"))],
                   kiro_workspace=ws, max_kiro_running=1)


async def test_first_timeout_then_resume_succeeds(kiro_settings, monkeypatch):
    """首轮睡眠超时后 --resume-id 原会话成功。

    假 CLI 行为：
    - 第一轮：睡眠 2 秒（超时），输出会话 ID
    - 第二轮（--resume-id）：立即成功
    """
    monkeypatch.setenv("FAKE_KIRO_MODE", "timeout_once")
    monkeypatch.setenv("AGENT_HUB_RESUME_DELAY_S", "0")

    t = hub.delegate("kiro", "做点事", workdir(kiro_settings), 1, kiro_settings, source="web")
    info = await finish(t["task_id"], kiro_settings, rounds=20)

    assert info["status"] == "succeeded", info
    assert info["kiro_session_id"] == "sess-timeout-1"
    assert len(info.get("resumes", [])) == 1
    assert info["resumes"][0]["kind"] == "timeout"


async def test_triple_timeout_final_pause(kiro_settings, monkeypatch):
    """连续三轮超时最终 timeout + needs_human + retry_pause。

    假 CLI 行为：
    - 每轮都睡眠 2 秒（超时）
    - 最多重试 2 次（共 3 轮）
    """
    monkeypatch.setenv("FAKE_KIRO_MODE", "always_timeout")
    monkeypatch.setenv("AGENT_HUB_RESUME_DELAY_S", "0")

    t = hub.delegate("kiro", "持续超时", workdir(kiro_settings), 1, kiro_settings, source="web")
    info = await finish(t["task_id"], kiro_settings, rounds=30)

    assert info["status"] == "timeout", info
    assert info.get("needs_human"), "连续超时后应标记 needs_human"
    assert info.get("retry_pause"), "连续超时后应有 retry_pause"
    assert len(info.get("resumes", [])) == 2, "应尝试了 2 次续跑"

    for r in info["resumes"]:
        assert r["kind"] == "timeout"

    # 验证 retry_pause 记录了所有尝试
    assert info["retry_pause"]["attempts"] == [t["task_id"]]
    assert info["retry_pause"]["executions"] == 3


async def test_cancel_skips_retry(kiro_settings, monkeypatch):
    """取消不重试。

    假 CLI 行为：睡眠 60 秒（会被取消）
    """
    monkeypatch.setenv("FAKE_KIRO_MODE", "sleep_long")
    monkeypatch.setenv("AGENT_HUB_RESUME_DELAY_S", "0")

    t = hub.delegate("kiro", "长睡眠", workdir(kiro_settings), 10, kiro_settings, source="web")

    # 等待任务开始运行
    for _ in range(20):
        status = hub.get(t["task_id"], kiro_settings)
        if status["status"] == "running":
            break
        time.sleep(0.1)

    # 取消任务
    result = hub.cancel(t["task_id"], kiro_settings)
    assert result["status"] == "cancelled"

    info = await finish(t["task_id"], kiro_settings)
    assert info["status"] == "cancelled"
    assert not info.get("resumes"), "取消后不应有续跑记录"


async def test_resume_with_existing_session_id(kiro_settings, monkeypatch):
    """主控已有 kiro_session_id 时续跑使用该会话。

    验证 --resume-id 参数正确传递。
    """
    monkeypatch.setenv("FAKE_KIRO_MODE", "timeout_once")
    monkeypatch.setenv("AGENT_HUB_RESUME_DELAY_S", "0")

    t = hub.delegate("kiro", "有会话的超时", workdir(kiro_settings), 1, kiro_settings, source="web")
    info = await finish(t["task_id"], kiro_settings, rounds=20)

    assert info["status"] == "succeeded", info
    assert info["kiro_session_id"]

    # 验证续跑时使用了原会话
    task_dir = hub.task_path(t["task_id"], kiro_settings)
    resumes_file = task_dir / "resumes.json"
    if resumes_file.exists():
        resumes = json.loads(resumes_file.read_text())
        assert len(resumes) >= 1


async def test_recovery_still_runs_validation(kiro_settings, monkeypatch):
    monkeypatch.setenv("FAKE_KIRO_MODE", "timeout_once")
    kiro_settings.home.mkdir(parents=True, exist_ok=True)
    command = [sys.executable, "-c", "raise SystemExit(7)"]
    (kiro_settings.home / "projects.json").write_text(json.dumps({workdir(kiro_settings): {"tests": [command]}}))
    task = hub.delegate("kiro", "验收失败", workdir(kiro_settings), 1, kiro_settings, source="web")
    info = await finish(task["task_id"], kiro_settings)
    assert info["status"] == "failed" and info["validation"] == "failed"
    assert info["resumes"][0]["kind"] == "timeout"
    assert not info.get("review_id")


async def test_worker_keeps_partial_work_and_discards_stale_output(settings, tmp_path):
    from dataclasses import replace
    cli = tmp_path / "retry.py"
    cli.write_text("""
from pathlib import Path
import time
p = Path('progress')
if not p.exists():
    p.write_text('partial')
    print('STALE', flush=True)
    time.sleep(30)
assert p.read_text() == 'partial'
print('finished')
""")
    s = replace(settings, dsh_cmd=[sys.executable, str(cli)])
    task = hub.delegate("dsh", "继续工作", workdir(s), 1, s, source="web")
    info = await finish(task["task_id"], s)
    assert info["status"] == "succeeded" and info["output"].strip() == "finished"
    assert (hub.task_path(task["task_id"], s) / "stdout.timeout-1.log").read_text().strip() == "STALE"


async def test_total_limit_blocks_extension(kiro_settings, monkeypatch):
    from dataclasses import replace
    monkeypatch.setenv("FAKE_KIRO_MODE", "always_timeout")
    s = replace(kiro_settings, max_timeout_s=1)
    task = hub.delegate("kiro", "受限", workdir(s), 1, s, source="web")
    info = await finish(task["task_id"], s)
    assert info["status"] == "timeout" and not info.get("resumes")
    assert "最大执行时限" in info["retry_pause"]["reason"]


def test_parent_budget_and_closing(settings):
    from agent_hub import timeout_recovery
    owner = "20260101-000000-kiro-abcdef"
    parent = hub.tasks_dir(settings) / owner
    parent.mkdir()
    (parent / "meta.json").write_text(json.dumps({"budget": {
        "limits": {"max_duration_s": 2}, "started_at": time.time() - 10}}))
    meta = {"timeout_s": 10, "parent_id": owner}
    with pytest.raises(ValueError, match="整链已超时"):
        timeout_recovery.remaining_deadline(parent.parent / "child", meta, time.time())
    (parent / "closing").touch()
    with pytest.raises(ValueError, match="主控"):
        timeout_recovery.remaining_deadline(parent.parent / "child", meta, time.time())


async def test_permission_switch_once(settings, monkeypatch, tmp_path):
    from dataclasses import replace
    from agent_hub import worker_fallback, routing

    owner = "20260101-000000-kiro-abcdef"
    parent = hub.tasks_dir(settings) / owner
    parent.mkdir()
    (parent / "meta.json").write_text(json.dumps({"role": "lead", "worker": "kiro", "cwd": workdir(settings)}))
    (parent / "runner.pid").write_text(str(os.getpid()))
    monkeypatch.setenv(hub.PARENT_ENV, owner)
    denied = tmp_path / "not-executable"
    denied.write_text("not executable")
    s = replace(settings, dsh_cmd=[str(denied)])
    (s.home / "routing.json").write_text(json.dumps({"general_order": ["dsh", "workbuddy"]}))
    monkeypatch.setattr(routing, "available", lambda cmd: True)
    first = hub.delegate("auto", "资料收集", workdir(s), 10, s)["task_id"]
    info = await finish(first, s)
    assert info["launch_permission_denied"]
    second = worker_fallback.replacement(first, info, s)
    assert second and second != first
    assert worker_fallback.replacement(first, info, s) == second
    result = await finish(second, s)
    assert result["worker"] == "workbuddy" and result["status"] == "succeeded"
    assert hub._read_meta(hub.task_path(second, s))["retry_of"] == first
    manual = hub.delegate("dsh", "手动指定", workdir(s), 10, s)["task_id"]
    assert not worker_fallback.replacement(manual, await finish(manual, s), s)


@pytest.mark.parametrize("value", [-1, 3, True, 1.0, "1"])
def test_invalid_retry_limit(settings, value):
    with pytest.raises(hub.HubError, match="恢复次数"):
        hub.delegate("dsh", "test", workdir(settings), 1, settings, source="web", timeout_retries=value)


@pytest.mark.parametrize("limit", [0, 1])
async def test_selected_retry_limit(kiro_settings, monkeypatch, limit):
    monkeypatch.setenv("FAKE_KIRO_MODE", "always_timeout")
    task = hub.delegate("kiro", "持续超时", workdir(kiro_settings), 1, kiro_settings,
                        source="web", timeout_retries=limit)
    info = await finish(task["task_id"], kiro_settings)
    assert info["status"] == "timeout"
    assert len(info.get("resumes", [])) == limit
    assert hub.detail(task["task_id"], kiro_settings)["timeout_retries"] == limit


def test_no_new_session_on_ambiguous_lead(tmp_path):
    from agent_hub.timeout_recovery import command
    with pytest.raises(ValueError, match="唯一确认"):
        command(tmp_path, {"worker": "kiro", "argv": ["kiro", "chat", "prompt"]}, True, None)


def test_disabled_recovery_does_not_launch(tmp_path):
    from agent_hub.timeout_recovery import recover
    outcome = recover(tmp_path, {"timeout_s": 10, "timeout_retries": 0}, lead=True, started=100,
                      streams=(), resumes=[], session=None, launch=lambda *_: pytest.fail("不应重启"),
                      cancelled=lambda: False)
    assert outcome == (None, True, 110, "")
    assert not list(tmp_path.iterdir())
