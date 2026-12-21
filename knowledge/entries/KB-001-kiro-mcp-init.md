# KB-001 Kiro MCP 初始化失败

关键词: mcp, 初始化失败, kiro, 重跑, live_rework
症状: Kiro 任务启动时 MCP 初始化失败，任务未进入正常执行
根因: 待查
状态: 未解决，重跑后通过

## 现象

plan1.md「B6 真实模型验收」记录：精准返工脚本的一次重跑遇到 Kiro MCP 初始化失败。仓库内没有保存该次报错原文。

## 根因

待查。已知线索：

- `agent_hub/workers.py` 的 `KIRO_TRANSIENT_RE` 只匹配网络类文本（dispatch failure、error sending request、connection reset 等），不含 MCP 初始化相关词。因此这类失败不会触发自动续跑，按失败结束。
- 是否与 MCP server 启动、环境变量或系统沙箱（见 KB-003）有关，尚无证据。

## 处理

重新派发同一任务。plan1.md 记录后续任务通过，百炼复审通过，待办为空。

## 验证命令

```sh
rg -n "KIRO_TRANSIENT_RE" -A3 agent_hub/workers.py
PYTHONPATH=. .venv/bin/python -m pytest -q tests/test_hub.py::test_mcp_server_lists_tools
```

## 回归证据

无专项回归用例。`test_mcp_server_lists_tools` 只验证 MCP server 能列出工具，不覆盖初始化失败。

## 未解决风险

- 复现条件和报错原文未知，再次出现时应先保存 stderr.log 中的关键一行再补充本条。
- 失败不自动续跑，无人值守时需要人工重派。
