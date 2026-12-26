# 排障知识库

记录 agent-orchestrator（agent-hub）已遇到的故障。每条一个文件，放在 `entries/`。来源为 BUGS.md、REVIEW_ROUND_2.md、plan1.md、源码、测试和本地复现。源码路径相对仓库根目录。

## 索引

| 编号 | 标题 | 根因 | 状态 | 关键词 |
| --- | --- | --- | --- | --- |
| [KB-001](entries/KB-001-kiro-mcp-init.md) | Kiro MCP 初始化失败 | 待查 | 未解决，重跑可过 | mcp, 初始化, kiro, 重跑 |
| [KB-002](entries/KB-002-kiro-dispatch-failure.md) | Kiro CLI dispatch failure (io error) 传输中断 | 已确认 | 已处理 | dispatch failure, io error, 续跑, resume |
| [KB-003](entries/KB-003-nested-sandbox.md) | 嵌套 sandbox-exec 报 sandbox_apply Operation not permitted | 已确认 | 已规避，测试环境仍受影响 | sandbox-exec, sandbox_apply, exit 71, 沙箱 |
| [KB-004](entries/KB-004-protected-dir.md) | Hub 受保护目录拒绝自身派发 | 已确认（设计行为） | 按设计 | 受保护目录, protected_roots, HUB_ROOT |
| [KB-005](entries/KB-005-empty-hub-issue.md) | 空 hub_issue 或“无”被误报为待办 | 已确认 | 已修复 | hub_issue, 误报, 需要用户决定, 无 |
| [KB-006](entries/KB-006-codex-disconnect.md) | Codex 主控断线 | 已确认 | 已处理，有次数上限 | codex, 断线, request timed out, Reconnecting |
| [KB-007](entries/KB-007-runner-lost.md) | Runner 丢失 / 主控失联 | 已确认 | 可手动接管，真实模型待实测 | lost, runner, 接管, takeover, 进程组 |
| [KB-008](entries/KB-008-dependency-cycle.md) | 循环依赖漏检 | 已确认 | 已修复 | 循环, 成环, depends_on, 依赖 |
| [KB-009](entries/KB-009-test-env-parent-task.md) | 在 Hub 任务内跑测试，用例报“任务不存在” | 已确认 | 有绕过方法 | AGENT_HUB_PARENT_TASK, 任务不存在, pytest |
| [KB-010](entries/KB-010-autofix-budget-reset.md) | 手动续跑后自动返工预算被重置 | 已确认 | 已改为整链统计，回归通过 | max_autofix, 自动返工, fix_round, 续跑 |
| [KB-011](entries/KB-011-config-revision-overflow.md) | 窄屏保存策略后 revision 长串撑宽配置卡片 | 已确认 | 缩短展示，提交保留完整值 | revision, 390px, 溢出, 配置页 |
| [KB-012](entries/KB-012-c4-rework-injection.md) | C4 复查与返工脚本在测试阶段注入缺陷冲突 | 已确认 | 改为临时 CLI 退出前注入 | live_rework, 注入, 复查, C4 |
| [KB-013](entries/KB-013-acceptance-false-alarm.md) | hub_acceptance 验收块被误判为待用户决定 | 已确认 | 已修复 | hub_acceptance, 需要用户决定, 误报, C5 |
| [KB-014](entries/KB-014-self-l1-note-false-todo.md) | “无”后附 L1 self 说明被误判为待用户决定 | 已确认 | 已修复 | L1, self, 需要用户决定, 假待办 |
| [KB-015](entries/KB-015-recovery-preview.md) | 恢复预览过期与快照引用失效 | 已确认 | 按设计 | 恢复点, 预览, 暂存区 |
| [KB-016](entries/KB-016-kiro-acceptance.md) | Kiro 有验收证据却无法解析 | 已确认 | 已修复 | Kiro, hub_acceptance, JSON, 代理, 模型 |
| [KB-017](entries/KB-017-change-delivery.md) | 追加需求已确认却未投递 | 已确认 | 已修复 | 追加需求, 投递失败, 重试, 待续接 |
| [KB-018](entries/KB-018-confirmed-notification.md) | 已确认的业务口径和通知重复生成待办 | 已确认 | 已修复 | Kiro, notify, 归档, 假待办 |
| [KB-019](entries/KB-019-isolated-recheck.md) | 修正隔离文件后续跑仍显示未合入 | 已确认 | 已修复 | 隔离, 续跑, 进度, 未合入 |
| [KB-020](entries/KB-020-timeout-recovery.md) | 主控超时后没有重试 | 已确认 | 已增加有限恢复 | timeout, 超时, Kiro, 续跑, retry_pause |
| [KB-021](entries/KB-021-timeout-group-race.md) | 超时停止后立即判定原进程组仍在运行 | 已确认 | 已修复 | 超时恢复, retry_pause, 进程组, stop_group |
| [KB-022](entries/KB-022-cancel-handler-eperm.md) | 取消任务时 Runner 意外退出，任务没有结果 | 已确认 | 已修复 | cancel, PermissionError, killpg, 信号处理器 |
| [KB-023](entries/KB-023-query-writes-plan.md) | 查看任务详情会改写计划文件 | 已确认 | 已修复 | plan.view, 只读, pending_refresh, damaged |
| [KB-024](entries/KB-024-dispatch-publish-failure.md) | 派发失败后任务显示运行中，随后变为 lost | 已确认 | 已修复 | handover, 接管凭证, Runner 启动失败, running |
| [KB-025](entries/KB-025-pycache-unintegrated.md) | 子任务已合入，交付仍报 __pycache__ 尚未整合 | 已确认 | 已修复 | 尚未整合, __pycache__, pyc, 子任务整合 |
| [KB-026](entries/KB-026-continue-ignores-prior-units.md) | 手动续跑后之前轮次失败的必需子任务没有被核对 | 已确认 | 已修复（D1） | 续跑, 必需子任务, 主任务单元 |
| [KB-027](entries/KB-027-dirty-repo-isolation.md) | 续接轮次无法创建独立工作树，调度节点失败后交付被阻断 | 已确认 | 已规避，调度节点重试待改进 | isolate, 干净的仓库, schedule_tasks, 续接 |
| [KB-028](entries/KB-028-uv-resync-in-sandbox.md) | 更新 Hub 代码后 Kiro 主控调用不到 agent-hub MCP 工具 | 已确认 | 已修复 | MCP, uv run, 沙箱, pyproject |
| [KB-029](entries/KB-029-fixture-parent-grace.md) | 全量回归偶发“父任务已结束” | 已确认 | 已修复 | 父任务已结束, 启动宽限期, runner.pid, 测试夹具 |
| [KB-030](entries/KB-030-eof-newline-unintegrated.md) | 主控已复制文件，交付仍报尚未整合（只差末尾换行） | 已确认 | 已修复 | 尚未整合, 末尾换行, verify_integration |
| [KB-031](entries/KB-031-cross-round-retry.md) | 续跑主控无法重做上一轮判为未整合的子任务 | 已确认 | 已修复 | 尚未整合, retry_of, 续跑 |
| [KB-032](entries/KB-032-failed-round-integrated-children.md) | 续跑后交付与终审都通过，主任务仍显示异常 | 已确认 | 已修复 | abnormal, 续跑, unintegrated_children |
| [KB-033](entries/KB-033-eof-tolerance-too-loose.md) | 末尾换行放宽过宽，二进制和多个换行差异被判已整合 | 已确认 | 已修复 | _integrated, 末尾换行, 二进制 |
| [KB-034](entries/KB-034-dispatch-mode-confusion.md) | 派发页模式和模板概念混乱、复选框错位、改动后统计仍归模板 | 已确认 | 已修复 | 派发页, 执行模式, 任务模板 |
| [KB-035](entries/KB-035-classic-script-global-collision.md) | 多个前端脚本声明同名顶层常量，后加载的脚本失效 | 已确认 | 已修复 | SyntaxError, 顶层 const, 静态脚本 |
| [KB-036](entries/KB-036-preview-overclaims.md) | 派发预览把条件性的 Codex 使用和并行执行写成必然 | 已确认 | 已修复 | 派发预览, Codex 调用, 并发 |
| [KB-037](entries/KB-037-smoke-check-hidden-text.md) | 正式服务巡检把正常的主任务列表判为失败 | 已确认 | 已修复 | web_smoke_check, 误报, data-testid |
| [KB-038](entries/KB-038-notify-split-and-stale-permission.md) | notify 仍被拆成多张业务待办；扩大权限后续跑仍是旧权限 | 已确认 | 已修复 | 待办拆分, notify, 待环境配置, preflight |
| [KB-039](entries/KB-039-managed-workspaces.md) | 临时副本散落在正式 workspace，清理只能靠前缀 | 已确认 | 已修复 | 工作区, agentpilot_root, 归档 |
| [KB-040](entries/KB-040-external-controller.md) | 外部主控派发的 Worker 没有主任务，审查是普通 Worker | 已确认 | 已修复 | 外部主控, MCP, 结构化审查 |
| [KB-041](entries/KB-041-empty-success-child.md) | 隔离子任务成功但无产出，无法按原编号重做 | 已确认 | 已修复 | retry_of, 空交付 |
| [KB-042](entries/KB-042-first-unintegrated-file-masks-rest.md) | 未整合提示只列第一个文件 | 已确认 | 已修复 | 尚未整合, verify_integration |
| [KB-043](entries/KB-043-archive-manifest-incomplete.md) | 归档后目录结构、执行位、符号链接变化仍允许删除原目录 | 已确认 | 已修复 | 归档, manifest, 符号链接 |
| [KB-044](entries/KB-044-external-review-bypass.md) | 外部主控用普通 Worker 做终审，完成声明缺少收尾核对 | 已确认 | 已修复 | request_review, 正式审查 |
| [KB-045](entries/KB-045-external-finish-startup-grace.md) | 外部完成声明漏判启动中的子任务并将其取消 | 已确认 | 已修复 | complete_main_task, 启动宽限期 |
| [KB-046](entries/KB-046-external-cannot-query-review.md) | 外部主控无法查询自己发起的正式审查 | 已确认 | 已修复 | request_review, wait_task |

