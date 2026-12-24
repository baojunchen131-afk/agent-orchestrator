"""Hub 错误类型与对外展示（Plan2 D2）。

所有对外错误都是 HubError：网页返回 400（策略冲突 409），MCP 返回 {"error": ...}，格式与之前一致。
子类只增加分类 kind 与可重试标识 retryable，便于定位：参数错误、并发名额、预算不足、工作区冲突、
模型不可用、审批与用户拒绝、Agent 不可用。describe 统一生成对外字段并脱敏。
"""
from __future__ import annotations

import os
import re


class HubError(Exception):
    """Hub 操作错误。"""
    kind = "error"
    retryable = False


class InvalidRequest(HubError):
    """参数不合法或不满足派发条件，修改请求后才能成功。"""
    kind = "invalid"


class CapacityExceeded(HubError):
    """并发名额已满，等已有任务结束后可以重试。"""
    kind = "capacity"
    retryable = True


class BudgetExceeded(HubError):
    """整链耗时、派发次数、自动返工次数或单 Worker 次数超出预算。"""
    kind = "budget"


class WorkspaceConflict(HubError):
    """工作区正被占用、仓库不干净或工作树无法创建，处理后可以重试。"""
    kind = "workspace"
    retryable = True


class ModelUnavailable(HubError):
    """指定的模型不可用或不允许按任务指定。"""
    kind = "model"


class LaunchFailed(HubError):
    """Runner 或移交登记启动失败，任务已记为失败，可以重试。"""
    kind = "launch"
    retryable = True


class ApprovalDenied(HubError):
    """需要审批确认，或用户已拒绝、要求追问，不能继续。"""
    kind = "approval"


_SECRET_MIN = 8  # 太短的值不替换，避免误伤正常文字


def _secrets() -> list[str]:
    from .config import SECRET_KEYS, read_env_file
    keys = [k for k in SECRET_KEYS if k.endswith("_KEY")]  # CODEBUDDY_INTERNET_ENVIRONMENT 等不是密钥
    try:
        values = dict(read_env_file())
    except Exception:  # noqa: BLE001  脱敏不能让错误处理本身失败
        values = {}
    values.update({k: os.environ[k] for k in keys if os.environ.get(k)})
    return sorted({v for k, v in values.items() if k in keys and len(v) >= _SECRET_MIN}, key=len, reverse=True)


_INLINE = re.compile(r"(?i)\b(api[_-]?key|token|secret|password|authorization)(\s*[:=]\s*(?:bearer\s+)?)([^\s,;\"'；，\u3000-\u9fff]{8,})")
_BEARER = re.compile(r"(?i)\b(bearer\s+)([A-Za-z0-9._~+/=-]{8,})")


def redact(text: str) -> str:
    """去掉已知密钥的值，以及形如 api_key=xxx、Authorization: Bearer xxx 的内联凭据。"""
    text = str(text)
    for value in _secrets():
        text = text.replace(value, "***")
    text = _INLINE.sub(lambda m: m.group(1) + m.group(2) + "***", text)
    return _BEARER.sub(lambda m: m.group(1) + "***", text)


def describe(exc: BaseException) -> dict:
    """对外的错误字段：error（已脱敏）、kind、retryable。"""
    return {"error": redact(str(exc)), "kind": getattr(exc, "kind", "error"),
            "retryable": bool(getattr(exc, "retryable", False))}
