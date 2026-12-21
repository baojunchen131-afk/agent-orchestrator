# KB-005 空 hub_issue 或“无”被误报为待办

关键词: hub_issue, 误报, 待我处理, 需要用户决定的事项, 无, 暂无, needs_human
症状: 主控汇报写了“无”或输出空 hub_issue，任务中心仍出现“待我处理”
根因: 已确认
状态: 已修复

## 现象

- 主控在“需要用户决定的事项”下写 `无`、`- 没有`、`1. 暂无` 等，或附加解释，仍被识别为待办。plan1.md 记录：首轮复审通过但主控将“无”后的解释误识别为待办。
- Kiro 渲染后的 `hub_issue` 块（带 ANSI 控制符、classification 为 notify）可能被当成第二条人工事项。

## 根因

已确认：汇报解析把空列表标记和解释文字当作决策项。修复见提交说明“修复 Kiro 空问题说明误报”和“修复人工决策漏报、空列表误报”。相关代码 `agent_hub/decisions.py`（空标记识别）、`agent_hub/issues.py`（只认 ```hub_issue 代码块，空数组或格式损坏返回空）。

## 处理

升级到包含上述修复的版本。仍误报时检查主控输出：真正需要用户决定的事项要写成可回答的问题，环境限制类说明（如“无法实际执行”）不应作为决策。

## 验证命令

```sh
env -u AGENT_HUB_PARENT_TASK PYTHONPATH=. .venv/bin/python -m pytest -q tests/test_decisions.py tests/test_issues.py
```

## 回归证据

- `tests/test_decisions.py::test_empty_list_markers`：多种“无/没有/暂无”写法返回空，混入真实问题时只保留真实问题。
- `tests/test_decisions.py::test_env_words_keep_real_decisions`、`test_permission_is_preserved_with_environment_or_cleanup`：环境说明不误报，授权类问题不漏报。
- `tests/test_issues.py::test_hints_ignore_logs_and_old_reports`：空数组和损坏的 hub_issue 返回空。
- `tests/test_issues.py::test_kiro_rendered_block_is_not_a_second_human_item`。
- 2026-12-21 本地运行通过。

## 未解决风险

- 识别基于文本规则，新的表述方式仍可能误报或漏报。
