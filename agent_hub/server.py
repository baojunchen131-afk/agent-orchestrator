"""兼容入口：实现已迁到 agent_hub/api/server.py（Plan2 D4）。旧模块名与新模块是同一个对象，旧的导入路径和测试替换点不变。"""
import sys

from .api import server as _module

if __name__ == "__main__":
    _module.main()
else:
    sys.modules[__name__] = _module
