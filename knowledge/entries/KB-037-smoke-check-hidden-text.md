# KB-037 正式服务巡检“主任务列表”误判失败：依赖折叠内容里的文本和卡片数量

关键词: web_smoke_check, 主任务列表, innerText, details, 折叠, 误报, data-testid
症状: 任务中心正常显示两条主任务，巡检仍报“主任务列表 · 失败”
根因: 已确认
状态: 已修复

## 现象

正式环境只有两条直接派发的 Worker 任务，任务中心显示两张折叠的主任务卡片，`web_smoke_check.cjs` 报“主任务列表 · 失败”。

## 根因

旧检查条件是“页面 innerText 包含主任务编号后 6 位，或 `.main-card, .card` 多于 2 个”。主任务编号只显示在折叠的 `<details>` 内容区，折叠时不计入 innerText；两张卡片又不满足“多于 2 个”。复现记录（只读探测）：`{"mains":[…两条，open:false],"cards":2,"idInText":[false,false],"idInDom":[true,true]}`。另外检查用固定等待，没有区分空列表、加载失败和渲染完成。

## 处理

已修复：
- 任务中心计数区加 `data-testid="center-count"`，并写入 `data-state`（loading / loaded / error）和 `data-total`；空状态加 `data-testid="center-empty"`。
- 巡检按页面相同的 scope、筛选和分页参数调用接口，比较 `details.main-task[data-main]` 的数量和顺序；空列表显示空状态即通过；加载失败、渲染异常判失败。
- 没有可用数据的详情、时间线、展开检查标记 SKIP 并写明原因；输出 PASS / FAIL / SKIP 数量。
- 所有等待改为条件等待。
- 只读校验分两层：浏览器侧记录全部请求，除只读的派发预览 POST 外出现任何非 GET 请求即失败；数据侧比较巡检前后都存在的文件，不计入服务自身的正常写入（日志、`tasks/<链根>/plan/` 链计划、开始或结束时仍有任务运行的整条链、巡检期间新建的任务目录）。百炼第二轮审查指出，只按 result.json 判断任务已结束会把审查返回时改写链计划误报为数据被修改。

百炼第三轮审查与复测补充（已修复）：
- 快照跳过原子写的 `.hub-*.tmp` 临时文件并容忍快照期间文件消失；链归属与 `tasks/plan.chain_of` 一致（review_root、agent_root、budget_root、review_of），meta 中没有 main_id 字段。
- 场景测试改为申请空闲端口，并用本场景的令牌访问成功才算服务就绪（复测时出现过连到上一个场景旧服务的 401）。
- 执行详情、主任务详情、时间线、交付报告、原始执行列表原样显示 Agent 输出，正式环境的审查输出里本来就有 “undefined” 字样，这些页面不做异常文本扫描，其余页面照常扫描。

## 验证命令

```sh
node scripts/web_smoke_check.cjs            # 正式服务只读巡检
node scripts/web_smoke_scenarios.cjs        # 临时 Hub：空列表、单条、多子任务、归档、异常、分页、故意渲染异常
```

## 回归证据

`scripts/web_smoke_scenarios.cjs` 的 7 种数据场景全部通过；把 `mainCard` 改为抛错的副本上巡检返回 FAIL（任务中心列表 · 页面显示加载失败）；巡检期间修改已结束任务的 result.json、页面发出写请求时巡检返回 FAIL；运行中链路改写计划和新建任务目录时不误报。

## 未解决风险

巡检对执行列表做数量比对，正式环境在巡检期间新增任务时可能出现一次不一致。`finish.deliver` 的续接失败已在 Plan3 C7 改为单独记入 deliveries.json，不再改写已发布的 result.json。数据侧只比较巡检前已有的文件，已结束链里新增的文件靠浏览器侧写请求拦截保证。
