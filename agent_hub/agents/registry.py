"""Agent 注册表与能力表（Plan2 C1）。能力数值与迁移前的实现一致，由 tests/test_agents.py 对照固定。"""
from __future__ import annotations

from .bailian import BailianAdapter
from .codex import CodexAdapter
from .kiro import KiroAdapter
from .dsh import DshAdapter
from .workbuddy import WorkBuddyAdapter
from .base import (Adapter, AgentError, AgentNotRegistered, AgentUnavailable, ModelNotSupported, ResumeNotSupported,
                   RoleNotSupported)

PLUGIN_ERRORS: list[str] = []  # 导入时加载失败的原因，由 check_workers 展示
RESERVED = ("auto", "random", "direct")  # 派发参数中的特殊取值，不能作为 Agent 名

ROLE_LABELS = {"lead": "主控", "worker": "执行者", "planner": "规划者", "reviewer": "裁判"}
_REGISTRY: dict[str, Adapter] = {}


def register(adapter: Adapter, *, replace: bool = False) -> Adapter:
    if not adapter.name:
        raise ValueError("适配器必须有名字")
    if adapter.name in RESERVED or adapter.name.endswith(("-lead", "-worker")) or adapter.name == "claude-bailian":
        raise ValueError(f"适配器名字 {adapter.name} 与派发参数的特殊取值冲突")
    if adapter.name in _REGISTRY and not replace:
        raise ValueError(f"适配器 {adapter.name} 已注册")
    _REGISTRY[adapter.name] = adapter
    return adapter


def load_plugins(spec: str | None = None) -> list[str]:
    """按 “模块:类名” 注册外部适配器，多个用逗号分隔。默认读环境变量 AGENT_HUB_AGENTS，
    Runner 等子进程继承同一变量，因此新 Worker 不需要修改派发与执行流程。"""
    import importlib
    import os
    loaded = []
    for item in [x.strip() for x in (os.environ.get("AGENT_HUB_AGENTS", "") if spec is None else spec).split(",")]:
        if not item:
            continue
        try:
            module, _, attr = item.partition(":")
            target = getattr(importlib.import_module(module), attr)
            adapter = target() if isinstance(target, type) else target
            if not isinstance(adapter, Adapter):
                raise TypeError("不是 Agent 适配器")
            if _REGISTRY.get(adapter.name) is not None and type(_REGISTRY[adapter.name]) is type(adapter):
                continue
            register(adapter)
        except Exception as exc:  # noqa: BLE001  插件的任何错误都要明确报告，不能让内置 Agent 不可用
            error = f"无法加载 Agent 适配器 {item}：{type(exc).__name__}: {exc}"
            if error not in PLUGIN_ERRORS:
                PLUGIN_ERRORS.append(error)
            raise AgentError(error) from exc
        loaded.append(adapter.name)
    return loaded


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


# 注册顺序与 workers.WORKERS 一致。能力来源：主控 web.task_create 的 controller 取值；规划者 stages.PLANNERS；
# 裁判 routing.reviewer；按任务指定模型 hub.resolve_model；续跑 query.detail 的 can_continue 与 timeout_recovery.command。
for _adapter in (KiroAdapter(), DshAdapter(), CodexAdapter(), WorkBuddyAdapter(), BailianAdapter()):
    register(_adapter)
try:
    load_plugins()
except AgentError:
    pass  # 原因记在 PLUGIN_ERRORS，check_workers 展示；内置 Agent 不受影响
