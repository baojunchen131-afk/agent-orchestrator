// 派发页执行流程预览的展示：Codex 使用原因、串行与并发上限、预算、空值不显示异常文本。
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const source = fs.readFileSync(path.join(__dirname, "../agent_hub/static/app-dispatch.js"), "utf8");
const h = (tag, attrs, ...children) => ({ tag, attrs: attrs || {}, children: children.flat(Infinity).filter((c) => c != null && c !== false) });
const ctx = vm.createContext({ h });
vm.runInContext(source + "\nthis.api = {renderDispatchPreview, previewLimits, previewConcurrency};", ctx);
const { renderDispatchPreview, previewLimits, previewConcurrency } = ctx.api;
const text = (n) => (typeof n === "string" || typeof n === "number" ? String(n) : (n.children || []).map(text).join(" "));
function render(data, direct = false) {
  const box = { replaceChildren(...k) { this.children = k; } };
  renderDispatchPreview(box, data, direct);
  return text(box);
}
const base = { ok: true, mode_name: "极致省额", codex: "forbidden", codex_detail: [], warnings: [],
  roles: { planner: "不启用独立规划", controller: "Kiro", worker: "Kiro（按需派发）", reviewer: "claude-bailian（满足条件时终审）" },
  steps: ["Kiro 主控", "Kiro 按需执行，支持并行", "成果整合（项目未配置测试命令，由主控自行验证）", "交付"],
  limits: { budget: {}, per_worker: {}, max_running: 4, max_kiro_running: 2, task_parallel: 4, serial: false } };

test("极致省额：禁止 Codex，按需派发，主控共享并发上限", () => {
  const t = render(base);
  for (const s of ["Codex 调用 禁止", "Kiro（按需派发）", "满足条件时终审", "不启用独立规划", "遵循实际预算（未设置额外上限）",
    "子任务最多同时 4 个（系统 Worker 共享上限 4）", "主控共享并发上限 2（Kiro、Codex、百炼主控共用）"]) assert.ok(t.includes(s), s);
  assert.ok(!t.includes("并行执行") && !t.includes("Kiro 主控同时最多"));
  assert.ok(!/\b(null|undefined|NaN)\b/.test(t));
});

test("可能使用 Codex 时逐个角色给出触发条件", () => {
  const t = render({ ...base, codex: "may", codex_detail: [{ role: "裁判", level: "may", reason: "存在代码改动且满足独立审查条件" },
    { role: "规划者", level: "must", reason: "先由 Codex 只读规划" }] });
  assert.ok(t.includes("Codex 调用 可能使用"));
  assert.ok(t.includes("· 裁判 可能使用：存在代码改动且满足独立审查条件"));
  assert.ok(t.includes("· 规划者 会使用：先由 Codex 只读规划"));
});

test("有效并发为 1 时显示串行；项目预算与单 Worker 限额分开显示", () => {
  const limits = { budget: { max_parallel: 1, max_children: 2 }, per_worker: { codex: 1 }, max_running: 4, max_kiro_running: 2,
    task_parallel: 1, serial: true };
  assert.equal(previewConcurrency(limits), "串行执行（系统 Worker 共享上限 4，项目预算并行上限 1）；主控共享并发上限 2（Kiro、Codex、百炼主控共用）");
  assert.equal(previewLimits(limits), "遵循实际预算：子任务最多 2 次，单 Worker 限额：codex 最多 1 次");
});

test("旧后端缺少有效并发字段时不显示 undefined", () => {
  assert.equal(previewConcurrency({ budget: {}, max_running: 4, max_kiro_running: 2 }),
    "按预算并行（系统 Worker 共享上限 4）；主控共享并发上限 2（Kiro、Codex、百炼主控共用）");
});

test("直接派发不显示主控并发，错误时给出配置入口", () => {
  const t = render({ ok: true, codex: "must", codex_detail: [{ role: "执行者", level: "must", reason: "直接派发给 Codex 执行" }],
    roles: { worker: "Codex" }, steps: ["Codex 直接执行", "交付（不经主控验收和独立审查）"], warnings: [] }, true);
  assert.ok(t.includes("直接派发（不适用执行模式）") && t.includes("会使用：直接派发给 Codex 执行"));
  assert.ok(!t.includes("主控共享") && !/\b(null|undefined)\b/.test(t));
  const err = { replaceChildren(...k) { this.children = k; } };
  renderDispatchPreview(err, { ok: false, error: "请先开启独立审查再使用极致省额模式" }, false);
  assert.ok(JSON.stringify(err.children).includes("#/config"));
});
