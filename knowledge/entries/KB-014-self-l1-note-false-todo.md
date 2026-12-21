# KB-014 “无”后附 L1 self 说明被误判为待用户决定

关键词: 需要用户决定, 误报, 假待办, report_human_items, L1, self, 百炼终审
症状: 主控已通过百炼终审，“需要用户决定的事项”写“无”并附一行 L1 已归类 self 的说明，Hub 仍显示一条待办
根因: 已确认
状态: 已修复

## 现象

`report_human_items` 返回单条：`无\nadd 节点的执行者上报过一个 L1 问题：当时 double.py 还不存在，所以 check.py 跑不通。后续的 double 节点已经补上 double.py，check.py 也已通过，这个问题由主控归类为 self，不需要用户处理。`，应为空。

## 根因

已确认：“无”后的非列表行被续接到“无”条目，条目不再等于“无”。原有的跳过规则只认“没有上报问题”等固定说法，不认 L1 self 说明。

## 处理

- 窄匹配：紧接“无”（允许 Kiro 渲染插入的空行）、非列表项、整行含 `L1` 且以“归类为 self，不需要用户处理”收尾，才跳过该行。
- 行内含 `_KEEP_RE` 词（问号、是否、确认等）或“审批、请、吗、呢”，另起一段的真实请求，列表项，未写明不需用户处理，或句尾还接了别的内容时，一律保留。

## 验证命令

```sh
env -u AGENT_HUB_PARENT_TASK PYTHONPATH=. .venv/bin/python -m pytest -q tests/test_decisions.py
```

## 回归证据

`tests/test_decisions.py::test_self_handled_l1_note_after_empty_is_not_decision`、`test_self_handled_l1_note_keeps_real_requests`，用原文测试。

## 未解决风险

- 其他措辞（如“已自行处理”“无需人工”）未覆盖，按原逻辑保留为待办。
