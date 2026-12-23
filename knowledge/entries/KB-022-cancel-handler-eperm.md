# KB-022 取消任务时 Runner 意外退出，任务没有结果

关键词: cancel, 取消, PermissionError, Operation not permitted, killpg, 信号处理器, 任务没有结束
症状: 取消刚断线或刚退出的任务后，任务一直显示运行中，随后变为 lost，没有 result.json；test_codex_cancel_during_backoff 偶发超时
根因: 已确认
状态: 已修复

## 现象

取消请求到达时，Worker 进程恰好已经退出但尚未被 Runner 回收。任务目录有 `cancel_requested`，没有 `result.json`，Runner 进程已不存在。约十次里出现一次。

## 根因

Runner 的 SIGTERM 处理器调用 `stop_group` 向 Worker 进程组发信号。macOS 上，进程组只剩未回收的僵尸进程时 `killpg` 返回 EPERM。`stop_group` 只捕获 ProcessLookupError，PermissionError 从信号处理器抛出，打断主线程的 `proc.wait`，Runner 直接退出，没有写结果。临时把 Runner 的 stderr 写入文件后复现到这条异常栈。KB-021 修复之前（`1fc8fde`）同样能复现，与该修复无关。

## 处理

修复前的任务：在详情页重投。已修复：`stop_group` 把 EPERM 视为组内只剩待回收进程，继续等待组长回收后再探测；取消处理器内的 OSError 不再向外抛出，主流程按取消标记收尾。

## 验证命令

```sh
env -u AGENT_HUB_PARENT_TASK .venv/bin/python -m pytest -q tests/test_runner_stop.py
for i in $(seq 12); do env -u AGENT_HUB_PARENT_TASK .venv/bin/python -m pytest -q tests/test_hub.py::test_codex_cancel_during_backoff | tail -1; done
```

## 回归证据

tests/test_runner_stop.py::test_stop_group_tolerates_eperm，修复前失败。test_codex_cancel_during_backoff 修复前 7 次失败 1 次，修复后连续 12 次通过。

## 未解决风险

信号处理器内仍会调用 `proc.wait`，若主线程持有回收锁，处理器最长等待约 15 秒后返回，取消结果会相应延迟。
