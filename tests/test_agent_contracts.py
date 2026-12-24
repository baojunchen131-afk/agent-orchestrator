"""C2 前置：各 Worker 端到端的执行结果基线。迁移适配器前后，用假 CLI 跑同一组任务，
对照退出状态、错误文案、会话、用量、费用和输出，并确认密钥不落入任务目录。

重新生成：UPDATE_AGENT_GOLDEN=1 pytest tests/test_agent_contracts.py
"""
import asyncio
import json
import os
import re
import sys
from pathlib import Path

import pytest

from agent_hub import hub, workers
from agent_hub.config import Settings

TESTS = Path(__file__).parent
GOLDEN = TESTS / "fixtures" / "agent_contracts.json"
BASELINE = "fb20fdd"  # 生成基线时的代码版本（Codex、Kiro 迁移前；DSH、WorkBuddy、百炼已分别在 5e32eb7、3b4d201、6dc4d84 基线上验证），重新生成必须在该版本的副本中进行
DSH_JSON = [sys.executable, str(TESTS / "fake_dsh_json.py")]
FAKE = [sys.executable, str(TESTS / "fake_worker.py")]
SECRET = "sk-plan2-contract-secret-0000"
KEEP = ("status", "exit_code", "error", "session_id", "usage", "total_cost_usd", "num_turns", "is_error",
        "finish_reason", "verdict_value", "launch_permission_denied", "needs_human", "codex_error", "models")
