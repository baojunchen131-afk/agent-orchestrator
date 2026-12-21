# 独立集成阶段（C4）

主控 Runner 成功收尾（子任务已停止并核对整合）后、启动独立审查前，执行集成阶段（`agent_hub/integration.py`）。任一检查失败时，主控状态改为失败，不送审、不交付，仓库保持原样供排查。

## 配置

`~/.agent-hub/projects.json` 新增可选 `build`，格式同 `tests`（命令参数数组的列表）：

```json
{"/path/to/project": {"build": [["npm", "run", "build"]], "tests": [["npm", "test"]]}}
```

构建全部成功后才运行全量测试。命令复用任务的沙箱（`sandboxed`）、RunnerGroups 进程组记录、任务截止时间和取消信号。输出分别写入 `build.log` 和 `validation.log`。

## 检查顺序

1. 子任务整合：沿用 `_finish_children` 的结果（未停止、未成功、未整合）。
2. 仓库状态（Git 项目，只读）：分支是否相对派发时被切换、是否有未解决冲突或进行中的 merge/rebase、相对 `git_base` 的文件差异（含未跟踪文件）。非 Git 项目记为 skipped；派发时是 Git 但现在读不到仓库则失败。
3. 构建：未配置时为 skipped。
4. 全量测试：未配置时为 skipped，且不写 `validation`，不会伪造通过。
5. 验收后复查：构建或测试运行后再读一次仓库状态，分支、冲突或文件差异发生变化即失败。

## 结果字段

`result.json` 顶层新增：

```json
"integration": {
  "status": "passed | failed | skipped",
  "branch": "main",
  "files": ["相对目标目录的路径"],
  "checks": [{"name": "构建", "status": "passed", "detail": "1 条构建命令通过"}],
  "error": ""
}
```

`checks` 和 `error` 只写序号、退出码等简短中文说明，不写命令参数。构建输出只保留在本地 `build.log`，不写入结果，避免泄露秘密。

`integration.status`：任一检查失败为 `failed`；全量测试实际通过且无失败为 `passed`；未配置测试（或测试未运行）且无失败为 `skipped`。各单项 `checks` 仍显示实际结果。构建失败时测试记为 skipped，不写 `validation`。

## 取消与异常

- 构建、测试命令启动后即成为 Runner 取消信号的目标，取消时立即停止当前命令进程组，不再运行后续命令，状态为 `cancelled`，不送审。
- 派发时已记录 `git_root`、`git_base` 或 `integration_branch` 的任务，集成时读不到 Git 仓库即判失败，不按非 Git 放行。
- 日志无法打开时对应检查记为失败（“日志无法写入”）；集成阶段意外异常时 `integration.status` 为 `failed`，只记录异常类型，Runner 照常写出 `result.json`。

## 兼容

- `validation`、`validation_tail`、测试失败时的 `error` 文案、`review_id` / `review_skipped` 和独立交叉审查流程保持不变。
- 主控未成功或等待人工决策（`review_skipped`）时，集成阶段只记录 skipped。
- 旧任务没有 `integration` 字段，交付判定不变。旧任务没有 `integration_branch` 时回退到 `snapshot.branch`；两者都没有时，分支检查记为 skipped。
- `lifecycle.delivery` 遇到 `integration.status == "failed"` 判为 failed。

## 回退

删除 `projects.json` 中的 `build` 即不再构建。代码回退只需恢复 runner 中原验收块，已写入的 `integration` 字段会被忽略。
