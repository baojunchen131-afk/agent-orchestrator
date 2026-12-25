const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const dir = path.join(__dirname, "../agent_hub/static");
const source = fs.readFileSync(path.join(dir, "policies.js"), "utf8");

function h(tag, attrs, ...children) {
  const el = { tag, className: "", attrs: {}, listeners: {}, value: "", disabled: false, children: [],
    append(...n) { this.children.push(...n); }, replaceChildren(...n) { this.children = n.map(c => c == null ? String(c) : c); } };
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === undefined || v === null || v === false) continue;
    if (k === "class") el.className = v;
    else if (k === "value") el.value = v;
    else if (k === "disabled") el.disabled = true;
    else if (k.startsWith("on")) el.listeners[k.slice(2)] = v;
    else el.attrs[k] = v;
  }
  el.children = children.flat(Infinity).filter((c) => c !== null && c !== undefined && c !== false);
  return el;
}
const flat = (n, out = []) => { if (n && typeof n === "object") { out.push(n); (n.children || []).forEach((c) => flat(c, out)); } return out; };
const text = (n) => (n == null || n === false ? "" : typeof n !== "object" ? String(n) : (n.children || []).map(text).join(""));
const button = (root, label) => flat(root).find((e) => e.tag === "button" && text(e) === label);
const byLabel = (root, label) => flat(root).find((e) => e.attrs["aria-label"] === label);
const tick = () => new Promise((r) => setImmediate(r));

function boot(server) {
  const calls = [], toasts = [];
  const ctx = { h, toast: (m, e) => toasts.push({ m, e: !!e }), confirm: () => ctx.confirmAnswer, confirmAnswer: true,
    api: async (url, opts = {}) => { calls.push({ url, ...opts }); return server(url, opts); } };
  vm.runInNewContext(source, ctx);
  return { ctx, calls, toasts };
}

test("预算：空值继承、0 限制、null 取消三态往返，未知字段保留", () => {
  const { ctx } = boot(() => ({}));
  const orig = { default: { max_parallel: 3, max_per_worker: { codex: 4 }, extra: 1 },
    projects: { "/p": { max_children: 0, max_per_worker: { codex: null } } }, note: "x" };
  const st = ctx.pcBudgetState(orig);
  assert.equal(st.projects[0].limits.fields.max_children.mode, "set");
  assert.equal(st.projects[0].limits.workers.codex.mode, "null");
  assert.equal(st.projects[0].limits.fields.max_parallel.mode, "");
  assert.deepEqual(JSON.parse(JSON.stringify(ctx.pcBudgetValue(st, orig))), orig);
  st.default.fields.max_autofix = { mode: "set", text: "0" };
  st.default.workers.codex = { mode: "", text: "" };
  st.projects[0].limits.fields.max_parallel = { mode: "null", text: "" };
  const v = ctx.pcBudgetValue(st, orig);
  assert.equal(v.default.max_autofix, 0);
  assert.equal(v.default.max_per_worker, undefined);
  assert.equal(v.projects["/p"].max_parallel, null);
  assert.equal(v.note, "x");
  st.default.fields.max_children = { mode: "set", text: "-1" };
  assert.throws(() => ctx.pcBudgetValue(st, orig), /非负整数/);
  const st2 = ctx.pcBudgetState({});
  st2.projects.push({ path: "rel", limits: ctx.pcLimitsState({}) });
  assert.throws(() => ctx.pcBudgetValue(st2, {}), /绝对路径/);
  st2.projects = [];
  assert.deepEqual(JSON.parse(JSON.stringify(ctx.pcBudgetValue(st2, {}))), {});
});

test("路由：顺序调整、权重校验、空则删除字段", () => {
  const { ctx } = boot(() => ({}));
  const orig = { code_order: ["codex", "kiro"], weights: { kiro: 3 } };
  const st = ctx.pcRoutingState(orig);
  st.orders.code_order = ctx.pcMoveItem(st.orders.code_order, 1, -1);
  st.orders.docs_order = ["claude"];
  st.weights.kiro = "";
  st.weights.codex = "2";
  assert.deepEqual(JSON.parse(JSON.stringify(ctx.pcRoutingValue(st, orig))),
    { code_order: ["kiro", "codex"], docs_order: ["claude"], weights: { codex: 2 } });
  st.weights.codex = "0";
  assert.throws(() => ctx.pcRoutingValue(st, orig), /正整数/);
  st.weights.codex = "1.5";
  assert.throws(() => ctx.pcRoutingValue(st, orig), /正整数/);
});

