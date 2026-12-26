# 千机 · AgentPilot

多智能体协作与自动交付平台。一人主控，千机协同。

技术标识保持不变：仓库 `agent-orchestrator`、Python 包 `agent_hub`、命令 `agent-hub` / `agent-hub-web`、MCP 服务 `agent-hub`、数据目录 `~/.agent-hub`。

排障知识库见 [knowledge/](knowledge/README.md)。配置文档：[自动路由](docs/routing.md)、[任务预算](docs/budgets.md)、[临时避让](docs/failover.md)、[集成验收](docs/integration.md)、[外部主控接入](docs/external-controller.md)。

网页派发时可选 Kiro、Codex、claude-bailian 或自动、随机选主控。主控负责规划、派发、整合和验收。直接派发给执行者时不会额外启动主控。

## 极致省额与主任务操作

在派发页勾选「极致省额」，选择目标仓库并填写可验证的验收要求。Kiro 负责主控和执行，百炼负责终审。Hub 按需求附上最多三条本地排障索引。连续失败触发暂停后，可在交付报告复制摘要，按需另行交给 Codex。普通模板和经济模式仍保留原角色选择。

在主任务概览点「追加需求」，填写原因并预览影响。可用 A1 等编号标记受影响的验收项。确认后在主控正常收尾时自动续接。若执行中断，需先恢复该主任务。投递失败可在概览点「重试投递」，同一变更成功后不会重复下发。预览按编号、未完成项估算影响和调用次数，实际费用以执行记录为准。历史证据仍可查看，新版本重新取证后再终审。

Git 主任务可选择「人工接管 / 切换主控」。等页面显示人工接管后再编辑。归还前检查分支和文件清单，工作区再次变化需要重新预览。解除占用只释放工作区，不会启动执行。详见[决策记忆与派发模板](docs/preferences.md)。

当前支持四个 worker：

| worker | 是什么 | 适合 |
|---|---|---|
| `claude` | claude-bailian | 默认裁判，可手动指定为主控或执行者 |
| `codex` | Codex CLI | 编码、跨文件重构、测试 |
| `dsh` | DeepSeek Harness（headless profile） | 边界清楚的编码、修 bug、写测试、批量修改 |
| `workbuddy` | 腾讯 WorkBuddy（CodeBuddy CLI） | 文档、报告、数据整理 |

```
网页 → Kiro / Codex / 百炼主控 → Agent Hub MCP → DSH / WorkBuddy / Codex / 百炼
                         → 项目测试 → 独立审查 → 原主控续接修复
```

### 指定主控、执行者与裁判

派发页先选主控，再选子任务执行者和裁判。主控可自行完成简单任务；一旦派发，Hub 强制使用指定执行者。选“百炼执行”会直接给百炼一个任务，不启动主控和裁判。百炼仅在显式指定时参与实现。

POST /api/tasks 示例：

```json
{
  "controller": "kiro",
  "preferred_worker": "dsh",
  "reviewer": "claude-bailian",
  "cwd": "/absolute/path/to/project",
  "prompt": "实现需求并验证"
}
```

| 字段 | 可选值 |
|---|---|
| controller | auto、kiro、codex、claude-bailian |
| preferred_worker | auto、dsh、workbuddy、codex、claude-bailian |
| reviewer | auto、claude-bailian、codex |
| planner | none（默认，单阶段原模式）、auto、codex、claude-bailian |

### 可选的双阶段模式：规划者、监工、执行者、裁判

传 `planner` 或在派发页选“规划者”后，任务分两段执行。派发页的“使用推荐配置”按钮会选 Codex 规划、Kiro 监工、自动选 Worker、百炼终审。不传 planner 或传 `none` 时行为与原来一致，旧任务记录不受影响。

