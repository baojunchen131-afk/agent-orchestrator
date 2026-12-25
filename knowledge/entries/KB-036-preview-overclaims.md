# KB-036 派发预览把条件性的行为写成必然：Codex 裁判标为必定使用，流程写死“并行执行”

关键词: 派发预览, Codex 调用, must, may, 终审跳过, 并行执行, 主控共享并发
症状: 指定 Codex 为裁判时预览显示 Codex“会使用”，实际任务没有代码改动或不是 Git 仓库时并未终审；选 Kiro 执行者时流程写“Kiro Worker 并行执行”，实际可能由主控自行完成或串行；“Kiro 主控同时最多 X 个”与实际含义不符
根因: 已确认
状态: 已修复

## 根因

1. `api/dispatch_preview.py` 把显式裁判直接计为 must，但 `hub.start_review` 会因审查关闭、不是 Git 仓库、没有代码改动等原因跳过终审。
2. 执行者步骤用固定文案，没有考虑主控按需派发、预算 max_parallel 与系统 max_running。
3. `max_kiro_running` 是 Kiro、Codex、百炼主控共享的上限（见 launch.check_capacity 的报错文案），页面写成了“Kiro 主控”。

## 处理

已修复：
- 新增 `quality/review.skip_reason` 与 `in_repo`，`start_review` 和预览共用派发前可确定的跳过条件。
- Codex 使用按角色判断：规划者、主控、直接执行为 must；指定执行者、裁判、自动 / 随机候选为 may，并给出触发条件；极致省额为 forbidden；审查关闭或非 Git 仓库时裁判不计入。
- 执行者步骤改为“按需执行，支持并行 / 串行执行”，有效并发取系统上限与项目预算的较小值；并发显示区分系统 Worker 共享上限、项目预算并行上限和主控共享并发上限。

百炼审查补充（已修复）：
- 执行者候选按主控是否进入系统沙箱计算（Kiro、百炼主控在 `kiro_sandbox` 开启且有 sandbox-exec 时沙箱运行，`routing.choose` 不给沙箱主控的子任务选 Codex），原先把 Codex 误列为可能使用。
- 自动裁判按 `routing.reviewer` 的家族规则判断 Codex 能否担任裁判；随机主控候选排除指定的裁判，与 `dispatch.select_worker` 一致。

## 验证命令

```sh
env -u AGENT_HUB_PARENT_TASK .venv/bin/python -m pytest -q tests/test_dispatch_preview.py
node --test tests/dispatch_preview.test.cjs
```

## 回归证据

`test_codex_usage_by_role`（12 种角色组合）、`test_sandboxed_lead_never_routes_children_to_codex`、`test_auto_reviewer_respects_family_rule`、`test_random_lead_excludes_named_reviewer`、`test_codex_reviewer_not_counted_when_review_cannot_run`、`test_serial_and_concurrency_labels`，以及 `tests/dispatch_preview.test.cjs`。

## 未解决风险

没有代码改动只能在任务结束后判断，预览只能写“满足条件时终审”。
