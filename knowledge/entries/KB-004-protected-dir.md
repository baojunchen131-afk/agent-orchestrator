# KB-004 Hub 受保护目录拒绝自身派发

关键词: 受保护目录, protected_roots, HUB_ROOT, Kiro 运行目录, check_not_protected, 自身派发
症状: 想让 agent 修改 agent-hub 自己的代码，派发时报“位于受保护目录”或“包含受保护目录”
根因: 已确认（设计行为）
状态: 按设计

## 现象

以 agent-hub 仓库、其子目录、Kiro 运行目录或它们的上级为工作目录时，派发被拒绝。报错为以下之一：

- `工作目录 … 位于受保护目录 … 内，agent 不能修改它`
- `工作目录 … 包含受保护目录 …，worker 在里面可写`
- `不能把 Kiro 运行目录 … 作为工作目录`

## 根因

已确认，`agent_hub/hub.py` 的 `check_not_protected`。默认受保护目录为 agent-hub 自身（`HUB_ROOT`）和 Kiro 运行目录下的 `.kiro/`（`agent_hub/config.py`），目的是防止 agent 修改限制自己的代码和配置。受保护目录还写入 Kiro 权限配置和沙箱 deny 规则。

## 处理

- 推荐：在 agent-hub 的独立副本目录里改代码，让副本不在运行中 Hub 的受保护目录内。
- 或在配置页“受保护目录”增删，或设置 `AGENT_HUB_PROTECTED_ROOTS`（`:` 分隔）。清空后 agent 可改 Hub 自身，页面会二次确认。
- “允许把 Kiro 运行目录作为目标项目目录”只对 Kiro 主控放开运行目录和受保护目录的上级。dsh、WorkBuddy、Codex 始终不放开。

## 验证命令

```sh
env -u AGENT_HUB_PARENT_TASK PYTHONPATH=. .venv/bin/python -m pytest -q \
  tests/test_hub.py::test_protected_dirs_rejected_as_workdir \
  tests/test_hub.py::test_protection_configurable \
  tests/test_hub.py::test_task_agent_denies_protected_dirs
```

2026-12-21 本地执行：清除 `AGENT_HUB_PARENT_TASK` 后前两项通过，不清除时报“任务不存在”（见 KB-009）。第三项的权限配置断言通过，末尾实际运行 Kiro 时因已在沙箱内以 71 退出（见 KB-003）。

## 回归证据

- `test_protected_dirs_rejected_as_workdir`、`test_protection_configurable`、`test_task_agent_denies_protected_dirs`、`test_bool_and_protected_validation`。
- README.md「受保护目录」一节。

## 未解决风险

- README 说明 Kiro 的 shell 输出重定向能绕过权限配置中的禁止写入，需依赖系统沙箱兜底。沙箱关闭或无法嵌套（KB-003）时保护变弱。
