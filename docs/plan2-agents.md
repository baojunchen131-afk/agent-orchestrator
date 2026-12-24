# Plan2 C1 · Agent 适配器接口与能力表

C1 建立接口、注册表和能力表。C2 已按 DSH、WorkBuddy、百炼、Codex、Kiro 的顺序把命令、输出和恢复逻辑迁进各自的适配器，[workers.py](../agent_hub/workers.py) 只保留兼容入口。C3 去掉核心流程里按名字判断的分支。

## 接口

代码在 [agents/base.py](../agent_hub/agents/base.py)。

| 成员 | 职责 |
|---|---|
| `capabilities` | 声明能否作为主控、执行者、规划者、裁判，哪些角色能续跑原会话（`resume_roles`）、能否按任务指定模型，输出能否解析会话和用量 |
| `available(settings)` | 只检查命令是否存在，返回不可用原因，不调用模型 |
| `prepare(prompt, settings, role=..., cwd=..., **options)` | 按角色返回 `Prepared`：命令、标准输入、临时环境和需要清理的文件。`prepare_roles` 列出支持的角色，不支持的角色抛 `RoleNotSupported` |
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

## 新增 Worker 的方式

1. 继承 `agents.base.Adapter`，设置 `name`、`label`、`capabilities`、`prepare_roles`，用 `command_field` 指向 Settings 中的命令字段，或覆盖 `command`。名字不能是 auto、random、direct、claude-bailian，也不能以 -lead、-worker 结尾。
2. 实现 `prepare`（返回命令和标准输入）与 `parse_result`（返回正文、会话、用量）。CLI 退出码为零却报告失败时实现 `failure`，就地把结果改为失败并写明原因。需要特殊环境时实现 `environment`，运行中日志需要转换时设置 `live_tail_chars`、实现 `live_text`，逐行事件流设置 `event_stream` 并实现 `event_text`。支持续跑时声明 `resume_roles` 并实现 `resume`。
3. 设置环境变量 `AGENT_HUB_AGENTS=模块:类名`（多个用逗号分隔）后启动 Hub。注册表在导入时加载，Runner 等子进程继承同一变量，派发（网页与 MCP）、执行、解析、查询、统计和取消都不需要改核心流程。名字会出现在派发校验、预算、路由配置、调度节点和 `check_workers` 中。加载失败不影响内置 Agent，原因显示在 `check_workers` 的 `plugin_errors`。
4. 插件模块在注册表导入过程中加载，模块顶层只导入 `agent_hub.agents.base` 等底层模块，其余在函数内导入，避免与 config 的导入顺序冲突。

外部 Worker 目前只能作为执行者：主控、规划者、裁判仍限内置 Agent；按任务指定模型需要 Hub 配置中的模型字段，外部 Worker 会被拒绝；详情页的续跑入口只对内置 Agent 开放。

[tests/echo_agent.py](../tests/echo_agent.py) 是只用于测试的示例，[tests/test_agent_plugin.py](../tests/test_agent_plugin.py) 用它验证网页派发、主控子任务、失败识别、会话记录、列表与统计、取消，以及未知 Worker 和加载失败的报错。

## 核心流程中的名字判断

主控、规划与审查仍有 Kiro、Codex、百炼各自的流程差异（Kiro 在运行目录启动并使用任务级 Agent 配置，Codex 与百炼可作规划者和裁判等），这些判断保留在派发、续跑和超时恢复中。执行者的命令、环境、输出解析、失败识别、运行中日志和会话记录已改由适配器提供。[tests/test_name_branches.py](../tests/test_name_branches.py) 统计核心文件中与 Worker 名字比较的次数，只允许减少：C2 完成时共 76 处，C3 后 56 处。

## C2 迁移记录

迁移前在 `5e32eb7` 生成 [端到端基线](../tests/fixtures/agent_contracts.json)：用假 CLI 跑各 Worker 的成功、失败、结构化错误、未登录，以及 DSH 的 `--json` 事件流（按任务模型的 `--patch`、Git 工作树的 `--add-dir`、无 final、final 报错），记录状态、错误、会话、用量、费用、输出和实时日志，并检查密钥不写入任务目录。[tests/test_agent_contracts.py](../tests/test_agent_contracts.py) 在每次迁移后对照该基线。

| Agent | 适配器 | 迁移提交 |
|---|---|---|
| DSH | [agents/dsh.py](../agent_hub/agents/dsh.py) | `3b4d201` |
| WorkBuddy | [agents/workbuddy.py](../agent_hub/agents/workbuddy.py) | `6dc4d84` |
| claude-bailian | [agents/bailian.py](../agent_hub/agents/bailian.py) | `fb20fdd` |
| Codex | [agents/codex.py](../agent_hub/agents/codex.py) | `d262e14` |
| Kiro | [agents/kiro.py](../agent_hub/agents/kiro.py) | 见 plan2.md C2 记录 |

每次迁移前在上一个提交重新生成两份基线：[启动命令基线](../tests/fixtures/agent_commands.json) 固定各 Agent 各角色的命令、标准输入、Kiro 提示词和任务级 Agent 配置；端到端基线见上。迁移后两份基线都必须原样通过。Codex 未报告用量时仍写入空字典，详情统计按无用量处理，未改动。
