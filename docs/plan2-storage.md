# Plan2 A1 · 公共写入与跨进程锁

## 使用边界

- [storage.atomic_write](../agent_hub/infrastructure/storage.py) 接受字符串或字节，调用方仍负责目录创建、路径校验、序列化和业务校验。临时文件与目标在同一目录，每个写入者独占自己的临时文件。完整写入并关闭后才替换目标。
- [locking.exclusive_lock](../agent_hub/infrastructure/locking.py) 使用文件描述符上的独占 flock。调用方指定原锁文件和打开方式。退出上下文时释放锁。不要删除锁文件，否则另一个进程可能在不同的文件上加锁。
- 原子替换只保证单个文件的发布。多个写入者并发修改同一条业务记录时，仍需在同一把锁内完成读取、核对版本、修改与发布。多个文件之间没有原子提交保证。
- 同步选项在替换前刷新文件并执行 fsync，不保证父目录在掉电后已持久化。普通异常清理本次临时文件。进程被强制终止可能遗留临时文件，后续写入不复用、不批量清除其他写入者的文件。
- 直接写入的任务元数据、只追加的日志、目录恢复和旧计划归档仍按各自生命周期处理。读取记录及 PID 存活判断留给 A2。

## 兼容矩阵

| 调用点 | 写入权限和同步 | 保留的约束 |
|---|---|---|
| config._atomic_write 及其调用者 | 私有 0600 | 配置、密钥、令牌、调度和决策记录继续走原入口 |
| policy_api._atomic_write | 私有 0600，文件同步 | 原始字节保持不变，保留按策略类型的版本锁 |
| checkpoints._write_json | 私有 0600 | 预览锁拒绝跟随符号链接，恢复副本只在全新目录发布 |
| plan._atomic_write | 普通权限，文件同步 | 保留计划锁。创建计划目录时恢复任务目录原修改时间，避免影响失联判定 |
| runner.write_json、PID、移交标记、会话回填和网页规则 | 普通权限 | 按原先的 0666 和进程 umask 创建，保留 UTF-8、JSON 格式及发布时点 |

锁路径与获取顺序见 [A0 边界说明](plan2-boundaries.md)。共享的派发锁继续使用 tasks/.lock。调度、决策、预览、计划和策略各自使用原锁，不共用一把全局锁。Runner 只在登记关闭和读取子任务归属等原有临界区持锁。

## 验证与回退

从项目根目录执行以下专项用例。它们使用临时目录和本地子进程，不调用模型。

```sh
env -u AGENT_HUB_PARENT_TASK .venv/bin/python -m pytest -q \
  tests/test_infrastructure.py tests/test_policy_api.py tests/test_scheduler.py \
  tests/test_checkpoints.py tests/test_plan2_contracts.py
```

验证同名并发写入、异常时保留旧内容、其他进程的锁可见性、进程在替换前退出后的恢复，以及旧入口的文件权限和同步行为。全量回归命令见 [Plan2](../plan2.md)。

回退时先暂停新派发，等活跃写入者退出。将本批调用方与基础设施作为一个提交撤销，重启网页与 MCP 服务。原文件路径、锁文件和数据格式不需要迁移。重新执行 A0 契约测试、工作树回退测试及调度并发测试。
