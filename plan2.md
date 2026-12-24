# Plan2 · agent-orchestrator 架构重构

**状态**　Plan2 完成：17 个计划批次与补充批次 A3.1 均已验收，最终真实多 Agent 验收通过；B4、C3 真实验收待用户决定 Kiro 模型；B4 真实验收待验收（三次未通过，待用户决定 Kiro 模型）（共 17 个计划批次，另加补充批次 A3.1）　｜　**基线**　`097ce72`　｜　**承接**　[Plan1](plan1.md)

本期目标是让维护者能单独修改派发规则、执行流程或某个 Worker，并通过测试证明其他流程保持原有行为。先固定外部行为，逐步迁移实现。每一步都应能独立交付和回退。

## 1. 范围与验收指标

本期保留本地文件存储、进程模型、网页、MCP 工具及已有 Agent。暂缓增加新模型、数据库迁移、微服务拆分和页面改版。发现现有缺陷时，先补复现测试，再单独提交修复，避免和代码搬迁混在一起。

| 指标 | 基线 | 目标 |
|---|---:|---|
| [hub.py](agent_hub/hub.py) | 1760 行，54 个顶层函数 | ≤300 行，保留兼容入口 |
| [delegate](agent_hub/hub.py#L365) | 544 行 | ≤80 行，展示派发顺序和事务边界 |
| [run](agent_hub/runner.py#L58) | 369 行 | ≤80 行，展示进程生命周期和收尾顺序 |
| 直接导入 hub 的生产模块 | 20 | ≤5，仅限迁移期兼容层或入口 |
| 新增普通 Worker | 需修改多处核心流程 | 仅新增适配器、注册和配置，不修改派发与执行流程 |
| 接口兼容 | 网页、MCP、Runner、历史任务 | 已有契约用例全部通过，旧数据无需迁移 |
| 回归测试 | Python 606 项，Node 53 项 | 原有行为全覆盖，新增测试全部通过 |

基线含 `agent_hub/` 顶层 46 个 Python 文件，共 11173 行。所有批次统一用 [scripts/plan2_metrics.py](scripts/plan2_metrics.py) 统计，口径如下，结果记入第 6 节的指标记录。

- 范围：`agent_hub` 包递归统计，含子包。
- 行数：文件物理行数，含空行和注释。
- 函数长度：Python AST 的结束行减起始行加一，含签名、文档字符串和注释，不含装饰器。
- 直接依赖：按文件去重，计入函数内导入和相对导入，不计动态加载、子进程和字符串指定的入口。

行数用于发现职责集中，不能靠压缩格式、移动大函数或删除测试达标。偏离目标时在验收报告说明理由。

## 2. 模块边界与依赖方向

下表是目标归属。先提取职责，再调整目录。已有成熟模块优先复用。

| 目标目录或入口 | 负责内容 | 主要来源 |
|---|---|---|
| `api/` | HTTP、MCP 参数解析、响应和错误映射 | web、server、policy_api |
| `orchestration/` | 派发、规划交接、路由、预算、依赖、调度、返工 | hub、routing、scheduler、budgets、dependencies、stages、failover |
| `agents/` | 适配器接口、注册、各 CLI 的命令、环境、输出和会话恢复 | workers、kiro 相关分支、codex、codex_recovery、bailian、models |
| `execution/` | 启动、等待、停止、超时、失联检测、退出收尾 | runner、runner_guard、lifecycle、sandbox、patrol |
| `tasks/` | 任务记录、状态、归属、主任务投影、计划、进度、时间线 | hub 的读写函数、main_tasks、main_detail、plan、progress、timeline |
| `decisions/` | 问题分级、人工答复、批次、恢复范围、接管、追加需求 | decisions、issues、intervention、live_decisions、recovery、manual、takeover、changes、preferences |
| `quality/` | 验收清单、集成检查、独立审查、交付证据 | acceptance、integration、review、delivery_report、feedback |
| `workspace/` | Git 工作树、文件差异、快照、恢复点 | workspace、snapshot、checkpoints |
| `infrastructure/` | 配置、文件锁、原子写入、时间和进程基础能力 | config、分散的存储与锁工具 |
| `static/` | 页面、路由、共享请求和组件 | app.js 及现有独立脚本 |
| `hub.py`、`runner.py`、`server.py`、`web.py` | 保留原调用方式，转发到新实现 | 现有入口 |

**依赖规则**

- 网页、MCP 和兼容入口调用应用服务。应用服务组合任务、决策、质量、工作区和 Agent 能力。底层模块不能反向导入入口。
- 领域规则接收明确的输入，返回判定或执行计划。落盘、派发、启动进程由调用方完成。Runner 收尾后通过注入的续跑、审查和决策投递接口触发后续工作，避免执行层与编排层互相导入。
- 任务仓库负责记录读写，状态机负责合法转换，主任务投影负责汇总。读取详情和统计不得启动任务或修改记录。
- `workspace.py`、`decisions.py` 与目标包同名。迁移时在同一提交完成模块移位和 `__init__.py` 兼容导出，禁止同名文件与目录并存。保留原有导入、可执行入口和测试替换点。

## 3. 实施批次

### 第一阶段 P0 · 保护现有行为，拆出任务存取

| 编号 | 工作与交付物 | 完成条件 |
|---|---|---|
| A0 | 固定接口样本和回归基线，列出调用方、锁的获取顺序、落盘时点与回滚动作。用脱敏临时目录覆盖旧任务、缺失记录、损坏 JSON、循环引用和跨链访问。 | 保存基线测试结果与依赖清单，网页和 MCP 的关键请求可重复对照。 |
| A1 | 提取 `infrastructure/storage.py` 与 `locking.py`，统一原子写入、文件权限和锁。保留原锁文件、锁粒度和嵌套顺序。 | 并发写入、写入失败、进程中断后无半份记录，不产生第二套锁。 |
| A2 | 提取 `tasks/repository.py`。先迁移路径、元数据、安全读取、结果读取和枚举，再迁移写入。将 PID 存活判断作为可替换依赖。 | 新旧接口读取同一组样本结果相同。非法编号、越界路径和失联进程仍按原规则处理。 |
| A3 | 提取任务归属、会话互斥、交接关系与查询服务。迁移 `get/detail/list_tasks/stats` 和日志读取，逐步消除对 hub 私有函数的引用。 | 归档可逆，历史重试不重复统计，跨任务操作被拒绝，查询无写入。 |
| A3.1 | 补充批次。详情、列表、统计等查询只读，不创建、更新、重命名或修复文件。计划刷新与修复改由派发、Runner 收尾和显式刷新接口完成。 | 查询前后整个数据目录（含计划与巡检目录）的文件内容、修改时间和目录清单不变。损坏和待保存状态在视图中标出。 |

### 第二阶段 P0 · 拆分派发与执行

| 编号 | 工作与交付物 | 完成条件 |
|---|---|---|
| B1 | 建立内部 `DispatchRequest` 和 `DispatchContext`，保留 `hub.delegate(...)` 原签名。提取参数规范化、角色选择、规划模式、验收清单冻结和目录预检。 | 自动、随机、指定、省额、直接执行及双阶段派发与原结果一致。 |
| B2 | 将派发拆成预检、锁内复核、准备工作区、生成启动参数、发布记录、启动 Runner、失败清理。每次只迁移一个完整步骤。 | 并发不超额、同一调度键只派一次、人工占用不被绕过。注入启动失败后，工作树、移交标记和接管凭证恢复到可重试状态。 |
| B3 | 提取进程监管，统一进程组、输出收集、超时、取消、离线识别和中断恢复。保留 `python -m agent_hub.runner <任务目录>`。 | 正常、崩溃、取消、超时、主控丢失均有可核查结果，旧写入者未退出时不能接管。 |
| B4 | 拆分输出解析、子任务收尾、集成验收、终审、结果发布和续接投递。为规划者、主控、执行者和裁判分别测试收尾顺序。 | 退出码为零但缺证据、未合入、测试失败或审查过期均不能完成。确认的需求和决策在正确轮次最多投递一次。 |

特别注意，预算、依赖、归属、恢复范围和工作区占用等会被并发修改的条件，应在原有锁内再次确认。发布记录后启动进程的顺序、失败时已有的清理动作必须保留。不要在持有派发锁时等待模型、长时间测试或终审。

### 第三阶段 P0 · 统一 Agent 适配器

| 编号 | 工作与交付物 | 完成条件 |
|---|---|---|
| C1 | 建立 `agents/base.py`、`registry.py`。从现有 [workers.py](agent_hub/workers.py) 抽取命令和输出契约，逐项记录各角色支持的能力。 | 未注册、不可用、不支持角色或不支持续跑时给出明确错误，禁止静默换模型。 |
| C2 | 先迁移 DSH、WorkBuddy，再迁移百炼、Codex，最后迁移 Kiro。每个适配器单独提交。 | 使用已有 fake CLI 对照命令、输入、环境、退出状态、费用、会话与错误解析。密钥不进入任务 JSON 或日志。 |
| C3 | 将 hub、runner、路由中的 CLI 特例迁入适配器。保留公共预算、隔离、审批、验收和裁判独立性规则。 | 注册一个只用于测试的 Worker 即可完成派发、执行、解析和取消，核心流程无新增按名称判断的分支。 |

建议的最小接口由以下能力组成，具体签名在 C1 通过契约测试确定。

| 接口 | 职责 |
|---|---|
| `capabilities` / `available` | 声明主控、执行、规划、审查和恢复能力，检查命令是否可用 |
| `prepare` | 生成命令、标准输入、临时环境和需要清理的资源 |
| `parse_result` | 统一输出正文、会话标识、错误、已知用量和未知用量 |
| `resume` | 按能力恢复原会话或返回明确的不支持原因 |

### 第四阶段 P1 · 状态、异常与依赖治理

| 编号 | 工作与交付物 | 完成条件 |
|---|---|---|
| D1 | 建立执行状态、子任务进度、主任务交付结论三份状态对照表。集中状态转换和合法性检查，为旧字段提供兼容读取。 | 保留现有状态值和接口含义。重试成功解除对应阻塞，不能覆盖其他失败或待审批。 |
| D2 | 统一内部错误分类、可重试标识、脱敏和用户提示，保留 `HubError`、HTTP 状态码及 MCP 返回格式。 | 参数错误、预算不足、工作区冲突、模型不可用、审批拒绝可独立定位，不再吞掉关键错误。 |
| D3 | 增加基于 AST 的依赖检查，覆盖相对导入和函数内导入。以 A0 清单为起点，迁走一个反向依赖就收紧一次允许列表。 | CI 阻止新增循环依赖、领域模块直接依赖入口、绕过仓库修改任务核心记录。 |
| D4 | 按第 2 节完成目录迁移，验证安装包、静态路径和命令入口。 | 新安装可启动，升级后旧任务可读、可续接，旧入口和脚本可用。 |

### 第五阶段 P2 · 前端与维护文档

| 编号 | 工作与交付物 | 完成条件 |
|---|---|---|
| E1 | 从 1276 行的 [app.js](agent_hub/static/app.js) 提取请求、路由、派发、配置和统计，复用已有主任务与决策组件。 | 原链接可刷新，桌面和窄屏可完成派发、人工答复、失败重投、查看报告和撤销偏好。 |
| E2 | 更新 README，补充模块依赖图、一次派发的时序图、术语表、接入 Worker 示例及排障入口。 | 新维护者能从一条任务编号定位主控、最新执行、子工作树、决策批次和终审证据。 |

## 4. 分配与执行顺序

主线依次为 A0 → A1 → A2 → A3 → A3.1 → B1 → B2 → B3 → B4 → C1 → C2 → C3 → D1–D4 → E1–E2。C1 的接口草案、D3 的依赖基线、E2 的现状文档可在 A0 后并行准备。执行清单以每个编号为一个可回退批次，C2 再按 Worker 拆分。

| 角色 | 责任 |
|---|---|
| Codex | 确认架构边界、验收证据与关键风险，处理明确交接的难题 |
| Kiro 主控 | 按批次拆分、派发、整合和执行回归，维护主任务记录 |
| Kiro Worker | 在隔离工作树实现单一职责，交付测试、变更摘要和回退说明 |
| claude-bailian | 独立检查行为兼容、并发和权限风险，给出可定位的审查证据 |
| 本地自动化 | 执行契约、回归、依赖与安装检查，保留可复核的日志 |

默认使用极致省额模式。不同 Worker 可并行补测试和迁移独立模块。同一批次的 `hub.py`、`runner.py` 或同一个适配器注册文件由一个负责人集成。遇到仓库不干净或隔离失败时保留现场并上报，不能自行改用共享目录。连续失败触发暂停时，交接最小复现、已尝试方案和证据。高风险操作仍需明确审批。

## 5. 验收与回滚

### 必测场景

| 场景 | 验收断言 | 现有测试入口 |
|---|---|---|
| 并行派发与预算竞争 | 不重复派发、不超限、不同任务独立写入 | test_scheduler、test_budgets、test_dependencies |
| 工作区与进程故障 | 启动失败可恢复，旧进程未退出前不能归还，过期预览失效 | test_hub、test_runner_crash、test_runner_guard、test_takeover |
| 人工决策与追加需求 | L2 只投递一次，L3 不复用历史审批，归档隐藏待办，失败重投不重复 | test_live_multibatch、test_decisions、test_changes、test_stages |
| 验收与终审 | 清单保留版本，未合入成果不能完成，复核合入后解除对应阻塞，过期终审无效 | test_progress、test_integration_stage、test_acceptance、test_rework_fixture |
| 角色与费用 | 指定角色不漂移，省额模式无隐式 Codex，未知用量不计为免费，交付率按主任务统计 | test_cost_route、test_saver、test_template_stats |
| 新旧入口与数据 | 原 URL、MCP 参数、命令和旧记录可用，历史归属不串链 | test_web、test_main_tasks、test_workflow_end_to_end，A0 新增兼容用例 |

每批先执行相关测试，合入前执行完整回归。以下命令从项目根目录运行。

```sh
.venv/bin/python -m pytest -q
node --test tests/*.test.cjs
node --check agent_hub/static/app.js
git diff --check
```

D4 另做临时环境安装与启动验证，检查 `agent-hub-web`、`agent-hub-mcp`、Runner、静态文件和本地知识库索引。测试使用独立的 `AGENT_HUB_HOME`，清除继承的 `AGENT_HUB_PARENT_TASK`，避免真实任务污染测试。

### 阶段性真实验收

B4、C3 和最终交付时在临时 Git 仓库复验。复用 [Plan1 订单验收记录](http://127.0.0.1:8765/#/main/20261222-093136-kiro-989e69/report) 的场景，新建任务并保存新证据。该链接只在原本机有效。

1. 六个 Kiro Worker 分别在独立工作树实现六项订单指标。核对并发上限、起止时间和工作树路径。记录实际重叠数，按预算分批时注明，不能将排队计为并行。
2. 主控提出退款口径决策，确认销售额不扣退款、退款单列。样例应显示销售额 210、退款 30。重复提交同一答复不应再次下发。
3. 运行中追加 CSV 导出，预览并确认。只让导出项超时一次，以原任务编号重试。原执行和重试都必须使用独立工作树，六项已通过指标不得重复派发。
4. 比对隔离成果与主仓库，故意保留一次未合入差异验证阻断，再修正并续跑。核对进度、测试和终审一致，主任务无残留待办。
5. 在 Hub 交付报告记录执行编号、重试关系、可复现命令、人工介入、独立审查结论和未知费用。缺少真实验收时标记待验收。

现有 [live_parallel.py](scripts/live_parallel.py) 会调用 Codex、DSH 和 WorkBuddy。仅在明确选择跨模型验证时使用，默认省额验收另建 Kiro 专用脚本。真实验收不得写入业务仓库或更改用户的长期预算设置。

### 回退与完成判定

- 每批提交包含实现、回归用例和迁移说明。记录基线提交、涉及接口、数据兼容范围及回退步骤。独立审查发现阻塞问题时，修正并重新送审。
- 保持旧数据格式可读。新增字段采用兼容默认值。若确需变更存储格式，先在副本验证新旧版本双向读取，另列迁移和恢复方案。
- 回退前停止向受影响入口派发新任务，核对运行中的写入者、已投递决策和工作树。按依赖逆序撤销对应提交，保留原始历史和用户修改。回退后复验读写、续接、审批和工作区互斥。
- 全部批次有测试与审查证据，真实场景通过，兼容入口可用，已知偏差和回退方案可查，方可将 Plan2 标记为完成。

## 6. 实施记录

### A0 已验收

- [调用边界与锁顺序](docs/plan2-boundaries.md) · [依赖快照](docs/plan2-baseline.json) · [HTTP 与 MCP 契约测试](tests/test_plan2_contracts.py) · [本机验收报告](http://127.0.0.1:8765/#/main/20261222-140001-kiro-4fdd42/report)
- Python 从 606 项增至 622 项，Node 53 项，全部通过。新增 15 项接口与历史记录测试、1 项扫描器测试。结合 6 项原有故障演练，专项共 22 项通过。百炼首审指出工具入口和锁说明问题，修订后复审通过。
- 在独立副本依次撤销 `d7fd10f` 和 `7311e05`，文件树与 `aff4347` 一致。生产代码、依赖配置和锁文件未改动。

### A1 已验收

- [写入与锁兼容矩阵](docs/plan2-storage.md) · [16 项新增测试](tests/test_infrastructure.py) · [本机验收报告](http://127.0.0.1:8765/#/main/20261222-143804-kiro-5584b8/report)
- 9 个调用模块共用文件锁和原子写入，保留原锁路径、权限和同步规则。4 个独立进程累计 48 次更新无丢失，替换前中断仍可读取旧内容并再次取得锁。另覆盖临时文件重名、严格权限掩码和网页令牌轮换。
- 首次 Hub 验收缺少测试文件。补齐后续跑，专项 90 项通过，百炼审查通过。审查会话继承父任务变量导致 24 项失败，见 KB-009。独立验收清除该变量后 Python 638 项、Node 53 项全部通过。

### A2 已验收

- 前置修复 `97c74fc` 让缺少 `argv` 的历史任务详情返回空列表，保留原文件。见 [接口用例](tests/test_plan2_contracts.py)。
- [任务仓库](agent_hub/tasks/repository.py) 统一任务目录校验与枚举、元数据和结果读写。Hub 保留原入口与异常类型，Runner 共用仓库，主任务列表和普通列表均跳过目录链接。元数据只在新目录创建一次，结果仍以原子替换发布。
- 进程检查按调用传入。保留 30 秒启动宽限和待答复、续跑信息。非正数 PID 按无效记录处理，避免误将进程组当作存活任务。拒绝指向其他任务的目录链接和重复创建。
- [本机验收报告](http://127.0.0.1:8765/#/main/20261222-152611-kiro-31daf9/report) 记录了首次整合阻断、合入 Worker 原始分支后续跑、专项 62 项和百炼审查通过。审查环境继承父任务变量，受 KB-009 影响的 24 项在独立环境均通过。
- 终审后整理缩进并补 3 项异常 PID 用例。[仓库测试](tests/test_task_repository.py) 与接口、故障专项共 65 项，Python 全量 687 项、Node 53 项均通过。18 组旧版样本输出一致。

### A3 已验收

- 新增 [errors.py](agent_hub/errors.py)（`HubError` 唯一定义，`hub.HubError` 为同一对象）、[tasks/ownership.py](agent_hub/tasks/ownership.py)（移交目标、子任务归属、归属检查、会话互斥）、[tasks/query.py](agent_hub/tasks/query.py)（get、detail、read_log、wait、摘要、列表、统计、人工事项、终审视图）。hub.py 保留原名转发，派发锁内的会话互斥仍经 `hub._status` 注入，原测试替换点有效。
- 20 个生产模块不再引用 `hub._safe_meta`、`hub._status`、`hub._read_meta`、`hub._tail`、`hub._handover_target`，改用 tasks 包。tasks 包和 errors 不导入 hub、runner、server、web，`main_tasks` 在 query 中按函数内导入，避免新增模块级环。hub.py 从 1726 行降到 1359 行。
- Kiro Worker `20261222-192720-kiro-52b029` 完成迁移和 11 项测试后在全量回归阶段超时（见 KB-021）。主控接手修正 patrol 的错误导入，补 [8 项契约测试](tests/test_task_query_contracts.py)：主控链上各查询前后记录不变、移交后旧主控被拒、未回指的移交不生效、会话互斥、归档可逆、续跑链只计一次交付、目录链接拒绝。test_workflow_ui、test_changes 仅把替换目标改到 `tasks.query`。
- 百炼审查 `20261223-094347-claude-ded0e7` 结论无阻塞，采纳 5 条建议：修正失效替换点、解除导入环、收窄豁免范围、常量单一来源、AST 检查改用绝对路径。
- 已知偏差：主控详情经 `plan.view` 刷新 `tasks/<链>/plan/` 派生文件，属基线既有行为，测试中单独豁免。已在 A3.1 改为只读并取消豁免。
- Python 全量 725 项、Node 53 项通过。回退只需撤销本批提交，数据格式未变。

### B1 已验收

- 前置 `860519d` 用 50 组派发输入固定锁外阶段结果，见 [派发矩阵](tests/test_dispatch_matrix.py)。覆盖自动、随机、指定、省额、节省、直接执行、MCP 子任务、双阶段规划和 26 种参数错误。
- 新增 [orchestration/dispatch.py](agent_hub/orchestration/dispatch.py)：`DispatchRequest` 与 delegate 签名一一对应，`DispatchContext` 逐步填充。步骤依次为 `normalize`、`freeze_acceptance`、`select_worker`、`precheck`，`planner_request` 返回双阶段规划者的递归参数，由 hub.delegate 在锁外递归派发。resolve_cwd、check_not_protected、resolve_model、_choose_planner、_inherited_acceptance 随之迁移，hub 保留别名。
- 读取任务记录经 `hub._dispatch_deps()` 在调用时注入 task_path、_status、_safe_meta、check_owner，原测试替换点有效。锁内代码未改，解包锁外改写过的变量后沿用原名，B2 再改为直接读取上下文。delegate 从 558 行降到 377 行，hub.py 从 1359 行降到 1119 行。
- Kiro Worker `20261223-153154-kiro-a7bde7` 只交付了独立的新模块和测试，没有接入 delegate，且改动了错误文案与提示引号，未采用。主控改用脚本把原代码逐字搬入步骤函数，只把局部变量替换为上下文字段，并补 [12 项步骤测试](tests/test_dispatch_prepare.py)，含签名字段对照和不导入入口的 AST 检查。
- 百炼审查 `20261223-172958-claude-a3479a` 逐句核对后无阻塞，采纳 PARENT_ENV 单一来源和去掉锁内未使用的解包两条建议。
- 回归中发现 test_codex_cancel_during_backoff 偶发超时。复现确认是取消信号处理器内 killpg 返回 EPERM 导致 Runner 无结果退出，与本批无关，已单独修复（`f0f5b79`，KB-022）。
- Python 全量 742 项、Node 53 项通过。回退只需撤销本批提交。

### A3.1 已验收

- 起因：A3 记录的已知偏差。查看主控详情会经 `plan.view → update` 刷新、备份或重写 `tasks/<链>/plan/`，巡检视图也会在锁内重建落盘，查询不是只读的。
- [plan.view](agent_hub/plan.py) 改为只读，不取锁、不建目录、不备份。已保存计划与任务记录一致时原样返回；不一致时在内存中按任务记录生成，修订号沿用已保存版本，并标出 `pending_refresh`，文件损坏或未同步时再标出 `damaged`。生成期间如有其他进程写入新修订，按新版本重新判断一次。[patrol.view](agent_hub/patrol.py) 同样只读，损坏时内存重建并标出 `damaged`。
- 落盘与修复只经显式写操作完成：派发结束和 Runner 收尾的计划刷新、巡检 tick 与 notices，以及新增的 `hub.repair_plan` 和 `POST /api/tasks/{task_id}/plan/refresh`。详情页计划卡片在待保存或损坏时显示“保存最新计划”或“修复计划文件”按钮。
- [契约测试](tests/test_task_query_contracts.py) 取消 plan 目录豁免，快照覆盖整个数据目录的文件内容、修改时间和目录清单。在记录未变、记录已变、plan.json 损坏、PLAN.md 损坏、巡检文件损坏五种状态下，调用详情、列表、统计、日志、人工事项、主任务列表与详情和 10 个网页 GET 接口，前后快照一致。恢复旧实现时这 7 项用例全部失败。
- test_hub 的 6 项计划用例和 test_patrol 的 2 项用例原本依赖“查看详情时自动修复”，改为先断言视图只读并标出状态，再显式刷新，原有修复、备份和修订号断言全部保留。
- 百炼审查 `20261223-212326-claude-2c4c40` 结论通过，无阻塞。采纳 5 条建议：并发写入时重新判断、repair_plan 异常范围与 refresh_plan 一致、网页接口断言改为 200、巡检视图容忍缺字段的旧记录、补本节记录。
- 新增 [scripts/plan2_metrics.py](scripts/plan2_metrics.py)，统一第 1 节的指标口径。
- Python 全量 749 项、Node 53 项通过。数据格式未变，回退只需撤销本批提交。

### B2 前置修复

- 起因：hub.delegate 发布 meta.json 后，登记移交或释放人工接管凭证失败时抛出原始 OSError，留下没有 Runner、显示运行中、约 30 秒后变 lost 的记录，期间同一会话不能续跑（KB-024）。
- 发布后的移交、凭证和 Runner 启动放在同一个异常处理中，失败时写入以“Runner 启动失败”开头的失败结果，自动返工次数不计入，再逆序撤销移交、私有原子地恢复凭证、删除 Agent 文件、回收工作树。发布前的文件和记录错误转为“无法准备任务文件”，未发布目录连同 Kiro 执行者的任务级 Agent 配置一起清理。
- [故障注入测试](tests/test_dispatch_faults.py) 覆盖移交写入失败、凭证删除失败、凭证删除后启动失败、Runner 启动失败、工作树创建失败、Agent 文件写入失败、沙箱配置失败，均断言没有运行中记录并能立即重试。修复前 4 项失败。
- 百炼审查 `20261223-213409-claude-2ea93c` 结论通过，采纳 4 条建议：凭证按私有文件原子恢复、清理任务级 Agent 目录、发布前异常范围扩大到 ValueError/KeyError/TypeError、断言失败结果的错误前缀。
- Python 全量 756 项、Node 53 项通过。

### B2 已验收

- 新增 [orchestration/launch.py](agent_hub/orchestration/launch.py)，派发锁内依次执行：`reserve` 复核规划取消与并发名额、生成编号、核对续跑会话与移交对象；`check_budget` 复核整链预算；`check_parent` 复核项目策略、父任务、重复派发、依赖、重试和链上预算；`check_isolation` 复核隔离条件、调度键唯一和写入方式；`prepare_workspace` 处理人工占用、独立工作树、提示词、命令和 Git 写入互斥；`prepare_files` 写任务目录、Agent 配置、恢复点、沙箱和标准输入；`publish` 发布 meta.json；`start_runner` 登记移交、释放凭证并启动 Runner。
- hub.delegate 只保留顺序和事务边界：锁外准备、规划者递归、锁内八步、`pop_all`、锁外刷新计划。B1 的变量解包已删除，步骤直接读写 DispatchContext。
- 迁移用脚本完成，只把跨步骤共享的变量改为上下文字段、hub 模块级函数改为 `deps`。`launch.deps_of(globals())` 每次派发时取 hub 当前值，原有测试替换点和故障注入有效。原 `from . import dependencies as deps` 改名为 `dep_rules`，Runner 启动目录随文件位置改为 `parents[2]`。两处异常包装在各步骤内原样保留，ruff 未报未定义名字。
- 新增 [锁内约束测试](tests/test_dispatch_locked.py)：6 个线程争抢 2 个名额只成功 2 个且被拒请求不留记录，4 个线程用同一调度键只派出 1 个，八个步骤按顺序执行，deps 跟随 hub 替换。派发矩阵、B2 前置故障注入、B1 步骤测试均未修改并通过。
- 百炼审查 `20261223-215926-claude-0f8d8c` 逐句核对后通过，无阻塞。采纳 3 条建议：更新 dispatch 模块说明、删除未使用的导入、两处无关的 previous 改回步骤局部变量。
- 已知遗留：hub.py 中为 deps 和兼容替换点保留的导入会被静态检查判为未使用，C3 迁移适配器后再收紧。
- Python 全量 760 项、Node 53 项通过。

### B3 已验收

- 新增 [execution/supervisor.py](agent_hub/execution/supervisor.py)。`Supervisor` 持有进程组记录、取消标记和当前进程，`on_cancel` 是原 SIGTERM 处理器，`start` 是原集成阶段的启动函数，信号处理器、续接循环和构建测试进程共用同一份状态，原闭包里的 `nonlocal` 全部取消。
- `supervise` 保留原顺序：先装处理器再发布 runner.pid，检查预先取消，启动 worker，按墙上时间等待。Codex 断线续接、Kiro 网络中断续跑、超时有限恢复拆成 `_codex_reconnect`、`_kiro_resume`、`_timeout_retry`。启动前取消或无法启动时写结果并返回退出码，否则返回监管结果交给收尾。`python -m agent_hub.runner <任务目录>` 入口不变。
- stop_group、等待、巡检挂钩、网络错误识别、会话查找、移交撤销等工具与三个常量迁入执行层，runner 用同名导入保留兼容。runner.run 从 409 行降到 244 行，剩余收尾由 B4 拆分。
- 新增 [监管测试](tests/test_supervisor.py) 8 项：启动前取消、无执行权限、正常结束、超时停止进程组、取消信号停止当前进程、取消后启动立即停止、兼容名字、执行层不导入入口。test_runner_stop 的 `KILL_GRACE_S` 替换目标随常量迁到 supervisor。
- 百炼审查 `20261223-222110-claude-6c6d07` 结论通过，无阻塞。采纳 3 条建议：删除迁移后未使用的导入、`sid` 在分支前显式初始化。审查会话没有 shell，等价性为静态核对，全量回归由主控执行。
- Python 全量 768 项、Node 53 项通过。

### B4 代码已验收，真实验收进行中

- 新增 [execution/finish.py](agent_hub/execution/finish.py)，收尾拆成 15 步：`settle_status` 判定初始状态，`parse_worker_output` 解析输出与用量，`apply_recovery` 处理续接失败和规划交接，`judge_review` 处理审查结论与返工，`explain_kiro` 记录会话和网络中断，`collect_issues` 解析问题分级和验收证据，`record_child` 反馈子任务结果，`close_children` 核对必需子任务、未合入成果和调度计划，`integrate` 关闭在线决策并执行集成阶段，`archive_agent` 归档 Agent 配置，`queue_change` 检查追加需求，`request_review` 保存快照并送审，`check_repo` 比对仓库快照，`publish` 写入结果，`deliver` 在发布后投递追加需求和人工决定。
- runner.run 只保留进程生命周期和收尾顺序，从 244 行降到 26 行。跨步骤变量放在上下文 `ctx`，runner 的工具函数经 `_finish_deps()` 在调用时注入，原有 `monkeypatch(runner, ...)` 替换点有效。对 Hub 的 review_stale、after_review、start_review 改为注入的钩子，执行层不再导入 hub。`deliver` 补上 `changes` 的导入，原来由 queue_change 在同一条件下导入。
- 新增 [收尾测试](tests/test_finish.py) 11 项：runner.run 的调用顺序与 `finish.STEPS` 一致，执行者、规划者、主控、裁判四种角色都按顺序走完全部步骤；缺验收证据、子任务未合入时不能完成；审查过期时不返工；追加需求在结果发布后只投递一次且跳过本轮终审；依赖覆盖完整并跟随替换；执行层不导入入口。
- 百炼审查 `20261223-223459-claude-6aa1e5` 结论通过，无阻塞。采纳 3 条建议：依赖与 Hub 钩子分开声明并去掉静默过滤、执行者用例改用非 Kiro 记录以覆盖子任务分支、清理多余空行。
- 新增 [Kiro 专用真实验收脚本](scripts/live_plan2.py)，结果见下一节。
- Python 全量 779 项、Node 53 项通过。

### B4 真实多 Agent 验收

第一次（`live_plan2.py` 受控取消一个指标子任务，未通过，保留现场证据）：

- 主任务 `20261223-224839-kiro-93bccc`，Kiro 主控加 6 个 Kiro Worker，极致省额模式，未调用 Codex。6 个子任务均在独立工作树执行，并发上限 4，实际最多 4 个同时运行，其余排队。
- 退款口径的 L2 决策只出现一次，重复提交同一请求编号返回同一回执，`requests` 中只有一条。运行中追加的 CSV 导出需求在主控恢复运行后预览、确认，主控结束后续接投递。
- 第一轮主控没有按原编号重派被取消的 customers 子任务，直接采用取消任务留下的文件，Hub 以“必需子任务未成功”阻断交付。同时发现 5 个已合入子任务被 `__pycache__` 缓存误判为未整合，修复为 KB-025（`bfb8ef9`、`5e32eb7`）。
- 用户续跑后，主控改派了一个非隔离子任务写同名文件，本轮被判成功并送审。百炼终审 `20261223-230407-claude-80da1d` 判定不通过，指出未按原编号重派、交付文件由主控代写。自动返工一轮后验收项 A1 仍未满足，交付失败。主任务视图始终显示 customers 单元受阻。续跑轮次不核对上一轮失败的必需单元，记为 KB-026，纳入 D1。
- 结论：Hub 的阻断、终审和返工按预期生效，模型未按要求重派，本次真实验收不通过。

第二次（`5e32eb7` 改为 plan2 原定场景：导出子任务首次执行挂起至超时，由 Hub 以原任务编号自动恢复，未通过）：

- 主任务 `20261223-231301-kiro-0838fc`。通过 6 项：只用 Kiro、六项指标各派发一次且隔离成功、实际并发 4 等于上限、决策只下发一次、导出子任务超时一次后以原编号 `969c60` 恢复成功、check.py 未改。第一轮集成与验收通过，因已确认追加需求而跳过本轮终审，交由下一轮。
- 未通过 5 项：续接轮次中主控用 schedule_tasks 隔离派发导出节点，Hub 以“独立工作树需要从干净的仓库根目录启动”拒绝。原因是提示要求主控不提交，第一轮成果未提交。主控改用非隔离派发完成导出，但调度节点保持失败，本轮以“调度计划仍有未成功的节点：export”失败，未进入终审，主任务未交付。记为 KB-027。
- 第三次改为主控每轮验收后提交（`d151316`），脚本逐项输出结论。

第三次（主任务 `20261223-232552-kiro-8b9d49`，未通过）：

- 通过 5 项：只用 Kiro、六项指标各派发一次且隔离成功、实际并发 4 等于上限、决策只下发一次、check.py 未改。主控按要求提交了第一轮成果。
- customers 子任务交付的实现有误，主控在主仓库直接改写而没有返工子任务，Hub 以“customers.py 尚未整合到主工作区”阻断。用户续跑 `20261223-233008-kiro-bec286` 后，主控未做修正就再次报告完成，续跑轮次复核历史未合入成果后再次阻断。追加需求因主控未成功而未投递，导出、超时恢复和终审没有执行。
- 结论：三次真实验收中，Hub 的阻断、复核、续跑与终审均按设计生效，并据此修复 KB-025、记录 KB-026、KB-027。未通过的直接原因是 Kiro 主控（glm-5）多次不按要求返工或重派子任务。是否换用更强的 Kiro 模型重跑需要用户决定，见交付报告。B4 的代码验收不受影响，真实验收标记为待验收。

### C1 已验收

- 新增 [agents](agent_hub/agents/) 包：`Capabilities` 声明主控、执行者、规划者、裁判、可续跑的角色、按任务指定模型、输出中的会话和用量；`Adapter` 约定 `available`、`prepare`、`parse_result`、`resume`；`registry.require` 对未注册、命令不可用、不支持的角色、不支持按任务指定模型、不支持续跑分别抛出明确的 `HubError` 子类，不替换 Agent 或模型。
- 五个内置适配器暂时包装 workers.py 的现有实现，派发和执行流程尚未改用，行为不变。各适配器只对已覆盖的角色生成命令，其余角色明确报“尚未迁入适配器”，避免在 C2 前被误用成只读审查命令。能力表与接口说明见 [plan2-agents.md](docs/plan2-agents.md)。
- [契约测试](tests/test_agents.py) 17 项：从网页派发接口、`stages.PLANNERS`、`routing.reviewer` 的源码读取取值范围核对能力表，按 `resolve_model` 的拒绝文案核对按任务指定模型，用真实格式的输出样本核对会话和用量字段，核对命令、输出解析、续跑命令与原函数一致且续跑可重复调用，验证注册测试专用适配器，并在子进程中确认导入 agents 包不会加载 hub、runner、server、web。
- 百炼审查 `20261223-225250-claude-d48fbc` 结论通过，无阻塞。采纳 10 条建议中的 9 条：prepare 增加角色参数、resume 返回命令和标准输入、Kiro 续跑去重、续跑能力按角色声明、空白模型视为未指定、测试从源码取值、补会话与用量样本、补续跑幂等用例、改为检查传递导入。Codex 未报告用量时写入空字典的问题留到 C2 迁移 Codex 时处理。
- Python 全量 801 项、Node 53 项通过。

### C2 已验收

- 迁移前在 `5e32eb7` 生成 [端到端基线](tests/fixtures/agent_contracts.json)，[对照测试](tests/test_agent_contracts.py) 用假 CLI 跑 14 个用例：DSH、WorkBuddy 的成功、失败、结构化错误、未登录，DSH 的 `--json` 事件流（按任务模型的 `--patch`、Git 工作树的 `--add-dir`、无 final、final 报错），Codex、百炼、Kiro 的成功执行。记录状态、错误、会话、用量、费用、输出和实时日志，检查密钥不写入任务目录，并固定各 Worker 的输出解析和 DSH 实时日志转换样本。
- DSH：命令、`--json` 事件解析、按任务模型的 patch 和实时日志转换迁入 [agents/dsh.py](agent_hub/agents/dsh.py)，共用的提示尾注与 Git 元数据目录查找迁入 [agents/common.py](agent_hub/agents/common.py)，workers.py 保留同名导出并委托。已迁移的适配器对不支持的角色抛 `RoleNotSupported`。百炼审查 `20261223-232321-claude-b9cca0` 结论通过，采纳 5 条建议：补 DSH 事件流端到端用例、补解析分支样本、固定实时日志转换、基线记录生成版本、更新文档字段名。另 1 条（假 CLI 不回显环境变量，无法模拟 Worker 自身泄漏密钥）记为已知限制。Python 全量 803 项、Node 53 项通过。
- 迁移 WorkBuddy 前，在 `3b4d201` 重新生成端到端基线，补 WorkBuddy 的按任务模型、非默认权限模式和 Git 工作树 `--add-dir` 用例，以及缓存用量、多个结果取最后一个、无结果回退、非字典用量等解析样本；另增 [启动命令基线](tests/test_agent_commands.py)，固定五个 Agent 在默认与按任务模型两种配置下的执行者、主控、规划者、裁判命令和标准输入（`055f509`）。
- WorkBuddy：命令与 JSON 结果解析迁入 [agents/workbuddy.py](agent_hub/agents/workbuddy.py)，结果解析函数供百炼复用。百炼审查 `20261224-075321-claude-22c438` 结论通过，4 条建议均已采纳（缓存用量样本、命令变体、解析边界、去掉多余的 noqa）。Python 全量 804 项、Node 53 项通过。
- claude-bailian：主控与执行者命令、只读规划、只读审查、输出解析和 PATH 补全迁入 [agents/bailian.py](agent_hub/agents/bailian.py)，裁判结论解析与审查工具清单迁入 agents/common.py，bailian.py、stages.py、workers.py、hub.py 保留同名入口。迁移前在 `6dc4d84` 重新生成两份基线，补百炼的消息数组、无结果、多模型、结论大小写与严重度规范化、无效严重度、末行等解析样本，以及 Git 工作树下审查、DSH、WorkBuddy 的 `--add-dir` 命令。百炼审查 `20261224-080415-claude-7565d0` 结论通过，采纳 5 条建议：删除重复的续跑函数、清理未使用的导入、仓库根目录单一来源、补解析样本、补 Git 工作树命令。PATH 补全与百炼主控超时续跑的覆盖不足属迁移前已有的空白，记为待补。Python 全量 804 项、Node 53 项通过。
- Codex：codex.py 全部内容迁入 [agents/codex.py](agent_hub/agents/codex.py)，新增只读规划、只读审查命令与适配器，codex.py、stages.py、workers.py 保留兼容入口。为避免 config → codex → agents → config 的导入环，Codex 与百炼的 MCP server 启动目录改为调用时读取 `config.HUB_ROOT`。迁移前在 `fb20fdd` 重新生成基线，补 Codex 裁判命令和带结论、本轮失败、只有中间消息的事件流样本。百炼审查 `20261224-085048-claude-cc1c37` 结论通过，采纳 4 条建议：删除重复的续跑函数、仓库根目录单一来源、补裁判命令基线、补解析样本。各适配器 `environment` 签名统一留到 C3。Python 全量 804 项、Node 53 项通过。
- Kiro：命令、任务级 Agent 配置、主控与返工及续跑提示词、续跑命令、网络错误识别和输出解析迁入 [agents/kiro.py](agent_hub/agents/kiro.py)，终端控制码清理迁入 agents/common.py，workers.py 只保留兼容导出。五个 Agent 全部迁移，注册表直接注册各适配器，删除包装旧实现的 LegacyAdapter 与重复的续跑函数。迁移前在 `d262e14` 重新生成命令基线，补 Kiro 提示词和任务级 Agent 配置（主控与执行者，默认、只写目标目录加只读目录、可写全部允许目录三种配置）。迁移中漏改的函数内相对导入由派发矩阵发现并修正。百炼审查 `20261224-091950-claude-553fbe` 结论通过，采纳 3 条建议：更新接口文档、更新 workers 模块说明、补可写全部允许目录的配置基线。Python 全量 804 项、Node 53 项通过。

### C3 代码已验收

- 执行者相关的特例改由适配器提供：`failure` 识别退出码为零但 CLI 报告失败（DSH 的 finish_reason、WorkBuddy 与百炼的 is_error、Codex 的错误事件与沙箱初始化失败），`environment` 统一构建 Runner 环境（Codex 隔离状态库与代理、百炼补全 PATH），`live_text`、`event_text` 处理运行中日志和 DSH 事件流，`model_field` 声明按任务指定模型的字段，`parse_on_finish` 让 Kiro 主控走专门的汇报解析。收尾、查询、派发和 Runner 环境不再按名字区分执行者。
- 注册表支持 `AGENT_HUB_AGENTS=模块:类名` 加载外部适配器，Runner 子进程继承同一变量。派发校验、预算、路由配置、调度节点、模板偏好、时间线名称、统计和 `check_workers` 的取值范围都来自注册表，MCP 的 `delegate_task` 改为接受字符串并由 Hub 校验。保留名不能注册，加载失败记在 `plugin_errors`，不影响内置 Agent。
- [测试 Worker](tests/echo_agent.py) 只注册不改核心流程，[插件测试](tests/test_agent_plugin.py) 9 项验证网页与 MCP 工具派发、主控子任务、失败钩子、会话记录、列表与统计、取消、routing.json 选中、按任务模型被拒、未知 Worker 与加载失败的报错。[名字判断计数](tests/test_name_branches.py) 固定核心文件中与 Worker 名字比较的次数只减不增：C2 后 76 处，现 56 处，剩余为 Kiro、Codex、百炼在主控、规划、审查和续跑上的流程差异。
- 百炼审查 `20261224-094040-claude-573210` 首轮判定 4 项阻塞：路由按名字取命令字段导致外部 Worker 报错、插件加载异常穿透且被静默吞掉、外部 Worker 按任务指定模型时报 500、MCP 工具参数枚举拒绝外部 Worker。均已修复并补测试。同时采纳 5 条建议：失败钩子在记录用量与会话之后单独隔离、通用超时重跑兼容命令行传提示词的 Worker、拒绝保留名、补插件测试、文档写明外部 Worker 的限制与导入约束。`ctx.status` 改为 `result["status"]` 仅影响 Codex 超时判断，两者在超时时取值相同。
- 真实多 Agent 验收与 B4 一样待用户决定 Kiro 主控模型后执行。
- Python 全量 814 项、Node 53 项通过。

### D1 已验收

- [三层状态对照表](docs/plan2-states.md)：执行状态（单次执行，`running`、`lost` 只推断不写入）、子任务单元进度（`done`、`running`、`blocked` 由单元的执行状态和完成标记派生）、主任务交付结论与任务中心状态，逐项写明来源、含义和规则。取值常量集中在 [tasks/states.py](agent_hub/tasks/states.py)，与 repository、lifecycle、main_tasks 实际使用的取值一致，没有新增或改名。`write_result` 只接受四种终态。
- 修复 KB-026：用户从网页发起的普通续跑轮次收尾时，核对主任务中仍受阻、且不由本轮负责的必需单元，存在时本轮失败并提示按原编号重试。按原单元重试成功只解除该单元；已成功的隔离单元以主工作区实际内容为准；接管续跑、自动返工、决策恢复、人工归还不做这项检查；核对出错时结果照常写出并记录原因。
- [状态测试](tests/test_states.py) 13 项与 [续跑单元测试](tests/test_prior_units.py) 12 项。
- 百炼审查 `20261224-100455-claude-ce82c3` 首轮判定 3 项阻塞：自动返工和决策恢复轮次会被误判失败且无法自救、上一轮失败但已整合的隔离单元被误判未整合、核对异常会让结果写不出来。均已修复并补测试。同时采纳 3 条建议：会话回填逐条容错、文档写明单元进度的派生关系、补全交付结论与任务中心状态的条件。
- Python 全量 837 项、Node 53 项通过。

### D2 已验收

- [错误分类](docs/plan2-errors.md)：`HubError` 新增 `InvalidRequest`、`CapacityExceeded`、`BudgetExceeded`、`WorkspaceConflict`、`ModelUnavailable`、`LaunchFailed`、`ApprovalDenied`，各带分类 `kind` 与可重试标识 `retryable`；Agent 错误也带分类。派发与锁内步骤、恢复范围、依赖和 L3 审批改用对应子类，错误文案不变，派发矩阵原样通过。
- 网页错误正文仍为 `{"error"}`、状态码不变，分类放在响应头 `X-Hub-Error-Kind`、`X-Hub-Retryable`；MCP 返回格式不变。网页、MCP 和写入 `result.json` 的错误都经 `redact` 脱敏。Runner 启动失败保留适配器自身的错误分类，其余记为可重试的启动失败。
- [错误测试](tests/test_errors.py) 13 项：参数错误、并发名额、预算不足、工作区冲突、模型不可用、审批拒绝、启动失败各触发一次真实派发或答复，并核对网页与 MCP 的格式、响应头、脱敏和不误改正常文案。
- 百炼审查 `20261224-110436-claude-3f34de` 首轮判定 3 项阻塞：Runner 启动失败把适配器错误统一改成参数错误、取消接口丢失分类响应头、把非密钥的 `CODEBUDDY_INTERNET_ENVIRONMENT`（值 internal）当作密钥替换。均已修复并补测试。同时采纳 5 条建议：路由与裁判不可用归为 Agent 不可用、依赖的待确认决策归为审批、写入结果时脱敏、脱敏容错与不吞中文、程序错误不再标为可重试。
- Python 全量 850 项、Node 53 项通过。

### D3 已验收

- [依赖检查](tests/test_import_rules.py) 用 AST 扫描生产包，覆盖相对导入和函数内导入，随全量测试执行，规则与现状见 [plan2-dependencies.md](docs/plan2-dependencies.md)。直接导入 hub 的模块（18 个）与导入 runner、server、web 的模块只能减少；agents、tasks、orchestration、execution、infrastructure、errors 不导入入口；模块顶层导入（含顶层 try、if、with 块）无环；计入延迟导入后参与环的 49 个模块只能减少，新模块加入即报错；只有任务仓库能写 `meta.json`、`result.json`，包括先把路径存进变量再写入、写模式的 open、复制、移动和改名。检查器自身的用例确认能找出环和各种写入方式。
- 仓库没有 CI 配置，规则随强制验收的全量 pytest 生效；接入 CI 时运行同一命令即可。
- 百炼审查 `20261224-112000-claude-0ea601` 首轮判定 1 项阻塞：写记录检查漏掉经变量、复制、改名和其他写模式的写入。已补全并在样例中逐一验证。同时采纳 5 条建议：文档不夸大检查范围、如实说明 A0 之后的反向依赖变化、说明 CI 现状、顶层 try 与 if 块中的导入计入导入时依赖、改用包式导入与迭代实现以免全局副作用。
- Python 全量 857 项、Node 53 项通过。

### D4 已验收

- 前置 `a82625e`：codex_recovery、dependencies、main_detail、main_tasks、plan 改为依赖 tasks、errors、infrastructure，直接导入 hub 的模块从 18 个收紧到 13 个。
- 按第 2 节迁移目录，归属与偏离见 [plan2-layout.md](docs/plan2-layout.md)。模块原样移入 api、orchestration、agents、execution、tasks、decisions、quality、workspace、infrastructure，只调整相对导入层级与配置、静态目录的路径；workspace.py、decisions.py 成为同名包的 `__init__`。旧模块名保留兼容入口，经 `sys.modules` 指向同一模块对象，旧导入、测试替换点和 `python -m` 入口不变。scheduler、worker_fallback 直接调用派发入口，暂留顶层。
- 依赖检查与名字判断计数按迁移后的真实模块名归类，数量不变。排障知识库随安装包发布，省额模式在安装环境中也能查询。
- [安装与升级检查](scripts/plan2_install_check.py)：构建 wheel 并在源码目录之外安装运行，`agent-hub-web` 与 `python -m agent_hub.web`、`agent-hub-mcp` 与 `python -m agent_hub.server`、`python -m agent_hub.runner` 均可用，静态文件与知识库随包安装；复制到临时目录的 30 条旧任务记录（31 次执行）都能读出详情，24 条可续跑判断为真，主任务列表可用。scripts 下 11 个脚本均可导入。
- 百炼审查 `20261224-122123-claude-256594` 结论通过，无阻塞（审查任务因超时自动恢复一次后完成）。采纳 2 条建议：安装检查覆盖 `python -m agent_hub.web` 与续跑判断的取值。包内经兼容入口的导入与 README 模块表更新留到 E2。
- 回归中 `test_required_optional_and_retry` 偶发失败一次（“父任务已结束”），单独重跑 3 次与全量重跑均通过，记为待观察。
- Python 全量 857 项、Node 53 项通过。

### E1 已验收

- 1297 行的 app.js 按原有分节逐字拆成经典脚本：[app-core.js](agent_hub/static/app-core.js)（令牌、元素构造、接口请求、提示、格式化）、app-router.js（路由）、app-overview.js（总览与统计）、app-tasks.js（任务中心、执行列表、执行详情）、app-dispatch.js（派发）、app-config.js（配置与编排规则）、app-templates.js（模板统计与编辑），app.js 只负责全部脚本加载后启动路由。路由表改为调用时取值，其余代码未改。主任务详情、决策卡片、追加需求和策略组件原有的独立脚本继续复用。所有响应带 `Cache-Control: no-store`，不会出现新旧脚本混用。
- 原来按源码切片测试 app.js 的 4 个 Node 测试改为读取按 index.html 顺序拼接的脚本（[app_source.cjs](tests/app_source.cjs)），断言未改；新增 [加载测试](tests/app_boot.test.cjs)：按顺序加载全部脚本，路由表的页面函数都已定义，9 个路由刷新后都能渲染且没有脚本错误。
- 无头 Chrome 对比拆分前后 8 个页面的 DOM，除仓库路径和密钥配置这类环境差异外一致。新增 [浏览器验收脚本](scripts/plan2_browser_check.cjs)：临时数据目录加假 CLI，在桌面 1440 与窄屏 390 两种宽度下实际操作页面，完成派发、人工答复、失败后以模板重新派发、打开并刷新交付报告、撤销决策记忆，10 项全部通过，页面没有横向溢出，也没有脚本错误。
- 百炼审查 `20261224-143049-claude-6085c1` 首轮判定 1 项阻塞：缺少五项交互的可复现证据。已用上述浏览器验收脚本补齐。同时采纳 2 条建议：任务中心分节注释随代码移入 app-tasks.js、加载测试的桩元素补齐连接状态以走到数据渲染路径。
- Python 全量 857 项、Node 63 项通过。

### E2 已验收

- [维护说明](docs/architecture.md)：模块依赖图、一次派发的时序图、术语表、接入新 Worker 的示例（适配器与 `AGENT_HUB_AGENTS`）、从任务编号排障与验收命令。README 的目录结构改为按新包说明并指向维护说明，开发一节写明运行测试前清除父任务变量。
- 新增 [locate_task.py](scripts/locate_task.py)：从主控、子任务、审查、规划者中任意一条任务编号，只读地列出主任务与状态、交付结论、各轮主控、当前主控、每个单元的当前执行与工作树分支、决策文件与批次、终审编号与结论、计划文件和网页报告地址。新记录按 `main_id`，旧记录按主任务投影查找，非法或不存在的编号返回错误。在 B4 第三次真实验收的现场数据上核对通过。[测试](tests/test_locate_task.py) 3 项覆盖新记录、无身份字段的旧记录与非隔离子任务、双阶段模式的计划位置和错误编号。
- 百炼审查 `20261224-144924-claude-8e1162` 首轮判定 2 项阻塞：旧记录无法定位主任务、双阶段模式的计划路径错误。均已修复并补测试。同时采纳 5 条建议：时序图步骤顺序、依赖图的真实调用关系、编号错误不抛异常、README 补 docs 与 scripts、插件需可导入的说明。
- Python 全量 860 项、Node 63 项通过。

### 最终交付真实多 Agent 验收（通过）

- 主任务 `20261224-153336-kiro-fb0944`，`scripts/live_plan2.py --label 最终交付`，极致省额模式：Kiro 主控 2 轮（`fb0944`、续接 `f25713`）加 7 个 Kiro Worker，百炼经 Hub 正式审查链路终审 `20261224-155226-claude-a504ce` 结论 pass，全程未调用 Codex。证据见 [plan2-live-final.json](docs/plan2-live-final.json)。
- 11 项检查全部通过：六项指标各派发一次、成功且在独立工作树；实际并发 4，等于上限；退款口径决策只下发一次，重复提交同一请求编号不产生第二条；运行中追加的 CSV 导出预览确认后由续接轮次投递；导出子任务首次执行挂起至超时，以原编号 `524a36` 自动恢复一次后成功，原执行与恢复都在独立工作树；集成测试输出 `PASS 210 30 export`；终审通过且未过期；主任务状态为完成、交付结论 passed、没有残留待办；check.py 未被修改。
- 第一次尝试时主控拿不到 agent-hub 的 MCP 工具：D4 修改 pyproject.toml 后，`uv run` 首次启动要重装 Hub 仓库的 .venv，主控沙箱禁止写入受保护目录。在沙箱外同步一次后重跑通过，记为 KB-028。
- 这次验收同时作为 B4、C3 的真实验收结论：B4 的三次未通过原因是主控未按要求重派或返工（KB-026 已在 D1 修复）、Python 缓存误判未整合（KB-025）和续接轮次仓库不干净（KB-027），修复后的完整场景在此次通过。

### 指标记录

用 `scripts/plan2_metrics.py` 对各提交的 `agent_hub` 统计。基线 `097ce72` 为 Plan2 起点，`87b76a0` 为 A3 开始前。

| 提交 | 批次 | hub.py 行数 | hub 顶层函数 | delegate | runner.run | 直接导入 hub 的模块 | 生产包文件 / 行数 |
|---|---|---:|---:|---:|---:|---:|---|
| `097ce72` | 基线 | 1760 | 54 | 544 | 369 | 20 | 46 / 11173 |
| `87b76a0` | A2 与超时恢复 | 1726 | 54 | 558 | 406 | 22 | 53 / 11500 |
| `1fc8fde` | A3 | 1359 | 54 | 558 | 406 | 18 | 56 / 11687 |
| `d635395` | B1 | 1119 | 51 | 377 | 409 | 18 | 58 / 11857 |
| `521c481` | A3.1 | 1132 | 52 | 377 | 409 | 18 | 58 / 11934 |
| `722c691` | B2 前置修复 | 1150 | 52 | 386 | 409 | 18 | 58 / 11952 |
| `591fe73` | B2 | 795 | 52 | 31 | 409 | 18 | 59 / 12060 |
| `d412670` | B3 | 795 | 52 | 31 | 244 | 18 | 61 / 12131 |
| `4fdab7f` | B4 | 795 | 52 | 31 | 26 | 18 | 62 / 12256 |
| `badf33d` | C1 | 795 | 52 | 31 | 26 | 18 | 65 / 12516 |
| `3b4d201` | C2 DSH | 795 | 52 | 31 | 26 | 18 | 67 / 12565 |
| `5887184` | C2 全部 | 782 | 52 | 31 | 26 | 18 | 71 / 12756 |
| `9317ea8` | C3 | 798 | 53 | 31 | 26 | 18 | 71 / 12909 |
| `33295ca` | D1 | 801 | 53 | 31 | 26 | 18 | 72 / 12994 |
| `c822273` | D2 | 801 | 53 | 31 | 26 | 18 | 72 / 13106 |
| `35571df` | D3 | 801 | 53 | 31 | 26 | 18 | 72 / 13106 |
| `b43b981` | D4 | 801 | 53 | 31 | 26 | 13 | 111 / 13343（含 37 个兼容入口） |
| `a8f4236` | E1 | 801 | 53 | 31 | 26 | 13 | 111 / 13343 |
| E2 提交 | E2 | 801 | 53 | 31 | 26 | 13 | 111 / 13343 |

### 收尾 F1–F5

| 项 | 提交 | 结果 |
|---|---|---|
| F1 MCP 启动 | `ea04371` | Kiro 的 agent-hub 启动改为 `uv run --no-sync`，`scripts/mcp_check.py` 普通与沙箱模式均通过（KB-028） |
| F2 网页服务 | `3b45a0f` | 8765 重启到最新代码，任务记录与结果文件摘要不变；`scripts/web_smoke_check.cjs` 只读巡检 11 个页面通过。F5 修复后再次重启并巡检通过 |
| F3 偶发失败 | `390ebb2` | 父任务夹具改用存活 PID，不改 30 秒宽限期；宽限期调到 3 秒的探针下也通过（KB-029） |
| F4 加强验收 | `13b0765`、`eec131e`、`f962280` | Runner 记录 worker 执行起止时间；`scripts/live_plan2_strict.py` 判定并发峰值、工作树归属、未合入阻断与恢复，`tests/test_live_strict_checks.py` 覆盖正反样例 |
| F5 最终验收 | `212712f`、`50d7ebf`、`5df5f50`、`b1e20dd` | 真实运行暴露三个问题并修复（KB-030、KB-031、KB-032），之后全新一次运行 12 项检查全部通过 |

F5 真实验收：主任务 `20261224-210729-kiro-9e82c2`，Kiro 主控 3 轮（首轮被阻断、整合续跑、追加需求续跑），7 个 Kiro Worker，并发峰值 4（按 worker 执行阶段计算），每个子任务独立工作树并由 Git 证明归属；max_sale 子任务多留的说明文件被 Hub 指出后整合，续跑后集成测试 `PASS 210 30 export`，百炼经 Hub 终审 `20261224-211942-claude-d32cb3` 结论 pass；导出子任务首次超时后以原编号恢复一次成功；全程未调用 Codex。证据见 [plan2-live-strict.json](docs/plan2-live-strict.json)，复核命令 `scripts/live_plan2_strict.py --evidence docs/plan2-live-strict.json`。历史证据 `docs/plan2-live-final.json` 保持不变。百炼对 F1–F5 全部改动的正式终审 `20261224-212636-claude-f9b6d3` 结论 PASS，唯一的 minor（证据文件复现命令含绝对路径）已改为相对路径。

作废的运行：第 1 次所有文件被判未整合（KB-030）；第 2 次续跑无法重做有误的子任务（KB-031）；第 3 次运行中电脑进入睡眠，超时恢复和模型连接失效，导出重试又被注入脚本再次挂起（已改为只挂起第一次执行，运行改用 `caffeinate -i`）；第 4 次只有主任务状态误判为异常（KB-032），修复后现场复核通过，但仍以第 5 次全新运行为准。

### 补丁 F6

复核补充了二进制 PGM 少一个像素的反例。未知后缀、无后缀及含异常 ASCII 控制字符的文件按字节核对。

独立验收（Codex）发现 KB-030 的放宽过宽（P1）：二进制文件缺少末尾 0x0A、文本缺少多个末尾换行都被判已整合。F6 收紧 `workspace._integrated`：默认严格比对，仅对已知文本后缀放过 1 MiB 以内的 UTF-8 文本恰好差单个末尾换行的情况；流式计算摘要，大文件不再整份读入内存（KB-033）。用真实 Git 工作树回归测试覆盖正反场景。用新代码复核 F5 严格验收证据和原始临时仓库现场，结果仍为 PASS。

### 遗留技术债

- hub.py 801 行，目标 ≤300 行。
- 直接导入 hub 的生产模块 13 个，目标 ≤5 个。
- 主控若不带 retry_of 新派子任务，被判未整合的旧编号仍会阻断（KB-031 未解决风险）。
- 真实验收依赖机器不睡眠；合盖或电池模式下 `caffeinate -i` 不能阻止睡眠。
- 待观察：非 UTF-8 文本只差末尾换行时按未整合处理（KB-033 有意从严）。
