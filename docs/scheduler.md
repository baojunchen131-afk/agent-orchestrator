# 主控批量 DAG 调度

主控通过 MCP 工具 `schedule_tasks(tasks=None, wait_s=30)` 一次提交一批有依赖的子任务，由 Hub 按依赖、优先级和提交顺序派发。实现在 `agent_hub/scheduler.py`。

## 调用

- 只有运行中的主控本人可以调用。主控由环境变量 `hub.PARENT_ENV`（`AGENT_HUB_PARENT_TASK`）确定；子任务、已取消或正在收尾（`cancel_requested`、`closing`、`validating`）的主控会被拒绝。
- cwd 固定为主控任务的项目目录（meta 里的 `cwd`），节点不能自选目录。
- 节点字段：
  - `id`：批内唯一，字母或数字开头，可含 `_ . -`，最长 64
  - `prompt`：自包含的任务描述
  - `worker`：默认 `auto`，可选值与 `delegate_task` 相同
  - `depends_on`：批内节点 id 列表
  - `priority`：整数，默认 0，数值大的先派
  - `isolate`：布尔，同仓并行写入时设 true
- 单批最多 50 个节点。字段错误、id 重复、依赖缺失或成环时整批拒绝，不派发任何节点。
- `wait_s` 取值 0 到 50。本次调用会轮询并补位，直到全部节点结束或等待超时。
- `tasks` 为空时表示续调。返回 `done=false` 时，主控必须继续空参调用，直到 `done=true`。

返回：`{done, timed_out, counts, nodes:[{id,prompt,priority,depends_on,status,task_id,error}], hint}`。

## 派发规则

- 每个节点都通过 `hub.delegate(source="mcp")` 派发，归属、预算、隔离和并发限制都由派发入口检查。`depends_on` 会换成前置节点真实的子任务 ID 传给派发入口，派发入口会再次核对前置已经成功。
- 依赖全部成功的排队节点先按 priority 从高到低排序，同优先级按提交顺序（FIFO）。
- 遇到并发上限、共享工作区占用、隔离与共享写入混用、并行预算等暂时性限制时，节点保持排队，`error` 中写明等待原因。本轮停止派发，不越过更高优先级的节点，也不抢占运行中的工作。
- 上限或限额为 0 的限制（例如 `max_parallel=0`、`max_running=0`）永远不会空出，按永久错误处理，节点直接 failed，不会一直排队。
- 其他派发错误（例如预算总次数用尽）会让该节点 failed。失败会传递阻塞所有下游节点（blocked），无关节点继续执行。
- 子任务成功但带有 `blocked_by_issue` 或 `needs_human` 时，节点算作 failed。
- Hub 不启动脱离主控的后台进程。调度只在主控的 `schedule_tasks` 调用中推进。

## 重入与并发

- 每轮推进都持有主控目录下 `.schedule.lock` 文件的排他锁，所以并发调用不会重复派发同一个节点。
- 重复提交同一批节点（内容相同，顺序可以不同）按续调处理。上一批还有未结束节点时，提交不同的批次会被拒绝。
- 上一批有 failed 或 blocked 节点时，新批次也会被拒绝，记录保留，`incomplete()` 能继续报出这些节点，验收不会漏掉。
- 上一批全部成功后，新批次成为当前批次，旧批次的请求摘要和节点结果归档到 `history`（保留最近 20 批）。之后重放已成功的旧批次时，直接返回归档结果（`done=true`），不会在新批次中再派发。
- 每批创建时生成随机批次号 `batch`。每个节点派发时都把稳定唯一键 `{主控ID}:{batch}:{节点id}` 作为 `schedule_key` 传给 `hub.delegate`，由派发入口写入子任务 `meta.schedule_key`。
- 派发前先记下 `dispatching_at`。如果进程在派发成功后、记录 task_id 前中断，下一轮只按精确的 `schedule_key` 认领该主控的子任务。prompt 相同的其他子任务不会被认领。找不到时节点保持排队重新派发；同一键对应多个子任务时节点 failed，交主控核对。缺少 `batch` 的旧记录如果有中断的派发，会报错请主控核对，不会重派。

## 持久化与对外接口（供其他模块使用）

每个主控任务目录下有 `schedule.json`。

- `scheduler.view(directory: Path)` 返回 `{nodes:[{id,prompt,priority,depends_on,status,task_id,error}]}`，没有队列时返回 `{nodes:[]}`。status 取值为 `queued`、`running`、`succeeded`、`failed`、`blocked`。记录损坏时抛出 `HubError`。
- `scheduler.prioritize(settings, owner: str, node_id: str, priority: int)` 在锁内先确认主控仍在运行且未收尾，再调整优先级，只允许修改 queued 节点，返回 view。
- `scheduler.incomplete(directory: Path)` 返回未成功节点的 id 列表。

## 工具白名单

- Codex 主控：`codex.lead_command` 的 `enabled_tools` 和自动批准列表都包含 `schedule_tasks`。
- 百炼主控：`bailian.HUB_TOOLS` 包含 `schedule_tasks`。
- Kiro 主控：`write_task_agent` 把 `schedule_tasks` 加入 `agent-hub` 服务器的 `autoApprove`。
- `issues.LEAD_HINT` 和 Kiro 续跑提示会告诉主控：必须续调到结束。
