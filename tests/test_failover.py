import json
import os
import time
from types import SimpleNamespace

import pytest

from agent_hub import failover


@pytest.fixture
def env(tmp_path):
    home, project = tmp_path / "home", tmp_path / "proj"
    (home / "tasks").mkdir(parents=True)
    project.mkdir()
    counter = iter(range(1000))

    def add(worker="codex", status="failed", ago=10, error=None, stdout="", stderr="", cwd=None, prompt="写代码"):
        d = home / "tasks" / f"t{next(counter):03d}"
        d.mkdir()
        meta = {"worker": worker, "cwd": str(cwd or project), "project": str(cwd or project), "prompt": prompt}
        result = {"status": status, "finished_at": time.time() - ago, "exit_code": 0 if status == "succeeded" else 1}
        if error:
            result["error"] = error
        (d / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
        (d / "result.json").write_text(json.dumps(result), encoding="utf-8")
        (d / "stdout.log").write_text(stdout, encoding="utf-8")
        (d / "stderr.log").write_text(stderr, encoding="utf-8")
        return d

    return SimpleNamespace(settings=SimpleNamespace(home=home), project=project, add=add, tmp=tmp_path)


def check(env, worker="codex", cwd=None):
    return failover.unavailable(env.settings, worker, cwd or env.project)


def test_no_history_is_available(env):
    assert check(env) == ""
    assert failover.unavailable(SimpleNamespace(home=env.tmp / "missing"), "codex", env.project) == ""


def test_codex_structured_quota(env):
    event = {"type": "turn.failed", "error": {"message": "You exceeded your current quota, sk-secret"}}
    env.add(stdout=json.dumps(event) + "\n", error="You exceeded your current quota, sk-secret")
    reason = check(env)
    assert "额度耗尽" in reason and "codex" in reason
    assert "sk-secret" not in reason and "quota" not in reason


def test_rate_limit_from_stderr_tail_then_expires(env):
    env.add(worker="kiro", stderr="working...\nerror: ThrottlingException: too many requests\n", ago=60)
    assert "限流" in check(env, "kiro")
    env2_dir = env.add(worker="dsh", stderr="Error: 429 Too Many Requests\n", ago=400)
    assert env2_dir and check(env, "dsh") == ""  # 已过 300 秒冷却


def test_login_and_network(env):
    env.add(worker="kiro", error="worker 未登录或凭据无效（Authentication required），请先登录")
    assert "未登录" in check(env, "kiro")
    env.add(worker="claude", stderr="fatal: connection refused while contacting api\n")
    assert "网络" in check(env, "claude")


def test_later_success_recovers(env):
    env.add(error="Request timed out", ago=60)
    assert "网络" in check(env)
    env.add(status="succeeded", ago=5)
    assert check(env) == ""


def test_ordinary_failure_does_not_trigger_or_hide_earlier_outage(env):
    env.add(worker="kiro", stderr="AssertionError: expected 1\nerror: test failed\n", ago=5)
    assert check(env, "kiro") == ""
    env.add(worker="kiro", stderr="error: dispatch failure\n", ago=30)
    assert "网络" in check(env, "kiro")


def test_user_text_in_logs_is_ignored(env):
    # 代码/工具输出里出现关键词，但不是 CLI 报错行
    env.add(worker="kiro", stderr='def handle():\n    raise RateLimitError("rate limit exceeded")\n'
                                  'print("quota exceeded")\n')
    env.add(worker="dsh", stdout='{"type":"text","text":"处理 429 Too Many Requests 和 insufficient_quota"}\n')
    # 报错行只是回显用户提示词
    env.add(worker="claude", prompt="请修复 Error: rate limit exceeded 的提示文案",
            stderr="Error: rate limit exceeded\n")
    # workbuddy 的普通 error 可能带模型文本，不采信
    env.add(worker="workbuddy", error="workbuddy 执行失败：文档里写了 rate limit 说明")
    for worker in ("kiro", "dsh", "claude", "workbuddy"):
        assert check(env, worker) == "", worker


def test_claude_is_error_result(env):
    env.add(worker="claude", stdout=json.dumps({"type": "result", "is_error": True, "api_error_status": 429,
                                                "result": "API Error"}) + "\n")
    assert "限流" in check(env, "claude")


def test_scoped_by_project_worker_and_ended(env):
    other = env.tmp / "other"
    other.mkdir()
    env.add(error="Request timed out", cwd=other)
    env.add(worker="kiro", error="Kiro 网络中断：dispatch failure")
    env.add(status="cancelled", error="Request timed out")
    assert check(env) == ""
    assert "网络" in check(env, "codex", other)


def test_old_results_skipped_by_mtime(env):
    d = env.add(error="usage limit reached", ago=10)
    old = time.time() - 7200
    os.utime(d / "result.json", (old, old))
    assert check(env) == ""


def test_no_writes(env):
    env.add(error="usage limit reached")
    before = sorted(p for p in env.tmp.rglob("*"))
    check(env)
    assert sorted(p for p in env.tmp.rglob("*")) == before


def test_errors_fail_open(env, monkeypatch):
    monkeypatch.setattr(failover, "_check", lambda *a: 1 / 0)
    assert check(env) == ""
