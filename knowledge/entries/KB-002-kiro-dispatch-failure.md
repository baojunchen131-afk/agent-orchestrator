# KB-002 Kiro CLI dispatch failure (io error) 传输中断

关键词: dispatch failure, io error, error sending request, having trouble responding, 网络中断, 续跑, resume
症状: Kiro 主控中途退出，stderr 出现 dispatch failure 或 error sending request
根因: 已确认
状态: 已处理（自动续接原会话，有次数上限）

## 现象

Kiro CLI 与服务端通信中断后非零退出，stderr 含 `dispatch failure`、`error sending request` 等。

## 根因

已确认为网络或服务端传输错误，非任务逻辑错误。`agent_hub/workers.py` 的 `KIRO_TRANSIENT_RE` 把以下文本视为可续跑：dispatch failure、error sending request、having trouble responding、connection reset/refused/closed、ServiceUnavailable、InternalServerException、ThrottlingException、too many requests。

## 处理

- Runner 自动用 `--resume-id` 续接原会话，记录到任务目录 `resumes.json`。
- 上限见 `agent_hub/runner.py`：`MAX_RESUMES = 2`，距超时不足 `MIN_RESUME_LEFT_S = 60` 秒不再续跑。每次等待 `AGENT_HUB_RESUME_DELAY_S`（默认 10 秒）乘以次数。
- 超过上限后在执行详情点「继续这个任务」手动续跑（见 KB-007）。
- 网络中断导致保留的子任务，由续跑主控按移交记录接管（REVIEW_ROUND_2.md B14）。

### Kiro 主控与 Worker 的区别

- Kiro 作为主控：按上面规则自动续跑原会话。
- Kiro 作为 Worker：传输失败后该执行记为失败，Hub 不重放这次操作，由主控决定是否重派。
- 自动模式下，带网络故障证据的失败会让同一项目后续的自动派发暂避该 Worker 约 3 分钟（见 [docs/failover.md](../../docs/failover.md)）。固定或随机选择的执行者不避让。

## 验证命令

```sh
PYTHONPATH=. .venv/bin/python -c "from agent_hub.workers import KIRO_TRANSIENT_RE as R; print(bool(R.search('Kiro CLI dispatch failure (io error)')), bool(R.search('io error')))"
env -u AGENT_HUB_PARENT_TASK PYTHONPATH=. .venv/bin/python -m pytest -q tests/test_hub.py::test_kiro_network_error_auto_resumes
```

2026-12-21 本地执行第一条输出 `True False`。

## 回归证据

- `tests/test_hub.py::test_kiro_network_error_auto_resumes`：模拟 Kiro（`tests/fake_kiro.py` 的 FLAKY 分支）先报 dispatch failure，断言续跑一次后成功、沿用原会话。
- `tests/test_hub.py::test_resumed_lead_takes_over_children`：续跑主控接管子任务（B14）。

## 未解决风险

- 只有 `io error` 而没有 `dispatch failure` 等词时不匹配，不会自动续跑。
- 在已启用沙箱的环境里，该用例会因 KB-003 失败（exit 71），不能据此判断续跑逻辑回归。
- 该用例使用模拟 CLI，未在真实断网下验证。
