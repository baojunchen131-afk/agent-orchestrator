# agent-orchestrator 维护说明

面向维护者：模块怎么分、一次派发怎么走、术语、怎么接入新 Worker、出了问题从哪里查。Plan2 各批次的设计细节见 [plan2.md](../plan2.md) 与 `docs/plan2-*.md`。

## 模块依赖

```mermaid
flowchart TD
  subgraph 入口
    web[api/web<br>网页 HTTP]
    server[api/server<br>MCP 工具]
    hub[hub<br>兼容入口与应用服务]
    runner[runner<br>python -m agent_hub.runner]
  end
  subgraph 编排
    dispatch[orchestration/dispatch<br>锁外：参数、角色、规划、预检]
    launch[orchestration/launch<br>锁内：复核、工作区、发布、启动]
    routing[orchestration/routing、budgets、dependencies、stages、failover]
    scheduler[scheduler<br>DAG 批量派发]
  end
  subgraph 执行
    supervisor[execution/supervisor<br>进程组、等待、续接、超时恢复]
    finish[execution/finish<br>收尾 15 步]
  end
  agents[agents<br>适配器与注册表]
  tasks[tasks<br>仓库、归属、查询、状态、主任务投影]
  decisions[decisions<br>问题分级、人工答复、恢复、接管、追加需求]
  quality[quality<br>验收、集成、审查、交付报告]
  workspace[workspace<br>工作树、快照、恢复点]
  infra[infrastructure<br>配置、锁、原子写入]

  web --> hub
  server --> hub
  scheduler --> hub
  hub --> dispatch
  hub -->|依次调用| launch
  launch -->|启动子进程| runner
  runner --> supervisor
  runner --> finish
  finish -->|注入的钩子：送审、返工| hub
  dispatch --> agents
  launch --> agents
  supervisor --> agents
  finish --> agents
  dispatch --> routing
  launch --> tasks
  launch --> quality
  launch --> routing
  tasks --> routing
  finish --> quality
  finish --> decisions
  decisions --> hub
  hub --> tasks
  tasks --> infra
  agents --> infra
  launch --> workspace
```

规则由 [tests/test_import_rules.py](../tests/test_import_rules.py) 检查（见 [plan2-dependencies.md](plan2-dependencies.md)）：agents、tasks、orchestration、execution、infrastructure、errors 不导入入口；模块顶层导入无环；直接导入 hub 的模块只能减少（现为 13 个，多为 decisions 下需要派发或续跑的模块）；只有 `tasks/repository.py` 写 `meta.json` 和 `result.json`。旧的顶层模块名（如 `agent_hub.web`、`agent_hub.config`）是兼容入口，指向迁移后的同一模块，见 [plan2-layout.md](plan2-layout.md)。

## 一次派发的时序

```mermaid
sequenceDiagram
  participant U as 网页 / MCP
  participant H as hub.delegate
  participant D as dispatch（锁外）
  participant L as launch（派发锁内）
  participant R as Runner 进程
  participant S as supervisor
  participant F as finish
  U->>H: delegate(worker, prompt, cwd, ...)
  H->>D: prepare：参数规范化、验收清单冻结、执行者选择、目录与模型预检
  alt 双阶段规划
    D-->>H: planner_request → 先派只读规划者，规划完成后启动监工
  end
  H->>L: reserve → check_budget → check_parent → check_isolation
  H->>L: prepare_workspace → prepare_files → publish（写 meta.json）
  H->>L: start_runner：登记移交、释放接管凭证、启动 Runner
  L-->>H: 失败时写失败结果并逆序回滚
  H-->>U: task_id（status=running）
  R->>S: 写 runner.pid，启动 worker 进程组，等待
  S-->>S: 断线续接、网络中断续跑、超时按原编号恢复
  R->>F: settle_status … close_children … integrate … request_review
  F->>F: publish：写 result.json
  F-->>H: deliver：投递追加需求和人工决定（续跑由 hub.continue_task）
```

派发锁是 `<Hub 数据目录>/tasks/.lock`。锁内只做文件检查和启动进程，不等待模型、测试或终审。

## 术语

