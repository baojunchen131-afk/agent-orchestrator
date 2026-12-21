# KB-003 嵌套 sandbox-exec 报 sandbox_apply Operation not permitted

关键词: sandbox-exec, sandbox_apply, Operation not permitted, exit 71, 沙箱, 嵌套, initialize in-process app-server
症状: 任务秒退，exit_code 71，stderr 只有一行 sandbox-exec: sandbox_apply: Operation not permitted
根因: 已确认
状态: Hub 派发链已规避；在沙箱内跑测试仍会失败

## 现象

- 任务 `result.json` 为 `status=failed`、`exit_code=71`、耗时约 0 秒。
- stderr 为 `sandbox-exec: sandbox_apply: Operation not permitted`。
- Codex 子任务在主控沙箱内运行时，stderr 含 `initialize in-process app-server` 和 `Operation not permitted`。

## 根因

已确认：进程已处于 macOS 沙箱中时，再调用 `/usr/bin/sandbox-exec` 会失败。2026-12-21 在已沙箱化的 shell 中执行单层 `sandbox-exec -p '(version 1)(allow default)' /usr/bin/true` 即复现，退出码 71。

Hub 对 Kiro 默认开启系统沙箱（`kiro_sandbox=True`，`agent_hub/sandbox.py`），Kiro 拉起的 MCP server 和子进程继承同一沙箱。

## 处理

代码中已有的规避（`agent_hub/hub.py` 派发处）：

- 父任务 `meta.json` 中 `sandboxed=true` 时，子任务不再用 sandbox-exec 包裹。
- `agent_hub/routing.py`：父任务已沙箱化时，自动路由不选 Codex。
- `agent_hub/runner.py`：Codex 子任务出现上述 app-server 报错时，错误改写为“Codex 在主控沙箱内初始化失败，请使用 Hub 直接派发，避免重复重试”。

遇到时：不要在沙箱内重复重试。Codex 改由 Hub 直接派发；本地调试可在配置页或 `AGENT_HUB_KIRO_SANDBOX=false` 关闭沙箱（关闭后 shell 重定向可写出可写范围，需权衡）。

## 验证命令

```sh
/usr/bin/sandbox-exec -p '(version 1)(allow default)' /usr/bin/true; echo exit=$?   # 已在沙箱内时输出 exit=71
rg -n 'owner_meta.get\("sandboxed"\)' agent_hub/hub.py
rg -n "initialize in-process app-server" agent_hub/runner.py
```

## 回归证据

- `tests/test_hub.py::test_kiro_sandbox_blocks_shell_redirect`：验证沙箱阻止 shell 重定向写出。
- `tests/test_hub.py::test_codex_state_dir_in_sandbox`：沙箱放行 `~/.codex`。
- 2026-12-21 在沙箱内运行时，`test_kiro_network_error_auto_resumes` 和 `test_task_agent_denies_protected_dirs` 的模拟 Kiro 因本问题以 71 退出，`test_kiro_sandbox_blocks_shell_redirect` 在建目录时报 `PermissionError`。两者是环境问题，不代表代码回归。

## 未解决风险

- “父任务已沙箱化则不嵌套”和 Codex 报错改写没有专项单测。
- `test_kiro_sandbox_blocks_shell_redirect` 的 skipif 只检查 sandbox-exec 文件是否存在，不检查当前进程是否已在沙箱中。依赖默认 `kiro_sandbox=True` 的 Kiro 用例在沙箱内会误报失败。
- 直接从外部沙箱环境（非 Hub 派发链）启动 Hub 时，`sandboxed` 标记为空，仍会尝试嵌套。
