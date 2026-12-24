# KB-032 续跑后交付已通过、终审通过，主任务仍显示“异常”

关键词: abnormal, 异常, progress blocked, unintegrated_children, 续跑, _merged
症状: 某轮主控因一个子任务未整合而失败，续跑整合后交付 passed、终审 pass，主任务状态却是 abnormal，进度显示其余子任务“阻塞”
根因: 已确认
状态: 已修复

## 现象

Plan2 F5 加强版真实验收：首轮主控因 max_sale 子任务多留的说明文件被阻断，续跑轮次整合后成功并复核了该子任务。此时交付 passed、终审 pass，但主任务进度为 7 项中完成 2 项、阻塞 5 项，状态 abnormal。

## 根因

`tasks/progress._merged` 判断隔离子任务是否已整合时，只采信所属主控的结论：主控成功才算已整合。首轮主控失败，那 5 个早已通过整合核对、没有列在 `unintegrated_children` 里的子任务也被算作未整合。续跑主控只复核被点名的子任务，所以它们永远完成不了。

## 处理

已修复：所属主控失败但留下非空的 `unintegrated_children` 时，说明收尾核对已覆盖它的全部成功隔离子任务，未被列出的子任务视为已整合。主控因其他原因失败、没有核对结果时，仍不算已整合。

## 验证命令

```sh
env -u AGENT_HUB_PARENT_TASK .venv/bin/python -m pytest -q tests/test_progress.py -k controller_check
```

## 回归证据

`test_isolated_child_counts_only_after_controller_check` 增加两种情况：同轮另一个隔离子任务已通过核对时算完成；主控没有核对结果就失败时不算完成。还原修复后该测试失败。在 F5 现场数据上重新计算，主任务变为 completed，进度 7/7。

## 未解决风险

无新增。
