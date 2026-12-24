# Plan2 D2 · 错误分类

所有对外错误仍是 `HubError`：网页返回 400（策略冲突 409），正文仍为 `{"error": "..."}`；MCP 工具仍返回 `{"error": "..."}`。子类只增加分类 `kind` 与可重试标识 `retryable`，定义在 [errors.py](../agent_hub/errors.py)。网页在响应头 `X-Hub-Error-Kind`、`X-Hub-Retryable` 中给出分类，正文和 MCP 返回格式不变。对外的错误文案经 `errors.redact` 脱敏：去掉配置中以 `_KEY` 结尾的密钥值，以及 `api_key=…`、`Authorization: Bearer …` 一类的内联凭据；写入 `result.json` 的 `error` 字段同样脱敏。脱敏只替换达到 8 个字符的值，不改动路径、任务编号和调度键。

| kind | 类 | 可重试 | 典型来源 |
|---|---|---|---|
| `invalid` | `InvalidRequest` | 否 | 派发参数不合法、目录不在允许范围、受保护目录、角色与来源不匹配、父任务已结束 |
| `capacity` | `CapacityExceeded` | 是 | 主控或执行者并发名额已满 |
| `budget` | `BudgetExceeded` | 否 | 整链耗时、派发次数、自动返工次数、单 Worker 次数超出预算，节省模式已派发两次，预算配置无效 |
| `workspace` | `WorkspaceConflict` | 是 | Git 工作区被占用、并行隔离与共享写入混用、仓库没有首次提交、工作树或任务文件无法准备 |
| `model` | `ModelUnavailable`、`ModelNotSupported` | 否 | Kiro 不支持按任务指定模型、模型不在可选列表、模型格式无效、外部 Worker 不支持按任务指定模型 |
| `launch` | `LaunchFailed` | 是 | Runner 启动或移交登记失败（任务已记为失败）；适配器自己抛出的错误保留原分类 |
| `approval` | `ApprovalDenied` | 否 | L3 操作审批未手写授权并确认、用户拒绝或要求追问的子任务与依赖不能重派、依赖任务有待确认的人工决策 |
| `agent`、`agent_unavailable` | `AgentError` 及其子类 | 否 | 未注册的 Agent、命令不可用、不支持的角色或续跑、指定的规划者不可用、没有可用的路由目标或不同家族的裁判 |
| `error` | `HubError` | 否 | 其余未分类的错误，按原样返回 |

调用方仍可用 `except HubError` 统一捕获。[tests/test_errors.py](../tests/test_errors.py) 对每一类各触发一次真实的派发或答复，并核对网页与 MCP 的返回格式和脱敏。
