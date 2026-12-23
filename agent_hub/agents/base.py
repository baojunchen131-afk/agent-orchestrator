"""Agent 适配器接口（Plan2 C1）。

每个 CLI 一个适配器，声明能力并负责命令、输入、输出解析和会话恢复。派发与执行流程只通过注册表
取适配器，遇到未注册、命令不可用、不支持的角色、不支持按任务指定模型或不支持续跑时给出明确错误，
不做静默替换。C1 先用适配器包装现有实现，C2 逐个迁移，C3 去掉核心流程里按名字判断的分支。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from ..errors import HubError

ROLES = ("lead", "worker", "planner", "reviewer")


class AgentError(HubError):
    """适配器相关错误的基类，保留 HubError 的 HTTP 与 MCP 映射。"""


class AgentNotRegistered(AgentError):
    pass


class AgentUnavailable(AgentError):
    pass


class RoleNotSupported(AgentError):
    pass


class ModelNotSupported(AgentError):
    pass


class ResumeNotSupported(AgentError):
    pass


@dataclass(frozen=True)
class Capabilities:
    """各角色与功能是否支持。数值来自现有实现，变更前先改契约测试。"""
    lead: bool = False
    worker: bool = True
    planner: bool = False
    reviewer: bool = False
    resume_roles: tuple[str, ...] = ()  # 哪些角色能在原会话续跑（主控续跑、断线续接）
    model_per_task: bool = False  # 能否按任务指定模型；不支持时必须报错，不能换成别的模型
    session_ids: bool = False     # 输出中能否解析出会话标识
    reports_usage: bool = False   # 输出中能否解析出用量

    @property
    def resume(self) -> bool:
        return bool(self.resume_roles)

    def supports(self, role: str) -> bool:
        if role not in ROLES:
            raise RoleNotSupported(f"未知角色: {role}，可选值: {', '.join(ROLES)}")
        return getattr(self, role)


@dataclass
class Prepared:
    """一次启动所需的命令、标准输入和需要清理的临时资源。"""
    argv: list[str]
    stdin: str | None = None
    env: dict[str, str] = field(default_factory=dict)
    cleanup: list[Path] = field(default_factory=list)


@dataclass
class Parsed:
    """统一的输出：正文与附加字段（会话、错误、用量、裁判结论等）。未知用量不写入，不能当作零。"""
    text: str
    extra: dict = field(default_factory=dict)

    @property
    def session_id(self) -> str:
        return str(self.extra.get("session_id") or self.extra.get("kiro_session_id") or "")

    @property
    def usage(self) -> dict | None:
        return self.extra.get("usage")


class Adapter:
    """适配器基类。子类设置 name、label、capabilities、command_field，并实现 prepare、parse_result。"""
    name: str = ""
    label: str = ""
    capabilities: Capabilities = Capabilities()
    command_field: str = ""  # Settings 中的命令字段，用于检查是否可用
    prepare_roles: tuple[str, ...] = ()  # prepare 已覆盖的角色

    def command(self, settings) -> list[str]:
        return list(getattr(settings, self.command_field, None) or [])

    def available(self, settings) -> str | None:
        """命令可用返回 None，否则返回原因。只检查可执行文件，不调用模型。"""
        from .. import routing
        cmd = self.command(settings)
        if not cmd:
            return f"{self.label or self.name} 未配置命令"
        if not routing.available(cmd):
            return f"{self.label or self.name} 命令不可用：{cmd[0]}"
        return None

    def check_role(self, role: str) -> None:
        """已迁移的适配器：不支持的角色抛 RoleNotSupported。"""
        if role not in self.prepare_roles:
            raise RoleNotSupported(f"{self.label or self.name} 不支持作为{role}")

    def prepare(self, prompt: str, settings, *, role: str = "worker", cwd: Path | None = None, **options) -> Prepared:
        """按角色生成启动命令。role 为 lead、worker、planner 或 reviewer，其余选项由各适配器约定。"""
        raise NotImplementedError

    def parse_result(self, stdout: str) -> Parsed:
        raise NotImplementedError

    def resume(self, argv: list[str], session_id: str, prompt: str) -> Prepared:
        """在原会话续跑：返回新命令和标准输入。多次调用不会重复追加续跑参数。"""
        raise ResumeNotSupported(f"{self.label or self.name} 不支持续跑原会话")


@dataclass
class LegacyAdapter(Adapter):
    """包装 workers.build_command / parse_output 的现有实现，行为与迁移前一致。"""
    name: str = ""
    label: str = ""
    capabilities: Capabilities = Capabilities()
    command_field: str = ""
    resume_argv: Callable[[list[str], str, str], Prepared] | None = None
    # C2 迁移前，包装的 workers.build_command 只覆盖这些角色；其他角色的命令仍由派发流程分别生成
    prepare_roles: tuple[str, ...] = ("worker",)

    def prepare(self, prompt, settings, *, role="worker", cwd=None, **options) -> Prepared:
        from ..workers import build_command
        if role not in self.prepare_roles:
            raise NotImplementedError(f"{self.label or self.name} 的{role}命令尚未迁入适配器（Plan2 C2）")
        argv, stdin = build_command(self.name, prompt, settings, cwd=cwd, **options)
        return Prepared(argv=argv, stdin=stdin)

    def parse_result(self, stdout) -> Parsed:
        from ..workers import parse_output
        parsed = parse_output(self.name, stdout)
        return Parsed(text=parsed["text"], extra=parsed["extra"])

    def resume(self, argv, session_id, prompt):
        if not self.capabilities.resume or self.resume_argv is None:
            return super().resume(argv, session_id, prompt)
        if not session_id:
            raise ResumeNotSupported(f"{self.label or self.name} 没有可续跑的会话标识")
        return self.resume_argv(argv, session_id, prompt)
