# KB-042 未整合提示只列第一个文件，后面的说明文件被掩盖，需要多轮续跑才看全

关键词: 尚未整合到主工作区, verify_integration, unintegrated_children, 续跑
发现时间: 2026-12-25（Plan3 真实多 Agent 验收第 2 次运行）
严重程度: P2
症状: 首轮主控自写了 max_sale.py（与子任务成果不同），同时子任务还多留了 max_sale_notes.md；Hub 只报“max_sale.py 尚未整合”，说明文件要等下一轮才被指出
根因: 已确认
状态: 已修复

## 根因

`workspace.verify_integration` 遇到第一个未整合文件就抛错。

## 处理

收集该子任务工作树中全部未整合文件后一次报告（最多列 20 个）。

## 验证命令

```sh
env -u AGENT_HUB_PARENT_TASK .venv/bin/python -m pytest -q tests/test_integration_cache.py -k listed_at_once
```

## 剩余风险

无。
