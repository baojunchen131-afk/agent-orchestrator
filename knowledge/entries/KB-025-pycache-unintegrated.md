# KB-025 子任务已合入，交付仍报 __pycache__ 尚未整合

关键词: 尚未整合到主工作区, __pycache__, pyc, unintegrated_children, 子任务整合, 隔离工作树
症状: 主控已把隔离子任务的文件复制到主仓库，集成阶段仍报“__pycache__/xxx.pyc 尚未整合到主工作区”，交付失败
根因: 已确认
状态: 已修复

## 现象

Kiro Worker 在独立工作树里运行 Python 测试后留下 `__pycache__/*.pyc`。主控用 `python3 -B` 验收，主仓库没有这些缓存。`verify_integration` 把子工作树里所有未跟踪文件逐个和主仓库比对，缓存文件不一致，判为未整合。

## 根因

agent_hub/workspace.py 的 `verify_integration` 不区分交付物和运行产生的缓存。目标项目没有 `.gitignore` 时，缓存以未跟踪文件出现在 `git status`。Plan2 B4 的真实验收（scripts/live_plan2.py）复现：6 个子任务中 5 个因缓存被判未整合。

## 处理

已修复：未跟踪的 `__pycache__/`、`.pytest_cache/` 目录下的文件和 `.pyc`、`.pyo` 文件不再参与整合比对。其他未跟踪文件（包括名为 `__pycache__` 的普通文件）仍需整合。建议目标项目也在 `.gitignore` 中忽略这些缓存。子工作树释放时仍要求目录干净，留有缓存时保留目录，不影响交付。

## 验证命令

```sh
env -u AGENT_HUB_PARENT_TASK .venv/bin/python -m pytest -q tests/test_integration_cache.py
```

## 回归证据

tests/test_integration_cache.py：字节码与 pytest 缓存不阻断，交付文件、相似名字的文件仍阻断。修复前 1 项失败。

## 未解决风险

其他语言的构建缓存（node_modules、target 等）仍按未整合处理，需要目标项目用 `.gitignore` 忽略。
