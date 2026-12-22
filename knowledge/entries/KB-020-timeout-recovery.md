# KB-020 主控超时后没有重试

旧版只对网络中断续接。一次 CCE 配置重构中，子任务被取消后主控接手，执行达到 1800 秒上限，整轮以 timeout 结束，既无续接记录也未完成验收。更新后仍保留旧任务原始状态，避免自动重放历史操作。

## 如何核对

1. 在主任务时间线查找“超时后第几次恢复”。同一 Runner 恢复仍使用原 task_id。任务目录的 resumes.json 中 kind 为 timeout 的条目记录恢复时间和本轮截止时间。网络中断另计。切换 Worker 会产生带 retry_of 的新编号。
2. 核对 result.json 的 status、retry_pause 和 integration，再看终审结果。恢复本身不代表验收通过。前几轮输出在 stdout.timeout-N.log 和 stderr.timeout-N.log，当前轮保留 stdout.log、stderr.log。
3. 若会话不唯一、存在待答复决策、旧进程组未释放或整链预算不足，先核对任务、进程、工作目录差异和外部操作状态。不要删除进程组记录或覆盖工作目录。手动续接前确认哪些操作已经完成。
4. 自动选人时，执行程序本身没有启动权限，主控通过 wait_task 或调度器等待时可以换一个可用执行者。手动指定、审批拒绝、运行中工具报错或系统限制都不会触发此路径。嵌套运行出现 sandbox_apply 时见 [KB-003](KB-003-nested-sandbox.md)。

## 验证

使用临时目录和模拟 CLI 执行 `env -u AGENT_HUB_PARENT_TASK .venv/bin/python -m pytest -q tests/test_timeout_recovery.py tests/test_patrol.py`。测试进程需要能够启动系统隔离环境。
