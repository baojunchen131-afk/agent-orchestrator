"""Agent 适配器接口（Plan2 C1）。

每个 CLI 一个适配器，声明能力并负责命令、输入、输出解析和会话恢复。派发与执行流程通过注册表
取适配器，遇到未注册、命令不可用、不支持的角色、不支持按任务指定模型或不支持续跑时给出明确错误，
不做静默替换。C2 已把五个 Agent 的实现迁入各自模块，C3 去掉核心流程里按名字判断的分支。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from ..errors import HubError

ROLES = ("lead", "worker", "planner", "reviewer")


class AgentError(HubError):
    """适配器相关错误的基类，保留 HubError 的 HTTP 与 MCP 映射。"""
    kind = "agent"


class AgentNotRegistered(AgentError):
    pass


class AgentUnavailable(AgentError):
    kind = "agent_unavailable"


class RoleNotSupported(AgentError):
    pass


class ModelNotSupported(AgentError):
    kind = "model"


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
    model_field: str = ""  # Settings 中的模型字段，按任务指定模型时替换它
    prepare_roles: tuple[str, ...] = ()  # prepare 已覆盖的角色
    parse_on_finish = True  # 收尾时解析输出，记录会话、用量并调用 failure
    live_tail_chars = 1500  # 详情页运行中尾部日志的字符数
    event_stream = False  # stdout 是逐行 JSON 事件，增量日志按事件转换为文本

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

    def failure(self, parsed: dict, result: dict, meta: dict, task_dir: Path) -> None:
        """退出码为零但 CLI 报告失败时，就地把 result 改为失败并写明原因。默认不改。"""

    def live_text(self, tail: str) -> str:
        """运行中尾部日志的展示文本。"""
        return tail

    def event_text(self, event: dict) -> str:
        """event_stream 为真时，把一条事件转成展示文本。"""
        return ""

    def environment(self, base: dict[str, str], task_dir: Path, settings) -> dict[str, str]:
        """Runner 启动该 Agent 时使用的环境；base 已去掉密钥并合并配置中的额外变量。"""
        return base

    def resume(self, argv: list[str], session_id: str, prompt: str) -> Prepared:
        """在原会话续跑：返回新命令和标准输入。多次调用不会重复追加续跑参数。"""
        raise ResumeNotSupported(f"{self.label or self.name} 不支持续跑原会话")
