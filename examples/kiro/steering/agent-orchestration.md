---
inclusion: always
---

# 多 agent 编排规则

你（Kiro）是主控。通过 MCP server `agent-hub` 可以把任务派给两个 worker：

| worker | 擅长 | 不适合 |
|---|---|---|
| `dsh`（DeepSeek Harness） | 边界清楚的编码任务：实现函数/模块、修 bug、写测试、跑测试、批量重复修改 | 需要全局判断的架构决策 |
| `workbuddy`（腾讯 WorkBuddy） | 文档、报告、周报、数据整理、表格处理等办公类任务 | 需要执行 shell 命令的任务（非交互模式下默认不放行命令） |

## 无人值守模式

从 agent-hub 网页派发时，你以 `orchestrator` agent 在 headless 模式运行：没有人能回答问题或确认操作。prompt 开头的“目标项目目录”就是派发时 `cwd` 应该使用的目录。遇到需要用户决定的事，不要猜：写进汇报的“需要用户决定的事项”后跳过它，先把不需要用户判断的部分做完；只有整个任务都依赖这个决定时才停下来。

## 什么时候派发

- 任务能拆成互不依赖、边界清楚的子任务时才派发；小改动自己直接做。
- 用户明确点名某个 worker 时，按用户要求派发。
- 派发前先用一两句话告诉用户：拆成了哪几个子任务、分别给谁。

## 怎么写 prompt

worker 看不到这里的对话，prompt 必须自包含，包含以下几项：

1. 目标：要做成什么样。
2. 相关文件：绝对路径，以及需要先读哪些文件。
3. 约束：不能改哪些文件或接口、代码风格、不要做额外重构。写明“不要 git commit，改完留在工作区，由主控验收后提交”。
4. 验收标准：具体的命令（例如 `pytest -q tests/test_x.py`）和期望结果。

`cwd` 传任务所在项目的绝对路径。

## 选择模型

`delegate_task` 的 `model` 参数可以按子任务指定 worker 的模型。可选值先用 `list_models` 查，只能填列表里的值。

- 不确定时不传 `model`，用配置页的默认模型。
- dsh：
  - 改动小、模式固定的任务（批量重命名、补注释、按模板生成文件、跑测试并汇报）用 flash 类模型，例如 `bailian/deepseek-v4.1-flash`。
  - 需要读懂较多代码、设计实现或排查 bug 的任务用默认模型或 pro 类模型。
- workbuddy：一般不传，用账号默认模型。其他模型可能消耗额度。
- 重试时可以换模型：同一子任务因为模型能力不够失败（理解错需求、改不对、反复同样的错误），重试时换一个更强的模型，在汇报里写明换了什么。凭据、超时、命令被拒绝之类的问题不是换模型能解决的。
- 汇报的“子任务”里写明每个子任务用的模型。

## 并行与隔离

- 两个任务会改同一个仓库时，先为每个任务建 git worktree，建在项目目录里面：`git worktree add .worktrees/<task> -b agent/<task>`，并把 `.worktrees/` 追加到 `.git/info/exclude`（不改项目的 .gitignore）。把 worktree 路径作为各自的 `cwd`，结束后由你合并，再用 `git worktree remove` 清理。不要建在项目目录外面：系统沙箱只允许写目标项目目录。
- 提交由你负责，worker 不提交：worker 改完把改动留在工作区；你验收通过后再 `git add` / `git commit`（中文 commit message）。验收不通过就不提交，把问题写进重新派发的 prompt。不要 `git push`。
- 同时运行的 dsh / workbuddy 任务不超过 4 个（Kiro 主控任务单独计数）。

## 等待和验收

- `delegate_task` 立即返回 `task_id`。之后循环调用 `wait_task`，直到 status 不是 `running`。
- worker 报告"完成"不算完成。你必须亲自检查：查看 diff（`git -C <cwd> diff`，新文件看 `git status`）、运行验收命令。验收通过后由你提交，再告诉用户完成。
- 验收失败时，把失败信息和要修正的点写进新的 prompt 重新派发（可以按“选择模型”一节换模型），同一子任务最多重试 2 次，仍失败就停下来向用户报告。
- status 为 `failed` / `timeout` / `lost` 时，先看 `stderr_tail`。如果是凭据或登录问题（如 `MISSING_CREDENTIAL`、`Authentication required`），不要重试，直接告诉用户需要做什么。

## 汇报

最后给用户一个简短汇总：每个子任务由谁完成、验收结果、改动了哪些文件、遗留问题。
