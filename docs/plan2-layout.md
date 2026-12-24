# Plan2 D4 · 目录与兼容入口

按 plan2.md 第 2 节迁移后的归属如下。模块原样移入目标包，只调整相对导入层级和基于 `__file__` 的路径（配置中的仓库根目录、网页静态目录）。原位置保留兼容入口：`agent_hub/<旧名>.py` 把旧模块名指向迁移后的同一个模块对象（`sys.modules` 别名），所以旧的 `from agent_hub import xxx`、`monkeypatch.setattr(xxx, ...)` 和 `python -m agent_hub.server`、`python -m agent_hub.web` 都不变。`workspace.py`、`decisions.py` 变成同名包的 `__init__.py`，没有同名文件与目录并存。

| 目录 | 内容 |
|---|---|
| `api/` | web、server、policy_api |
| `orchestration/` | dispatch、launch（Plan2 新增），routing、budgets、dependencies、stages、failover |
| `agents/` | 各 Agent 适配器与注册表（Plan2 新增），workers、models、codex_recovery |
| `execution/` | supervisor、finish（Plan2 新增），runner_guard、lifecycle、sandbox、patrol、timeout_recovery |
| `tasks/` | repository、ownership、query、states（Plan2 新增），main_tasks、main_detail、plan、progress、timeline |
| `decisions/` | 问题分级（原 decisions.py，现为包的 `__init__`），issues、intervention、live_decisions、recovery、manual、takeover、changes、preferences |
| `quality/` | acceptance、integration、review、delivery_report、feedback |
| `workspace/` | Git 工作树（原 workspace.py，现为包的 `__init__`），snapshot、checkpoints |
| `infrastructure/` | locking、storage（Plan2 新增），config |
| 顶层 | 入口 hub、runner，错误类型 errors，各旧模块名的兼容入口，以及暂未迁移的 scheduler、worker_fallback、saver、template_stats |

偏离第 2 节的地方：scheduler 与 worker_fallback 直接调用派发入口 `hub.delegate`，迁入 orchestration 会让分层包依赖入口，暂留顶层；saver、template_stats 等 Plan1 后期新增的模块不在第 2 节的表中，未迁移。

[scripts/plan2_install_check.py](../scripts/plan2_install_check.py) 构建 wheel，安装到临时虚拟环境后在源码目录之外运行：确认静态文件和排障知识库索引随包安装，`agent-hub-web` 能启动并返回首页、静态文件和任务接口，`agent-hub-mcp` 与 `python -m agent_hub.server` 都能列出工具，`python -m agent_hub.runner` 能执行任务并写出结果，复制到临时目录的 30 条旧任务记录都能读出详情和续跑判断，主任务列表可用。用户的数据目录只读不写。
