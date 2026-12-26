# KB-045 外部主控完成声明漏判启动中的子任务，收尾时把它取消

关键词: complete_main_task, runner.pid, 启动宽限期, closing, cancel_requested, compute_status
发现时间: 2026-12-26（Codex 独立复核）
严重程度: P1
症状: 子任务刚创建、Runner 尚未写入 runner.pid；外部主控调用 complete_main_task 被接受，收尾核对给子任务写入 cancel_requested，主任务进入 closing
根因: 已确认
状态: 已修复

## 根因

`tasks/external.finish` 判断子任务是否运行中时要求 runner.pid 存在且进程存活，没有复用 `repository.compute_status`（无 PID 时有 30 秒启动宽限期）；检查与写 closing 之间也没有派发锁，新子任务可能在窗口中派出。

## 处理

在派发共用的 `tasks/.lock` 内，用 `repository.compute_status` 检查全部子任务；有运行中（含启动宽限期内）的子任务时拒绝成功完成声明，不写 closing、不取消子任务；检查通过后在锁内写 closing，之后的派发被拒绝。失败声明仍会停止运行中的子任务。

## 验证命令

```sh
env -u AGENT_HUB_PARENT_TASK .venv/bin/python -m pytest -q tests/test_external_controller.py -k "starting_child or fail_declaration"
```

回归证据：`test_starting_child_without_pid_blocks_completion_without_side_effects` 在修复前失败；`test_fail_declaration_still_stops_running_children`。

## 剩余风险

无。
