# KB-030 主控已复制子任务文件，交付仍报“尚未整合”，差别只在文件末尾换行

关键词: 尚未整合到主工作区, unintegrated_children, 末尾换行, No newline at end of file, verify_integration
症状: 主控把隔离子任务的 .py 复制到主仓库并提交，集成阶段仍报所有文件“尚未整合到主工作区”，续跑也无法解除
根因: 已确认
状态: 已修复

## 现象

Plan2 F5 加强版真实验收：六个子任务全部成功，主控写入主仓库并提交，Hub 以“无法确认子任务已整合”阻断六个子任务。逐个比对发现内容一致，只是主仓库的文件末尾没有换行（`\ No newline at end of file`）。主控续跑后核对“工作区干净”，再次被阻断。

## 根因

`workspace.verify_integration` 对子工作树中的每个未跟踪文件，按执行位和 SHA-256 与主工作区逐字节比较。Kiro 主控用写文件工具重写内容而不是原样复制时，工具会去掉文件末尾的换行，导致摘要不同，被判为未整合。

## 处理

已修复：执行位相同、内容只差末尾换行时算已整合。最初的实现放宽过宽，现行规则以 KB-033 为准：只放过已知文本后缀、通过控制字符检查且在 1 MiB 以内的 UTF-8 文本恰好差单个末尾换行（`\n` 或 `\r\n`），其他差异一律严格比对。修复前遇到时，可让主控用 `cp` 原样复制后续跑。

## 验证命令

```sh
env -u AGENT_HUB_PARENT_TASK .venv/bin/python -m pytest -q tests/test_integration_cache.py -k trailing_newline
```

## 回归证据

`test_trailing_newline_tolerance_in_real_worktree`（KB-033 重写，覆盖正反场景）。在 F5 第一次运行的现场数据上复核：六个指标中五个判为已整合，只有故意多留说明文件的 max_sale 仍被指出 `max_sale_notes.md` 未整合。

## 未解决风险

本条的放宽过宽（二进制、多个末尾换行也会放行），已在 KB-033 收紧。