| 术语 | 含义 |
|---|---|
| 主任务（main） | 用户发起的一件事，`main_id` 是首个主控（或规划者）的任务编号；续跑、返工、子任务、审查都属于同一主任务 |
| 执行（task / attempt） | 一个任务目录 `tasks/<编号>/`，一次 CLI 运行；编号格式 `日期-时间-worker-随机` |
| 主控（lead） | 拆解、派发、整合、验收的 Agent（Kiro、Codex、百炼）；`agent_root` 串起同一条主控链的各轮 |
| 执行者（worker） | 完成具体子任务的 Agent；`parent_id` 指向派发它的主控 |
| 规划者（planner） | 双阶段模式下先只读给出计划的 Agent |
| 裁判（review） | 独立审查主控交付的 Agent，必须与作者不同模型家族；`review_of` 指向被审查的主控 |
| 单元（unit） | 同一逻辑子任务，`unit_id` 串起原执行和 `retry_of` 重试 |
| 移交（handover / adopts） | 主控中断后续跑，新一轮接管上一轮的子任务 |
| 决策批次（batch） | 主控一次提交的一组人工决策，答复按批投递 |
| 恢复范围（recovery scope） | 自动返工、决策恢复时允许重派的单元 |
| 交付结论（delivery） | `lifecycle.delivery` 沿主控、审查、返工得出，见 [plan2-states.md](plan2-states.md) |
| 适配器（adapter） | 一个 Agent 的命令、输出解析、环境和续跑实现，见 [plan2-agents.md](plan2-agents.md) |

## 接入新 Worker

```python
# myagents/echo.py
from agent_hub.agents.base import Adapter, Capabilities, Parsed, Prepared


class EchoAdapter(Adapter):
    name, label = "echo", "Echo"
    capabilities = Capabilities(worker=True, session_ids=True)
    prepare_roles = ("worker",)

    def command(self, settings):
        return ["/usr/local/bin/echo-cli"]

    def prepare(self, prompt, settings, *, role="worker", cwd=None, **options):
        self.check_role(role)
        return Prepared(argv=[*self.command(settings), "--json"], stdin=prompt)

    def parse_result(self, stdout):
        ...  # 返回 Parsed(text=正文, extra={"session_id": ..., "usage": {...}})

    def failure(self, parsed, result, meta, task_dir):
        if parsed["extra"].get("is_error"):
            result.update(status="failed", error="echo 报告失败")
```

```bash
# myagents 需要可导入：放在启动目录下，或加入 PYTHONPATH
PYTHONPATH=/path/to/plugins AGENT_HUB_AGENTS=myagents.echo:EchoAdapter agent-hub-web
```

注册后网页与 MCP 都能派发 `worker="echo"`，执行、解析、列表、统计和取消不需要改核心流程。外部 Worker 只能作执行者；加载失败显示在 `check_workers` 的 `plugin_errors`。完整示例见 [tests/echo_agent.py](../tests/echo_agent.py)。

## 从一条任务编号排障

```bash
.venv/bin/python scripts/locate_task.py <任务编号>          # 可以是主控、子任务、审查中的任意一条
.venv/bin/python scripts/locate_task.py <任务编号> --json
```

新记录按 `main_id` 定位，旧记录按主任务投影中的执行归属查找。输出主任务编号与状态、交付结论、各轮主控、当前主控、每个单元的当前执行与工作树分支（隔离子任务为 `agent/<编号>`，目录在项目的 `.agent-hub-worktrees/<编号>`）、决策文件与各批次、终审编号与结论、计划文件和网页报告地址。只读，不修改任何记录。

常用的直接查看：

| 想看什么 | 位置 |
|---|---|
| 一次执行的输入、命令、结果 | `tasks/<编号>/meta.json`、`result.json`、`stdout.log`、`stderr.log` |
| 主任务的计划与交接 | `tasks/<主控链根>/plan/PLAN.md` |
| 人工决策与批次 | `decisions/<main_id>.json` |
| 追加需求 | `changes/<main_id>/changes.json` |
| 巡检记录 | `tasks/<主控链根>/patrol/patrol.json` |
| 网页 | `#/main/<main_id>`（详情）、`#/main/<main_id>/report`（交付报告）、`#/tasks/<编号>`（单次执行） |

已知故障按报错原文或现象查 [knowledge/README.md](../knowledge/README.md)：

```bash
rg -n -i "报错原文" knowledge/
```

## MCP 启动与依赖同步

