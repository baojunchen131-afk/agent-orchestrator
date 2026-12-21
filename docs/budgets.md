# 任务预算

配置文件：`<settings.home>/budgets.json`，可选。文件不存在时不限制（与旧版本一致）；格式错误时拒绝新的根主控派发。

```json
{
  "default": {"max_parallel": 3, "max_children": 12, "max_per_worker": {"codex": 4},
              "max_duration_s": 7200, "max_autofix": 2},
  "projects": {"/abs/project": {"max_children": 6, "max_per_worker": {"codex": null}}}
}
```

| 键 | 含义 |
| --- | --- |
| `max_parallel` | 每条主任务链同时运行的子任务数 |
| `max_children` | 子任务总次数（含重试） |
| `max_per_worker` | 各 Worker 的派发次数，键只能是 `kiro`、`dsh`、`codex`、`workbuddy`、`claude`，拼错按配置无效处理 |
| `max_duration_s` | 整链耗时，从根主控（或其规划任务）创建时算起。超时后拒绝手动续跑、决策续跑、接管、新增子任务、自动返工和独立审查，报错以“整链已超时，拒绝…”开头；已启动的任务不会被终止 |
| `max_autofix` | 整条任务链已实际派出的自动返工（`source=autofix`）总次数，Runner 未能启动的不算。在派发锁内统计，手动续跑把 `fix_round` 归零也不会重置 |

- 值为非负整数；项目覆盖里写 `null` 表示取消该项限制。`max_per_worker` 按 Worker 合并。
- 根主控派发时把限额和起始时间快照到 `meta.json` 的 `budget`。续跑、自动返工、接管都沿用这份快照，修改配置只影响新任务。
- 检查在派发锁内进行。超限时拒绝派发或跳过自动返工，并在报错里给出可选做法：主控自行完成剩余工作、等待运行中的子任务结束、结束本任务后按新限额重新派发。
- 节省模式在配置之上再收紧：子任务最多 2 次，自动返工最多 1 次。
- 原有按轮规则独立保留：配置页“审查不通过时自动修复的轮数”和节省模式按 `fix_round` 判断的一轮限制仍然生效，与 `max_autofix` 同时满足才会自动返工。
- 缺少起始时间但设置了耗时限额时按超限处理。
- 详情接口 `budget` 字段：`limits`（生效限额）、`used`（`children`、`parallel`、`per_worker`、`elapsed_s`、`autofix` 为整链已派出的自动返工次数）、`snapshot`（是否有快照）。`unpriced` 是没有报价的执行数，`usd_complete` 为 false 时 `usd` 只是下限。
