# KB-009 在 Hub 任务内跑测试，用例报“任务不存在”

关键词: AGENT_HUB_PARENT_TASK, 任务不存在, pytest, 测试环境, 环境变量泄漏
症状: 由 Hub 派发的 agent 运行项目测试，派发类用例报 HubError “任务不存在: <父任务 ID>”
根因: 已确认
状态: 有绕过方法，程序未改

## 现象

2026-12-21 在 Hub 派发的任务里运行 `test_protected_dirs_rejected_as_workdir`，期望“受保护目录”报错，实际报“任务不存在”，ID 为外层任务。

## 根因

已确认：Hub 给子进程注入 `AGENT_HUB_PARENT_TASK`（`agent_hub/hub.py` 的 `PARENT_ENV`）。测试进程继承后，`hub.delegate` 把测试中的派发当成外层任务的子任务，到测试的临时任务目录里查找父任务失败。

## 处理

运行测试时清除该变量：

```sh
env -u AGENT_HUB_PARENT_TASK PYTHONPATH=. .venv/bin/python -m pytest -q tests/test_hub.py::test_protected_dirs_rejected_as_workdir
```

## 验证命令

```sh
env | rg -o "^AGENT_HUB_PARENT_TASK"   # 有输出说明处于 Hub 任务内
```

## 回归证据

2026-12-21 本地：不清除时 `test_protected_dirs_rejected_as_workdir`、`test_protection_configurable` 失败，清除后通过。

## 未解决风险

- 测试夹具未清除该变量，Hub 派发的 agent 自测时容易误判为回归。已沙箱化的环境还会叠加 KB-003。
