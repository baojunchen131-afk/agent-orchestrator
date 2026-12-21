# 自动路由临时避让（failover）

`agent_hub/failover.py` 提供 `unavailable(settings, worker, cwd) -> str`。返回非空字符串表示这个 worker 在该项目上需要暂避，内容是简短中文原因，例如 `codex 最近额度耗尽，约 12 分钟后再试`。返回空字符串表示可用。调用方（`routing.py`）把它当作候选过滤条件。

## 判定规则

- 范围：`settings.home/tasks` 下 `worker` 相同、`project` 或 `cwd` 与传入 `cwd` 相同（解析为绝对路径后比较）、并且已结束（`succeeded` / `failed` / `timeout`）的执行。`cancelled` 和仍在运行的执行不参与判定。
- 从最近一次结束的执行往前看：
  - 遇到成功：视为已恢复，返回空。
  - 遇到带明确故障证据的失败：在冷却期内返回原因，过了冷却期返回空。
  - 普通失败（编码错误、测试失败等）：既不触发避让，也不算恢复，继续看更早的记录。
- 冷却时长（从该次执行的 `finished_at` 算起）：

| 分类 | 说明 | 冷却 |
| --- | --- | --- |
| quota | 额度耗尽 | 30 分钟 |
| login | 未登录或凭据失效 | 15 分钟 |
| rate | 被限流 | 5 分钟 |
| network | 网络故障 | 3 分钟 |

`result.json` 的修改时间早于最长冷却的记录直接跳过，不读取内容。

## 证据来源（按可信度）

1. `result.error`：只采信 Hub/runner 自己写入的前缀（未登录、Kiro 启动连不上服务、Kiro 网络中断、执行超时附带的 Codex 请求超时），以及 Codex 的 error（来自 JSONL 的 `turn.failed` / `error` 事件）。WorkBuddy/DSH 的 error 可能夹带模型文本，不采信。
2. stdout 中 CLI 标记为错误的 JSON 事件：`type` 为 `error`/`turn.failed`，`is_error: true` 的结果（含 `api_error_status`），DSH `final` 事件的非 completed 原因。普通回复和工具输出不看。Kiro 的 stdout 是对话文本，不看。
3. stderr 尾部：只看最后一次运行（`===== agent-hub：` 之后）最后 15 个非空行中形如 `error:` / `fatal:` / `[ERROR]` 的 CLI 报错行。

与任务提示词重合的候选文本视为回显，忽略。

## 安全约束

- 只读本地文件，不发网络请求，不写文件，不重放失败操作。
- 返回值只含 worker 名、分类和剩余分钟数，不包含日志原文、密钥或路径。
- 内部任何异常都按可用处理（返回空），避免影响路由。
