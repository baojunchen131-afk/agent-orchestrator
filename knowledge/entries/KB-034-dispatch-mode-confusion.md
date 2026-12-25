# KB-034 派发页模式和模板概念混乱：复选框错位、标准模式不可见、模板改动后统计仍归模板

关键词: 派发页, 节省模式, 极致省额, 复选框错位, 任务模板, 推荐配置, template_stats
症状: 派发页只有“节省模式”“极致省额”两个复选框且明显错位；看不到标准模式；“使用推荐配置”按钮与模板重复；改了模板的角色后提交，任务仍计入模板统计
根因: 已确认
状态: 已修复

## 现象

1. 复选框单独占一行，标签文字掉到下一行，与其他表单项不对齐。
2. 三种成本模式在后端是 economy / saver 两个布尔值，页面用两个复选框表示，标准模式只能靠“两个都不勾”表达；两个都勾时后端静默按极致省额处理。
3. 模板、推荐配置按钮、复选框、角色下拉各自的 onchange 互相覆盖；用户改了模板角色后提交仍带 template，统计归属错误。
4. 提交前看不到最终会由谁执行、是否会用 Codex。

## 根因

1. `style.css` 的全局规则 `input, select, textarea { width: 100%; padding: 7px 10px }` 也作用于复选框，复选框被拉成整行宽度。
2. 前端没有集中的配置状态，模式与角色锁定写在多个同步函数里；后端只校验模板 ID 存在，不校验提交的配置是否与模板一致。

## 处理

已修复：
- 复选框和单选框单独设为 `width: auto; padding: 0`。
- 执行模式改为三张互斥单选卡片，前端状态集中在 `static/dispatch-state.js`；提交携带 `mode`，后端 `_dispatch_args` 校验 mode 与 economy / saver 不冲突（只给布尔值的旧客户端兼容）。
- 删除推荐配置按钮，改为“复杂任务·Codex 规划”模板；模板增加 mode、planner 字段，`template_stats.validate_template` 校验极致省额锁定与禁止自审。
- `dispatch._check_template`：带 template 派发时角色和模式必须与模板一致，否则拒绝；页面在配置被改动后提示“已修改”，按自定义提交。
- 新增 `/api/dispatch/preview`，复用 `dispatch.prepare` 的锁外步骤计算实际流程和 Codex 使用情况，预览与提交使用同一请求体。

## 验证命令

```sh
env -u AGENT_HUB_PARENT_TASK .venv/bin/python -m pytest -q tests/test_dispatch_preview.py tests/test_template_stats.py
node --test tests/dispatch_state.test.cjs tests/templates.test.cjs
node scripts/dispatch_ui_check.cjs
```

## 回归证据

`tests/test_dispatch_preview.py`（预览、模式冲突、模板一致性、预览与实际 meta 一致），`tests/dispatch_state.test.cjs`（默认值、互斥、锁定与恢复、模板归属、直接派发），`scripts/dispatch_ui_check.cjs` 桌面与窄屏实际操作。

## 未解决风险

预览中“可能使用 Codex”按路由候选保守判断，主控实际是否派发 Codex 取决于运行时任务内容。
