# Plan2 C1 · Agent 适配器接口与能力表

C1 只建立接口、注册表和能力表，适配器暂时包装 [workers.py](../agent_hub/workers.py) 的现有实现，派发和执行流程还没有改用它。C2 按 DSH、WorkBuddy、百炼、Codex、Kiro 的顺序把命令、输出和恢复逻辑迁进各自的适配器，C3 再去掉核心流程里按名字判断的分支。

## 接口

代码在 [agents/base.py](../agent_hub/agents/base.py)。

| 成员 | 职责 |
|---|---|
| `capabilities` | 声明能否作为主控、执行者、规划者、裁判，哪些角色能续跑原会话（`resume_roles`）、能否按任务指定模型，输出能否解析会话和用量 |
| `available(settings)` | 只检查命令是否存在，返回不可用原因，不调用模型 |
| `prepare(prompt, settings, role=..., cwd=..., **options)` | 按角色返回 `Prepared`：命令、标准输入、临时环境和需要清理的文件。C1 的包装适配器只覆盖 `legacy_roles` 中的角色，其余角色抛 `NotImplementedError`，C2 迁入 |
| `parse_result(stdout)` | 返回 `Parsed`：正文与附加字段。没有报告的用量不写入，不能当作零 |
| `resume(argv, session_id, prompt)` | 返回续跑的 `Prepared`（命令与标准输入），重复调用不会重复追加续跑参数。不支持或缺少会话标识时抛 `ResumeNotSupported` |

[registry.require](../agent_hub/agents/registry.py) 按角色取适配器。未注册、命令不可用、不支持的角色、不支持按任务指定模型、不支持续跑分别抛 `AgentNotRegistered`、`AgentUnavailable`、`RoleNotSupported`、`ModelNotSupported`、`ResumeNotSupported`，都是 `HubError` 的子类，网页和 MCP 的错误格式不变。不满足条件时直接报错，不会换成别的 Agent 或模型。

## 能力表

| Agent | 主控 | 执行者 | 规划者 | 裁判 | 续跑原会话的角色 | 按任务指定模型 | 输出含会话 | 输出含用量 |
|---|---|---|---|---|---|---|---|---|
| Kiro | 是 | 是 | 否 | 否 | 主控 | 否，配置页统一设置 | 否，经 `--list-sessions` 查找 | 否 |
| DSH | 否 | 是 | 否 | 否 | 无 | 是 | 是 | 是 |
| Codex | 是 | 是 | 是 | 是 | 主控、直接派发的执行者 | 是 | 是 | 是 |
| WorkBuddy | 否 | 是 | 否 | 否 | 无 | 是 | 是 | 是 |
| claude-bailian | 是 | 是 | 是 | 是 | 主控、直接派发的执行者 | 是 | 是 | 是 |

数值来自迁移前的实现：主控取自网页派发接口的 controller 取值，规划者取自 `stages.PLANNERS`，裁判取自 `routing.reviewer` 的候选，按任务指定模型取自 `resolve_model`，续跑取自详情页的 `can_continue` 和超时恢复。[tests/test_agents.py](../tests/test_agents.py) 从这些源码中读取取值范围固定能力表，用真实格式的输出样本核对会话与用量字段，并核对命令、输出解析和续跑命令与原函数一致、续跑可重复调用。

## 新增 Worker 的方式（C3 完成后）

继承 `Adapter`，设置 `name`、`label`、`command_field` 和 `capabilities`，实现 `prepare` 与 `parse_result`，需要续跑时实现 `resume`，再调用 `agents.register`。C1 的测试已用一个只用于测试的适配器验证注册、取用和注销。C3 完成后，这样注册即可走完派发、执行、解析和取消。

## C2 需要补充的内容

- 主控、规划者、裁判的命令仍分别由 `codex.lead_command`、`bailian.command`、`stages.command` 和派发步骤生成，迁移时按角色放进各适配器的 `prepare`，补充 `task_id`、会话、只读与沙箱等选项。
- Codex 未报告用量时现有解析写入空字典，迁移时改为不写入，避免被当作零用量。
- Kiro 的会话标识经 `--list-sessions` 查找，迁移时放进适配器的会话查找接口。
