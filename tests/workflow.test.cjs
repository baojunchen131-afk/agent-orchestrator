const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const appSrc = require("./app_source.cjs").appSource();
const mdSrc = fs.readFileSync(path.join(__dirname, "../agent_hub/static/main-detail.js"), "utf8");
const css = fs.readFileSync(path.join(__dirname, "../agent_hub/static/main-detail.css"), "utf8");

class Text { constructor(t) { this.text = t; } }
function h(tag, attrs, ...children) {
  const el = {tag, attrs: {}, className: ""};
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === undefined || v === null || v === false) continue;
    if (k === "class") el.className = v; else el.attrs[k] = v;
  }
  el.children = children.flat(Infinity).filter((c) => c !== null && c !== undefined && c !== false)
    .map((c) => (c && c.tag) ? c : new Text(String(c)));
  return el;
}
const text = (n) => n instanceof Text ? n.text : (n.children || []).map(text).join("");
const find = (n, pred, out = []) => { if (n && n.tag) { if (pred(n)) out.push(n); n.children.forEach((c) => find(c, pred, out)); } return out; };

function helpers() {
  const part = appSrc.slice(appSrc.indexOf("function acceptanceLines("), appSrc.indexOf("let toastTimer"));
  const ctx = {};
  vm.runInNewContext(part + "\nthis.acceptanceLines = acceptanceLines; this.continueBody = continueBody; this.acceptanceTexts = acceptanceTexts;", ctx);
  return ctx;
}

function boot(calls = []) {
  const ctx = {h, window: {}, badge: (s) => h("span", {}, s), workerTag: (w) => h("span", {}, w), actorName: String,
    fmtTime: String, centerLabels: {}, location: {hash: ""}, toast: () => {},
    api: async (url, opts) => { calls.push([url, opts]); return {}; }};
  vm.runInNewContext(mdSrc, ctx);
  return ctx.window.__mainDetailTest;
}

test("逐行清单去空行；继续时无修改不传，修改须填原因", () => {
  const {acceptanceLines, continueBody, acceptanceTexts} = helpers();
  assert.deepEqual([...acceptanceLines(" a \r\n\n b\n  ")], ["a", "b"]);
  const orig = acceptanceTexts({items: [{id: "1", text: "a"}, {id: "2", text: "b"}]});
  assert.deepEqual(JSON.parse(JSON.stringify(continueBody("p", orig, "a\n\nb\n", ""))), {prompt: "p"});
  assert.throws(() => continueBody("p", orig, "a\nc", " "), /原因/);
  assert.deepEqual(JSON.parse(JSON.stringify(continueBody("p", orig, "a\nc", " 需求变 "))),
    {prompt: "p", acceptance: ["a", "c"], acceptance_reason: "需求变"});
  assert.deepEqual(JSON.parse(JSON.stringify(continueBody("p", [], "", ""))), {prompt: "p"});
});

test("新派发表单只在有清单时提交 acceptance；继续页面接入清单与原因", () => {
  assert.match(fs.readFileSync(path.join(__dirname, "../agent_hub/static/dispatch-state.js"), "utf8"),
    /if \(form\.acceptance && form\.acceptance\.length\) body\.acceptance = form\.acceptance;/);
  assert.match(appSrc, /continueBody\(contText\.value, contOriginal, contAcc\.value, contReason\.value\)/);
  assert.match(appSrc, /acceptanceField\.hidden = direct;/);
});

test("验收清单显示当前与历史版本、逐项证据、初审与独立终审区别，文本不解析", () => {
  const t = boot();
  const row = {review_id: "R", evidence: [{role: "review", task_id: "R", verdict: "fail"}], acceptance: {
    current: {task_id: "L2", version: 2, reason: "加 <b>一项</b>", reported: true, items: [
      {id: "1", text: "<img src=x>", passed: true, evidence: "pytest <ok>"},
      {id: "2", text: "二", passed: false, evidence: ""}, {id: "3", text: "三", passed: null, evidence: ""}]},
    history: [{task_id: "L1", version: 1, reason: "", reported: false, items: [{id: "1", text: "旧", passed: null}]}]}};
  const node = t.acceptanceNode(row);
  const s = text(node);
  for (const re of [/当前清单 v2/, /修改原因：加 <b>一项<\/b>/, /初审 1\/3 项通过/, /初审通过/, /初审未通过/, /缺少证据/,
    /pytest <ok>/, /<img src=x>/, /独立终审/, /驳回/, /初审通过不等于终审通过/, /历史版本 1 个/, /历史清单 v1/, /初审缺失/])
    assert.match(s, re);
  assert.equal(t.acceptanceNode({}), null);
  const tests = text(t.testsPanel({...row, evidence: []}));
  assert.match(tests, /验收清单/);
});

