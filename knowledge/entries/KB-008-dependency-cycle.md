# KB-008 循环依赖漏检

关键词: 循环, 成环, 依赖, depends_on, retry_of, 传递依赖, 不存在
症状: 子任务依赖链中存在环或缺失前置，派发仍被受理
根因: 已确认
状态: 已修复

## 现象

修复前，派发只看直接依赖。前置任务的祖先链里成环、自环或引用不存在的任务时可能漏检。提交说明“校验当前执行和传递依赖，拦截待决策与循环依赖”对应此修复。

## 根因

已确认：依赖检查未沿逻辑子任务的当前执行做传递检查。修复后在派发锁内沿传递前置校验，成环报“成环”，缺失报“不存在”（plan1.md B5）。主任务归并中，循环引用单列为“循环引用或依赖循环”（`agent_hub/main_tasks.py`）。

## 处理

看到“成环”或“不存在”报错时，修正子任务的 `depends_on`，不要用重试绕过。菱形依赖（共享祖先）合法。

## 验证命令

```sh
env -u AGENT_HUB_PARENT_TASK PYTHONPATH=. .venv/bin/python -m pytest -q tests/test_dependencies.py tests/test_main_tasks.py
```

## 回归证据

- `tests/test_dependencies.py`：`test_cycle_and_missing_rejected`、`test_cycle_inside_prerequisite_ancestors_rejected`、`test_self_cycle_in_ancestor_rejected`、`test_diamond_shared_ancestor_allowed`、`test_broken_ancestor_dependencies_rejected` 等。2026-12-21 本地运行通过。
- `tests/test_main_tasks.py`：归并时循环记录列入异常。

## 未解决风险

- plan1.md：完整依赖图调度（C1，含拒绝循环依赖和优先级）尚未实现，当前只覆盖派发时的显式依赖校验。
