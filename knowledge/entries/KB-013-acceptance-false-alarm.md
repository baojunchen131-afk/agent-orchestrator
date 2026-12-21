# KB-013 hub_acceptance 验收块被误判为待用户决定

关键词: hub_acceptance, 需要用户决定, 误报, 待办, report_human_items, C5, 验收
症状: 主控汇报“需要用户决定的事项”写了“无”，后面附 hub_acceptance JSON，Hub 仍显示有待用户决定的事项
根因: 已确认
状态: 已修复

## 现象

C5 验收复现：汇报为 `## 需要用户决定的事项` 换行 `无`，随后是 hub_acceptance 块（Markdown 围栏，或 Kiro 渲染后去掉围栏，变成独占一行的 `hub_acceptance` 加一行 `{"items":[...]}`）。任务被标为待办。

## 根因

已确认：`agent_hub/decisions.py` 的 `report_human_items` 只剥离 hub_issue 围栏。hub_acceptance 块落在该章节内，其行不是列表项，被续接到“无”条目后面，条目变成“无\nhub_acceptance\n{...}”，不再等于“无”，于是被当成待办。用 HEAD 版本复现，围栏和裸块两种形态都返回这一条。回归用例见 `tests/test_decisions.py::test_acceptance_block_is_not_decision`。

## 处理

- 提取章节前先去掉 hub_acceptance 块：`hub_acceptance` 围栏整体去掉；独占一行的 `hub_acceptance` 只在其后 JSON 能完整解析且是含 `items` 列表的对象时，才去掉该行和这段 JSON。
- 前后的真实授权、选择条目保留。行内提到 hub_acceptance、JSON 不完整或结构不对时不剥离，宁可多报。
- 不依赖 `agent_hub/acceptance.py`。

## 验证命令

```sh
env -u AGENT_HUB_PARENT_TASK PYTHONPATH=. .venv/bin/python -m pytest -q tests/test_decisions.py
```

## 回归证据

`tests/test_decisions.py::test_acceptance_block_is_not_decision`、`test_acceptance_block_keeps_real_items_around_it`。

## 未解决风险

- 其他渲染形态（如 `hub_acceptance:` 带冒号、JSON 与标记同行）未覆盖，会按原逻辑保留为待办。
