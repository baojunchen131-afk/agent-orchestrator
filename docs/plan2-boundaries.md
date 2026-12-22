# Plan2 A0 · 改动派发与执行前先核对什么

生产代码基线为 `097ce72`。本批只增加文档、离线扫描脚本和契约测试。下列链接指向当前仓库，后续重构时可用 `git show 097ce72:agent_hub/hub.py` 查看迁移前实现。

## 从入口定位调用方

| 从哪里开始 | 经过哪些函数 | 需要保留的行为 |
|---|---|---|
| [HTTP](../agent_hub/web.py) 的 `POST /api/tasks` | `task_create → hub.delegate` | controller 与直接执行者的区别、参数校验、错误码和返回的任务编号 |
| [MCP](../agent_hub/server.py) 的 `delegate_task` | `_safe → hub.delegate` | 使用当前主控身份。查询、等待和取消还要经过 `_check_task`，外链请求只返回错误 |
| MCP 的 `schedule_tasks` | [scheduler.schedule → tick](../agent_hub/scheduler.py) → `hub.delegate` | 重放不得重复派发。用调度键认领已启动的子任务 |
| 双阶段派发 | `hub.delegate` 锁外递归派规划者，`runner._finish_planning → hub.start_supervisor → hub.delegate` | 规划者成功且计划有效才能派监工，保留冻结的验收项 |
| HTTP 的 `POST /api/tasks/{task_id}/continue` | `task_continue → hub.continue_task → hub.delegate` | 继承任务链、预算和历史验收。终审返工、决策恢复、需求投递也会调用 continue_task |
| [人工归还](../agent_hub/manual.py) | `manual.action → hub.delegate` | 校验预览凭证、分支、提交和文件变化。归还与普通续跑路径不同 |
| [独立审查](../agent_hub/hub.py#L1184) | `runner.run → hub.start_review → hub.delegate` | 审查结果先检查过期与归属。仅有可修问题且符合限制时，after_review 才会续接返工 |
| [后台执行](../agent_hub/runner.py#L717) | `hub.delegate → python -m agent_hub.runner <任务目录> → main → run` | Runner 是独立进程。main 在 finally 中刷新计划，异常且尚无结果时尝试撤销移交 |

## 派发与收尾的时序

1. [delegate 锁外](../agent_hub/hub.py#L365) 规范化角色、来源与选项，检查目录和模型，处理验收清单及规划模式。此处的预检不能代替锁内并发检查。
2. [进入派发锁](../agent_hub/hub.py#L561) 后检查并发名额、会话、预算、恢复范围、父任务、依赖和调度键。检查人工占用后按需创建工作树，再检查目标的接管状态与并发写入冲突。
3. 创建任务目录，准备 Agent 文件、命令和输入。写入 `meta.json` 后才登记移交、释放归还凭证并启动 Runner。密钥由环境传递。成功启动后解除 ExitStack 的回滚回调，退出锁后刷新计划。
4. [runner.run](../agent_hub/runner.py#L58) 先安装取消信号处理器，再通过临时文件替换发布 `runner.pid`。检查预先取消标记，启动进程组并分别写标准输出和错误日志，按截止时间等待。不同 CLI 的恢复与结果解析必须分别保留。
5. 主控核对验收证据和人工问题。[子任务收尾](../agent_hub/runner.py#L628) 先关闭新派发入口，再处理残留进程、必需子任务、未合入工作树以及历史待复核项。调度节点和集成检查也可阻断交付。
6. 需要续接的已确认需求可跳过旧轮次审查。正常送审路径先创建审查任务再写本轮结果。结果通过 `write_json` 替换发布后，才调用 `changes.deliver` 和 `intervention.drain`。查询和刷新不得替代这些投递动作。

## 锁与持久化边界

路径相对 Hub 数据目录。表中箭头表示已有的嵌套路径，各行是独立入口。

| 入口 | 实际锁顺序和保护范围 |
|---|---|
| [调度补位](../agent_hub/scheduler.py#L227) | 主控目录的 `.schedule.lock` → `tasks/.lock`。tick 持有前者时调用 delegate。等待下一轮补位不长期占用派发锁 |
| [在线决策](../agent_hub/live_decisions.py#L36) | `decisions/<main_id>.lock` → `tasks/.lock`。检查当前主控、关闭标记和确认回执 |
| [人工答复](../agent_hub/intervention.py#L240) | 在决策文件锁内校验版本和请求编号，保存答复及队列状态。需要启动时经 _launch、continue_task 进入派发锁 |
| [追加需求](../agent_hub/changes.py#L161) | `changes/<main_id>/changes.lock` → `tasks/.lock`。投递时复核目标，写回后继编号或失败原因 |
| [人工归还](../agent_hub/manual.py#L98) | 先在派发锁内检查接管记录，退出锁后再调用 delegate。派发锁内重新校验归还凭证，不能把两次获取改为递归持锁 |
| 主控关闭入口 | _finish_children 在 `tasks/.lock` 下写 `closing` 并登记需要核对的子任务，退出锁后才等待进程和检查 Git。避免倒序获取调度锁或决策锁 |
| [归档](../agent_hub/main_tasks.py#L363)与计划 | 归档在派发锁内原子更新 `main-archives.json`。主任务重建不持有此锁。计划读改写另用 [plan._locked](../agent_hub/plan.py#L62) 的目录锁 |

提取仓库时保留不同文件的写入方式。派发阶段的 `meta.json` 直接写入，Runner 结果与移交标记使用临时文件替换。不能假定所有文件具有相同的原子发布保证。

## 失败与回退演练

| 故障注入 | 预期现场 | 回归入口 |
|---|---|---|
| 创建工作树后基线生成失败 | 空工作树和对应分支回收。若已有改动，保留工作树并报告位置 | test_dispatch_rollback 的 baseline、dirty |
| Runner 启动失败 | 已发布的任务保留失败结果，未发布的空目录可清理。逆序恢复接管凭证、撤销移交并清理临时资源 | test_dispatch_rollback 的 launch，test_takeover_rules_rollback_and_shared_lock |
| Runner 已启动但 Worker 缺失或提前取消 | revert_handover 只撤销仍指向本轮的标记，旧主控重新拥有子任务，新主控访问被拒绝 | test_runner_start_failure_reverts_handover |

在仓库根目录运行以下命令。均使用临时数据和本地假 CLI，不调用模型。

```sh
env -u AGENT_HUB_PARENT_TASK .venv/bin/python -m pytest -q \
  tests/test_plan2_baseline.py tests/test_plan2_contracts.py \
  tests/test_hub.py::test_dispatch_rollback \
  tests/test_hub.py::test_takeover_rules_rollback_and_shared_lock \
  tests/test_hub.py::test_runner_start_failure_reverts_handover
```

A0 演练合计 22 项通过，含 6 项故障与回滚用例。后续每批在独立副本核对回退前后的入口、数据目录与未提交修改。撤销 A0 时仅需撤销对应的测试、文档和扫描脚本提交，生产数据无需转换。

## 可复现的依赖与契约基线

[静态快照](plan2-baseline.json) 按模块列出直接导入边、20 个 hub 引用方和超过 80 行的顶层函数。模块与文件一一对应时文件数为 46。包含函数内导入，排除动态加载、子进程和字符串指定的入口。静态导入环不代表启动必然失败。以下命令只读取生产源码，不加载 Hub 配置。

```sh
.venv/bin/python scripts/plan2_baseline.py | diff -u docs/plan2-baseline.json -
```

[契约样本](../tests/test_plan2_contracts.py) 在临时目录创建缺省身份字段的旧记录，覆盖缺失父记录、损坏文件、循环引用及读取前后字节与修改时间对照。HTTP 使用 TestClient，MCP 使用已注册的工具和 call_tool。二者对同一编号核对 Worker、状态及错误格式。此处验证进程内工具调用，安装包和标准输入输出传输留给 D4。

下一批 A1 先迁移读写和锁工具。保留锁路径、异常和临时文件替换时点，避免同时改动决策语义和调度算法。

### 已知兼容边界

本批的旧记录样本保留 `argv` 和 `timeout_s`，仅省略旧版没有的身份字段。另用缺失 `argv` 的不完整记录访问单次执行详情，已复现 [hub.detail](../agent_hub/hub.py#L1308) 抛出 KeyError。索引能够读取不代表详情一定可读。此项纳入 A2 异常读取用例，生产修复与存取迁移分开提交。
