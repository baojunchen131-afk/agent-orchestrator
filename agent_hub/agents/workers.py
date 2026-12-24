"""Worker 命令与输出的兼容入口。各 Agent 的实现在 agents/ 包，新增 Worker 实现适配器并注册即可（见 docs/plan2-agents.md）。"""
from __future__ import annotations

from pathlib import Path
from typing import Literal

from ..agents.common import (REPORT_FOOTER, REVIEW_ALLOWED, REVIEW_TOOLS, VERDICT_RE, git_add_dirs as _git_add_dirs,  # noqa: F401
                            git_dirs_outside, parse_verdict)
from ..agents.workbuddy import result as _wb_result  # noqa: F401  兼容旧引用
from ..agents.dsh import event_text as dsh_event_text, read_events as _dsh_events, model_patch as dsh_model_patch  # noqa: F401
from ..agents.common import ANSI_RE, strip_ansi  # noqa: F401
from ..agents.kiro import (KIRO_AGENT, KIRO_TRANSIENT_RE, SESSION_TAG, kiro_continue_prompt, kiro_fix_prompt,  # noqa: F401
                          kiro_prompt, kiro_resume_argv, task_agent_name, write_task_agent)
from ..config import Settings

Worker = Literal["kiro", "dsh", "codex", "workbuddy", "claude"]
# claude 的主控和执行权限由 bailian.command 单独构建，审查使用只读命令。
WORKERS: tuple[str, ...] = ("kiro", "dsh", "codex", "workbuddy", "claude")
# MCP 派发的 Kiro 仅作执行者，不挂载主控工具。
SUB_WORKERS = WORKERS


def build_command(worker: str, prompt: str, settings: Settings, kiro_agent: str | None = None,
                  cwd: Path | None = None) -> tuple[list[str], str | None]:
    """返回 (argv, stdin 文本)。全部用 argv 列表执行，不经过 shell。"""
    if worker == "kiro":
        from ..agents import kiro
        return kiro.command(prompt, settings, kiro_agent)
    if worker == "claude":
        from ..agents import bailian
        return bailian.review_command(prompt, settings, cwd)
    full_prompt = prompt.rstrip() + REPORT_FOOTER
    if worker == "codex":
        from ..codex import command
        return command(settings, full_prompt)
    if worker == "dsh":
        from ..agents import dsh
        return dsh.command(prompt, settings, cwd)
    if worker == "workbuddy":
        from ..agents import workbuddy
        return workbuddy.command(prompt, settings, cwd)
    from ..agents import AgentNotRegistered, get  # 经 AGENT_HUB_AGENTS 注册的其他 Worker
    try:
        prepared = get(worker).prepare(prompt, settings, role="worker", cwd=cwd)
    except AgentNotRegistered:
        raise ValueError(f"未知 worker: {worker}，可选值: {', '.join(WORKERS)}") from None
    return prepared.argv, prepared.stdin


def parse_output(worker: str, stdout: str) -> dict:
    """把 worker 的原始输出整理成 {text, extra}。"""
    if worker == "codex":
        from ..agents import codex
        return codex.parse_result(stdout)
    if worker == "dsh":
        from ..agents import dsh
        return dsh.parse(stdout)
    if worker == "kiro":
        from ..agents import kiro
        return kiro.parse(stdout)
    if worker == "claude":
        from ..agents import bailian
        return bailian.parse(stdout)
    if worker == "workbuddy":
        from ..agents import workbuddy
        return workbuddy.parse(stdout)
    from ..agents import AgentNotRegistered, get
    try:
        parsed = get(worker).parse_result(stdout)
    except AgentNotRegistered:
        return {"text": stdout, "extra": {}}
    return {"text": parsed.text, "extra": parsed.extra}