CASES = {
    "dsh-ok": ("dsh", "写 hello"), "dsh-fail": ("dsh", "FAIL now"), "dsh-structured": ("dsh", "STRUCTURED_ERROR"),
    "dsh-noauth": ("dsh", "NOAUTH"),
    "wb-ok": ("workbuddy", "整理周报"), "wb-fail": ("workbuddy", "FAIL now"),
    "wb-structured": ("workbuddy", "STRUCTURED_ERROR"), "wb-noauth": ("workbuddy", "NOAUTH"),
    "wb-model-git": ("workbuddy", "整理周报"),
    "dsh-json": ("dsh", "写 hello"), "dsh-json-nofinal": ("dsh", "NOFINAL"), "dsh-json-errfinal": ("dsh", "ERRFINAL"),
    "codex-ok": ("codex", "实现 hello"), "claude-ok": ("claude", "实现 hello"), "kiro-ok": ("kiro-worker", "实现 hello"),
}
PARSE = {
    "dsh": ["纯文本", "\n".join(json.dumps(e) for e in ({"type": "text", "text": "甲"}, {"type": "text", "text": "乙"})),
            json.dumps({"type": "final", "text": "无原因"}),
            "\n".join(json.dumps(e) for e in (
                {"type": "status", "phase": "step_end", "usage": {"inputTokens": 2}},
                {"type": "status", "phase": "step_end", "usage": None},
                {"type": "status", "phase": "step_end", "usage": {"inputTokens": 3, "outputTokens": None}},
                {"type": "final", "text": "x"})),
            "\n".join(json.dumps(e) for e in (
        {"type": "session", "sessionId": "d1"}, {"type": "text", "text": "过程"},
        {"type": "status", "phase": "step_end", "usage": {"inputTokens": 3, "outputTokens": 2, "cacheReadTokens": 1}},
        {"type": "final", "text": "完成", "reason": {"kind": "completed"}})),
        json.dumps({"type": "final", "text": "坏了", "reason": {"kind": "error"}})],
    "workbuddy": ["纯文本", json.dumps({"result": "完成", "session_id": "w1", "is_error": False, "num_turns": 2,
                                        "total_cost_usd": 0.02, "usage": {"input_tokens": 3, "output_tokens": 2}}),
                  json.dumps([{"type": "message"}, {"type": "result", "result": "数组", "session_id": "w2"}]),
                  "日志\n" + json.dumps({"result": "末行", "is_error": True}),
                  json.dumps({"result": "缓存", "usage": {"input_tokens": 9, "output_tokens": 1, "cache_read_input_tokens": 4}}),
                  json.dumps([{"result": "第一条"}, {"type": "message"}, {"result": "最后一条", "session_id": "w3"}]),
                  json.dumps([{"type": "message"}, {"type": "assistant"}]),
                  json.dumps({"result": 42, "usage": "unknown"})],
    "claude": ["纯文本", json.dumps({"result": "审查\n```json\n" + json.dumps({"verdict": "pass", "summary": "s", "issues": []})
                                     + "\n```", "session_id": "c1", "is_error": False, "modelUsage": {"qwen4-max": {}}}),
               json.dumps([{"type": "message"}, {"result": "数组结果", "session_id": "c2"}]),
               json.dumps({"type": "message", "text": "没有 result"}),
               json.dumps({"result": "多模型", "modelUsage": {"qwen4-max": {}, "qwen3.8-flash": {}}, "total_cost_usd": 0.3}),
               json.dumps({"result": "```json\n" + json.dumps({"verdict": "PASS", "issues": [
                   {"severity": "Medium", "problem": "x", "needs_human": "yes"}]}) + "\n```"}),
               json.dumps({"result": "```json\n" + json.dumps({"verdict": "pass", "issues": [{"severity": "critical"}]}) + "\n```"}),
               "日志\n" + json.dumps({"result": "末行"})],
    "codex": ["纯文本", "\n".join(json.dumps(e) for e in (
        {"type": "thread.started", "thread_id": "01a27dd3-2b7c-7793-b6ca-ea9d6a5ca061"},
        {"type": "item.completed", "item": {"type": "agent_message", "text": "完成"}},
        {"type": "turn.completed", "usage": {"input_tokens": 3, "output_tokens": 2}})),
        json.dumps({"type": "error", "message": "Reconnecting... 2/5 (request timed out)"}),
        "\n".join(json.dumps(e) for e in (
            {"type": "thread.started", "thread_id": "t2"}, {"type": "turn.started"},
            {"type": "item.completed", "item": {"type": "agent_message", "phase": "final_answer", "text": "审查\n```json\n"
                                                + json.dumps({"verdict": "fail", "summary": "s", "issues": [
                                                    {"severity": "high", "problem": "p", "needs_human": False}]})
                                                + "\n```"}},
            {"type": "turn.completed", "usage": {"input_tokens": 1, "output_tokens": 1}})),
        "\n".join(json.dumps(e) for e in ({"type": "turn.started"}, {"type": "turn.failed", "error": {"message": "429"}})),
        "\n".join(json.dumps(e) for e in ({"type": "item.completed", "item": {"type": "agent_message", "phase": "commentary",
                                                                               "text": "中间"}},
                                          {"type": "turn.completed"}))],
    "kiro": ["工具调用\n## 结论\n完成", "\x1b[32m无结论\x1b[0m", "过程\n> hub_acceptance\n{\"items\": []}"],
}


