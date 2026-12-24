# KB-029 全量回归偶发“父任务已结束”

关键词: 父任务已结束, 启动宽限期, 30 秒, runner.pid, lost, 测试夹具, test_required_optional_and_retry
症状: 全量回归时 test_required_optional_and_retry 偶发失败，报“父任务已结束”，单独重跑通过
根因: 已确认
状态: 已修复

## 现象

测试用 `_record` 造一个主控记录作为父任务，然后连续派发 4 个子任务并等待结束。机器负载高时偶发失败，错误为 `InvalidRequest: 父任务已结束`。

## 根因

`tasks/repository.compute_status` 对没有 `result.json` 的任务：有 `runner.pid` 时按进程是否存活判断；还没有 PID 时只在目录修改后 30 秒内算运行中（Runner 启动的宽限期），之后判为 lost。测试里的父任务只是记录，没有 Runner 和 PID，状态完全靠这 30 秒窗口。全量回归负载高时，4 次派发加等待超过 30 秒，父任务变为 lost，派发锁内的父任务检查随即拒绝。生产中的主控都有 Runner 写入的 PID，不受影响。

复现：在副本中把宽限期临时改为 3 秒运行全量测试，只有 `test_required_optional_and_retry` 与 `test_child_repeated_failure_stops_only_its_own_retries` 失败，二者都用无 PID 的父任务并做多次派发。

## 处理

测试改用 `_live_lead` 夹具：父任务的 `runner.pid` 指向测试进程本身，生命周期明确，与测试运行快慢无关。生产的 30 秒宽限期和失联判断不变。

## 验证命令

```sh
for i in $(seq 20); do env -u AGENT_HUB_PARENT_TASK .venv/bin/python -m pytest -q tests/test_hub.py::test_required_optional_and_retry | tail -1; done
env -u AGENT_HUB_PARENT_TASK .venv/bin/python -m pytest -q tests/test_hub.py -k parent_after_startup_grace
```

## 回归证据

`test_parent_after_startup_grace`：把父任务目录时间调到 31 秒前，无 PID 时判为 lost 并拒绝派发，有存活 PID 时仍可派发。宽限期改为 3 秒的探测运行中，修复后的两个用例通过。连续 20 次运行通过。

## 未解决风险

其他用 Mock 替换 Runner 启动的用例（如 `_hold_runner`）仍依赖 30 秒宽限期维持运行中状态，但它们都在几秒内结束，3 秒探测下未失败。
