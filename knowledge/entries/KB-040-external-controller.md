# KB-040 外部 Kiro / Codex 主控派发的 Worker 没有主任务，独立审查只是普通 Worker

关键词: 外部主控, register_main_task, MCP, review_of, 结构化审查, request_review
发现时间: 2026-12-25
严重程度: P0
症状: 用户在 Kiro / Codex 客户端直接提需求，外部 Agent 经 MCP 派发 Worker；任务中心只看到多个独立 Worker。百炼审查（如 20261225-112639-claude-7c3e9d、114159-claude-1829ee、134018-claude-9b046f）作为普通 Worker 派发，只有文字结论，没有 review_of 和结构化 verdict
根因: 已确认
状态: 已修复（新任务）；历史审查只做兼容展示，不改写原记录

## 根因

MCP 派发只在 Hub 启动的主控进程里通过环境变量 AGENT_HUB_PARENT_TASK 关联父任务；外部客户端没有父任务，派发的 Worker 都是独立执行。审查只能用普通 delegate_task 派给 claude-bailian，不进入 Hub 的审查流程。

## 处理

- `tasks/external.py` 与 MCP 工具 register_main_task / update_main_task / get_main_task / complete_main_task / fail_main_task：外部主控 + 会话编号登记幂等，首次登记签发凭据，重新绑定、更新、完成都要凭据；登记后本 MCP 连接的派发以主任务为父任务（按连接身份归属，不猜测）。主任务记录 runner.pid 指向 MCP 服务进程，断开显示失联，重新绑定恢复。
- MCP 工具 request_review：复用 hub.start_review（review_of、代码摘要、结构化 verdict、过期判定）；外部主任务不通过时 Hub 不代为续跑（after_review 跳过自动返工），外部主控返工后再次请求复审；complete_main_task 沿用最近一次未过期的审查，没有则发起。自然语言中的 PASS 不算通过，verdict 只取结构化 JSON。

## 验证命令

```sh
env -u AGENT_HUB_PARENT_TASK .venv/bin/python -m pytest -q tests/test_external_controller.py
.venv/bin/python scripts/plan3_external_controller_check.py
```

## 剩余风险

没有接入本协议的外部客户端无法被自动发现（技术边界）。真实 Codex 客户端未验证（本轮禁止调用 Codex），只用 MCP 客户端模拟。
