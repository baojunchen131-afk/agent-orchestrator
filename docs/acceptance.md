# 用户验收清单

## 入口

- `hub.delegate(..., acceptance=[...])`：只有网页 / API（`source="web"`）新派发主控时可传。MCP、自动返工、续跑传入会被拒绝。空清单等于不传，行为与原来一致。
- `hub.continue_task(..., acceptance=[...], acceptance_reason="...")`：只有网页 / API 续跑主控时可传，用来显式修订清单。不传就继承上一轮。

## 数据

```text
meta.acceptance   = {version: int, reason: str, items: [{id: str, text: str}]}
meta.acceptance_history = [以前各版的 meta.acceptance]   # 只在修订过时出现
result.acceptance = {version, reason, items: [{id, text, passed: bool, evidence: str}]}
```

用户项的 id 是 `A1`、`A2`……；修订时文本不变的项保留原 id，新项接着编号。

## 规则

- 冻结：派发时、规划之前冻结。双阶段模式下规划者看到清单；监工的清单 = 用户项 + 执行计划每步（`P-<步骤 id>`）+ 全局验收（`P-G<n>`），版本不变。用户没填清单时双阶段也强制冻结计划项（版本 1）；单阶段没有清单时行为不变。
- 编号：全局项 `P-G<n>` 跳过已被步骤占用的 id（例如步骤 id 为 `G1` 时全局第 1 项记为 `P-G2`），不会互相覆盖；文本与已有项完全相同的计划项不重复加入。
- 继承：续跑、决策续跑、丢失接管、自动返工都沿用上一轮清单。`delegate` 内会再核对一次，续跑信息里的清单与上一轮不一致且不是用户修订时拒绝派发。
- 修订：清单内容有变化时必须写理由，版本 +1，旧版本追加到 `acceptance_history`。内容不变不算修订。
- 取证：主控提示里附上清单，要求在输出末尾单独给出 ```` ```hub_acceptance ```` JSON：`{"items": [{"id", "passed", "evidence"}]}`。Kiro 渲染时去掉围栏、只剩 `hub_acceptance` 标记行和 JSON 的情况也能识别。只取最后一个块。
- 判定：每轮只认本轮输出。任何一项未通过、缺少该项、evidence 为空或同一 id 报了多次（`证据 id 重复`），主控结果改为 `failed`，不进入集成验收和送审。Hub 只记录证据，不执行其中的命令。
- 送审：裁判提示里包含清单和主控初审证据（仅供参考），verdict 格式不变。
- 送审复核：送审时把代码摘要记在裁判任务的 `meta.review_digest`。裁判返回后重新计算，摘要变化时裁判结果记 `review_stale`，不触发返工，交付状态为 `unverified`。复核出错（原任务缺基线或不存在、计算摘要失败、复核函数抛异常）同样记 `review_stale`，不默认通过；只有没有 `review_digest` 的旧记录跳过复核。
- 详情：`hub.detail` 顶层 `acceptance` 是 `meta.acceptance` 冻结的原始完整清单（失败、未取证时也返回，没有清单时为 `null`），本轮逐项结果在 `acceptance_result`，修订过时附 `acceptance_history`。终审被判 `review_stale` 时 `review.verdict` 为 `null`，原结论放在 `review.stale_verdict`，原因在 `review.review_stale` 和顶层 `review_stale`。
- 调度完成（C1）：主控收尾、子任务处理完之后、集成阶段之前，若主控任务目录里有 `schedule.json`，调用 `agent_hub.scheduler.incomplete(task_dir)`。返回非空时结果记 `incomplete_nodes` 并改为 `failed`，不送审；调用出错也按未完成处理。没有该文件时不导入调度器。
- 调度键：`hub.delegate(..., schedule_key="N1")` 只允许主控通过 MCP（`source="mcp"`，有 `parent_id`）派发的子任务使用，去掉首尾空白后写入子任务 `meta.schedule_key`，供调度器精确认领。空字符串等于不传；非字符串、超过 200 字或含控制字符时拒绝。Hub 锁内检查同一主控（含接管链）下已有相同键的子任务时拒绝派发，不论其状态，重试也不能复用旧键。
