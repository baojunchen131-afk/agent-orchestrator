"""兼容入口：Codex 适配已迁到 agents/codex.py（Plan2 C2）。"""
from .agents.codex import (APP, command, default_command, environment, lead_command, parse,  # noqa: F401
                           planner_command, review_command)
