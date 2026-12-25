# KB-039 临时开发、审查、验收副本散落在正式 workspace，清理只能靠前缀通配

关键词: hub-*, 工作区, agentpilot_root, 归档, 恢复, workspaces.json, create_workspace
发现时间: 2026-12-25
严重程度: P1
症状: 正式 workspace 下积累了 41 个 hub-* 等副本，清理时无法判断来源、是否有未合入成果；只能按前缀批量处理，风险高
根因: 已确认
状态: 已修复（新副本）；历史 38 个目录已由 Codex 迁移到 archive/legacy-hub-20261225-170949，只读兼容

## 根因

Hub 没有统一的工作副本创建与登记入口，主控和人工都在 allowed_roots（正式 workspace）下自建克隆；没有登记来源、主任务、用途，也没有归档与恢复流程。

## 处理

- 配置项 `agentpilot_root`（B1）：与允许的工作目录、只读、受保护目录不能重叠，不能是 / 或主目录；未配置时行为不变。其下 development / review / acceptance / temp 可作派发目标（Kiro 只放开目标自身），archive 只读。
- `workspace/registry.py`（B2–B4）：统一创建（独立 clone 或空目录，名称唯一）并登记到 `<home>/workspaces.json`；只读盘点（占用、Git 修改、本地独有提交、关联工作树、运行中 / 待人工）；归档打包 + 清单 + SHA-256，临时目录试恢复；删除原目录单独确认且再次核对未变化；从归档恢复；保留标记。不按名称或通配符删除。
- MCP 工具 `create_workspace`、网页“工作区”页和 `/api/workspaces`；历史归档批次只读展示。
- 百炼审查补充：kiro_write_scope=allowed 时管理目录中的目标自身加入可写范围（沙箱、Kiro 权限、预检一致）。

## 验证命令

```sh
env -u AGENT_HUB_PARENT_TASK .venv/bin/python -m pytest -q tests/test_workspace_registry.py tests/test_managed_workspace.py
.venv/bin/python scripts/plan3_workspace_check.py --legacy ~/baojun/agentpilot
```

## 剩余风险

需要用户在配置页设置“千机工作根目录”后才启用；默认不自动删除任何目录。归档使用 tar.gz，超大目录归档耗时较长。
