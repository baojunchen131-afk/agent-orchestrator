# KB-044 外部主控用普通百炼 Worker 做终审，文字 PASS 被当成正式审查；完成声明缺少收尾核对

关键词: request_review, review_of, verdict_value, 正式审查, complete_main_task, 外部主控
发现时间: 2026-12-26（Codex 独立复核）
严重程度: P2
症状: Plan3 最终代码审查任务 20261225-222243-claude-12548e 为 role=worker、review_of=None、verdict_value=None，只有文字 PASS；而真实业务终审 20261225-221838-claude-12e2d3 是 role=review、有 review_of 与 verdict_value
根因: 已确认
状态: 已修复（流程与代码）；历史记录不改写

## 根因

1. 外部主控（本会话的 Kiro）当时的 MCP 连接没有加载 request_review，只能用 delegate_task 派普通百炼 Worker 做审查；文档也没有要求必须走正式审查链路。
2. complete_main_task 只写结果和审查字段，不检查仍在运行的子任务，也不做未整合成果核对。

## 处理

- 新增 `docs/external-controller.md`：独立审查必须用 request_review；普通百炼 Worker 的文字 PASS 不是终审；验收读取 role、review_of、verdict_value、review_digest、review_stale、裁判与问题列表；登记时的 git_base 覆盖请求审查前已提交的修改。
- `tasks/external.finish`：仍有子任务在执行时拒绝完成；调用 `hub.finish_children`（与内部主控同一收尾规则），未整合的隔离成果写入 unintegrated_children，主任务不会显示已完成。
- 测试：`test_review_covers_committed_changes`、`test_complete_rejected_with_running_child_and_unintegrated_blocks`。

## 剩余风险

MCP 工具无法阻止外部主控另外派普通 Worker 写“PASS”；但交付判定只认正式审查记录。
