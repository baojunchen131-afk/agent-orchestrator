"""Plan3 C1/C2：外部主控登记主任务、幂等与凭据、子任务归属（假 CLI，不调用模型）。"""
import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

from agent_hub import config, hub, main_detail
from agent_hub.tasks import external

TESTS = Path(__file__).parent


@pytest.fixture
def s(tmp_path, monkeypatch):
    work = tmp_path / "work"
    work.mkdir()
    subprocess.run(["git", "init", "-q", str(work)], check=True)
    for k, v in {"AGENT_HUB_HOME": tmp_path / "home", "AGENT_HUB_ENV_FILE": tmp_path / "none", "AGENT_HUB_ALLOWED_ROOTS": work,
                 "AGENT_HUB_DSH_CMD": f"{sys.executable} {TESTS / 'fake_worker.py'}"}.items():
        monkeypatch.setenv(k, str(v))
    monkeypatch.delenv(hub.PARENT_ENV, raising=False)
    settings = config.load_settings()
    settings.home.mkdir(parents=True, exist_ok=True)
    return settings


def wait(tid, s):
    for _ in range(100):
        if hub.get(tid, s)["status"] != "running":
            return
        time.sleep(0.1)


def test_register_is_idempotent_and_rebind_needs_token(s):
    work = str(s.allowed_roots[0])
    first = external.register(s, "kiro", "sess-1", "重构派发页", work, acceptance=["测试通过"])
    assert first["created"] and first["token"]
    with pytest.raises(external.ExternalError, match="凭据"):
        external.register(s, "kiro", "sess-1", "重构派发页", work)
    with pytest.raises(external.ExternalError, match="凭据"):
        external.register(s, "kiro", "sess-1", "重构派发页", work, token="wrong")
    again = external.register(s, "kiro", "sess-1", "重构派发页", work, token=first["token"])
    assert again == {"main_id": first["main_id"], "created": False}
    other = external.register(s, "codex", "sess-1", "另一个", work)  # 不同外部主控是不同的主任务
    assert other["main_id"] != first["main_id"]
    row = main_detail.find(s, first["main_id"])
    assert row["main_id"] == first["main_id"] and row["state"] == "running"
    meta = json.loads((s.home / "tasks" / first["main_id"] / "meta.json").read_text())
    assert meta["external"] == {"controller": "kiro", "session_id": "sess-1"} and meta["acceptance"]
    with pytest.raises(external.ExternalError, match="凭据"):
        external.update(s, first["main_id"], other["token"], stage="testing")
    assert external.update(s, first["main_id"], first["token"], stage="testing")["stage"] == "testing"


def test_children_belong_to_registered_main(s, monkeypatch):
    work = str(s.allowed_roots[0])
    reg = external.register(s, "kiro", "sess-2", "派发页重构", work)
    monkeypatch.setenv(hub.PARENT_ENV, reg["main_id"])  # MCP 服务在登记后为本连接设置
    a = hub.delegate("dsh", "模板编辑器开发", work, None, s)["task_id"]
    wait(a, s)
    b = hub.delegate("dsh", "修复审查意见", work, None, s)["task_id"]
    wait(b, s)
    row = main_detail.find(s, reg["main_id"])
    assert {u["task_id"] for u in row["units"]} == {a, b}
    centre = [r["main_id"] for r in __import__("agent_hub").main_tasks.rebuild(s)["tasks"]]
    assert centre.count(reg["main_id"]) == 1 and a not in centre and b not in centre  # 任务中心只显示一个聚合主任务
    done = external.finish(s, reg["main_id"], reg["token"], status="succeeded", summary="完成")
    assert done["status"] == "succeeded"
    assert external.finish(s, reg["main_id"], reg["token"], status="failed")["repeated"]  # 已结束不改写
    monkeypatch.delenv(hub.PARENT_ENV)
    with pytest.raises(external.ExternalError, match="已结束"):
        external.register(s, "kiro", "sess-2", "x", work, token=reg["token"])


def test_validation(s):
    work = str(s.allowed_roots[0])
    for kw, msg in ((dict(controller="dsh"), "controller"), (dict(session_id=""), "会话"), (dict(prompt=" "), "需求")):
        args = dict(controller="kiro", session_id="s", prompt="p", cwd=work) | kw
        with pytest.raises(external.ExternalError, match=msg):
            external.register(s, **args)
    with pytest.raises(hub.HubError):
        external.register(s, "kiro", "s2", "p", "/")


