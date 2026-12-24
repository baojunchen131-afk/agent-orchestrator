# KB-028 更新 Hub 代码后 Kiro 主控调用不到 agent-hub MCP 工具

关键词: MCP, agent-hub, uv run, 沙箱, schedule_tasks, 工具不可用, pyproject
症状: Kiro 主控反复说“无法直接调用 MCP 工具”，尝试用 shell 或 socket 访问 agent-hub，任务不派发子任务
根因: 已确认
状态: 已规避

## 现象

Plan2 D4 修改 pyproject.toml 后的第一次真实验收，Kiro 主控始终拿不到 agent-hub 的工具，只能在目标目录里用 shell 摸索。

## 根因

Kiro 的 MCP 配置用 `uv run --directory <Hub 仓库> python -m agent_hub.server` 启动 Hub。项目元数据变化后，`uv run` 首次运行会重新安装项目到 `<Hub 仓库>/.venv`。主控运行在 macOS 沙箱里，Hub 仓库是受保护目录，写入被拒绝，MCP server 启动失败，Kiro 不报错，只是没有这些工具。在沙箱外运行一次同样的命令后，项目已同步，后续启动不再写 .venv，问题消失。

## 处理

更新 Hub 代码（尤其是 pyproject.toml 或依赖）后，先在 Hub 仓库执行一次 `uv sync`，再派发 Kiro 主控。也可以在 Kiro 的 MCP 配置参数里加 `--no-sync`，让 `uv run` 不尝试同步。

## 验证命令

```sh
uv sync
.venv/bin/python -c "import agent_hub.server"
```

## 回归证据

Plan2 最终交付真实验收：同步后重跑，主控正常调用 schedule_tasks 与 decision_exchange。

## 未解决风险

用户的 `.kiro` 配置未改为 `--no-sync`，需要用户决定。
