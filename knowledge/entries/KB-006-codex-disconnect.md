# KB-006 Codex 主控断线

关键词: codex, 断线, 网络超时, request timed out, stream disconnected, Reconnecting, 续接, codex_recovery
症状: Codex 主控工作中途网络超时或断流，任务超时或失败
根因: 已确认
状态: 已处理（原任务内自动续接，有次数上限）

## 现象

plan1.md 记录：Codex 主控在工作完成后网络超时，需手动续接原会话；另一次真实任务在模拟完成信号丢失后自动续接，又遇到一次真实请求超时，共续接两次。超时时错误信息追加“Codex 报告请求超时，请检查网络连接”。

## 根因

已确认为网络中断。`agent_hub/codex_recovery.py` 只采信当前进程的 JSONL 事件，按以下文本判定可恢复：request timed out、connection reset/refused/closed/timed out、stream disconnected before completion、error sending request、network is unreachable、DNS 解析失败、unexpected status 502/503/504。400/401/403/429、quota、rate limit、认证、billing、context window 等判为不可恢复。

## 处理

- Runner 自动续接原会话，同一任务内不新建执行，次数上限与 KB-002 相同（`MAX_RESUMES = 2`）。
- 续接后会话 ID 不一致时失败并提示“原会话”，不串会话。
- 超过上限或不可恢复错误：检查网络和账户额度后手动「继续这个任务」。

## 验证命令

```sh
env -u AGENT_HUB_PARENT_TASK PYTHONPATH=. .venv/bin/python -m pytest -q \
  tests/test_hub.py::test_codex_lead_recovery \
  tests/test_hub.py::test_codex_cancel_during_backoff \
  tests/test_hub.py::test_codex_reconnect_requires_unambiguous_idle_session \
  tests/test_hub.py::test_codex_resume_reuses_existing_child
```

## 回归证据

- 上述用例使用 `tests/fake_codex.py` 模拟断线，覆盖续接次数、会话不一致、退避期间取消、复用已有子任务。2026-12-21 本地四项均通过。
- plan1.md「Codex 主控网络恢复」：真实模型任务三段日志会话 ID 相同，自动测试及百炼终审通过。

## 未解决风险

- plan1.md 记录最初“固定续接一次”的断言因额外真实超时失败，现改为逐次验证。真实网络下续接次数不可预期，可能用尽上限。
- 不可恢复错误的正则基于文本，服务端措辞变化可能导致误判。