def test_formal_review_rework_and_delivery(s, monkeypatch):
    """C3：外部主控发起正式审查，结构化 verdict 不通过 → 外部返工 → 复审通过 → 完成后交付通过。"""
    monkeypatch.setenv("AGENT_HUB_CLAUDE_CMD", f"{sys.executable} {TESTS / 'fake_claude.py'}")
    s = config.load_settings()
    work = s.allowed_roots[0]
    reg = external.register(s, "kiro", "sess-r", "改代码", str(work))
    (work / "a.py").write_text("x = 'BUGGY'\n")
    first = external.request_review(s, reg["main_id"], reg["token"], hub.start_review)
    assert first.get("review_id"), first
    wait(first["review_id"], s)
    r1 = hub.get(first["review_id"], s)
    meta = json.loads((s.home / "tasks" / first["review_id"] / "meta.json").read_text())
    assert meta["review_of"] == reg["main_id"] and r1.get("verdict_value") == "fail"
    assert "外部主控负责返工" in str(hub._status(s.home / "tasks" / first["review_id"]).get("autofix_skipped"))
    (work / "a.py").write_text("x = 'fixed'\n")  # 外部主控返工
    assert hub.review_stale(first["review_id"], s)  # 代码变化后旧结论失效
    second = external.request_review(s, reg["main_id"], reg["token"], hub.start_review)
    wait(second["review_id"], s)
    assert hub.get(second["review_id"], s).get("verdict_value") == "pass"
    external.finish(s, reg["main_id"], reg["token"], status="succeeded", summary="完成", review=(hub.start_review, hub.review_stale))
    row = main_detail.find(s, reg["main_id"])
    assert row["review_id"] == second["review_id"] and row["delivery"] == "reviewed", (row["delivery"], row.get("review_id"))


