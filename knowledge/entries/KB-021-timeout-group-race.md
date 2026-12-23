# KB-021 超时停止后立即判定原进程组仍在运行，自动恢复被暂停

关键词: 超时恢复, retry_pause, 仍在运行，不能接管, stop_group, 进程组
症状: Worker 超时后结果显示“已暂停自动恢复：原进程组 N 仍在运行，不能接管”，几秒后再查进程组已经不存在
根因: 已确认
状态: 已修复

## 现象

Kiro Worker 执行超过 timeout_s 后被停止，result.json 写入 `retry_pause`，原因是原进程组仍在运行。事后用 `pgrep -g <pgid>` 查不到任何进程。

## 根因

`runner.stop_group` 向进程组发 SIGTERM 后只等待直接子进程（组长）退出就返回。组内其他进程（Worker 拉起的 pytest、shell 等）还在处理 SIGTERM。随后 `timeout_recovery.check_stopped → runner_guard.ensure_released` 用信号 0 探测进程组，探到仍有成员，判定不能接管并暂停恢复。见 agent_hub/runner.py 的 stop_group 与 agent_hub/runner_guard.py 的 ensure_released。

## 处理

修复前的任务：等进程组完全退出后在任务详情页手动续跑或重投。已修复：`stop_group` 在组长退出后继续用信号 0 探测整个进程组，SIGTERM 宽限期内未全部退出再对组发 SIGKILL，确认组消失后才返回。

## 验证命令

```sh
env -u AGENT_HUB_PARENT_TASK .venv/bin/python -m pytest -q tests/test_runner_stop.py tests/test_runner_crash.py
```

## 回归证据

tests/test_runner_stop.py：组员延迟退出、组员忽略 SIGTERM、整组正常退出三种情形。修复前前两项失败。

## 未解决风险

组员忽略 SIGTERM 且在 SIGKILL 前派生新会话（setsid）的进程不在原进程组内，探测不到。
