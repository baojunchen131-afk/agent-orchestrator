# 外部主控接入（Kiro / Codex 客户端直接作为主控）

用户在 Kiro 或 Codex 客户端里直接提需求时，客户端中的 Agent 是主控。它通过 agent-hub MCP 服务把工作交给千机，千机负责归属、隔离、审查与交付判定。

## 接入方式与技术边界

- 接入只通过 agent-hub MCP 工具显式登记，千机不读取客户端私有数据，也不扫描聊天记录。没有调用登记工具的会话，千机看不到。
- 一个 MCP 服务进程只服务一个客户端连接；登记后，本连接派发的子任务、审查、决策和工作区都归入该主任务。
- MCP 服务代码更新后，已打开的客户端会话需要重新连接 agent-hub MCP 服务（Kiro：`/mcp` 中重启 agent-hub，或新开会话），才能看到新增工具。

## 操作流程

1. `register_main_task(controller, session_id, prompt, cwd, acceptance)`：登记主任务。首次登记返回 `token`，只保存在客户端内存中，不要写入日志、报告、截图或仓库。断开后以同一 `session_id` 加 `token` 重新登记即可恢复绑定；同一会话重复登记不会产生新的主任务。
2. 需要独立副本时用 `create_workspace(kind, source)`（development / review / acceptance / temp），不要在正式 workspace 下自建副本。
3. 用 `delegate_task` / `schedule_tasks` 派发 Worker，`wait_task` / `get_task` 查看结果；`update_main_task(stage, note)` 记录阶段。
4. **独立审查必须用 `request_review`。** 它启动 Hub 的正式审查：裁判任务 `role=review`、`review_of=主任务`，结论 `verdict_value` 只取结构化 JSON，记录代码摘要 `review_digest`，代码变化后 `review_stale` 让旧结论失效。用 `delegate_task(worker="claude")` 派出的普通百炼 Worker 可以做开发、文档、分析，但它的文字 PASS 不是正式终审，不能作为交付依据。
5. 审查基线是登记时记录的 `git_base`。请求审查前已经提交全部修改也没有关系：审查比较的是登记时的基线与当前代码，覆盖本轮完整变更。若本轮部分改动在登记之前就已提交，登记时传 `review_base=<本轮起点提交>`：它必须是当前 HEAD 的祖先，审查以该提交的树为基线，覆盖登记前已提交的改动。
6. 审查不通过（verdict fail）时，Hub 不会代为续跑。外部主控按 `get_task(review_id)` 的问题列表交给对应 Worker 返工、重新测试，再次 `request_review` 复审。
7. 所有子任务结束后调用 `complete_main_task(summary)`。这只表示外部主控执行完成：
   - 仍有子任务在执行时拒绝；
   - 与内部主控同一规则做子任务收尾核对，未整合的隔离成果会阻断交付；
   - 沿用最近一次未过期的正式审查，没有则自动发起。
   主任务是否“已完成”由交付结论决定（整合核对、测试、正式审查），不由完成声明决定。
8. 无法完成时调用 `fail_main_task(error)`。

## 验收时读取的正式记录

审查任务：`role`、`review_of`、所属主任务、`verdict_value`、`review_digest`、`review_stale`、裁判 `worker` / `model`、问题列表（`verdict.issues`）。主任务：`state`、`delivery`、`progress`、`review_id`、`unintegrated_children`。
