const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const source = fs.readFileSync(path.join(__dirname, "../agent_hub/static/main-detail.js"), "utf8");
const css = fs.readFileSync(path.join(__dirname, "../agent_hub/static/main-detail.css"), "utf8");

class Text { constructor(t) { this.text = t; } }
function wrap(list) {
  return list.flat(Infinity).filter((c) => c !== null && c !== undefined && c !== false)
    .map((c) => (c && c.tag) ? c : new Text(String(c)));
}
function h(tag, attrs, ...children) {
  const el = {tag, attrs: {}, className: "", disabled: false, checked: false,
    replaceChildren(...n) { this.children = wrap(n); },
    set textContent(v) { this.children = [new Text(v)]; }};
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === undefined || v === null || v === false) continue;
    if (k === "class") el.className = v;
    else if (k === "disabled") el.disabled = true;
    else if (k.startsWith("on")) el["on" + k.slice(2)] = v;
    else el.attrs[k] = v;
  }
  el.children = wrap(children);
  return el;
}
const text = (n) => n instanceof Text ? n.text : (n.children || []).map(text).join("");
function find(n, pred, out = []) {
  if (n && n.tag) { if (pred(n)) out.push(n); n.children.forEach((c) => find(c, pred, out)); }
  return out;
}
const btn = (root, label) => find(root, (n) => n.tag === "button" && text(n) === label)[0];
const tick = () => new Promise((r) => setImmediate(r));

function boot(server) {
  const calls = [], toasts = [], copied = [];
  const ctx = {h, window: {}, badge: (s) => h("span", {}, s), workerTag: (w) => h("span", {}, w), actorName: String,
    fmtTime: String, centerLabels: {}, location: {hash: ""}, Date,
    navigator: {clipboard: {writeText: async (v) => { copied.push(v); }}},
    toast: (m, bad) => toasts.push({m, bad: !!bad}),
    api: async (url, opts = {}) => { calls.push({url, ...opts}); return server(url, opts); }};
  vm.runInNewContext(source, ctx);
  return {t: ctx.window.__mainDetailTest, ctx, calls, toasts, copied};
}

const summary = "交付汇总\n一、完成情况：全部完成\n二、测试：通过\n三、风险：<b>无</b>";
const row = {main_id: "m/1", report: {title: "交付报告", completed: true, summary, metrics: {calls: {total: 3}, duration: {wall_s: 27}, acceptance: {passed: 2, total: 3}}},
  evidence: [], progress: {},
  checkpoints: [{task_id: "t1", stage: "执行", branch: "agent/x", commit: "0123456789abcdef", created_at: 1}]};
const preview = {token: "tok", files: ["a.py", "src/<b>.js"], total: 2, stage: "执行", branch: "agent/x"};

test("报告展示完整 summary、结构化指标，可复制完整报告", async () => {
  const {t, copied, toasts} = boot(() => ({}));
  const node = t.reportPanel(row);
  const s = text(node);
  assert.ok(s.includes(summary));
  assert.match(s, /执行耗时27 秒/);
  assert.ok(s.includes("验收通过2 / 3"));
  assert.ok(!s.includes("wall_s"));
  btn(node, "复制完整报告").onclick();
  await tick();
  assert.deepEqual(copied, [summary]);
  assert.equal(toasts[0].bad, false);
});

test("恢复点列表显示阶段、分支、提交；无恢复点有提示", () => {
  const {t} = boot(() => ({}));
  const s = text(t.reportPanel(row));
  assert.match(s, /执行/);
  assert.match(s, /agent\/x/);
  assert.match(s, /0123456789ab/);
  assert.match(s, /不会改动原项目/);
  assert.match(text(t.reportPanel({report: null})), /还没有恢复点/);
});

test("预览→确认→恢复：显示影响，未勾选不能恢复，发送 confirm:true，显示结果目录", async () => {
  const {t, calls, copied} = boot((url) => url.endsWith("/preview") ? preview : {path: "/hub/restores/r1"});
  const node = t.reportPanel(row);
  btn(node, "预览恢复").onclick();
  await tick();
  assert.equal(calls[0].url, "/api/main-tasks/m%2F1/checkpoints/t1/preview");
  assert.deepEqual(JSON.parse(JSON.stringify(calls[0].body)), {});
  const s = text(node);
  assert.match(s, /影响/);
  assert.match(s, /2 个文件/);
  assert.match(s, /原项目目录、分支和工作区都不会被修改/);
  assert.match(s, /src\/<b>\.js/);
  assert.match(s, /过期/);
  const go = btn(node, "确认恢复");
  assert.equal(go.disabled, true);
  await go.onclick();
  assert.equal(calls.length, 1, "未勾选不应发请求");
  const check = find(node, (n) => n.tag === "input" && n.attrs.type === "checkbox")[0];
  check.checked = true; check.onchange();
  assert.equal(go.disabled, false);
  const p = go.onclick();
  go.onclick(); // 连点只发一次
  await p; await tick();
  assert.equal(calls.length, 2);
  assert.equal(calls[1].url, "/api/main-tasks/m%2F1/checkpoints/t1/restore");
  assert.deepEqual(JSON.parse(JSON.stringify(calls[1].body)), {token: "tok", confirm: true});
  assert.match(text(node), /\/hub\/restores\/r1/);
  assert.match(text(node), /原项目未改动/);
  btn(node, "复制目录").onclick();
  await tick();
  assert.deepEqual(copied, ["/hub/restores/r1"]);
});

test("token 过期：显示过期提示并可重新预览", async () => {
  const {t, calls} = boot((url) => {
    if (url.endsWith("/restore")) throw new Error("预览已过期，请重新预览");
    return preview;
  });
  const node = t.reportPanel(row);
  btn(node, "预览恢复").onclick();
  await tick();
  const check = find(node, (n) => n.tag === "input" && n.attrs.type === "checkbox")[0];
  check.checked = true; check.onchange();
  await btn(node, "确认恢复").onclick();
  assert.match(text(node), /预览已过期或失效/);
  btn(node, "重新预览").onclick();
  await tick();
  assert.equal(calls.filter((c) => c.url.endsWith("/preview")).length, 2);
  assert.ok(btn(node, "确认恢复"));
});

test("本地超时的预览不发恢复请求", async () => {
  const {t, ctx, calls} = boot(() => preview);
  const node = t.reportPanel(row);
  btn(node, "预览恢复").onclick();
  await tick();
  const realNow = Date.now;
  ctx.Date.now = () => realNow() + 11 * 60 * 1000;
  try {
    const check = find(node, (n) => n.tag === "input" && n.attrs.type === "checkbox")[0];
    check.checked = true; check.onchange();
    await btn(node, "确认恢复").onclick();
  } finally { ctx.Date.now = realNow; }
  assert.equal(calls.length, 1);
  assert.match(text(node), /重新预览/);
});

test("窄屏：恢复点与指标样式在 700px 下单列", () => {
  const narrow = css.slice(css.lastIndexOf("@media (max-width: 700px)"));
  assert.match(narrow, /\.md-metrics dl/);
  assert.match(narrow, /\.md-cp-ops button/);
  assert.match(css, /\.md-cp-path[^}]*overflow-wrap: anywhere/);
});

test("省额报告复制交接摘要而非完整日志", async () => {
  const {t, copied} = boot(() => ({}));
  const brief = "主任务 T1 测试通过，终审驳回，app.py:42 需补测试";
  const panel = t.reportPanel({...row,report:{...row.report,brief}});
  assert(text(panel).includes(brief));
  await btn(panel,"复制验收与交接摘要").onclick();
  assert.deepEqual(copied,[brief]);
});