def test_review_covers_committed_changes(s, monkeypatch):
    """D4：外部主控在请求审查前已提交全部修改，审查仍以登记时的基线覆盖完整变更，不因工作区干净而跳过。"""
    monkeypatch.setenv("AGENT_HUB_CLAUDE_CMD", f"{sys.executable} {TESTS / 'fake_claude.py'}")
    s = config.load_settings()
    work = s.allowed_roots[0]
    subprocess.run(["git", "-C", str(work), "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "--allow-empty", "-m", "base"], check=True)
    reg = external.register(s, "kiro", "sess-c", "改代码", str(work))
    (work / "a.py").write_text("x = 'BUGGY'\n")
    subprocess.run(["git", "-C", str(work), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(work), "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "c"], check=True)
    r = external.request_review(s, reg["main_id"], reg["token"], hub.start_review)
    assert r.get("review_id") and "a.py" in r["review_files"], r
    wait(r["review_id"], s)
    assert hub.get(r["review_id"], s)["verdict_value"] == "fail"


def test_complete_rejected_with_running_child_and_unintegrated_blocks(s, monkeypatch):
    import os
    from agent_hub import runner
    work = str(s.allowed_roots[0])
    reg = external.register(s, "kiro", "sess-u", "x", work)
    child = s.home / "tasks" / "20261226-100000-dsh-abcdef"
    child.mkdir(parents=True)
    (child / "meta.json").write_text(json.dumps({"worker": "dsh", "role": "worker", "parent_id": reg["main_id"], "cwd": work,
                                                 "prompt": "p", "created_at": time.time(), "budget_root": reg["main_id"]}))
    (child / "runner.pid").write_text(str(os.getpid()))
    with pytest.raises(external.ExternalError, match="仍有子任务在执行"):
        external.finish(s, reg["main_id"], reg["token"], status="succeeded", children=runner._finish_children)
    (child / "result.json").write_text(json.dumps({"status": "succeeded"}))
    done = external.finish(s, reg["main_id"], reg["token"], status="succeeded",
                           children=lambda d: {"unintegrated_children": {child.name: "a.py 尚未整合到主工作区"}})
    assert done["status"] == "succeeded"
    row = main_detail.find(s, reg["main_id"])
    assert row["state"] != "completed" and row["delivery"] != "passed"


def test_starting_child_without_pid_blocks_completion_without_side_effects(s, monkeypatch):
    """KB-045：子任务刚创建、Runner 还没写 PID（启动宽限期内）时拒绝完成声明，不写 closing、不取消子任务。"""
    from agent_hub import runner
    work = str(s.allowed_roots[0])
    reg = external.register(s, "kiro", "sess-p", "x", work)
    main = s.home / "tasks" / reg["main_id"]
    child = s.home / "tasks" / "20261226-100500-dsh-abcdef"
    child.mkdir(parents=True)
    (child / "meta.json").write_text(json.dumps({"worker": "dsh", "role": "worker", "parent_id": reg["main_id"], "cwd": work,
                                                 "prompt": "p", "created_at": time.time(), "budget_root": reg["main_id"]}))
    with pytest.raises(external.ExternalError, match="仍有子任务在执行"):
        external.finish(s, reg["main_id"], reg["token"], status="succeeded", children=runner._finish_children)
    assert not (main / "closing").exists() and not (child / "cancel_requested").exists()
    assert not (main / "result.json").exists()
    # 子任务结束后可以完成；完成后不能再往该主任务派发
    (child / "result.json").write_text(json.dumps({"status": "failed", "error": "x"}))
    assert external.finish(s, reg["main_id"], reg["token"], status="succeeded", children=runner._finish_children)["status"] == "succeeded"
    monkeypatch.setenv(hub.PARENT_ENV, reg["main_id"])
    with pytest.raises(hub.HubError):
        hub.delegate("dsh", "晚到的子任务", work, None, s)


def test_fail_declaration_still_stops_running_children(s):
    from agent_hub import runner
    work = str(s.allowed_roots[0])
    reg = external.register(s, "kiro", "sess-f", "x", work)
    child = s.home / "tasks" / "20261226-100600-dsh-abcdef"
    child.mkdir(parents=True)
    (child / "meta.json").write_text(json.dumps({"worker": "dsh", "role": "worker", "parent_id": reg["main_id"], "cwd": work,
                                                 "prompt": "p", "created_at": time.time(), "budget_root": reg["main_id"]}))
    done = external.finish(s, reg["main_id"], reg["token"], status="failed", error="放弃", children=runner._finish_children)
    assert done["status"] == "failed" and (child / "cancel_requested").exists()


def test_historical_review_base_covers_prior_commits(s, monkeypatch):
    """review_base：登记前已提交的改动也进入正式审查；非祖先或不存在的提交被拒绝。"""
    monkeypatch.setenv("AGENT_HUB_CLAUDE_CMD", f"{sys.executable} {TESTS / 'fake_claude.py'}")
    s = config.load_settings()
    work = s.allowed_roots[0]
    g = lambda *a: subprocess.run(["git", "-C", str(work), "-c", "user.email=t@t", "-c", "user.name=t", *a],  # noqa: E731
                                  check=True, capture_output=True, text=True).stdout.strip()
    g("commit", "-q", "--allow-empty", "-m", "base")
    base = g("rev-parse", "HEAD")
    (work / "early.py").write_text("x = 1\n")
    g("add", "-A")
    g("commit", "-q", "-m", "登记前的修复")
    with pytest.raises(external.ExternalError, match="找不到"):
        external.register(s, "kiro", "sess-b0", "x", str(work), review_base="deadbeef")
    g("checkout", "-q", "-b", "side", base)
    g("commit", "-q", "--allow-empty", "-m", "side")
    side = g("rev-parse", "HEAD")
    g("checkout", "-q", "-")
    with pytest.raises(external.ExternalError, match="祖先"):
        external.register(s, "kiro", "sess-b1", "x", str(work), review_base=side)
    reg = external.register(s, "kiro", "sess-b", "x", str(work), review_base=base[:7])
    (work / "late.py").write_text("y = 2\n")
    r = external.request_review(s, reg["main_id"], reg["token"], hub.start_review)
    assert set(r["review_files"]) == {"early.py", "late.py"}, r
    meta = json.loads((s.home / "tasks" / reg["main_id"] / "meta.json").read_text())
    assert meta["git_base"]["historical_base"] == base


def test_external_lead_can_query_its_formal_review(s, monkeypatch):
    """KB-046：外部主控能用 get_task / wait_task 查询自己 request_review 发起的正式审查，不能查询别的主任务的审查。"""
    monkeypatch.setenv("AGENT_HUB_CLAUDE_CMD", f"{sys.executable} {TESTS / 'fake_claude.py'}")
    s = config.load_settings()
    work = s.allowed_roots[0]
    reg = external.register(s, "kiro", "sess-q", "x", str(work))
    other = external.register(s, "kiro", "sess-q2", "y", str(work))
    (work / "a.py").write_text("x = 1\n")
    r = external.request_review(s, reg["main_id"], reg["token"], hub.start_review)
    assert hub.check_owner(r["review_id"], reg["main_id"], s)["role"] == "review"
    with pytest.raises(hub.HubError, match="只可查询自己的子任务"):
        hub.check_owner(r["review_id"], other["main_id"], s)
    wait(r["review_id"], s)
