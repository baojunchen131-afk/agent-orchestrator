// 派发页配置状态（dispatch-state.js）：默认值、模式互斥、极致省额锁定与恢复、模板归属、直接派发、请求体。
const test = require("node:test");
const assert = require("node:assert/strict");
const S = require("../agent_hub/static/dispatch-state.js");

// 与后端 template_stats.TEMPLATES 一致的数据（用于前端逻辑测试）
const TEMPLATES = {
  "daily-coding": { name: "日常编码（推荐）", mode: "saver", planner: "none", controller: "kiro", preferred_worker: "kiro", reviewer: "claude" },
  "simple-task": { name: "简单任务", mode: "economy", planner: "none", controller: "kiro", preferred_worker: "kiro", reviewer: "claude" },
  "complex-codex-plan": { name: "复杂任务·Codex 规划", mode: "standard", planner: "codex", controller: "kiro", preferred_worker: "auto", reviewer: "claude" },
  "complex-kiro": { name: "复杂任务·纯 Kiro", mode: "saver", planner: "none", controller: "kiro", preferred_worker: "kiro", reviewer: "claude" },
  "bug-fix": { name: "Bug 修复", economy: false, controller: "kiro", preferred_worker: "dsh" },  // 旧格式：无 mode/planner/reviewer
  "economy": { name: "经济模式", economy: true, controller: "kiro", preferred_worker: "dsh" },
};
const FORM = { cwd: " /w ", prompt: "我的需求", timeout_retries: 2, timeout_s: null, acceptance: ["a"] };

test("全新打开默认日常编码模板和极致省额", () => {
  const s = S.initDispatchState(TEMPLATES, {});
  assert.equal(s.template, "daily-coding");
  assert.equal(s.mode, "saver");
  assert.deepEqual(s.roles, { planner: "none", controller: "kiro", worker: "kiro", reviewer: "claude" });
  const body = S.dispatchBody(s, FORM);
  assert.deepEqual(body, { cwd: "/w", prompt: "我的需求", timeout_retries: 2, timeout_s: null, worker: "kiro",
    preferred_worker: "kiro", reviewer: "claude", planner: "none", mode: "saver", economy: false, saver: true,
    template: "daily-coding", acceptance: ["a"] });
});

test("三种模式互斥，提交的 economy / saver 永不同时为 true", () => {
  let s = S.initDispatchState(TEMPLATES, {});
  for (const mode of ["standard", "economy", "saver", "economy", "standard"]) {
    s = S.setMode(s, mode);
    const b = S.dispatchBody(s, FORM);
    assert.equal(b.mode, mode);
    assert.deepEqual([b.economy, b.saver], [mode === "economy", mode === "saver"]);
  }
  assert.equal(S.setMode(s, "bogus"), s);
});

test("极致省额锁定角色，锁定的角色不能手动修改", () => {
  const s = S.setMode(S.setRole(S.setMode(S.initDispatchState(TEMPLATES, {}), "standard"), "worker", "dsh"), "saver");
  assert.deepEqual(S.lockedRoles(s), { planner: "none", controller: "kiro", worker: "kiro", reviewer: "claude" });
  assert.equal(S.setRole(s, "worker", "codex"), s);
  assert.equal(S.setRole(s, "planner", "codex"), s);
  const b = S.dispatchBody(s, FORM);
  assert.ok(![b.worker, b.preferred_worker, b.reviewer, b.planner].includes("codex"));
});

test("退出极致省额恢复之前的角色配置", () => {
  let s = S.setMode(S.initDispatchState(TEMPLATES, {}), "standard");
  s = S.setRole(S.setRole(S.setRole(s, "worker", "dsh"), "planner", "codex"), "controller", "auto");
  const custom = { ...s.roles };
  s = S.setMode(s, "saver");
  assert.equal(s.roles.worker, "kiro");
  assert.deepEqual(S.setMode(s, "standard").roles, custom);
  assert.deepEqual(S.setMode(s, "economy").roles, custom);
  // 套用极致省额模板后切回标准模式，同样恢复套用前的自定义角色
  s = S.applyTemplate(S.setMode(s, "standard"), "complex-kiro");
  assert.deepEqual(S.setMode(s, "standard").roles, custom);
  // 从未修改的模板切到极致省额模板再切回标准：保留模板角色，不恢复另一个模板的配置
  s = S.setMode(S.applyTemplate(S.applyTemplate(s, "complex-codex-plan"), "daily-coding"), "standard");
  assert.deepEqual(s.roles, { planner: "none", controller: "kiro", worker: "kiro", reviewer: "claude" });
});

test("模板切换预填整套配置；节省模板和 Codex 规划模板正确", () => {
  let s = S.applyTemplate(S.initDispatchState(TEMPLATES, {}), "simple-task");
  assert.equal(s.mode, "economy");
  assert.deepEqual(s.roles, { planner: "none", controller: "kiro", worker: "kiro", reviewer: "claude" });
  s = S.applyTemplate(s, "complex-codex-plan");
  assert.equal(s.mode, "standard");
  assert.deepEqual(s.roles, { planner: "codex", controller: "kiro", worker: "auto", reviewer: "claude" });
  assert.equal(S.dispatchBody(s, FORM).template, "complex-codex-plan");
});

