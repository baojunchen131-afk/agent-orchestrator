"""Agent 注册表与能力表（Plan2 C1）。能力数值与迁移前的实现一致，由 tests/test_agents.py 对照固定。"""
from __future__ import annotations

from .base import (Adapter, AgentNotRegistered, AgentUnavailable, Capabilities, LegacyAdapter, ModelNotSupported,
                   Prepared, ResumeNotSupported, RoleNotSupported)

ROLE_LABELS = {"lead": "主控", "worker": "执行者", "planner": "规划者", "reviewer": "裁判"}
_REGISTRY: dict[str, Adapter] = {}


def register(adapter: Adapter, *, replace: bool = False) -> Adapter:
    if not adapter.name:
        raise ValueError("适配器必须有名字")
    if adapter.name in _REGISTRY and not replace:
        raise ValueError(f"适配器 {adapter.name} 已注册")
    _REGISTRY[adapter.name] = adapter
    return adapter


def unregister(name: str) -> None:
    _REGISTRY.pop(name, None)


def names() -> tuple[str, ...]:
    return tuple(_REGISTRY)


def get(name: str) -> Adapter:
    try:
        return _REGISTRY[name]
    except KeyError:
        raise AgentNotRegistered(f"未注册的 Agent: {name}，可选值: {', '.join(_REGISTRY)}") from None


def require(name: str, role: str, settings=None, *, model: str | None = None, resume: bool = False) -> Adapter:
    """取出能承担该角色的适配器。不满足条件时抛出对应错误，不替换为其他 Agent 或模型。"""
    adapter = get(name)
    label = adapter.label or adapter.name
    if not adapter.capabilities.supports(role):
        raise RoleNotSupported(f"{label} 不支持作为{ROLE_LABELS[role]}")
    if (model or "").strip() and not adapter.capabilities.model_per_task:
        raise ModelNotSupported(f"{label} 的模型在配置页设置，不支持按任务指定")
    if resume and role not in adapter.capabilities.resume_roles:
        raise ResumeNotSupported(f"{label} 的{ROLE_LABELS[role]}不支持续跑原会话")
    if settings is not None:
        reason = adapter.available(settings)
        if reason:
            raise AgentUnavailable(reason)
    return adapter


def capability_table() -> dict[str, dict]:
    """供文档和网页展示的能力表。"""
    return {name: {"label": a.label, **vars(a.capabilities), "resume": a.capabilities.resume}
            for name, a in _REGISTRY.items()}


def _kiro_resume(argv, session_id, prompt):
    """去掉旧的 --resume-id 后插入新的，替换末尾的提示词（与 timeout_recovery.command 一致）。"""
    from ..workers import kiro_resume_argv
    argv = list(argv)
    if "--resume-id" in argv:
        i = argv.index("--resume-id")
        del argv[i:i + 2]
    return Prepared(argv=kiro_resume_argv(argv, session_id, prompt))


def _codex_resume(argv, session_id, prompt):
    from ..codex_recovery import resume_argv
    return Prepared(argv=resume_argv(argv, session_id), stdin=prompt)


def _claude_resume(argv, session_id, prompt):
    return Prepared(argv=list(argv) if "--resume" in argv else [*argv, "--resume", session_id], stdin=prompt)


# 注册顺序与 workers.WORKERS 一致。能力来源：主控 web.task_create 的 controller 取值；规划者 stages.PLANNERS；裁判 routing.reviewer；
# 按任务指定模型 hub.resolve_model；续跑 query.detail 的 can_continue 与 timeout_recovery.command。
_BUILTIN = {a.name: a for a in (
    LegacyAdapter(name="kiro", label="Kiro", command_field="kiro_cmd", resume_argv=_kiro_resume,
                  legacy_roles=("lead", "worker"),
                  capabilities=Capabilities(lead=True, worker=True, resume_roles=("lead",))),  # 会话经 --list-sessions 查找
    LegacyAdapter(name="dsh", label="DSH", command_field="dsh_cmd",
                  capabilities=Capabilities(worker=True, model_per_task=True, session_ids=True, reports_usage=True)),
    LegacyAdapter(name="workbuddy", label="WorkBuddy", command_field="wb_cmd",
                  capabilities=Capabilities(worker=True, model_per_task=True, session_ids=True, reports_usage=True)),
    LegacyAdapter(name="codex", label="Codex", command_field="codex_cmd", resume_argv=_codex_resume,
                  legacy_roles=("worker",),  # 主控、规划、只读审查命令分别由 codex、stages、launch 生成
                  capabilities=Capabilities(lead=True, worker=True, planner=True, reviewer=True, resume_roles=("lead", "worker"),
                                            model_per_task=True, session_ids=True, reports_usage=True)),
    LegacyAdapter(name="claude", label="claude-bailian", command_field="claude_cmd", resume_argv=_claude_resume,
                  legacy_roles=("reviewer",),  # workers.build_command 只生成百炼的只读审查命令
                  capabilities=Capabilities(lead=True, worker=True, planner=True, reviewer=True, resume_roles=("lead", "worker"),
                                            model_per_task=True, session_ids=True, reports_usage=True)),
)}
for _name in ("kiro", "dsh", "codex", "workbuddy", "claude"):
    register(_BUILTIN[_name])
