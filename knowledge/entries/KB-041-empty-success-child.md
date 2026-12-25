# KB-041 隔离子任务“成功”但没有产出，主控无法按原编号重做，只能另派一个，指标被重复派发

关键词: retry_of, 只能重试同一主控已失败的子任务, changed_files, 空交付, blocked_by_issue
发现时间: 2026-12-25（Plan3 真实多 Agent 验收）
严重程度: P1
症状: refunds 子任务写文件被拒，只上报了 hub_issue 后正常退出，Hub 记为成功、changed_files 为空；整合核对没有可核对的文件。续跑主控用 retry_of 重做被拒，只能不带 retry_of 新派一个，同一指标出现两次派发
根因: 已确认
状态: 已修复

## 根因

`orchestration/launch._retryable` 只允许重做失败的子任务，或被判未整合的子任务（KB-031）。成功但交付为空的隔离子任务两者都不是。

## 处理

隔离子任务状态为成功但 `changed_files` 为空、或上报了阻塞（blocked_by_issue）时，视为交付为空，本主控与同链续跑主控都可以按原编号重做一次；有改动的成功子任务仍不能重派。

## 验证命令

```sh
env -u AGENT_HUB_PARENT_TASK .venv/bin/python -m pytest -q tests/test_hub.py -k empty_successful
```

## 剩余风险

非隔离子任务没有可比较的工作树，仍按原规则只能重试失败的子任务。