@pytest.fixture
def settings(tmp_path, monkeypatch):
    work = (tmp_path / "work").resolve()
    work.mkdir()
    ws = tmp_path / "ws"
    (ws / ".kiro/agents").mkdir(parents=True)
    (ws / ".kiro/agents/orchestrator.json").write_text("{}")
    monkeypatch.delenv(hub.PARENT_ENV, raising=False)
    monkeypatch.setenv("FAKE_HUB_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("FAKE_HUB_WORK", str(work))
    monkeypatch.setenv("FAKE_WORKER", FAKE[1])
    return Settings(home=tmp_path / "home", allowed_roots=(work,), kiro_workspace=ws, kiro_sandbox=False,
                    kiro_cmd=[sys.executable, str(TESTS / "fake_kiro.py")], dsh_cmd=FAKE, wb_cmd=FAKE,
                    codex_cmd=[sys.executable, str(TESTS / "fake_codex.py")],
                    claude_cmd=[sys.executable, str(TESTS / "fake_claude.py")], max_running=4,
                    extra_env={"DEEPSEEK_API_KEY": SECRET, "CODEBUDDY_API_KEY": SECRET, "BAILIAN_API_KEY": SECRET})


def _normalize(value, tmp):
    text = json.dumps(value, ensure_ascii=False, sort_keys=True).replace(str(tmp), "<TMP>")
    return json.loads(re.sub(r"[0-9]{8}-[0-9]{6}-[a-z]+-[0-9a-f]{6}", "<ID>", text))


async def _run(name, settings, tmp_path):
    from dataclasses import replace
    worker, prompt = CASES[name]
    if name.startswith("dsh-json"):  # --json 事件流，带按任务模型的 --patch 和 Git 工作树的 --add-dir
        settings = replace(settings, dsh_cmd=DSH_JSON, dsh_model="bailian/deepseek-v4.1-flash")
    if name == "wb-model-git":  # 按任务模型、非默认权限模式和 Git 工作树的 --add-dir
        settings = replace(settings, wb_model="hy4std", wb_permission_mode="plan")
    worktree = name.startswith("dsh-json") or name == "wb-model-git"
    if worker in ("codex", "claude") or worktree:
        subprocess = __import__("subprocess")
        subprocess.run(["git", "init", "-q", str(settings.allowed_roots[0])], check=True)
        if worktree and not (settings.allowed_roots[0] / "wt").exists():
            root = settings.allowed_roots[0]
            subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q",
                            "--allow-empty", "-m", "init"], check=True)
            subprocess.run(["git", "-C", str(root), "worktree", "add", "-q", str(root / "wt")], check=True)
    cwd = settings.allowed_roots[0] / "wt" if worktree else settings.allowed_roots[0]
    tid = hub.delegate(worker, prompt, str(cwd), 60, settings, source="web")["task_id"]
    for _ in range(60):
        info = await hub.wait(tid, 5, settings)
        if info["status"] != "running":
            break
    folder = hub.task_path(tid, settings)
    for path in folder.rglob("*"):
        if path.is_file():
            assert SECRET not in path.read_text(errors="replace"), f"{name}: 密钥写入了 {path.name}"
    result = json.loads((folder / "result.json").read_text())
    picked = {k: result[k] for k in KEEP if k in result}
    picked["output"] = info.get("output", "")[:300]
    picked["log"] = hub.read_log(tid, "stdout", 0, settings)["data"][:300]  # 实时日志经 dsh 事件转换
    meta = json.loads((folder / "meta.json").read_text())
    picked["argv"] = meta["argv"][len(settings.wb_cmd if worker == "workbuddy" else []):] if worker == "workbuddy" else None
    return _normalize(picked, tmp_path)


def test_end_to_end_results_match_golden(settings, tmp_path):
    results = {}
    for name in CASES:
        results[name] = asyncio.run(_run(name, settings, tmp_path))
    parsed = {w: [workers.parse_output(w, s) for s in samples] for w, samples in PARSE.items()}
    events = [{"type": "session", "sessionId": "s"}, {"type": "thinking", "text": " 想 "},
              {"type": "status", "phase": "turn_end", "turn": 2, "reason": {"kind": "completed"}},
              {"type": "status", "phase": "step_end"}, {"type": "tool", "name": "read", "args": {"p": 1}},
              {"type": "final", "text": "x"}, {"type": "text", "text": "y"}]
    parsed["dsh_event_text"] = [workers.dsh_event_text(e) for e in events]
    data = {"baseline": BASELINE, "run": results, "parse": parsed}
    if os.environ.get("UPDATE_AGENT_GOLDEN"):
        GOLDEN.write_text(json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    expected = json.loads(GOLDEN.read_text(encoding="utf-8"))
    for name in CASES:
        assert results[name] == expected["run"][name], name
    assert expected["baseline"] == BASELINE
    assert json.loads(json.dumps(parsed, ensure_ascii=False)) == expected["parse"]
