# KB-038 主控已标 notify，待办仍被拆成多张业务决策；扩大权限后续跑仍是旧权限

关键词: 待办拆分, notify, report_human_items, 可写范围, 重新派发, 待环境配置, preflight
发现时间: 2026-12-25
严重程度: P0
症状: 目录归档任务第 3 轮主控用 hub_issue 标为 notify（需要用户在 Hub 修改可写范围），页面仍把“在 Hub 新建任务时请这样设置”“可写目录”“任务描述”三段显示成三张 L2 待办；用户选“扩大可写范围后重新派发”，续跑仍只能写目标目录，同一问题反复出现
根因: 已确认
状态: 已修复

## 复现

`tests/test_plan3_archive_case.py`（脱敏案例 `tests/fixtures/plan3_archive_case/`，三轮主控与最终决策记录）。修复前 `test_notify_round_has_no_business_cards`、`test_permission_block_is_one_environment_card` 失败。

## 根因

1. `decisions/intervention._questions` 对每轮主控同时采用结构化 hub_issue 与汇报正文“需要用户决定的事项”逐条解析的结果；结构化记录为 notify / self 时，正文仍被当成独立 L2 问题。
2. 没有阻塞原因分类：权限不足这类环境问题只能以 L2 问题或 notify 出现，无法提供“前往配置、重新检测、按新配置派发”。
3. 续跑总用当前配置启动，但配置没有改，续跑没有任何检查，等于原样重试。

## 处理

- `decisions.blocker_of`：阻塞原因 decision / approval / environment / execution 与级别分开；hub_issue 新增可选字段 `blocker`、`paths`（LEAD_HINT 已说明）。旧记录中 notify / self 且主控仍要求人工处理、内容指向权限 / 依赖 / 登录 / 配置时视为待环境配置，其余 notify / self 不生成待办。
- 主控本轮有结构化记录时，汇报正文只作为卡片补充说明（`report_notes`）；只有明确的问句且未被结构化记录覆盖才兜底成题，避免漏报。
- 新增 `execution/preflight.py`（只读）：目标目录、允许目录、受保护与只读目录、Kiro 可写范围（与 launch 的沙箱可写范围一致）、符号链接与 .. 越界。
- 待环境配置卡只接受 recheck / redispatch / ask / defer / reject：重新检测记录结果；按新配置重新派发要求检测通过，并在锁内与真正投递前各复查一次；同一请求编号幂等。
- 新增展示字段不参与决策编号，历史答复仍能对上。

百炼审查（20261225-194308-claude-2f0c63，NEEDS_CHANGES）后补充，已修复：
- 收尾判定 `execution/finish.py` 改用 `decisions.needs_human`，与待办聚合同一规则：环境阻塞进入人工处理，不会假成功；notify 的设置说明不升级。
- `explicit_question` 检查所有行（代码块除外），并识别授权 / 批准 / 决定 / 选择请求（“已批准”等陈述除外），避免漏报续行问句和非问句式授权。
- L3 / approval 优先于结构化 blocker，L3 即使标了 environment 也需要明确授权。
- 预检按实际主控：只有 Kiro 主控按 kiro_write_scope 放宽，百炼、Codex 主控只能写目标目录；并检查文件系统写权限。
- 沿用答复要求证据、影响、选项、路径都未变化。

## 验证命令

```sh
env -u AGENT_HUB_PARENT_TASK .venv/bin/python -m pytest -q tests/test_plan3_archive_case.py tests/test_preflight.py
```

## 剩余风险

旧记录的环境阻塞靠关键词识别，新记录应由主控显式填写 `blocker`。环境卡不能代替用户修改配置，Agent 也不能自行扩大权限。