test("面板：加载、编辑、带 revision 保存、失败保留修改、恢复内置", async () => {
  let rev = "r1", fail = false;
  const { ctx, calls, toasts } = boot((url, opts) => {
    if (opts.method === "PUT") {
      if (fail) throw new Error("revision 已过期");
      rev = "r" + (Number(rev.slice(1)) + 1);
      return { value: opts.body.value, revision: rev };
    }
    return { value: { code_order: ["codex"] }, revision: rev };
  });
  const panel = ctx.pcPanel("routing");
  await tick();
  assert.match(text(panel), /1\. codex/);
  assert.match(text(panel), /已自定义/);
  const add = byLabel(panel, "编码任务 添加候选");
  add.value = "kiro"; add.listeners.change();
  button(panel, "保存自动路由").listeners.click();
  await tick();
  const put = calls.find((c) => c.method === "PUT");
  assert.deepEqual(JSON.parse(JSON.stringify(put.body)), { value: { code_order: ["codex", "kiro"] }, revision: "r1" });
  assert.equal(panel.pc.revision, "r2");

  fail = true;
  const w = byLabel(panel, "dsh 权重");
  w.value = "5"; w.listeners.input();
  button(panel, "保存自动路由").listeners.click();
  await tick();
  assert.match(text(panel), /保存失败：revision 已过期/);
  assert.equal(panel.pc.state.weights.dsh, "5");
  assert.ok(toasts.some((t) => t.e));

  fail = false;
  ctx.confirmAnswer = false;
  button(panel, "恢复内置").listeners.click();
  assert.equal(calls.filter((c) => c.method === "PUT").length, 2);
  ctx.confirmAnswer = true;
  button(panel, "恢复内置").listeners.click();
  await tick();
  const last = calls.filter((c) => c.method === "PUT").pop();
  assert.deepEqual(JSON.parse(JSON.stringify(last.body)), { value: {}, revision: "r2" });
  assert.match(text(panel), /使用内置/);
});

test("面板：预算加载失败显示错误且禁止保存；非法输入不发请求", async () => {
  let ok = false;
  const { ctx, calls } = boot(() => { if (!ok) throw new Error("HTTP 500"); return { value: {}, revision: "a" }; });
  const panel = ctx.pcPanel("budgets");
  await tick();
  assert.match(text(panel), /加载失败：HTTP 500/);
  assert.equal(button(panel, "保存任务预算").disabled, true);
  ok = true;
  button(panel, "重新加载").listeners.click();
  await tick();
  const mode = byLabel(panel, "同时运行的子任务数 方式");
  mode.value = "set"; mode.listeners.change();
  const num = byLabel(panel, "同时运行的子任务数");
  num.value = "abc"; num.listeners.input();
  button(panel, "保存任务预算").listeners.click();
  await tick();
  assert.equal(calls.filter((c) => c.method === "PUT").length, 0);
  assert.match(text(panel), /非负整数/);
  button(panel, "+ 添加项目").listeners.click();
  assert.ok(text(panel).includes("继承默认"));
});

test("面板：revision 只显示短版本，提交仍用完整值", async () => {
  const full = "0123456789abcdef0123456789abcdef01234567";
  const { ctx, calls } = boot((url, opts) => opts.method === "PUT"
    ? { value: opts.body.value, revision: full.split("").reverse().join("") } : { value: {}, revision: full });
  const panel = ctx.pcPanel("routing");
  await tick();
  assert.ok(!text(panel).includes(full));
  assert.match(text(panel), /版本 01234567(?![0-9a-f])/);
  const add = byLabel(panel, "文档任务 添加候选");
  add.value = "kiro"; add.listeners.change();
  button(panel, "保存自动路由").listeners.click();
  await tick();
  assert.equal(calls.find((c) => c.method === "PUT").body.revision, full);
  assert.ok(!text(panel).includes(panel.pc.revision));
  assert.match(text(panel), /版本 76543210/);
});

