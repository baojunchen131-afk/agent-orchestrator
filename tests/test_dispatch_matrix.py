"""Plan2 B1 前置：固定 hub.delegate 锁外阶段的派发结果（角色选择、规划模式、验收清单、预检错误）。

用假 CLI、替换 Runner 启动，只比较规范化后的 meta、stdin 和返回值，不调用模型。
重新生成基线：UPDATE_DISPATCH_GOLDEN=1 pytest tests/test_dispatch_matrix.py
"""
import json
import os
import re
import sys
from pathlib import Path

import pytest

from agent_hub import hub
from agent_hub.config import Settings

TESTS = Path(__file__).parent
GOLDEN = TESTS / "fixtures" / "dispatch_matrix.json"
FAKE = str(TESTS / "fake_worker.py")
CODEX = [sys.executable, str(TESTS / "fake_codex.py")]
CLAUDE = [sys.executable, str(TESTS / "fake_claude.py")]
KIRO = [sys.executable, str(TESTS / "fake_kiro.py")]
VOLATILE = {"created_at", "started_at", "max_timeout_s", "patrol"}

CASES = {
    "web-kiro-lead": dict(worker="kiro", source="web"),
    "web-auto-lead": dict(worker="auto", source="web"),
    "web-random-lead": dict(worker="random", source="web"),
    "web-codex-lead": dict(worker="codex-lead", source="web"),
    "web-bailian-lead": dict(worker="claude-bailian-lead", source="web"),
    "web-saver": dict(worker="kiro", source="web", saver=True, reviewer="codex", model=None),
    "web-economy-codex": dict(worker="codex-lead", source="web", economy=True),
    "web-preferred-dsh": dict(worker="kiro", source="web", preferred_worker="dsh"),
    "web-preferred-kiro": dict(worker="auto", source="web", preferred_worker="kiro"),
    "web-acceptance": dict(worker="kiro", source="web", acceptance=["输出 hello", "测试通过"]),
    "web-template": dict(worker="kiro", source="web", template="complex-refactor", preferred_worker="codex"),
    "web-template-saver": dict(worker="kiro", source="web", template="daily-coding", preferred_worker="kiro",
                               reviewer="claude", saver=True),
    "web-timeout-retries": dict(worker="kiro", source="web", timeout_retries=0, timeout_s=120),
    "web-kiro-worker": dict(worker="kiro-worker", source="web"),
    "web-dsh": dict(worker="dsh", source="web"),
    "web-workbuddy": dict(worker="workbuddy", source="web"),
    "web-codex-worker": dict(worker="codex", source="web", model=None),
    "web-random-worker": dict(worker="random-worker", source="web"),
    "web-auto-worker": dict(worker="auto-worker", source="web"),
    "mcp-dsh": dict(worker="dsh", source="mcp"),
    "mcp-kiro-worker": dict(worker="kiro-worker", source="mcp"),
    "mcp-auto": dict(worker="auto", source="mcp"),
    "plan-auto": dict(worker="kiro", source="web", planner="auto", reviewer="claude"),
    "plan-bailian": dict(worker="codex-lead", source="web", planner="claude-bailian"),
    "plan-codex-acceptance": dict(worker="kiro", source="web", planner="codex", reviewer="claude",
                                  acceptance=["A 完成"]),
    "err-mcp-kiro": dict(worker="kiro", source="mcp"),
    "err-reviewer": dict(worker="kiro", source="web", reviewer="dsh"),
    "err-preferred": dict(worker="kiro", source="web", preferred_worker="x"),
    "err-role-type": dict(worker=1, source="web"),
    "err-planner": dict(worker="kiro", source="web", planner="dsh"),
    "err-planner-worker": dict(worker="dsh", source="web", planner="auto"),
    "err-stage": dict(worker="kiro", source="web", stage={"worker": "kiro"}),
    "err-template": dict(worker="kiro", source="mcp", template="daily-coding"),
    "err-template-name": dict(worker="kiro", source="web", template="nope"),
    "err-template-mismatch": dict(worker="kiro", source="web", template="daily-coding"),
    "err-retries": dict(worker="kiro", source="web", timeout_retries=3),
    "err-saver-mcp": dict(worker="dsh", source="mcp", saver=True),
    "err-saver-worker": dict(worker="dsh", source="web", saver=True),
    "err-acceptance-worker": dict(worker="dsh", source="web", acceptance=["x"]),
    "err-acceptance-type": dict(worker="kiro", source="web", acceptance=[1]),
    "err-kiro-model": dict(worker="kiro-worker", source="web", model="m"),
    "err-unknown-worker": dict(worker="other", source="web"),
    "err-empty-prompt": dict(worker="dsh", source="web", prompt="   "),
    "err-timeout": dict(worker="dsh", source="web", timeout_s=0),
    "err-review-of": dict(worker="claude", source="web", review_of="20261201-000000-kiro-000000"),
    "err-review-source": dict(worker="dsh", source="review"),
    "err-digest": dict(worker="dsh", source="web", review_digest="x"),
    "err-depends": dict(worker="dsh", source="mcp", depends_on=["a"]),
    "err-optional": dict(worker="dsh", source="mcp", optional=True),
    "err-schedule-key": dict(worker="dsh", source="web", schedule_key="k"),
    "err-schedule-type": dict(worker="dsh", source="mcp", schedule_key=3),
    "err-cwd": dict(worker="dsh", source="web", cwd="/"),
}