B01–B17 的历史缺陷见 [BUGS.md](../BUGS.md) 和 [REVIEW_ROUND_2.md](../REVIEW_ROUND_2.md)，这里不重复。

## 查询

每个条目开头都有 `关键词:` 和 `症状:` 两行，可以直接按报错文本或现象搜。

```sh
rg -n -i "sandbox_apply" knowledge/            # 按报错原文
rg -n "^症状:.*断线" knowledge/entries/        # 按症状
rg -n "^关键词:.*续跑" knowledge/entries/      # 按关键词
rg -n "^根因: 待查" knowledge/entries/         # 列出根因未确认的条目
rg -n -A3 "^## 未解决风险" knowledge/entries/  # 汇总遗留风险
rg -l -i "codex" knowledge/entries/            # 只列文件名
```

## 追加条目

1. 复制模板：`cp knowledge/TEMPLATE.md knowledge/entries/KB-0NN-短名.md`，编号顺延。
2. 按模板填写。根因只写 `已确认` 或 `待查`，已确认需写明依据（测试、复现或代码位置）。
3. 验证命令写能直接运行的命令，回归证据写测试名或文档出处。
4. 在本页索引表加一行。
5. 不写密钥、个人目录绝对路径、原始日志全文、会话或任务 ID。报错只摘关键一行。
