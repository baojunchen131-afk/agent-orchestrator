# KB-043 归档后新增目录符号链接、改执行位或新增空目录，仍允许删除原工作区

关键词: 归档, remove_original, manifest, 符号链接, 执行位, 空目录, manifest_version
发现时间: 2026-12-26（Codex 独立复核）
严重程度: P1
症状: 工作区归档后，在原目录新增指向目录的符号链接、修改文件执行位或新增空目录，remove_original 仍然删除原目录，这些变化没有进入归档
根因: 已确认
状态: 已修复

## 根因

`workspace/registry._manifest` 用 os.walk 只遍历普通文件名：记录普通文件摘要和部分符号链接；指向目录的符号链接被当成目录跳过，目录本身（含空目录）和权限位都不记录。删除前用同一份不完整清单比较，变化被忽略。归档预览核对也只比较 dirty / unpushed，同大小修改无法识别。

## 复现

`tests/test_workspace_integrity.py`：修复前 5 项失败（新增空目录、删除空目录、执行位、新增目录符号链接、预览后同大小修改）。

## 处理

- 清单 v2（`manifest_version: 2`）：用 lstat 逐项记录类型；普通文件记大小、执行位、流式 SHA-256；目录（含空目录）；符号链接（含目录链接、悬空链接）只记原始目标，不跟随遍历；设备、管道、套接字直接阻断。
- 归档：打包前后各取一次清单，期间变化即中止并清理；记录 Git HEAD 与状态摘要、源目录 inode；在临时目录解包后逐项对比清单和 Git 状态。
- 删除原目录：单独确认；重新校验归档；源目录必须是登记时的同一目录（inode）；逐项对比清单；检查关联工作树与 Git 状态；保留标记与运行中任务照旧检查。任何一步失败都不删除。
- 归档预览新增 `preview`（含完整清单摘要），执行时核对 dirty、unpushed、size 与清单摘要。
- 旧版（v1）清单仍可查看、校验和恢复，但不能据此删除原目录，提示重新归档；不改写已有历史清单。

## 验证命令

```sh
env -u AGENT_HUB_PARENT_TASK .venv/bin/python -m pytest -q tests/test_workspace_integrity.py tests/test_workspace_registry.py
.venv/bin/python scripts/plan3_workspace_check.py --legacy ~/baojun/agentpilot
```

## 剩余风险

只记录执行位，不记录其他权限位与属主；扩展属性（xattr）不在清单内。