@pytest.fixture
def env(tmp_path, monkeypatch):
    work = (tmp_path / "work").resolve()
    work.mkdir()
    ws = tmp_path / "ws"
    (ws / ".kiro/agents").mkdir(parents=True)
    (ws / ".kiro/agents/orchestrator.json").write_text("{}")
    settings = Settings(home=tmp_path / "home", allowed_roots=(work,), kiro_cmd=KIRO, kiro_workspace=ws,
                        dsh_cmd=[sys.executable, FAKE], wb_cmd=[sys.executable, FAKE], codex_cmd=CODEX,
                        claude_cmd=CLAUDE, kiro_sandbox=False, max_kiro_running=4, max_running=4)
    monkeypatch.delenv(hub.PARENT_ENV, raising=False)
    # 随机路由固定取最后一个候选，结果可重复
    monkeypatch.setattr(hub.routing.secrets, "choice", lambda seq: list(seq)[-1])
    monkeypatch.setattr(hub.routing.secrets, "randbelow", lambda n: n - 1)
    launched = []
    real = hub.subprocess.Popen

    def popen(argv, *a, **kw):
        if list(argv[1:3]) == ["-m", "agent_hub.runner"]:
            return launched.append(argv)
        return real(argv, *a, **kw)
    monkeypatch.setattr(hub.subprocess, "Popen", popen)
    return settings, tmp_path, launched


def _normalize(value, tmp, ids):
    text = json.dumps(value, ensure_ascii=False, sort_keys=True)
    for tid, name in ids.items():
        text = text.replace(tid, name)
    text = text.replace(str(tmp), "<TMP>").replace(sys.executable, "<PY>").replace(str(TESTS.parent), "<REPO>")
    text = re.sub(r"[0-9]{8}-[0-9]{6}-[a-z]+-[0-9a-f]{6}", "<ID>", text)
    return json.loads(text)


def _strip(meta):
    out = {k: v for k, v in meta.items() if k not in VOLATILE}
    if isinstance(out.get("budget"), dict):
        out["budget"] = {k: v for k, v in out["budget"].items() if k not in VOLATILE}
    if isinstance(out.get("stage"), dict):
        out["stage"] = {k: v for k, v in out["stage"].items() if k not in VOLATILE}
    return out


def run_case(name, env):
    settings, tmp, launched = env
    args = dict(CASES[name])
    worker, source = args.pop("worker"), args.pop("source")
    prompt = args.pop("prompt", "实现 hello")
    cwd = args.pop("cwd", str(settings.allowed_roots[0]))
    timeout = args.pop("timeout_s", None)
    try:
        reply = hub.delegate(worker, prompt, cwd, timeout, settings, source=source, **args)
    except hub.HubError as exc:
        return {"error": str(exc).replace(str(tmp), "<TMP>"), "launched": len(launched)}
    folders = sorted(p for p in (settings.home / "tasks").iterdir() if p.is_dir())
    ids = {p.name: f"<T{i}>" for i, p in enumerate(folders)}
    records = []
    for folder in folders:
        meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
        stdin = folder / "stdin.txt"
        records.append({"meta": _strip(meta), "stdin": stdin.read_text(encoding="utf-8") if stdin.exists() else None,
                        "files": sorted(p.name for p in folder.iterdir())})
    agents = sorted(p.name for p in (settings.kiro_workspace / ".kiro/agents").iterdir())
    return _normalize({"reply": reply, "records": records, "agents": agents, "launched": len(launched)}, tmp, ids)


def test_matrix_matches_golden(env, request):
    results = {}
    for name in CASES:
        # 每个用例使用独立数据目录，避免并发名额互相影响
        settings, tmp, launched = env
        home = tmp / "homes" / name
        case_settings = type(settings)(**{**settings.__dict__, "home": home})
        for p in (settings.kiro_workspace / ".kiro/agents").glob("orchestrator-*.json"):
            p.unlink()
        launched.clear()
        results[name] = run_case(name, (case_settings, tmp, launched))
    if os.environ.get("UPDATE_DISPATCH_GOLDEN"):
        GOLDEN.parent.mkdir(exist_ok=True)
        GOLDEN.write_text(json.dumps(results, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    expected = json.loads(GOLDEN.read_text(encoding="utf-8"))
    assert sorted(results) == sorted(expected)
    for name in CASES:
        assert results[name] == expected[name], name
