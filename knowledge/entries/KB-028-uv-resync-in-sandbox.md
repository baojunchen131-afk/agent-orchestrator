# KB-028 更新 Hub 代码后 Kiro 主控调用不到 agent-hub MCP 工具

关键词: MCP, agent-hub, uv run, 沙箱, schedule_tasks, 工具不可用, pyproject
症状: Kiro 主控反复说“无法直接调用 MCP 工具”，尝试用 shell 或 socket 访问 agent-hub，任务不派发子任务
根因: 已确认
状态: 已修复

## 现象

Plan2 D4 修改 pyproject.toml 后的第一次真实验收，Kiro 主控始终拿不到 agent-hub 的工具，只能在目标目录里用 shell 摸索。

## 根因

Kiro 的 MCP 配置用 `uv run --directory <Hub 仓库> python -m agent_hub.server` 启动 Hub。项目元数据变化后，`uv run` 首次运行会重新安装项目到 `<Hub 仓库>/.venv`。主控运行在 macOS 沙箱里，Hub 仓库是受保护目录，写入被拒绝，MCP server 启动失败，Kiro 不报错，只是没有这些工具。在沙箱外运行一次同样的命令后，项目已同步，后续启动不再写 .venv，问题消失。

## 处理

已修复：Kiro 的 MCP 配置（`.kiro/settings/mcp.json` 与 `.kiro/agents/orchestrator.json`，项目模板 `examples/kiro/` 同步）启动参数改为 `uv run --no-sync --directory <Hub 仓库> python -m agent_hub.server`，日常启动不再同步环境。依赖或 pyproject.toml 变化后，在沙箱外的终端里手动执行一次 `uv sync`（见 docs/architecture.md）。

## 验证命令

```sh
uv sync --locked
.venv/bin/python scripts/mcp_check.py            # 按 .kiro/settings/mcp.json 启动并做只读查询
.venv/bin/python scripts/mcp_check.py --sandbox  # 在主控同类沙箱中启动
```

## 回归证据

复现：在临时副本中改动 pyproject.toml 版本号后，用沙箱启动不带 `--no-sync` 的配置报 MCP Connection closed，带 `--no-sync` 的配置正常发现 10 个工具并完成只读查询。Plan2 最终交付真实验收在同步后通过。

## 未解决风险

`--no-sync` 下若依赖确实变化而未手动同步，MCP 会用旧环境启动或在导入时报错，需要按上面的说明执行 `uv sync`。