test("调度图分层、按优先级排序，只有排队节点可插队；插队调用授权 API", async () => {
  const calls = [];
  const t = boot(calls);
  const nodes = [
    {id: "a", prompt: "<b>A</b>", priority: 0, depends_on: [], status: "succeeded", task_id: "t1"},
    {id: "b", prompt: "B", priority: 1, depends_on: ["a"], status: "queued"},
    {id: "c", prompt: "C", priority: 5, depends_on: ["a"], status: "queued"},
    {id: "d", prompt: "D", priority: 0, depends_on: ["b", "c"], status: "blocked", error: "依赖失败"},
    {id: "x", prompt: "X", priority: 0, depends_on: ["missing"], status: "failed"}];
  const ls = t.layers(nodes).map((l) => l.map((n) => n.id));
  assert.deepEqual(JSON.parse(JSON.stringify(ls)), [["a"], ["c", "b"], ["d"], ["x"]]);
  let reloaded = 0;
  const node = t.scheduleNode({main_id: "m/1", schedule: {owner: "L", nodes}}, () => { reloaded++; });
  const s = text(node);
  assert.match(s, /第 1 层/); assert.match(s, /<b>A<\/b>/); assert.match(s, /依赖失败/); assert.match(s, /阻塞/);
  const jump = find(node, (n) => n.tag === "button" && text(n) === "插队");
  assert.equal(jump.length, 2);
  await jump[1].attrs.onclick();  // 第 2 层第二个是 b
  assert.equal(calls[0][0], "/api/main-tasks/m%2F1/schedule/b/priority");
  assert.deepEqual(JSON.parse(JSON.stringify(calls[0][1])), {method: "POST", body: {priority: 6}});
  assert.equal(reloaded, 1);
  assert.equal(t.scheduleNode({}), null);
  const units = text(t.unitsPanel({main_id: "m", units: [], attempts: [], schedule: {nodes, error: "部分失败"}}, () => {}));
  assert.match(units, /调度依赖图/); assert.match(units, /部分失败/);
});

test("新样式有窄屏规则", () => {
  assert.match(css, /\.md-nodes/);
  assert.match(css, /@media \(max-width: 700px\)[^}]*\{[^}]*\.md-nodes/);
});

test("审查结论过期：报告、清单、审查、测试页都显示原因且不算完成；无过期保持原样", () => {
  const t = boot();
  const why = "src/a.py 在审查后被修改";
  const row = {review_id: "R", review_stale: why, state: "abnormal", current_id: "L",
    evidence: [{role: "review", task_id: "R", verdict: "pass", stale: why}],
    report: {completed: true, title: "交付完成", review: "通过", summary: "s"},
    acceptance: {current: {task_id: "L", version: 2, reported: true, items: [{id: "1", text: "a", passed: true, evidence: "ok"}]}, history: []}};
  const rep = text(t.reportPanel(row));
  assert.match(rep, /未完成/); assert.doesNotMatch(rep, /已完成/); assert.match(rep, /已过期/); assert.match(rep, new RegExp(why));
  for (const node of [t.acceptanceNode(row), t.reviewPanel(row), t.testsPanel(row)]) {
    const s = text(node);
    assert.match(s, /已过期/); assert.match(s, new RegExp(why)); assert.doesNotMatch(s, /独立审查：通过/);
  }
  assert.match(text(t.reviewPanel(row)), /结论已过期/);
  const [cls, msg] = t.nextInfo(row);
  assert.equal(cls, "bad"); assert.match(msg, /过期/);
  const ok = {...row, review_stale: undefined, state: "completed", evidence: [{role: "review", task_id: "R", verdict: "pass"}]};
  assert.match(text(t.reportPanel(ok)), /已完成/);
  assert.doesNotMatch(text(t.reviewPanel(ok)), /过期/);
  assert.match(text(t.statusLine(ok)), /独立审查：通过/);
});

test("证据版本与清单不符时提示不计入本轮", () => {
  const t = boot();
  const s = text(t.acceptanceNode({acceptance: {current: {task_id: "L", version: 3, evidence_version: 2, reported: false,
    items: [{id: "1", text: "a", passed: null, evidence: ""}]}, history: []}}));
  assert.match(s, /证据属于清单 v2/); assert.match(s, /初审 0\/1 项通过/);
});
