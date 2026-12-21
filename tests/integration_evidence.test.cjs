const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const source = fs.readFileSync(path.join(__dirname, "../agent_hub/static/main-detail.js"), "utf8");
const css = fs.readFileSync(path.join(__dirname, "../agent_hub/static/main-detail.css"), "utf8");

class Text { constructor(t) { this.text = t; } }
function h(tag, attrs, ...children) {
  const el = {tag, attrs: {}, className: ""};
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === undefined || v === null || v === false) continue;
    if (k === "class") el.className = v; else el.attrs[k] = v;
  }
  // 与 app.js 相同：非节点一律转成文本节点，不解析 HTML
  el.children = children.flat(Infinity).filter((c) => c !== null && c !== undefined && c !== false)
    .map((c) => (c && c.tag) ? c : new Text(String(c)));
  return el;
}
const text = (n) => n instanceof Text ? n.text : (n.children || []).map(text).join("");
function find(n, pred, out = []) {
  if (n && n.tag) { if (pred(n)) out.push(n); n.children.forEach((c) => find(c, pred, out)); }
  return out;
}

function boot() {
  const ctx = {h, window: {}, badge: (s) => h("span", {}, s), workerTag: (w) => h("span", {}, w), actorName: String,
    fmtTime: String, centerLabels: {}, location: {hash: ""}};
  vm.runInNewContext(source, ctx);
  return ctx.window.__mainDetailTest;
}

const failed = {status: "failed", branch: "agent/<b>", files: ["src/<img src=x onerror=1>.py", "b.js"],
  checks: [{name: "合并检查", status: "failed", detail: "<script>冲突</script>"}, {name: "单测", status: "passed", detail: ""}],
  error: "合并冲突 <b>"};

test("集成失败显示分支、失败原因、检查和可展开文件，文本不被解析", () => {
  const t = boot();
  const node = t.integrationNode(failed, "当前轮集成检查");
  const s = text(node);
  assert.match(s, /未通过/);
  assert.match(s, /agent\/<b>/);
  assert.match(s, /失败原因：合并冲突 <b>/);
  assert.match(s, /<script>冲突<\/script>/);
  const details = find(node, (n) => n.tag === "details");
  assert.equal(details.length, 1);
  assert.match(text(details[0]), /差异文件 2 个/);
  assert.equal(find(node, (n) => ["script", "img"].includes(n.tag)).length, 0);
  assert.ok(node.className.includes("bad"));
});

test("集成失败时交付报告不能标为已完成，下一步提示为失败", () => {
  const t = boot();
  const row = {integration: failed, report: {completed: true, title: "交付完成", summary: "x", test: "通过", review: "通过"},
    evidence: [], progress: {}};
  const s = text(t.reportPanel(row));
  assert.match(s, /未完成/);
  assert.doesNotMatch(s, /已完成/);
  assert.equal(t.nextInfo(row)[0], "bad");
});

test("区分测试通过与审查未终审", () => {
  const t = boot();
  const row = {current_id: "L", evidence: [{task_id: "L", role: "lead", validation: "passed"}], progress: {}};
  const s = text(t.statusLine(row));
  assert.match(s, /测试：通过/);
  assert.match(s, /独立审查：未终审/);
  assert.match(s, /当前轮集成：未提供/);
  assert.match(text(t.reviewPanel(row)), /独立审查未终审/);
  assert.match(text(t.statusLine({...row, review_skipped: "已关闭"})), /未终审（已关闭）/);
});

test("旧记录没有 integration 时各面板照常渲染", () => {
  const t = boot();
  const row = {current_id: "L", progress: {}, report: {completed: true, summary: "旧", title: "交付完成"},
    evidence: [{task_id: "L", role: "lead", validation: "passed", files: ["a.py"], branch: "main"}]};
  assert.equal(t.integrationNode(undefined), null);
  assert.match(text(t.reportPanel(row)), /已完成/);
  assert.match(text(t.testsPanel(row)), /测试结果：通过/);
  assert.match(text(t.changesPanel(row.evidence)), /a\.py/);
});

test("测试页展示当前轮集成，历史轮次单独标注", () => {
  const t = boot();
  const row = {current_id: "L2", integration: failed, progress: {},
    evidence: [{task_id: "L1", role: "lead", validation: "passed", integration: {status: "passed", files: [], checks: []}},
      {task_id: "L2", role: "lead", validation: "passed", integration: failed}]};
  const s = text(t.testsPanel(row));
  assert.match(s, /当前轮集成检查/);
  assert.equal((s.match(/集成检查（历史轮次）/g) || []).length, 1);
});

test("样式包含集成检查类名", () => {
  assert.match(css, /\.md-integration/);
  assert.match(css, /\.md-checks/);
});
