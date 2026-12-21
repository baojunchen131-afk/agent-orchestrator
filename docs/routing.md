# 自动路由配置（routing.json）

路由只在本地判断，不调用模型，也不推断或展示价格。

## 文件位置

`<settings.home>/routing.json`（默认 `~/.agent-hub/routing.json`）。文件不存在时保持内置路由规则不变。指定了具体执行者（非 `auto` / `random`）的任务不经过这里，行为不变。

## 字段（全部可选）

| 字段 | 类型 | 作用 |
| --- | --- | --- |
| `code_order` | 字符串数组 | 编码类任务（含复杂/跨模块）的候选顺序 |
| `docs_order` | 字符串数组 | 文档类任务的候选顺序 |
| `general_order` | 字符串数组 | 其他常规任务的候选顺序 |
| `controller_order` | 字符串数组 | 主控（监工）自动选择的候选顺序，只能是 `kiro`、`codex`、`claude` |
| `weights` | 对象 `{执行者: 正整数}` | `random` 模式的权重，未列出的可用执行者权重为 1 |

执行者可选值：`kiro`、`dsh`、`codex`、`workbuddy`、`claude`。

```json
{
  "code_order": ["codex", "kiro", "dsh"],
  "docs_order": ["workbuddy", "claude"],
  "weights": {"kiro": 3, "codex": 2}
}
```

## 选择规则

- **auto**：按对应类别的顺序取第一个可用者；未配置该类别时用内置顺序。路由理由写明 `按 routing.json <字段> 顺序`，首选不可用时注明改用谁。
- **random**：只在可用者中抽取；配置了 `weights` 时按权重抽取，理由列出参与抽取的执行者及权重；否则等概率。
- “可用”指：命令存在；Kiro 需有 `.kiro/agents/orchestrator.json`；Codex 需在 Git 目录内且父任务未沙箱化；并通过 Hub 的审查资格检查。
- **failover**：非主控、非 random 的自动选择中，`agent_hub.failover.unavailable(settings, worker, cwd)` 返回非空原因字符串的执行者会被跳过，理由中写 `跳过 <执行者>: <原因>`。全部不可用时抛 `ValueError`，信息中带上跳过原因。

## 严格校验

以下情况抛 `ValueError`，任务不会被创建：JSON 无法解析、顶层不是对象、出现未知字段、顺序字段不是非空字符串数组、含未知或重复执行者、`controller_order` 含非主控执行者、`weights` 不是非空对象、权重不是正整数（`0`、小数、布尔值都不接受）。
