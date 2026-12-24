"""兼容入口：实现已迁到 agent_hub/orchestration/dependencies.py（Plan2 D4）。旧模块名与新模块是同一个对象，旧的导入路径和测试替换点不变。"""
import sys

from .orchestration import dependencies as _module

sys.modules[__name__] = _module
