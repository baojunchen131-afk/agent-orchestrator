# KB-007 Runner 丢失 / 主控失联

关键词: lost, runner, 失联, 接管, takeover, 继续这个任务, 进程组, runner-groups
症状: 任务状态显示 lost，主控已停止推进，子任务或人工答复悬空
根因: 已确认
状态: 可手动接管；真实模型接管待实测

## 现象

Runner 进程异常退出后，任务显示 `lost`。BUGS 记录过另一来源：裁判输出 `issues=1` 时 Runner 抛 TypeError，未写 result.json，Hub 返回 `lost`（REVIEW_ROUND_2.md B13，已修复）。

## 根因

已确认：Runner 进程退出而未写 result.json 时，Hub 无法得到终态。具体退出原因因场景而异，需看任务目录日志。

## 处理

- 在执行详情点「继续这个任务」。有未确认的人工问题时，先答复，再在待办点「重新投递」。
- Hub 接管前复核原会话、主控归属、运行中的任务和进程组，拒绝重复接管（`agent_hub/takeover.py`）。
- 以下情况会拒绝接管：旧进程仍存活、有运行中子任务或审查、已请求取消、缺少 `runner-groups.json`。旧版缺少进程组记录的任务不能直接接管。
- 取消、超时、执行丢失时不自动恢复人工答复，需显式重试。

## 验证命令

```sh
env -u AGENT_HUB_PARENT_TASK PYTHONPATH=. .venv/bin/python -m pytest -q tests/test_takeover.py tests/test_runner_crash.py
```

## 回归证据

- `tests/test_takeover.py`：一次接管、拒绝不安全接管、lost 后工作区仍占用、答复需显式重试、Codex 会话一致性、损坏结果不能绕过进程组检查、派发锁内复核。
- `tests/test_runner_crash.py::test_crashed_runner_requires_writer_exit_before_kiro_takeover`：真实 Runner 加模拟 Kiro，旧进程存活时拒绝，退出后续接成功，再次接管被拒。
- `tests/test_hub.py::test_invalid_review_not_lost_or_accepted`（B13）。
- 2026-12-21 本地运行通过。

## 未解决风险

- plan1.md：真实模型的 Runner 异常退出接管仍待实测。
- 旧版无进程组记录的任务只能人工处理。
