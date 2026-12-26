# KB-046 外部主控无法用 wait_task / get_task 查询自己发起的正式审查

关键词: request_review, wait_task, 主控只可查询自己的子任务, review_of, check_owner
发现时间: 2026-12-26（Plan3 D3 真实外部 Kiro 主控验收）
严重程度: P2
症状: 外部主控调用 request_review 得到 review_id 后，wait_task(review_id) 返回“主控只可查询自己的子任务”，只能去网页查看审查结论
根因: 已确认
状态: 已修复（需重新连接 MCP 才生效）

## 根因

`tasks/ownership.check_owner` 只按 parent_id（含续跑移交）判断归属。正式审查任务没有 parent_id，归属记录在 review_of / review_root，因此外部主控被拒绝。

## 处理

check_owner 同时接受 review_of / review_root 等于当前主控的正式审查；别的主任务的审查仍被拒绝。

## 验证命令

```sh
env -u AGENT_HUB_PARENT_TASK .venv/bin/python -m pytest -q tests/test_external_controller.py -k can_query
```

回归证据：`test_external_lead_can_query_its_formal_review` 修复前失败、修复后通过。

## 剩余风险

已连接的 MCP 进程运行旧代码，需重新连接后生效；本次 D3 中审查结论改由网页接口读取。
