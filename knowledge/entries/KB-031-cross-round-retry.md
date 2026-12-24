# KB-031 续跑主控无法重做上一轮判为未整合的子任务，阻断永远无法解除

关键词: 尚未整合到主工作区, retry_of, 只能重试同一主控已失败的子任务, 续跑, unintegrated_children
症状: 上一轮 Hub 指出某个成功子任务的成果未整合；主控发现子任务成果有误，在主仓库改正后，续跑每轮仍报同一子任务未整合
根因: 已确认
状态: 已修复

## 现象

Plan2 F5 加强版真实验收：customers 子任务成果有误（`len(set(rows))`），主控在主仓库改正，Hub 按规则判 customers.py 未整合。续跑主控想用 retry_of 重做，Hub 拒绝（“只能重试同一主控已失败的子任务”），主控只好不带 retry_of 新派一个子任务。新任务成功，但旧编号仍在待整合列表里，连续四轮续跑都被同一原因阻断。

## 根因

1. `orchestration/launch.py` 的普通 retry_of 只接受本主控自己的失败子任务，续跑主控无法重做上一轮的子任务，成功但未整合的子任务也不能重做。
2. `runner._pending_integrations` 只认 `reverified_children`，不认按 retry_of 重做成功的新执行，旧成果永远需要核对。

## 处理

已修复：
- 续跑主控可以对同一主控链（`budget_root` 等于本链 `agent_root`）上一轮的子任务使用 retry_of。前提是原主控已结束、该编号还没被重做过，并且原任务失败，或被某轮主控判为未整合。未被阻断的成功子任务仍不能重派。
- 待整合核对跳过已有 retry_of 重做成功的旧编号，由新执行接受正常的整合核对。

## 验证命令

```sh
env -u AGENT_HUB_PARENT_TASK .venv/bin/python -m pytest -q tests/test_hub.py -k unintegrated_child_redone
```

## 回归证据

`test_unintegrated_child_redone_in_continuation`：续跑主控重做被阻断的子任务成功，工作树隔离，unit_id 沿用原编号；重派未阻断的成功子任务被拒绝，同一编号第二次重做被拒绝；重做成功后旧编号不再出现在待整合列表。分别还原两处修复，该测试都会失败。

## 未解决风险

主控如果不带 retry_of 新派一个子任务，旧编号仍会阻断。主控须按 Hub 的提示使用 retry_of。
