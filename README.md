# agent-orchestrator

让 [Kiro](https://kiro.dev) 作为主控 agent：接收任务、拆解，自己完成或派给 worker，最后亲自验收。

当前支持两个 worker：

| worker | 是什么 | 适合 |
|---|---|---|
| `dsh` | DeepSeek Harness（headless profile） | 边界清楚的编码、修 bug、写测试、批量修改 |
| `workbuddy` | 腾讯 WorkBuddy（CodeBuddy CLI） | 文档、报告、数据整理 |

```
你（网页“派发”页）
  │ kiro-cli chat --no-interactive --agent orchestrator
  ▼
Kiro（主控：拆解、派发、验收）
  │ MCP stdio
  ▼
agent-hub（本项目）
  ├─ dsh --profile headless "<prompt>"                    → DeepSeek Harness
  └─ codebuddy -p --output-format json（prompt 走 stdin）  → WorkBuddy
```

有两种用法：

- **网页派发给 Kiro（推荐）**：在网页“派发”页写任务，agent-hub 在后台启动 Kiro。任务详情里能看到 Kiro 的汇报和它派出的子任务。
- **在 Kiro CLI 里对话**：Kiro 按编排规则调用 agent-hub 的 MCP 工具派发任务。

所有任务都异步执行，每个任务在独立的后台进程里运行。重启 MCP server 或网页服务不会中断正在运行的任务。

## 目录结构

| 路径 | 作用 |
|---|---|
| `agent_hub/server.py` | MCP 工具定义 |
| `agent_hub/hub.py` | 派发、查询、等待、取消、并发上限、目录白名单、统计 |
| `agent_hub/runner.py` | 后台执行 worker，处理超时、取消和级联取消，写结果 |
| `agent_hub/workers.py` | 各 worker 的命令行拼装和输出解析；新增 worker 改这里 |
| `agent_hub/models.py` | 读取各 worker 可选的模型列表，供网页下拉框使用 |
| `agent_hub/config.py` | 配置和密钥的读取、校验、保存（每次调用重新读取） |
| `agent_hub/web.py`、`agent_hub/static/` | 网页后端（Starlette）和前端（原生 JS，无第三方依赖） |
| `examples/kiro/` | 需要复制到 workspace 根目录 `.kiro/` 下的 Kiro 配置模板 |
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
| 总览 | 各 worker 是否可用、密钥状态、运行数和上限、近 7 天任务数、成功率、平均耗时、WorkBuddy 费用 |
| 任务 | 按 worker 和状态筛选、搜索任务内容；Kiro 派出的子任务会缩进显示 |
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
- **仓库恢复点**：派发 Kiro 任务前，把目标仓库当前的工作区（含未跟踪文件）存成一个提交，挂在 `refs/agent-hub/snapshots/<task_id>`，不碰工作区、暂存区和分支；每个仓库保留最近 30 个。任务结束后对比：分支被切换、原来的提交丢失（reset/rebase）、派发前就有未提交改动的文件被改动或删除，都会在任务详情顶部显示“仓库状态有变化”，并给出恢复命令（`git switch` / `git restore --source=<快照>`），由你确认后手动执行。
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

## 继续任务和自动续跑

Kiro 的会话会保存下来。每个 Kiro 任务的第一条消息带有 `【agent-hub 任务 <task_id>】` 标记，agent-hub 据此找到对应的会话。

- **自动续跑**：Kiro 因网络类错误退出（`dispatch failure`、`error sending request`、`having trouble responding` 等）时，runner 用 `kiro-cli chat --resume-id <会话>` 接着原会话继续，最多 2 次，间隔 10 秒、20 秒；离超时不足 60 秒时不再续跑。续跑记录在任务详情的“自动续跑”里。
- **网络中断时不取消子任务**：续跑后的 Kiro 会接着等它们。重试用完仍失败时，任务标记为可继续，子任务也保留。
- **继续这个任务**：任务详情页的按钮。可以补充要求，新建一个任务续接原会话，Kiro 保留之前读过的代码和派发过的子任务。继续时沿用原任务的 agent 名（否则 Kiro 会退回默认 agent），独立审查使用原任务的 git 基线，覆盖所有轮次的改动。
- Kiro 启动时就连不上服务时，CLI 会报“模型不存在”，任务详情会提示检查网络或“Kiro 代理地址”。

## 独立审查

Kiro 任务成功、目标目录是 git 仓库且有代码改动时，agent-hub 会自动启动一个审查任务（worker `claude`），由另一个模型家族在新的上下文里审查结果。这样做是为了减少“自己审自己”的偏差：同一个模型给自己的产出打分会偏高（见 NeurIPS 2024《LLM Evaluators Recognize and Favor Their Own Generations》）。

- 审查员默认是 `claude-bailian`（Claude Code 工具，模型走百炼），模型默认 `qwen4-max`，可在配置页“审查员模型”里换（qwen4-max / qwen3.7-plus / qwen3.8-flash）。命令可在配置页“独立审查”里改。建议 Kiro 和审查员用不同家族的模型。
- 审查员只看到原始任务、目标目录、相对派发时基线的 git diff 和新增文件列表，看不到 Kiro 的推理和汇报。派发前就已存在的改动、`__pycache__` 等运行产物不送审。
- 审查员只读：只开放 Read / Grep / Glob，以及 `git diff/log/show/status`、`ls` 和常见测试命令（pytest、unittest、npm test、go test、cargo test），`--permission-mode dontAsk` 下其他命令直接拒绝（已实测 `touch` 被拒）。
- 审查员要输出结构化结论：`pass` 或 `fail`，每个问题附严重程度、文件行号和证据。有 high / medium 问题时一律算 `fail`。
- **审查不通过时自动修复**：审查员给每个问题标 `needs_human`。不需要人决定的 high / medium 问题会自动续接原 Kiro 会话交给它修复（Kiro 先复现再修，审查员也可能误报），修完重新审查，直到通过或达到“审查不通过时自动修复的轮数”（默认 2，0 表示关闭）。需要人决定的问题不交给 Kiro，只记录。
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
uv run pytest -q
```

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
    "tests": [["uv", "run", "pytest", "-q"]]
  }
}
```

- 启用 worktree 后从干净仓库根目录启动，同级目录需在允许范围内。每次新任务从 HEAD 创建分支 `agent/<任务ID>` 和目录 `agent-<任务ID>`。继续和自动修复复用该目录。不会复制被忽略的环境文件，也不会自动提交、合并或删除。验收后自行处理分支及目录。
- tests 为参数数组列表，按顺序在目标目录执行，不经过 shell。只配置可信项目。沿用任务超时和 Kiro 的沙箱配置。首次失败停止，详情显示末尾日志，完整输出在任务目录 validation.log。测试失败后可继续任务，自动修复仅由独立审查触发。
- status 保留单次执行结果，Kiro 的 delivery 汇总审查和后续自动修复。validating、reviewing、fixing 分别代表测试、审查、修复中。passed 表示配置的测试通过且审查通过、关闭或没有变更。reviewed 表示审查通过但未配置测试。unverified 表示缺少验收证据。rejected 表示审查未通过。needs_human 表示需要人工决策。独立审查不占普通 Worker 并发名额。
- 任务开始时用临时 Git 索引记录已跟踪文件内容，未跟踪文件记录摘要。审查只读变动后的未跟踪文件，无法还原其原文。项目配置变更在下次派发时生效。


### 并行子任务

在 Hub 启动的 Kiro 会话里，使用 `delegate_task(worker="dsh", prompt="修改 src/main.py", cwd="<主控仓库根目录>", isolate=true)`。无需开启项目级 worktree。Hub 统一处理两层工作树：

- 项目级 worktree 可选，用于隔离不同主控会话。每个并行子任务在当前主控目录的 `.agent-hub-worktrees/<任务ID>` 下从干净 HEAD 创建独立分支。Hub 通过 Git 解析共享的 info/exclude，加入该保留目录的忽略规则。
- 派发结果包含实际 cwd 和 branch。Worker 使用相对路径，不自行提交。主控验收后在子目录提交、在主控目录合并，再运行集成测试。未完成合并时不要宣告任务完成。
- 主控调用 `release_worktree(task_id)` 释放已合入、无遗留文件的子工作树，保留 Git 分支。冲突、任务失败、取消或存在忽略文件时保留现场。没有主控会话或仓库不干净时使用普通串行派发。

### 真实三 Worker 集成测试

在项目根目录执行 `.venv/bin/python scripts/live_parallel.py`。该脚本使用当前 Kiro、DSH、WorkBuddy 及独立审查配置，会消耗模型额度，需要至少三个可用 Worker 名额、已启用独立审查和允许写入的 Kiro 工作空间。普通 pytest 不会启动此测试。

脚本在工作空间新建 hub-live-* 测试仓库，请 Kiro 同时派发两个 DSH 和一个 WorkBuddy，分别实现加法、减法和示例文档。主控负责在临时仓库提交、合并、运行 check.py 并释放子工作树。监控脚本检查三者运行时间重叠、各分支文件范围、提交合入、工作树释放、工作区状态和独立审查结论。保留测试仓库和分支供复核。输出任务 ID 后可用 `.venv/bin/python scripts/live_parallel.py <主控任务ID>` 再次核验，带 ID 时不会重新派发。监控超时不会终止后台任务。