test("面板：保存中整个表单禁用，增删移动被忽略，结束后恢复原禁用状态", async () => {
  let release;
  const { ctx, calls } = boot((url, opts) => opts.method === "PUT"
    ? new Promise((r) => { release = () => r({ value: opts.body.value, revision: "b" }); })
    : { value: { code_order: ["codex", "kiro"], projects: { "/p": {} } }, revision: "a" });
  const panel = ctx.pcPanel("budgets");
  await tick();
  const mode = byLabel(panel, "同时运行的子任务数 方式");
  mode.value = "set"; mode.listeners.change();
  button(panel, "保存任务预算").listeners.click();
  await tick();
  assert.equal(calls.filter((c) => c.method === "PUT").length, 1);
  const fs1 = flat(panel).find((e) => e.tag === "fieldset");
  assert.equal(fs1.disabled, true);
  assert.equal(button(panel, "保存任务预算").disabled, true);
  button(panel, "+ 添加项目").listeners.click();
  button(panel, "删除项目").listeners.click();
  assert.equal(panel.pc.state.projects.length, 1);
  release();
  await tick();
  assert.equal(flat(panel).find((e) => e.tag === "fieldset").disabled, false);
  assert.equal(byLabel(panel, "子任务总次数（含重试）").disabled, true);
  assert.equal(byLabel(panel, "同时运行的子任务数").disabled, false);

  const r = boot((url, opts) => opts.method === "PUT"
    ? new Promise((res) => { release = () => res({ value: opts.body.value, revision: "b" }); })
    : { value: { code_order: ["codex", "kiro"] }, revision: "a" });
  const rp = r.ctx.pcPanel("routing");
  await tick();
  byLabel(rp, "dsh 权重").value = "2"; byLabel(rp, "dsh 权重").listeners.input();
  button(rp, "保存自动路由").listeners.click();
  await tick();
  const chips = flat(rp).filter((e) => e.title === undefined && e.attrs.title === "前移");
  assert.equal(chips[0].disabled, true);
  chips[1].listeners.click();
  const addSel = byLabel(rp, "编码任务 添加候选");
  addSel.value = "claude"; addSel.listeners.change();
  assert.deepEqual([...rp.pc.state.orders.code_order], ["codex", "kiro"]);
  release();
  await tick();
  assert.equal(rp.pc.revision, "b");
});

test("样式：面板防横向溢出", () => {
  const css = fs.readFileSync(path.join(dir, "policies.css"), "utf8");
  assert.match(css, /\.pc-panel \{[^}]*min-width: 0/);
  assert.match(css, /\.pc-body \{[^}]*min-width: 0[^}]*border: 0/);
  assert.match(css, /\.pc-rev \{[^}]*text-overflow: ellipsis/);
  assert.doesNotMatch(css, /min-width: 180px/);
});

test("页面接入：index.html 引入、app.js 嵌入配置页", () => {
  const html = fs.readFileSync(path.join(dir, "index.html"), "utf8");
  assert.ok(html.indexOf("policies.js") < html.indexOf("app.js") && html.includes("policies.css"));
  assert.match(require("./app_source.cjs").appSource(), /app\.append\(pcView\(\)\)/);
});

test("自动路由和预算无警告时不显示 null 文本", async () => {
  const { ctx } = boot(() => ({value:{},revision:"absent"}));
  const panels = ["routing", "budgets"].map(name => ctx.pcPanel(name));
  await tick();
  for (const panel of panels) {
    assert.match(text(panel), /使用内置/);
    assert.ok(!panel.children.includes("null"));
  }
});

test("Kiro 手动刷新绕过缓存，保留选择和失败前的列表", async () => {
  const { ctx, calls } = boot(() => calls.length === 1
    ? {kiro:{choices:["glm-5","gpt-test"]}} : {kiro:{error:"读取失败"}});
  vm.runInNewContext(fs.readFileSync(path.join(dir, "app-config.js"), "utf8"), ctx);
  let dirty = true;
  const picker = ctx.kiroPicker("glm-5", {choices:["glm-5"]}, () => dirty);
  const refresh = button(picker.hint, "刷新模型列表");
  await refresh.listeners.click();
  assert.equal(calls.length, 0);
  dirty = false;
  await refresh.listeners.click();
  assert.equal(calls[0].url, "/api/models?refresh=1");
  assert.equal(picker.select.value, "glm-5");
  assert.match(text(picker.select), /gpt-test/);
  await refresh.listeners.click();
  assert.match(text(picker.select), /gpt-test/);
  assert.match(picker.hint.children[0].textContent, /读取失败/);
});
