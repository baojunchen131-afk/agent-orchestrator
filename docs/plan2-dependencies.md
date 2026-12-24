# Plan2 D3 · 依赖检查

[tests/test_import_rules.py](../tests/test_import_rules.py) 用 AST 扫描 `agent_hub` 包，覆盖相对导入和函数内导入，随全量 pytest 执行。仓库目前没有 CI 配置，Plan2 每批的强制验收命令包含全量 pytest，规则在这里生效；接入 CI 时运行同一命令即可。允许列表以 D3 时的状态为起点，只能收紧：迁走一个反向依赖后，把它从列表中删除。

| 规则 | 允许范围 | 现状 |
|---|---|---|
| 直接导入 hub 的生产模块不得新增 | `HUB_IMPORTERS` 列表 | A0 [依赖快照](plan2-baseline.json) 有 20 个；A0 之后 patrol、runner_guard、timeline 已迁走，Plan1 末期新增的 worker_fallback 仍在，D3 时 18 个；D4 去掉 codex_recovery、dependencies、main_detail、main_tasks、plan 的依赖后为 13 个（入口 runner、server、web 和 10 个业务模块） |
| 导入 runner、server、web 的模块不得新增 | `ENTRY_IMPORTERS` | 只有 hub 导入 runner |
| 分层包不导入入口 | agents、tasks、orchestration、execution、infrastructure、errors | 无例外 |
| 导入时不得成环 | 模块顶层导入的图（含顶层 try、if、with 块） | 无环 |
| 计入延迟导入的环只能缩小 | `LAZY_CYCLE_MEMBERS` | 49 个模块，新模块加入即报错，来自入口与业务模块的互相引用，以及 config 加载时经 Codex 适配器导入 agents |
| 只有任务仓库写任务核心记录 | `tasks/repository.py` | 其他文件中对 `meta.json`、`result.json` 的 `write_text`、`write_bytes`、写模式的 `open`、`atomic_write`，以及 `shutil`、`os` 的复制、移动、改名都会报错，包括先把路径存进变量再写入。按名字近似追踪，跨函数传参或动态拼接的文件名不在覆盖内 |

检查器自身也有用例：小图上能找出环，样例代码中的直接写入能被发现。

后续收紧方向：业务模块对 hub 的延迟导入多为读取任务状态和派发，改为依赖 tasks 与 orchestration 后可从 `HUB_IMPORTERS` 删除；config 对 Codex 默认命令的导入改为延迟后，延迟导入环会明显缩小。
