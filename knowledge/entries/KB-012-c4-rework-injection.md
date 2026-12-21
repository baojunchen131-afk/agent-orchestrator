# KB-012 C4 复查与返工脚本的测试阶段注入冲突

关键词: live_rework, 注入, fixture.py, C4, 复查仓库, 集成阶段, 测试只读, 临时 CLI
症状: 加入 C4 集成复查后，scripts/live_rework.py 的精准返工验收无法按预期得到“首轮驳回、只重派减法”的结果
根因: 已确认
状态: 已改为测试专用临时 CLI 退出前注入，项目测试只读

## 现象

C4 要求测试通过后再复查仓库（分支、冲突、文件差异），然后才交叉审查。原 `scripts/live_rework.py` 把注入脚本放进 projects.json 的 tests 列表，夹在两次冒烟测试之间，由测试步骤修改 minus.py。

## 根因

已确认：测试命令写入了工作区。C4 复查看到的差异来自测试步骤而非任何子任务，归属核对和“测试不改仓库”的前提都不成立，返工无法精准定位到减法子任务。依据为旧版脚本 `run()` 中 `tests = [smoke, injector, smoke]` 的写法。

## 处理

- 缺陷改由仅供该脚本使用的临时 CLI 注入：它仅包装首次主控 CLI，在主控成功退出后、Runner 开始集成检查前改写 minus.py。执行者和裁判使用原命令。
- projects.json 的 tests 保留只读冒烟和符号、快照检查，不再写文件。
- 普通项目不受影响，临时 CLI 只出现在脚本新建的临时 Hub 配置里。

## 验证命令

```sh
grep -n "tests = " scripts/live_rework.py   # tests 中不应再出现注入脚本
.venv/bin/python scripts/live_rework.py --verify <临时目录>   # 只读复核已有记录，不调用模型
```

完整验收需运行 `.venv/bin/python scripts/live_rework.py`，会消耗 Kiro 和百炼额度。核对：首轮驳回只指向 minus.py 和减法子任务，加法只执行一次，测试前后工作区无测试引入的变更。

## 回归证据

新版脚本已只读复核改动前的真实验收记录。新注入流程由 `tests/test_rework_fixture.py` 离线验证，尚未重跑真实模型。集成阶段规则见 [docs/integration.md](../../docs/integration.md)。

## 未解决风险

- 其他 live_* 脚本如果也在 tests 中写文件，会遇到同样冲突，需逐个检查。