Kiro 通过 `.kiro/settings/mcp.json` 与 `.kiro/agents/orchestrator.json` 中的 `uv run --no-sync --directory <Hub 仓库> python -m agent_hub.server` 启动 Hub 的 MCP 工具（模板见 `examples/kiro/`）。`--no-sync` 让启动不再检查和同步虚拟环境：主控运行在沙箱里，Hub 仓库不可写，同步会让 MCP 启动失败（KB-028）。

以下情况需要在沙箱外的终端里手动执行一次 `uv sync --locked`（依赖有意升级时用 `uv sync`），然后用 `scripts/mcp_check.py` 确认：

- 拉取或修改了 `pyproject.toml`、`uv.lock`；
- 新建或删除了 `.venv`，或升级了 Python；
- `scripts/mcp_check.py` 报告启动失败或缺少工具。

只改 `agent_hub/` 下的源码不需要同步，项目以可编辑方式安装。

```bash
.venv/bin/python scripts/mcp_check.py            # 按 mcp.json 启动，发现工具并做只读查询
.venv/bin/python scripts/mcp_check.py --sandbox  # 在主控同类沙箱中启动
```

## 重启网页服务

网页服务只提供页面和接口。Runner 是独立进程（新会话启动），调度器由主控调用 `schedule_tasks` 驱动，自动续跑与超时恢复在 Runner 内完成，所以重启网页不会中断运行中的任务。重启前仍建议确认没有运行中的任务：

```bash
lsof -tiTCP:8765 -sTCP:LISTEN                          # 当前服务进程
.venv/bin/python -c "from agent_hub import config, hub; s=config.load_settings(); print([t['task_id'] for t in hub.list_tasks(s, limit=5000) if t['status']=='running'])"
kill -TERM <进程号>
env -u http_proxy -u https_proxy -u all_proxy nohup uv run --no-sync agent-hub-web > ~/.agent-hub/web.log 2>&1 &
node scripts/web_smoke_check.cjs                       # 只读逐页检查，记录脚本错误和失败的请求
```

访问令牌保存在 `~/.agent-hub/web-token`，重启后不变。

## 验收命令

```bash
env -u AGENT_HUB_PARENT_TASK .venv/bin/python -m pytest -q
node --test tests/*.test.cjs
node --check agent_hub/static/app.js
git diff --check
.venv/bin/python scripts/plan2_metrics.py            # 代码指标
.venv/bin/python scripts/plan2_install_check.py      # 打包安装与升级
node scripts/plan2_browser_check.cjs                 # 桌面与窄屏的页面操作
.venv/bin/python scripts/mcp_check.py --sandbox      # 按 Kiro 配置启动 MCP 并列出工具
node scripts/web_smoke_check.cjs                     # 只读巡检正在运行的 8765 网页
```

## 真实多 Agent 验收（加强版）

`scripts/live_plan2_strict.py` 在临时 Git 仓库里跑订单报表场景：Kiro 主控加至少 7 个 Kiro Worker，百炼经 Hub 正式审查链路终审，不调用 Codex。用 Kiro 命令外包脚本注入两种故障：导出子任务第一次执行挂起至超时，max_sale 子任务成功后在工作树多留一个文件。

- 并发按 Runner 写入 result.json 的 `timing.worker_started_at` / `worker_exited_at` 计算，峰值需在 2 到并发上限之间，纯串行判失败。
- 隔离逐个核对子任务工作目录唯一、不是主仓库、位于 `<项目>/.agent-hub-worktrees/` 下，并由 `git worktree list` 或 `agent/<编号>` 分支证明。
- 未合入阻断：首轮主控必须失败并指出 max_sale 子任务的说明文件；测试程序按 Hub 给出的原因续跑，续跑后集成测试和终审重新生效。

判定是纯函数 `evaluate(facts)`，`tests/test_live_strict_checks.py` 覆盖正反样例。结果写入 `docs/plan2-live-strict.json`（不覆盖历史的 `docs/plan2-live-final.json`），失败时退出码为 1。

```bash
caffeinate -i env -u AGENT_HUB_PARENT_TASK .venv/bin/python scripts/live_plan2_strict.py --label F5
.venv/bin/python scripts/live_plan2_strict.py --verify <临时目录>              # 现场复核
.venv/bin/python scripts/live_plan2_strict.py --evidence docs/plan2-live-strict.json  # 凭证据复核
.venv/bin/python scripts/live_plan2_strict.py --resume <临时目录>              # 测试程序中断后续跑
```

运行期间系统不能睡眠，睡眠会冻结计时，让超时恢复和模型连接失效。
