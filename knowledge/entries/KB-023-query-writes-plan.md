# KB-023 查看任务详情会改写计划文件

关键词: plan.view, PLAN.md, plan.json, 只读, 详情, pending_refresh, damaged, 计划修复
症状: 只是打开任务详情页，任务目录下 plan/ 的文件修改时间变化、修订号增加，损坏的计划文件被改名备份
根因: 已确认
状态: 已修复

## 现象

网页或 MCP 查询主控详情后，`tasks/<链>/plan/plan.json`、`PLAN.md` 被重写，损坏的文件被改名为 `*.corrupt-*`，巡检文件也会被重建。查询与写入混在一起，回退和排障时无法判断文件是谁改的。

## 根因

`plan.view` 直接调用 `plan.update`，在锁内重新生成并落盘；`patrol.view` 在锁内调用 `_load`，遇到损坏文件时备份并保存。见 A3 实施记录的已知偏差和 `tests/test_task_query_contracts.py` 的快照对照。

## 处理

查询只读。详情返回的计划带 `pending_refresh` 表示有尚未保存的更新，带 `damaged` 表示文件损坏或未同步。需要落盘时在详情页点“保存最新计划”或“修复计划文件”，或调用 `POST /api/tasks/<任务编号>/plan/refresh`。派发结束、Runner 收尾和巡检仍会自动刷新。

## 验证命令

```sh
env -u AGENT_HUB_PARENT_TASK .venv/bin/python -m pytest -q tests/test_task_query_contracts.py tests/test_patrol.py
```

## 回归证据

tests/test_task_query_contracts.py::test_queries_never_touch_task_directories 的五种状态；恢复旧实现时 7 项用例失败。

## 未解决风险

只读视图不取锁。另一进程连续两次在读取过程中写入新修订时，视图可能短暂标出 damaged，下一次刷新页面即恢复。
