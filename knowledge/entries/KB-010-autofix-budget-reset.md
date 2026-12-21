# KB-010 手动续跑后自动返工预算被重置

关键词: max_autofix, 自动返工, fix_round, source=autofix, 预算, 续跑, 重置
症状: 审查不通过、自动返工用完后，手动「继续这个任务」续跑，之后又按完整轮数重新自动返工
根因: 已确认
状态: 已改为整链统计，已通过回归验收

## 现象

验收时发现：自动返工达到 `max_autofix` 后手动续跑，续跑后的审查不通过又会触发新的自动返工，次数从头计算。

## 根因

已确认：原实现用 `meta.json` 的 `fix_round` 判断是否超限。`fix_round` 只记录当前这一轮返工链的序号，手动续跑开启新的一轮时从 0 重新计数，所以预算被重置。可对照 `agent_hub/hub.py` 的 `continue_task` 和 `_autofix_dispatched`。

## 处理

改为在派发锁内统计整条主任务链中 `source=autofix` 的执行次数，与 `budget` 快照中的 `max_autofix` 比较（规则见 [docs/budgets.md](../../docs/budgets.md)）。手动续跑、接管不再重置计数。

## 验证命令

```sh
env -u AGENT_HUB_PARENT_TASK PYTHONPATH=. .venv/bin/python -m pytest -q tests/test_budgets.py
```

## 回归证据

- 2026-12-21 合并验收通过。`tests/test_budgets.py::test_autofix_counted_across_chain` 验证手动续跑后已用次数仍为 1，`tests/test_budgets.py::test_continue_blocked_by_duration_and_autofix` 验证超限续跑被拒绝。

## 未解决风险

- 旧记录如果缺少 `source` 字段，不会计入整链次数。