test("手动改动关键配置后模板显示已修改，按自定义提交不计入模板统计", () => {
  let s = S.initDispatchState(TEMPLATES, {});
  s = S.setMode(s, "standard");
  assert.deepEqual(S.templateStatus(s), { id: "", name: "日常编码（推荐）", modified: true });
  assert.equal(S.dispatchBody(s, FORM).template, undefined);
  s = S.setMode(s, "saver");  // 改回原样：重新归属模板
  assert.equal(S.templateStatus(s).modified, false);
  assert.equal(S.dispatchBody(s, FORM).template, "daily-coding");
  s = S.setRole(S.applyTemplate(s, "complex-codex-plan"), "worker", "kiro");
  assert.equal(S.templateStatus(s).modified, true);
  assert.equal(S.dispatchBody(S.applyTemplate(s, "complex-codex-plan"), FORM).template, "complex-codex-plan");
});

test("模板和模式状态不包含任务内容、目录和验收要求，切换不会改动它们", () => {
  let s = S.initDispatchState(TEMPLATES, {});
  for (const step of [(x) => S.applyTemplate(x, "complex-codex-plan"), (x) => S.setMode(x, "economy"),
    (x) => S.setRole(x, "worker", "dsh"), (x) => S.applyTemplate(x, "daily-coding")]) {
    s = step(s);
    const b = S.dispatchBody(s, FORM);
    assert.deepEqual([b.prompt, b.cwd, b.acceptance], ["我的需求", "/w", ["a"]]);
    assert.deepEqual(Object.keys(s).sort(), ["mode", "roles", "saved", "template", "templates"]);
  }
});

test("历史模板（只有 economy、缺 planner / reviewer）兼容", () => {
  let s = S.applyTemplate(S.initDispatchState(TEMPLATES, {}), "economy");
  assert.equal(s.mode, "economy");
  assert.deepEqual(s.roles, { planner: "none", controller: "kiro", worker: "dsh", reviewer: "auto" });
  assert.equal(S.applyTemplate(s, "bug-fix").mode, "standard");
  assert.equal(S.dispatchBody(s, FORM).template, "economy");
});

test("历史任务重新派发、草稿恢复优先使用原设置", () => {
  let s = S.initDispatchState(TEMPLATES, { worker: "codex-lead", preferred_worker: "dsh", reviewer: "claude", planner: "none",
    economy: true, saver: false, prompt: "旧需求" });
  assert.equal(s.template, "");
  assert.equal(s.mode, "economy");
  assert.deepEqual(s.roles, { planner: "none", controller: "codex-lead", worker: "dsh", reviewer: "claude" });
  s = S.initDispatchState(TEMPLATES, { worker: "kiro", preferred_worker: "kiro", reviewer: "claude", saver: true,
    template: "daily-coding" });
  assert.equal(s.mode, "saver");
  assert.equal(s.template, "daily-coding");
  s = S.initDispatchState(TEMPLATES, { worker: "kiro", preferred_worker: "auto", reviewer: "auto", template: "daily-coding" });
  assert.equal(s.template, "");  // 与模板不一致的草稿按自定义恢复
  assert.equal(s.mode, "standard");
});

test("直接派发 Worker 不套用主控模式；自动和随机路由正确映射", () => {
  for (const [draftWorker, worker, target] of [["kiro-worker", "kiro", "kiro-worker"], ["random-worker", "random", "random-worker"],
    ["auto-worker", "auto", "auto-worker"], ["dsh", "dsh", "dsh"], ["codex", "codex", "codex"]]) {
    const s = S.initDispatchState(TEMPLATES, { worker: draftWorker, saver: false });
    assert.equal(S.isDirect(s), true);
    assert.equal(s.roles.worker, worker);
    const b = S.dispatchBody(s, FORM);
    assert.deepEqual(b, { cwd: "/w", prompt: "我的需求", timeout_retries: 2, timeout_s: null, worker: target });
  }
  let s = S.setMode(S.initDispatchState(TEMPLATES, {}), "standard");
  s = S.setRole(s, "controller", "direct");
  assert.equal(S.isDirect(s), true);
  assert.equal(S.setMode(s, "saver"), s);  // 直接派发时模式不可选
  assert.equal(S.templateStatus(s).modified, true);
  s = S.setRole(s, "controller", "random");
  assert.equal(S.dispatchBody(s, FORM).worker, "random");
  assert.equal(S.dispatchBody(S.setRole(s, "worker", "random"), FORM).preferred_worker, "random");
});

test("极致省额下不能切到直接派发（主控锁定）", () => {
  const s = S.initDispatchState(TEMPLATES, {});
  assert.equal(S.setRole(s, "controller", "direct"), s);
});
