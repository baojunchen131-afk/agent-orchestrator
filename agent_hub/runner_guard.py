"""兼容入口：实现已迁到 agent_hub/execution/runner_guard.py（Plan2 D4）。旧模块名与新模块是同一个对象，旧的导入路径和测试替换点不变。"""
import sys

from .execution import runner_guard as _module

sys.modules[__name__] = _module
