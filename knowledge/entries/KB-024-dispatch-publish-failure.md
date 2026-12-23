# KB-024 派发失败后任务显示运行中，随后变为 lost，无法立即重试

关键词: handover, 移交, 接管凭证, Runner 启动失败, running, lost, 同一会话的任务正在运行, OSError
症状: 续跑或派发报错后，任务列表多出一条“运行中”的记录，约 30 秒后变为 lost；期间续跑提示“同一会话的任务正在运行”
根因: 已确认
状态: 已修复

## 现象

派发时磁盘写入失败（权限、磁盘满、文件被占用），接口返回 500 或原始异常。任务目录已有 meta.json，没有 runner.pid 和 result.json。

## 根因

`hub.delegate` 在派发锁内先写 meta.json，再登记移交（`tasks/<原主控>/handover`）、释放人工接管凭证，最后启动 Runner。原实现只对 Runner 启动失败写入失败结果，移交和凭证两步抛出的 OSError 直接向外传播：ExitStack 只清理未发布的目录，已发布的记录保留下来，状态按 30 秒启动宽限期显示 running。发布前的 Agent 文件、沙箱配置写入失败同样抛出原始 OSError。tests/test_dispatch_faults.py 在修复前复现。

## 处理

已修复：发布后三步放在同一个异常处理中，任一步失败都写入 failed 结果（错误以“Runner 启动失败”开头，不计入自动返工次数），再逆序撤销移交、恢复凭证、删除 Agent 文件、回收工作树。发布前的文件错误转为“无法准备任务文件”。修复前留下的记录等 30 秒变为 lost 后可以续跑。

## 验证命令

```sh
env -u AGENT_HUB_PARENT_TASK .venv/bin/python -m pytest -q tests/test_dispatch_faults.py
```

## 回归证据

tests/test_dispatch_faults.py：移交写入失败、凭证删除失败、凭证删除后启动失败、Runner 启动失败、工作树创建失败、Agent 文件写入失败，均断言无运行中记录且可立即重试，另含沙箱配置失败。修复前 4 项失败。

## 未解决风险

写入 failed 结果本身失败时（磁盘不可写），仍会留下只有 meta.json 的记录，按原规则 30 秒后显示 lost。
