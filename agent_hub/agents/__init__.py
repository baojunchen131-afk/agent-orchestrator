"""Agent 适配器：接口、能力与注册表（Plan2 第三阶段）。"""
from .base import (Adapter, AgentError, AgentNotRegistered, AgentUnavailable, Capabilities, ModelNotSupported,  # noqa: F401
                   Parsed, Prepared, ResumeNotSupported, RoleNotSupported)
from .registry import capability_table, get, load_plugins, names, register, require, unregister  # noqa: F401