1. 规划者先运行，只读。Codex 使用 `--sandbox read-only --skip-git-repo-check`，百炼只开放 Read、Glob、Grep。两者都不挂 Hub 工具，不能派发，也不参与 Git 写入互斥。规划者占用主控共享并发名额。
2. 规划者最后要输出一个 ```json 执行计划，含 steps（id、title、owner、files、depends_on、acceptance）、整体 acceptance 和 risks。每一步都必须有验收方法，依赖只能指向前面的步骤。规划失败、超时、取消或计划无法校验时不启动监工，原因写在规划任务详情里。
3. 计划通过校验后，Hub 在派发锁内把主控名额转给监工，启动所选主控（来源显示为“规划完成后由 Hub 启动”）。监工的首条指令附上执行计划，任务目标和独立审查仍按用户原任务。之后的派发、续接、自动修复、预算、子任务收尾和独立审查与单阶段模式相同。
4. 监工链的计划（plan.json / PLAN.md）多一节“规划阶段”。规划用量计入链用量，不计派发次数。续接和自动修复保留规划者信息。规划任务本身不能续接，需要重来时用“以此为模板重新派发”。

角色校验在派发时完成。规划者命令不可用时直接报错并指出配置项。auto 优先 Codex，并避开指定的裁判。裁判不能与规划者或主控相同，也不能与它们同一模型家族。手动指定冲突时拒绝派发，自动裁判会排除它们。双阶段模式也排除已参与执行的 Worker 及已知同家族模型。无独立候选时，派发前已知冲突直接报错，执行中新增冲突则无法通过独立审查。百炼仍可指定为主控或执行者。规划任务启动监工之后再取消规划任务不会影响监工，需要停止时取消监工。

百炼的内部标识是 `claude`。直接执行时省略 controller 并传 `worker: "claude"`。MCP 只允许派发执行者。续接和自动修复保留原主控、执行者偏好与裁判选择。自动裁判优先百炼，尽量避开实际参与的 Worker。若主控和裁判相同或模型同家族，明确指定时拒绝派发，自动模式尝试另一裁判。全局关闭审查、没有 Git 变更时不启动裁判。

百炼共用 AGENT_HUB_CLAUDE_CMD。AGENT_HUB_CLAUDE_MODEL 配置主控和执行者，AGENT_HUB_REVIEW_MODEL 单独配置裁判。百炼主控和执行者可读取和编辑文件，不提供通用 Shell。主控另有四个 Hub 工具，执行者不能递归派发。裁判使用独立会话及审查工具列表，不提供 Write 或 Edit。

显式运行 `.venv/bin/python scripts/live_bailian.py` 会在新的临时仓库使用真实模型额度，验证百炼主控派发百炼 Worker 并交给 Codex 裁判。加主控任务 ID 可复核现有结果，不重复派发。

### 派发、审查与成本

- 派发页分开选择主控和执行者。两者均可自动、随机或固定。主控可用 Kiro、Codex、百炼，执行者还可用 DSH、WorkBuddy。主控选“无主控 · 直接执行”时，仅运行执行者，不走主控验收。
- 自动主控优先 Kiro，自动执行编码优先 Kiro，文档优先 WorkBuddy。按本地命令、配置、项目和角色约束选择，不查询订阅余额。随机主控在新派发时选一次，随机执行者每次派发子任务独立抽取。固定执行者适用于所有派出的子任务，主控也可自行完成工作。
- POST /api/tasks 的 controller 支持 auto、random、kiro、codex、claude。preferred_worker 支持 auto、random、kiro、codex、claude、dsh、workbuddy。直接执行省略 controller，worker 用 kiro-worker、auto-worker、random-worker 或原有执行者名称。worker=kiro 仍表示主控。MCP 使用 kiro-worker 调用目标目录受限、不挂载 Hub 工具的 Kiro 执行者。Kiro 执行者使用 Worker 并发额度，不支持主控续接。
- Codex 主控按进程配置本仓库的 MCP 服务，预授权 delegate_task、wait_task、get_task、release_worktree 四个工具，不更改用户全局 Codex 配置。仅对自己的项目派发，查询和释放自己的子任务。Codex 默认 workspace-write。非交互模式可能无法提交 Git 变更，可让隔离的子任务只读分析、由主控在项目目录整合并测试。
- reviewer 传 `auto`、`claude` 或 `codex`。全局审查配置优先。自动审查优先使用 Claude Code 配置的审查模型，其次是只读 Codex。按配置的模型标识推断家族，默认 Codex 推断为 OpenAI，未知 Kiro 模型标为 unknown。模型别名和代理可能影响判断。明确同家族或不可用的手动选项会被拒绝。审查失败续接原主控，沿用原 Git 基线。
- economy 默认为 false。启用后同一主控会话含续接最多派发两次，自动修复上限降至一次，原配置关闭时保持关闭。Codex 使用 low 推理强度。仅合计已有上报的 Token 和美元金额，供应商对缓存输入口径有差异，不代表账单或固定节省比例。历史任务可能缺少统计。
- saver（极致省额）默认为 false。启用后锁定 Kiro 主控执行、百炼终审，禁用隐式 Codex。适用于对成本敏感且不需要额外规划的场景。saver 与 economy 互斥，启用 saver 时 economy 被强制设为 false。
- 运行 `.venv/bin/python scripts/live_controller.py` 会实际使用模型额度，在新测试仓库验证 Codex 主控、两个并行只读子任务、主控整合和独立审查。附加任务 ID 可以复核已有结果。

所有任务都异步执行，每个任务在独立的后台进程里运行。重启 MCP server 或网页服务不会中断正在运行的任务。

### 自动巡检

主控（含监工）运行期间，它自己的 Runner 在等待主控进程的循环里按间隔做一次本地检查，不另起常驻进程，也不调用模型。检查项：

- 存活：子任务的 Runner 已退出却没写结果（lost），或超过自身超时 60 秒仍在运行。
- 日志进展：主控和每个运行中子任务的 stdout / stderr 字节数多久没有增长。
- 反复失败：链上失败、超时或丢失的子任务数达到阈值。
- 任务停滞：有子任务在运行，但整条链在阈值时间内没有任何日志增长或状态变化。

巡检只记录和提醒，不会因为日志安静就杀进程、取消或重复派发。发现异常或里程碑（子任务结束、子任务全部结束）时，提示会附在主控下一次 `wait_task` / `get_task` 的结果里（`patrol_alerts`），每条只交付一次，不额外消耗模型额度。同一异常持续存在时只在冷却期后再提醒；冷却期内恢复后又出现的只记录不提醒。失败数和丢失只在内容变化时再提醒。

状态按主控链存放在 Hub 任务目录的 `<链根任务>/patrol/patrol.json`，不写进项目。文件锁保证多个进程同时巡检时同一间隔只执行一次。Runner 或续跑主控重新开始时沿用上次检查时间、子任务基线和冷却记录。主控完成、失败、超时或取消后停止巡检并记录原因。文件损坏时改名备份后重新开始。详情页“自动巡检”卡片显示配置、最近一次检查的证据、未恢复的异常和巡检记录。

| 配置项 | 默认 | 说明 |
|---|---|---|
| patrol_interval_s | 60 | 检查间隔，0 关闭 |
| patrol_stall_s | 600 | 日志或任务链无进展多久算停滞 |
| patrol_fail_threshold | 3 | 失败子任务数阈值 |
| patrol_cooldown_s | 600 | 同一异常再次提醒的间隔 |
| patrol_notify | true | 是否把提示交给主控；false 时只记录 |

可在配置页修改，或用 `AGENT_HUB_PATROL_INTERVAL_S` 等同名大写环境变量设置。配置在派发时写进主控记录，运行中的任务不受之后的修改影响。

## 目录结构

模块依赖、一次派发的时序、术语、接入新 Worker 和排障入口见 [docs/architecture.md](docs/architecture.md)。

| 路径 | 作用 |
|---|---|
| `agent_hub/hub.py` | 应用服务与兼容入口：派发、查询、等待、取消、续跑、送审 |
| `agent_hub/runner.py` | 后台 Runner，`python -m agent_hub.runner <任务目录>`，串起进程监管与收尾 |
| `agent_hub/api/` | 网页后端（web）、MCP 工具（server）、策略接口 |
| `agent_hub/orchestration/` | 派发锁外与锁内步骤、路由、预算、依赖、双阶段规划、故障切换 |
| `agent_hub/agents/` | 各 Agent 适配器与注册表；新增 Worker 写适配器并注册 |
| `agent_hub/execution/` | 进程监管、收尾步骤、Runner 进程组、巡检、超时恢复、沙箱 |
| `agent_hub/tasks/` | 任务仓库、归属、查询、状态对照、主任务投影、计划、进度、时间线 |
| `agent_hub/decisions/` | 问题分级、人工答复、在线决策、恢复范围、人工接管、追加需求、决策记忆 |
| `agent_hub/quality/` | 验收清单、集成阶段、独立审查、交付报告、返工反馈 |
| `agent_hub/workspace/` | Git 工作树、快照、恢复点 |
| `agent_hub/infrastructure/` | 配置、文件锁、原子写入 |
| `agent_hub/static/` | 前端（原生 JS，无第三方依赖），按页面拆分为 `app-*.js` |
| 顶层其他 `agent_hub/*.py` | 旧模块名的兼容入口，以及调度、Worker 切换、省额、模板统计 |
| `examples/kiro/` | 需要复制到 workspace 根目录 `.kiro/` 下的 Kiro 配置模板 |
| `docs/` | 维护说明（architecture.md）与 Plan2 各批次的设计记录 |
| `scripts/` | 定位任务（locate_task.py）、代码指标、安装与浏览器验收、真实模型验收脚本 |
| `knowledge/` | 排障知识库 |
| `tests/` | 测试，用假的 worker 和假的 kiro-cli，不调用模型 |

## 安装

前提：已安装 [uv](https://docs.astral.sh/uv/)、`kiro-cli`，以及要用的 worker（DeepSeek Harness 桌面端、CodeBuddy CLI）。

本项目要放在一个 workspace 目录下，例如 `<WORKSPACE>/agent-orchestrator`。worker 只能在 workspace 内工作，Kiro 也在 workspace 根目录运行，这样才能加载 `.kiro/` 配置。

```bash
cd <WORKSPACE>/agent-orchestrator
uv sync

# Kiro 配置：复制模板，把 <WORKSPACE> 和 <HOME> 替换成实际路径
mkdir -p ../.kiro
cp -r examples/kiro/* ../.kiro/
```

| 文件（位于 `<WORKSPACE>/.kiro/`） | 作用 |
|---|---|
| `settings/mcp.json` | 让 Kiro 连上 agent-hub 的 MCP server |
| `agents/orchestrator.json` | 网页派发时 Kiro 使用的主控 agent：工具权限、拒绝的命令、汇报格式 |
| `steering/agent-orchestration.md` | 编排规则：分工、prompt 写法、验收、重试 |

## 配置 worker

### 密钥

密钥放在项目根目录的 `.env.local` 里（已在 `.gitignore` 中，不会提交）。格式参考 `env.example`：

```bash
cp env.example .env.local && chmod 600 .env.local
```

| 变量 | 用途 |
|---|---|
| `BAILIAN_API_KEY` | dsh 通过阿里云百炼调用模型时使用 |
| `DEEPSEEK_API_KEY` | dsh 使用 DeepSeek 官方接口时使用 |
| `CODEBUDDY_API_KEY`、`CODEBUDDY_INTERNET_ENVIRONMENT` | WorkBuddy 用 API key 认证时使用（可选，国内版需要设 `internal`） |

密钥只在启动 worker 时注入环境变量，不会写进任务记录；网页上只能写入或删除，不能查看。也可以在网页“配置”页填写。

### dsh

headless profile 默认使用的模型，在 `~/.dsh/profiles/headless/cordis.patch.yml` 中配置（需要 `agent-default-model` 和对应 provider 的配置，可以参考桌面端 profile）。注意：桌面端 Models 页面的设置对 headless 不生效。

网页配置页的“dsh 模型”下拉框设置默认模型；Kiro 派发子任务时也可以按任务指定模型（编排规则里写了选择原则：简单任务用 flash，复杂任务用默认或 pro）。任务详情会显示每个任务实际用的模型。agent-hub 会为每个任务叠加一层 `--patch`，不会修改 `cordis.patch.yml`。

### WorkBuddy

WorkBuddy 桌面端内置的 CLI 是精简版，不能交互登录，也不会复用桌面端的登录状态。需要安装完整版：

```bash
npm i -g @tencent-ai/codebuddy-code
codebuddy        # 输入 /login 登录，然后退出
```

然后在网页配置页把 “WorkBuddy 命令”设为绝对路径，避免依赖 PATH，例如：
`<node 路径> <npm 全局目录>/@tencent-ai/codebuddy-code/bin/codebuddy`。

### Kiro

`kiro-cli` 需要先登录。模型在网页配置页的“Kiro 模型”下拉框里选（列表来自 `kiro-cli chat --list-models`，括号里是计费倍率）。

Kiro 提供哪些模型取决于网络出口：不走代理时只有 grok、kimi、deepseek、minimax、glm、qwen 等，没有 Claude 和 GPT。需要时在配置页填“Kiro 代理地址”（如 `http://127.0.0.1:7897`，只支持 http/https）。agent-hub 只在启动 Kiro 和读取 Kiro 模型列表时使用它；Kiro 再派给 dsh / WorkBuddy 的子任务会去掉这个代理，保持直连。

## 网页

```bash
uv run agent-hub-web            # 默认端口 8765，--port 可改
```

启动后用打印出来的 `http://127.0.0.1:8765/#token=...` 打开。token 会保存在浏览器里。

| 页面 | 功能 |
|---|---|
| 总览 | 各 worker 是否可用、密钥状态、运行数和上限、近 7 天执行次数、执行成功率、主任务交付率和平均耗时 |
| 任务 | 默认以主任务为单位显示进度、当前阶段和待办。展开查看各子任务的执行者、阻塞原因、历史尝试和日志入口 |
| 主任务详情 | 从任务中心打开「查看主任务」，按时间查看派发、上报、答复、测试、返工和终审。各条事件可跳转到原始执行 |
| 待办 | 集中处理当前主控或独立审查提出的问题。已答复和已投递事项留在主任务详情里 |
| 原始执行列表 | 按 Worker 和状态筛选单次执行，点击执行 ID 查看详情 |
| 任务详情 | prompt、执行命令、最终输出，stdout 和 stderr 实时刷新；可以取消，也可以以此为模板重新派发。Kiro 任务额外显示汇报和子任务列表 |
| 派发 | 默认交给 Kiro 主控，填目标项目目录和任务；也可以直接派给 dsh 或 workbuddy（这种方式没人验收） |
| 配置 | 工作环境与权限（Kiro 运行目录、允许的工作目录、只读参考目录、Kiro 可写范围，带权限预览）；各 worker 的命令和模型（下拉选择）；超时和并发上限；密钥 |
| 编排规则 | 编辑 `.kiro/steering/agent-orchestration.md` |

**配置立即生效**：MCP server 和网页每次调用都会重新读取配置。优先级从低到高是：内置默认值、环境变量 `AGENT_HUB_*`、网页保存的 `~/.agent-hub/config.json`。修改 Python 代码后，需要重启网页服务，并退出、重新进入 Kiro CLI。

**安全措施**：

- 只监听 `127.0.0.1`，并校验 Host 头，防止 DNS rebinding。
- 所有接口都要求 Bearer token（存在 `~/.agent-hub/web-token`，权限 600）。执行 `--rotate-token` 可以重新生成。
- 不开放跨域；页面使用严格的 CSP。
- 保存配置时会校验：目录必须是存在的绝对路径，不能是 `/` 或用户主目录；命令中的绝对路径必须存在；切换到 `bypassPermissions` 需要二次确认。

### 交付报告和阶段恢复

打开「任务 → 查看主任务 → 交付报告」。报告可整份复制，按主任务汇总并行去重耗时、各执行累计时间、模型用量、已上报费用、返工、决策、文件、逐项验收、测试与终审。未上报的用量标为未知。送审前快照只代表该轮代码，当轮是否通过仍以测试和独立审查为准。

1. 选择对应轮次的「派发前」或「送审前」，点击「预览恢复」，核对分支、提交和文件清单。
2. 勾选确认后点击「确认恢复」。预览有效期 10 分钟。工作目录变化或快照失效时需要重新预览。
3. 点击「复制目录」获取新副本位置。默认在 `~/.agent-hub/recovered/`。重复确认同一预览返回同一目录。原仓库、分支、暂存区及后续修改均保留。

只导出项目目录内的普通文件，包括快照收录的未跟踪文件。副本没有 Git 历史，不含符号链接、子模块或被忽略的未跟踪文件。一个仓库保留最近 30 个快照，已清理的引用无法恢复。旧任务可能只有派发前记录，非 Git 项目没有恢复点。

### 任务中心与归档

「任务」默认进入 `#/tasks`。旧地址 `#/mains` 也打开任务中心。点击「原始执行列表」可切换到 `#/executions`。执行详情仍使用 `#/tasks/{task_id}`。

- 点击顶部状态筛选主任务。「全部」默认排除已归档。项目、主控、更新时间和关键词可以组合筛选。命中执行 ID 或子任务内容时自动展开所属主任务。顶部计数按筛选后的主任务计算，待我处理和执行中可能重叠。
- 进度按必需的逻辑子任务计数。重试保留首轮标题和可选属性。待主控处理、尚未确认合入的隔离任务不计完成。没有必需子任务时不显示百分比。进度达到 100% 后仍需验收和审查。任务中心的「已完成」要求通过测试和独立审查，未终审的直接执行仍显示「未验收」。
- 「查看主任务」打开 `#/main/{main_id}`。总览显示时间线。另有任务分解、执行计划、人工决策、代码变更、测试验收、审查、日志和交付报告。浏览器后退可回到原筛选和展开位置。时间线只展示有时间依据的事件，计划仅展示已保存的当前版本。
- 「待我处理」依据当前执行链的人工标记。子任务可以用 `hub_issue` 代码块向主控报告问题，主控通过 `get_task` 或 `wait_task` 获取。子任务上报不会直接进入人工待办。兼容原汇报和独立审查标记。原始问题缺失时保留补充说明入口。
- 在「人工决策」或「待办」处理同一事项。可采纳建议、选择方案、自由输入、追问、拒绝或搁置。L3 操作审批需要手写并勾选确认。拒绝和追问可传回主控，均不授权原操作。
- 答复保存在 Hub 数据目录 `decisions/{main_id}.json`，同一批全部答复后才投递。运行或审查期间显示「等待主控接收」。主控可通过 MCP 领取并确认，已确认的答复不会启动第二个主控。未确认时，正常收尾后由 Runner 检查批次并尝试续接原会话。取消、超时或丢失不自动续跑。会话不可用时可查看失败原因、手动重投。
- Kiro、Codex 和百炼主控可调用 `decision_exchange(questions=[...])` 提交一批 `hub_issue` 对象。同一主控可按顺序处理多批问题，先确认当前批次，再提交下一批。相同问题清单重复提交会返回原批次的确认记录，迟到的确认不会清除新问题。空参查询返回 `pending` 或 `ready`。收到 `answers` 和 `recovery` 后，用 `decision_exchange(ack_batch=...)` 确认批次，再执行授权范围内的工作。重复读取未确认的批次返回相同答复。主控需要主动调用该工具。最终汇报仍可提出新问题。
- 已拆分的任务按明确的 `unit_ids` 和匹配的子任务上报定位。恢复时按清单调用 `delegate_task(retry_of=...)`，沿用原目录、隔离方式、执行者偏好和预算。新子任务可用 `depends_on` 声明已成功的前置任务 ID。仅未完成的显式下游依赖会随上游恢复。已有子任务却无法定位时禁止盲目重派。首次拆解前的业务澄清仍允许主控正常拆分。拒绝和追问不授权重派对应子任务。
- 列表定时刷新，也可手动刷新。查看、搜索和刷新不会修改历史任务。归档只影响显示。

| 接口 | 行为 |
| --- | --- |
| `GET /api/main-tasks` | 每次从任务目录重建索引，先归并再筛选分页。支持 `q`、`project`、`lead`、`state`、`since` 和 `until`（按更新时间，Unix 秒，含起不含止）、`scope=active/archived/all/flagged`、`offset` 和 `limit`（1–100）。默认 active 为全部未归档记录，flagged 为未归档且带历史人工标记。 |
| `GET /api/main-tasks/{main_id}` | 返回主任务及全部尝试、计划、时间线、证据、决策和报告。按 `unit_id` 关联重试，`links` 给出归属依据。规划、主控和审查的 `unit_id` 为空。 |
| `GET /api/main-tasks/{main_id}/events` | 时间升序，支持 `cursor` 和 `limit`（1–200），下一页传回 `next_cursor`。 |
| `GET /api/decisions` | 查询待答复、已搁置和投递失败的事项。归档不撤销待办。 |
| `POST /api/decisions/{decision_id}/responses` | 传 `main_id`、`revision`、`request_id`、`action`、`answer`。动作支持 accept、choose、answer、ask、reject、defer、retry。L3 授权须传 `confirmed: true`。网络重试应复用原请求编号，投递失败后重投使用新编号并沿用已保存答复。 |
| `POST /api/main-tasks/{main_id}/archive` | 提交 JSON `{"archived":true}` 归档，传 false 恢复。只更新 Hub 数据目录中的 `main-archives.json`，重复设置结果一致。 |

列表的 `facets` 返回分页前各状态计数，`project_counts` 返回各项目在当前状态筛选下的数量。状态参数可选 `running`、`attention`、`validating`、`reviewing`、`completed`、`abnormal`、`unverified`。每个主任务的 `units` 为逻辑子任务，`progress` 记录必需数、完成数、运行数、阻塞数和百分比。

列表的 `counts` 和 `exceptions` 是全局对账结果，`total` 是筛选后的主任务数。缺失关联、环和冲突单列，保留原始 ID。任务总记录数应等于已归并执行数加异常数。新任务在元数据里记录身份，旧记录在查询时计算，不做批量回写。回退时直接返回「原始执行列表」，原有 `/api/tasks`、详情链接和 MCP 工具继续可用。

### 配置页：路由与预算

在配置页可调整主控和编码、文档、常规任务的候选顺序，设置随机权重、默认预算和项目预算。独立裁判沿用原有选择规则。保存时提交读取时的 revision，配置已被他人修改则拒绝保存并提示刷新，避免并发覆盖。页面上 revision 缩短显示，提交仍用完整值，见 [KB-011](knowledge/entries/KB-011-config-revision-overflow.md)。规则见 [自动路由](docs/routing.md) 和 [任务预算](docs/budgets.md)。

### 交付与审查口径

- 主任务的 `lead_id` 指向最新一次非自动修复主控，手动续跑会更新这个入口。任务中心和总览沿该入口的自动修复链计算 `delivery`。直接执行和没有主控的规划任务不计入主控交付率。
- 近 7 天的交付按入口创建时间和主控归属统计。正在执行、测试、审查或修复的任务暂不计入分母。其余有交付结论的主任务每个计一次，仅 `passed` 计入分子。未验收、待人工处理及只通过审查但未运行约定测试的任务不计为通过。归档不改变统计。调用次数、耗时和已知费用按每次实际执行的时间累计。
- 执行详情保留原始 `review_id`，`latest_lead_id` 表示本轮执行，`latest_review_id` 和 `review` 表示本轮审查。查看 `review_history` 可追溯之前的轮次。修复尚未产生复审结果时，不再展示上一轮的修改入口。自动返工跳过复审时，原任务显示未验收及跳过原因。手动续跑后，旧执行保留当时的状态并通过 `superseded_by` 指向当前主控，`main_delivery` 显示当前交付结果。

## Kiro 主控任务

- Kiro 在“Kiro 运行目录”（默认 workspace 根目录）运行。你选的目标项目目录会写进 prompt，派发子任务时用作 `cwd`。
- 每次派发 Kiro 任务时，agent-hub 以 `.kiro/agents/orchestrator.json` 为基础，生成本任务专用的 `orchestrator-<task_id>.json`，按配置页的设置收紧权限。任务结束后删除这个文件，并在任务目录里保留一份 `agent.json` 副本。
  - **目录填写格式**：“允许的工作目录”和“只读参考目录”都是每行一个绝对路径，多个目录按回车换行，不要用逗号分隔。保存时会检查目录是否存在。
  - **Kiro 可写范围**：默认“只能写目标项目目录”。也可以改成“所有允许的工作目录”。
  - **只读参考目录**：Kiro 可以用 read、grep、glob 读取，但写入会被拒绝，shell 命令中出现这个路径也会被拒绝（防止 `sed -i`、`cp` 绕过）。只读目录不能和允许的工作目录重叠，否则 worker 能在里面写文件。
- **受保护目录**：在配置页“受保护目录”里设置，默认是 agent-hub 自身（本项目目录）和 Kiro 运行目录下的 `.kiro/`，可以增删或清空。worker 的工作目录不能在受保护目录内，默认也不能是 Kiro 运行目录本身或受保护目录的上级；每个 Kiro 任务的权限配置都禁止写入受保护目录。这样 agent 不能修改限制自己的代码和配置。
- **允许把 Kiro 运行目录作为目标项目目录**：配置页开关，默认关闭。打开后，Kiro 主控任务可以用 Kiro 运行目录（或受保护目录的上级）作为目标，受保护目录仍写进 Kiro 的权限配置；dsh / WorkBuddy 没有可配置的禁止写入列表，始终不放开。
- **git worktree**：worker 的工作目录是 git worktree（或仓库子目录）时，仓库的 git 元数据在工作目录之外。agent-hub 会自动给 dsh / WorkBuddy / 审查员加上 `--add-dir <主仓库>/.git`，否则 worker 的沙箱会拒绝 git 写操作。受保护目录里的 `.git` 不会加。
- **提交**：按编排规则，worker 只改代码不提交，由 Kiro 验收通过后提交。
- **仓库恢复点**：派发主控任务前及主控成功收尾准备送审时，把目标仓库当前的工作区（含未跟踪文件）存成一个提交，分别挂在 `refs/agent-hub/snapshots/<task_id>` 与同名加 `-final` 的引用，不碰工作区、暂存区和分支；每个仓库保留最近 30 个。任务结束后对比：分支被切换、原来的提交丢失（reset/rebase）、派发前就有未提交改动的文件被改动或删除，都会在任务详情顶部显示“仓库状态有变化”，并给出恢复命令（`git switch` / `git restore --source=<快照>`），由你确认后手动执行。
- **系统沙箱**（配置页“用系统沙箱限制 Kiro 的写入”，默认开启）：Kiro 用 macOS `sandbox-exec` 启动，内核层面只允许写可写范围、目标仓库的 git 元数据目录和各 CLI 自己的状态/缓存/临时目录；受保护目录和只读参考目录始终禁止写。Kiro 拉起的 MCP server、dsh、WorkBuddy 继承同样的限制，所以 shell 重定向（`echo x > 文件`）、脚本写文件也被拦住（已实测）。每个任务的规则文件在任务目录的 `sandbox.sb`。关闭沙箱时只剩 Kiro 自己的工具规则，shell 重定向能绕过。并行子工作树由 Hub 在主控目标目录内部创建。
- 权限不使用 `--trust-all-tools`。以下行为在 headless 模式下实测过：
  - 在可写范围内写文件、执行普通 shell 命令、调用 agent-hub 工具：自动放行。
  - 在可写范围外写文件：被拒绝，因为没有人能确认。
  - shell 访问只读参考目录：被拒绝。
  - `rm -rf`：被拒绝。`sudo`、`git push`、`git reset --hard`、全局安装软件、读写 `.env` 也配了同样的拒绝规则。
  - 不要把 `write` 加进 `allowedTools`。否则它会覆盖 `allowedPaths`，workspace 外的写入也会被放行。
- Kiro 中途不能向你提问。需求不清楚时，它会停下来，把问题写在汇报的“需要用户决定的事项”里。
- Kiro 通过 MCP 只能派发 dsh 和 workbuddy，不能再派 Kiro，防止递归。子任务会记录父任务。Kiro 任务结束时（包括超时和取消），它还没结束的子任务会被一并取消。
- 并发分开计数：Kiro 主控任务上限是 `max_kiro_running`（默认 2），dsh 和 workbuddy 的上限是 `max_running`（默认 4）。
- 超时按实际经过的时间计算，包含 Mac 睡眠的时间。

### 超时自动恢复

派发页的“更多选项”可以设置单轮超时和恢复次数。默认最多恢复 2 次，可选 1 次或关闭。网页派发接口使用整数 `timeout_retries`。主控和子任务分别计次，沿用最初的整链预算，每个任务的多轮执行受 `max_timeout_s` 限制。默认单轮 1800 秒时，最多执行三轮。计时包含睡眠，停止进程和收尾可能额外耗时。

- 主控仅恢复可确认的原会话。普通网页 Worker 和主控派发的子任务沿用原目录和输入，先检查已完成的工作。工作目录可以保留文件进度，外部副作用无法自动去重，付款、部署等不可重复操作请关闭自动恢复。
- 取消、待人工答复、无法确认原进程已退出或预算不足时不继续。次数耗尽后转人工核对。恢复后的主控仍需完成原验收和审查。规划、审查、构建及测试命令自身的超时不触发模型重跑。
- 通过主任务时间线和任务详情核对次数及原因。已有终态记录不会自动重跑。排障参见 [KB-020](knowledge/entries/KB-020-timeout-recovery.md)。

## 继续任务和自动续跑

Codex 主控遇到网络中断时，Runner 会尝试在同一个任务内用 `codex exec resume` 续接原会话。不会新建主任务，也不会重置超时上限。

- 只识别当前进程 JSONL 事件中的网络错误，要求有效的会话 ID。正常结束、主动取消、鉴权失败、额度耗尽、普通工具输出和日志静默都不会触发重试。Codex Worker、规划和审查不启用此机制。
- 进程退出时检查最后一条事件。进程仍在运行时，仅在剩余时间不超过 240 秒、连续收到至少两条网络重连错误且没有未结束的工具调用时，才提前结束该次 CLI 进程并尝试续接。最多两次，默认等待 10 秒、20 秒，等待后须剩余超过 60 秒，提前结束进程还要预留 10 秒。到达单轮时限后改用超时恢复策略。
- 续接提供原子任务 ID、状态及已确认答复。原 MCP 归属、工作目录、模型和沙箱配置保持不变。恢复后，对相同目录和相同提示词的重复派发，Hub 会返回已有执行 ID 供查询。改写提示词的重复意图无法通过文本匹配识别。时间线和执行详情展示续接次数及原因。

Kiro 的会话会保存下来。每个 Kiro 任务的第一条消息带有 `【agent-hub 任务 <task_id>】` 标记，agent-hub 据此找到对应的会话。

- **自动续跑**：Kiro 因网络类错误退出（`dispatch failure`、`error sending request`、`having trouble responding` 等）时，runner 用 `kiro-cli chat --resume-id <会话>` 接着原会话继续，最多 2 次，间隔 10 秒、20 秒；离超时不足 60 秒时不再续跑。续跑记录在任务详情的“自动续跑”里。
- **网络中断时不取消子任务**：续跑后的 Kiro 会接着等它们。重试用完仍失败时，任务标记为可继续，子任务也保留。
- **继续这个任务**：任务详情页的按钮。可以补充要求，新建一个任务续接原会话，Kiro 保留之前读过的代码和派发过的子任务。继续时沿用原任务的 agent 名（否则 Kiro 会退回默认 agent），独立审查使用原任务的 git 基线，覆盖所有轮次的改动。
- Kiro 启动时就连不上服务时，CLI 会报“模型不存在”，任务详情会提示检查网络或“Kiro 代理地址”。

### Runner 异常退出后手动接管

主控 Runner 退出但没有写入结果时，任务会显示「丢失」。Hub 不会自动重启。先核对工作目录中的改动、子任务和审查进度，再按待办状态选择入口。

- 没有待确认的人工问题时，打开当前主控的执行详情，点击「继续这个任务」。
- 如果有尚未确认的人工问题，先在待办中答完该批问题。首次答复会保存，显示投递失败后点击「重新投递」。已答复的批次沿用原答案。
- 接管成功会在原主任务下新建一轮执行，续接原会话，移交子任务，并向主控提供已确认的答复和子任务状态。请核对已完成的工作，尤其是异常退出前可能已执行但未回报的操作。

Kiro 优先使用已保存的会话 ID，否则要求会话标题以对应任务标记开头且只匹配一个会话。Codex 使用已记录的会话 ID 或从日志识别原线程，记录冲突时拒绝接管。百炼主控需要任务元数据已有有效会话 ID，首次执行崩溃时可能无法续接。

Hub 在派发锁内复核主控归属、取消状态和运行中的执行或审查，拒绝重复接管。Runner 在任务目录的 `runner-groups.json` 中登记 CLI、重试和验收命令的进程组。原进程组仍存活、处于启动窗口或记录无法核实时，Hub 拒绝接管，不会强行结束进程。对启用登记的新任务，向重叠工作目录或同一 Git 工作区重新派发也会检查失联任务的进程组。旧版没有进程组记录的丢失任务不能直接接管，也不会永久锁住目录。重新派发前需人工确认旧进程已退出。

[异常退出集成测试](tests/test_runner_crash.py) 使用真实 Runner 和模拟 Kiro CLI，验证旧进程存活期间阻止接管和同目录派发，释放后续接原会话并拒绝重复接管。

## 任务链计划

每条主控链（Kiro、Codex 或百炼主控，含续跑和自动修复的所有轮次）有一份由 Hub 维护的计划，存放在链首任务的私有目录 `<home>/tasks/<首个任务 ID>/plan/`：

- `plan.json`：结构化计划，包含目标、补充需求、子任务（执行者、状态、必需或可选、依赖的原失败任务、来源主控、当前负责主控、隔离分支）、进度、验收（项目测试、测试结果、独立审查、交付状态）和交接信息（当前主控、会话、移交记录、待处理子任务、需要用户决定的事项、下一步、最近一轮汇报）。
- `PLAN.md`：同一份计划的可读版本，任务详情页的“执行计划”卡片直接显示它，详情 API 在 `plan` 字段返回结构化内容和 `markdown`。

进度、子任务、验收和交接每次都从真实任务记录重新生成。派发、任务结束和打开详情时刷新，内容没变化时不改写。更新在计划目录的文件锁内完成读取、合并和原子替换，多个进程同时更新时不会丢失内容。续跑、自动修复和 Hub 重启都复用同一份计划。网页“继续这个任务”填写的补充要求同时记在计划和该轮任务的 `meta.json`（`requirement` 字段）里。`plan.json` 损坏时，原文件改名为 `plan.json.corrupt-<时间>` 保留，计划从任务记录重建，详情页会提示。没有 `requirement` 字段的旧记录按“网页续接的内容即补充要求”推断，自动修复的审查意见不算需求。

计划只由 Hub 写入，不写进项目目录，不会出现在 git diff 和独立审查里。直接派发的执行者任务不属于主控链，没有计划。

## 独立审查

Kiro 任务成功、目标目录是 git 仓库且有代码改动时，agent-hub 会自动启动一个审查任务（worker `claude`），由另一个模型家族在新的上下文里审查结果。这样做是为了减少“自己审自己”的偏差：同一个模型给自己的产出打分会偏高（见 NeurIPS 2024《LLM Evaluators Recognize and Favor Their Own Generations》）。

- 审查员默认是 `claude-bailian`（Claude Code 工具，模型走百炼），模型默认 `qwen4-max`，可在配置页“审查员模型”里换（qwen4-max / qwen3.7-plus / qwen3.8-flash）。命令可在配置页“独立审查”里改。建议 Kiro 和审查员用不同家族的模型。
- 审查员只看到原始任务、目标目录、相对派发时基线的 git diff 和新增文件列表，看不到 Kiro 的推理和汇报。派发前就已存在的改动、`__pycache__` 等运行产物不送审。
- 审查员只读：只开放 Read / Grep / Glob，以及 `git diff/log/show/status`、`ls` 和常见测试命令（pytest、unittest、npm test、go test、cargo test），`--permission-mode dontAsk` 下其他命令直接拒绝（已实测 `touch` 被拒）。
- 审查员要输出结构化结论：`pass` 或 `fail`，每个问题附严重程度、文件行号和证据。有 high / medium 问题时一律算 `fail`。
- **审查不通过时自动修复**。可修复的 high / medium 问题交回原主控。Hub 根据成功子任务的 Git 变更记录和本轮送审文件匹配责任子任务。仅唯一匹配的文件允许定向重派，审查员提供的任务 ID 不能直接授权派发。共享文件、目录不一致、无法取得基线等情况交给主控核对。标记为需要人工决定的问题保留在决策卡。
- **返工与复审**。主控按恢复清单处理，必需项未恢复或改动未合入时不能通过。修复后重新执行项目约定测试并独立复审。自动修复默认最多 2 轮，设置为 0 可关闭。相邻两轮驳回问题和文件相同、送审内容未变化、内容回到之前被驳回的版本时提前暂停。手动续接开启新的判断窗口。
- **子任务重试**。同一主控下沿 `retry_of` 连续三次相同错误或五次失败时，暂停该链重试。详情时间线保留原因和执行 ID。短暂没有日志只触发巡检提示，其他任务可继续运行。
- **需要你决定的事项**：Kiro 遇到需要你决定的部分会写进汇报并跳过，先把其余部分做完。这些事项和审查里 `needs_human` 的问题一起显示在任务详情顶部的“需要你决定”卡片里，任务列表标“待你决定”。决定后点“继续这个任务”，把决定写进补充要求。
- 任务详情页显示审查结论和问题列表；也可以手动点“按审查意见继续修改”。
- 审查失败或跳过不会改变 Kiro 任务本身的状态，原因写在详情页。配置页可以关闭审查。

## MCP 工具

| 工具 | 说明 |
|---|---|
| `delegate_task(worker, prompt, cwd, timeout_s?, model?)` | 派发任务给 dsh 或 workbuddy，返回 `task_id`。`model` 可按任务指定模型，必须是 `list_models` 里的值 |
| `list_models()` | 列出 dsh 和 workbuddy 可选的模型和默认模型 |
| `wait_task(task_id, wait_s=45)` | 最多等待 50 秒，任务结束就返回结果 |
| `get_task(task_id)` | 立即返回状态或结果 |
| `cancel_task(task_id)` | 终止 worker 的进程组 |
| `list_tasks(limit=20)` | 列出最近的任务 |
| `check_workers()` | 检查可执行文件、密钥、允许的目录，不调用模型 |

任务状态：`running`、`succeeded`、`failed`、`timeout`、`cancelled`、`lost`。如果 worker 因为没登录而没有任何输出，即使退出码是 0，也会记为 `failed`。

每个任务的日志在 `~/.agent-hub/tasks/<task_id>/`。

## 开发

```bash
uv sync
env -u AGENT_HUB_PARENT_TASK .venv/bin/python -m pytest -q   # 在 Hub 任务里运行时须清除父任务变量（KB-009）
node --test tests/*.test.cjs
```

完整的验收命令与排障方法见 [docs/architecture.md](docs/architecture.md)。

## 已知限制

- 百炼对部分模型的最大输出 token 有上限，例如 `deepseek-v4.1-flash` 不能超过 393216。`cordis.patch.yml` 里 `maxTokens` 设得太大，dsh 会报 400 `invalid_parameter_error`。

- dsh 还处于 developer preview，命令行参数可能随版本变化。当前适配的版本是 0.2.2-rc.5。
- WorkBuddy 的 `acceptEdits` 模式在非交互运行时，需要确认的 shell 命令预计会被拒绝，这一点未实测。
- dsh 和 workbuddy 都是单轮调用。Kiro 任务可以在原会话上继续，见“继续任务和自动续跑”。

## Git 隔离和交付验收

默认情况下，Hub 按 Git 工作树互斥派发。主控可向当前工作树派发子任务，同一工作树的子任务依次执行（冲突时返回错误，需稍后重试）。不同工作树允许并行。此机制只协调由同一 Hub 派发的任务，不能阻止外部编辑器写入。

可在本机 `$AGENT_HUB_HOME/projects.json`（默认 `~/.agent-hub/projects.json`）使用项目绝对路径配置 Kiro。示例为 Python 项目，命令按实际项目调整。

```json
{
  "/absolute/path/to/project": {
    "worktree": true,
    "build": [["uv", "build"]],
    "tests": [["uv", "run", "pytest", "-q"]]
  }
}
```

- 启用 worktree 后从干净仓库根目录启动，同级目录需在允许范围内。每次新任务从 HEAD 创建分支 `agent/<任务ID>` 和目录 `agent-<任务ID>`。继续和自动修复复用该目录。不会复制被忽略的环境文件，也不会自动提交、合并或删除。验收后自行处理分支及目录。
- build 与 tests 格式相同，供 C4 集成阶段使用，见 [集成验收](docs/integration.md)。tests 应配置全量测试。
- tests 为参数数组列表，按顺序在目标目录执行，不经过 shell。只配置可信项目。沿用任务超时和 Kiro 的沙箱配置。首次失败停止，详情显示末尾日志，完整输出在任务目录 validation.log。测试失败后可继续任务，自动修复仅由独立审查触发。
- status 保留单次执行结果，Kiro 的 delivery 汇总审查和后续自动修复。validating、reviewing、fixing 分别代表测试、审查、修复中。passed 表示配置的测试通过且审查通过、关闭或没有变更。reviewed 表示审查通过但未配置测试。unverified 表示缺少验收证据。rejected 表示审查未通过。needs_human 表示需要人工决策。独立审查不占普通 Worker 并发名额。
- 任务开始时用临时 Git 索引记录已跟踪文件内容，未跟踪文件记录摘要。审查只读变动后的未跟踪文件，无法还原其原文。项目配置变更在下次派发时生效。

### C4 集成阶段

主控合并子任务后，Hub 依次检查 Git 分支、合并冲突和文件差异，运行 projects.json 中的 build 和 tests（全量测试）。Hub 复查仓库状态后再交独立裁判做交叉审查。任一步失败都不能标记完成，未合入的改动保留在原分支。没有独立裁判时标为“未终审”。主任务详情展示每一步的证据。规则与字段见 [docs/integration.md](docs/integration.md)。

### C1 调度与 C5 验收

- C1 调度：主控用 MCP `schedule_tasks(tasks, wait_s)` 提交依赖图。调用在 `wait_s` 内没结束就返回当前进度，主控须用空参数续调，直到返回 done。主任务详情的“任务分解”页按层展示调度图，同一主控下排队中的节点可调优先级或插队，运行中的不抢占。详见 [docs/scheduler.md](docs/scheduler.md)。
- C5 验收：单阶段模式在派发或继续时显式填写验收清单，修改清单须写原因并生成新版本。双阶段模式由规划者产出清单，计划校验后冻结，主控不能自行降低标准。主控逐项给出初审证据，独立裁判终审；证据版本与当前清单不符不计入本轮。代码变化后裁判结论标为过期（`review_stale`），即使原结论为通过也不能完成，需重新审查。详见 [docs/acceptance.md](docs/acceptance.md)。

### 并行子任务

在 Hub 启动的 Kiro 会话里，使用 `delegate_task(worker="dsh", prompt="修改 src/main.py", cwd="<主控仓库根目录>", isolate=true)`。无需开启项目级 worktree。Hub 统一处理两层工作树：

- 项目级 worktree 可选，用于隔离不同主控会话。每个并行子任务在当前主控目录的 `.agent-hub-worktrees/<任务ID>` 下从干净 HEAD 创建独立分支。Hub 通过 Git 解析共享的 info/exclude，加入该保留目录的忽略规则。
- 派发结果包含实际 cwd 和 branch。Worker 使用相对路径，不自行提交。主控验收后在子目录提交、在主控目录合并，再运行集成测试。未完成合并时不要宣告任务完成。
- 主控调用 `release_worktree(task_id)` 释放已合入、无遗留文件的子工作树，保留 Git 分支。冲突、任务失败、取消或存在忽略文件时保留现场。没有主控会话或仓库不干净时使用普通串行派发。

### 真实人工决策验收

在项目根目录运行以下任一命令会使用真实模型额度。脚本创建临时 Git 仓库和独立 Hub 数据目录，沿用本机 CLI 配置，启用 Kiro 沙箱。需要 Kiro 工作空间已配置 agent-hub MCP，以及对应主控和百炼裁判可用。

```sh
.venv/bin/python scripts/live_decisions.py --controller kiro
.venv/bin/python scripts/live_decisions.py --controller codex-lead
```

执行者先只读分析，由主控提交一道固定的 L2 演示问题。脚本只对新建主任务中符合预期的题目、选项和子任务编号答复“绿色”。收到答复后，原逻辑子任务重派给 Kiro 实现，Hub 运行测试并交百炼终审。验收核对重派关联、运行输出、裁判、交付状态和剩余待办。脚本保留临时目录，便于诊断失败。只读复核使用 `.venv/bin/python scripts/live_decisions.py --verify <首次输出的临时目录>`，不再调用模型。

### Codex 主控断线验收

`.venv/bin/python scripts/live_decisions.py --controller codex-lead --disconnect` 会消耗模型额度。在上述隔离项目中，测试脚本把首次成功的完成信号替换为断线错误。实际续接仍由原 Codex CLI 执行。验收逐段检查相同会话 ID、每次错误、最终完成事件、任务归属、自动测试和百炼终审。复核已有记录用 `.venv/bin/python scripts/live_decisions.py --verify <临时目录> --disconnect`，不重复调用模型。

### 同轮多批决策验收

`.venv/bin/python scripts/live_multibatch.py` 会消耗 Kiro 和百炼额度。脚本在同类隔离项目中启动一个 Kiro 主控，主控在拆解前依次提交两批固定的 L2 测试问题：标签颜色（蓝色或绿色）和尺寸（小号或大号）。每批确认后才提交下一批。脚本只对题目和选项完全符合预期的批次分别答复“绿色”“大号”，其他问题一律不答复并报错。两批确认后主控一次派发 Kiro worker，测试输出 `PASS 绿色/大号` 后交百炼终审。只读复核使用 `.venv/bin/python scripts/live_multibatch.py --verify <首次输出的临时目录>`，不再调用模型。

**真实终审返工验收**

运行 `.venv/bin/python scripts/live_rework.py` 会消耗 Kiro 和百炼额度。脚本新建临时项目和独立 Hub，由 Kiro 顺序派发加法、减法两个子任务。首次主控成功退出后，脚本只在临时项目的减法函数中注入一次符号错误。百炼独立审查，脚本核对驳回文件、责任子任务、返工范围、重试关联和复审结论，并验证加法文件未变化、负数用例通过、没有剩余待办。运行 `.venv/bin/python scripts/live_rework.py --verify <临时目录>` 可只读复核已有记录。缺陷由仅供该脚本使用的临时 CLI 在退出前注入，项目测试命令只读，见 [KB-012](knowledge/entries/KB-012-c4-rework-injection.md)。

### 真实三 Worker 集成测试

在项目根目录执行 `.venv/bin/python scripts/live_parallel.py`。该脚本使用当前 Kiro、DSH、WorkBuddy 及独立审查配置，会消耗模型额度，需要至少三个可用 Worker 名额、已启用独立审查和允许写入的 Kiro 工作空间。普通 pytest 不会启动此测试。

脚本在工作空间新建 hub-live-* 测试仓库，请 Kiro 同时派发两个 DSH 和一个 WorkBuddy，分别实现加法、减法和示例文档。主控负责在临时仓库提交、合并、运行 check.py 并释放子工作树。监控脚本检查三者运行时间重叠、各分支文件范围、提交合入、工作树释放、工作区状态和独立审查结论。保留测试仓库和分支供复核。输出任务 ID 后可用 `.venv/bin/python scripts/live_parallel.py <主控任务ID>` 再次核验，带 ID 时不会重新派发。监控超时不会终止后台任务。

### Codex Worker

先从运行 Hub 的用户环境执行 `codex login status` 检查本机登录。在网页派发页选择 Codex，指定 Git 项目目录。也可通过 MCP 使用 `delegate_task(worker="codex", prompt="...", cwd="...")`。Hub 使用 `codex exec --json --sandbox workspace-write`，任务通过 stdin 传入。直接任务支持会话续接，任务详情显示 CLI 返回的会话 ID 和 token 统计。只有 CLI 正常退出且 JSONL 包含完成事件和最终消息时才判定执行成功，代码验收仍需独立完成。

网页 Worker 配置支持命令、模型 ID、推理强度和代理，环境变量为 AGENT_HUB_CODEX_CMD、AGENT_HUB_CODEX_MODEL、AGENT_HUB_CODEX_EFFORT 和 AGENT_HUB_CODEX_PROXY。模型及推理强度留空使用 CLI 默认设置。Codex 不自动继承 Kiro 专用代理。

本机 macOS 环境中，Kiro 的子进程启动 Codex 时出现过 app-server 初始化权限错误。出现该错误时使用 Web 直派，不要反复重试。总览中的命令检测不验证登录或嵌套沙箱兼容性。

- `.venv/bin/python scripts/live_workers.py` 使用 Hub 直接并行派发 Codex、DSH、WorkBuddy，检查各自的变更并在独立测试仓库合并。
- `.venv/bin/python scripts/live_parallel.py --codex` 额外验证 Kiro 经 MCP 派发、合并和独立审查。省略 --codex 保留原双 DSH 测试。

两种命令都会调用真实模型并在工作空间保留测试仓库，不推送。
