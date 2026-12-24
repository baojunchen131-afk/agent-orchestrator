// E1：按 index.html 顺序加载全部前端脚本，确认加载时没有引用错误，路由表里的页面函数都已定义，
// 每个路由都能渲染出内容（接口返回空数据），原链接刷新后进入同一页面。
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const dir = path.join(__dirname, "../agent_hub/static");
const html = fs.readFileSync(path.join(dir, "index.html"), "utf8");
const scripts = [...html.matchAll(/<script src="\/static\/([\w-]+\.js)"><\/script>/g)].map((m) => m[1]);

class Node {}

function element(tag) {
  const el = Object.assign(Object.create(Node.prototype), {
    tagName: String(tag).toUpperCase(), children: [], attributes: {}, style: {}, dataset: {}, hidden: false,
    classList: { add() {}, remove() {}, toggle() {}, contains: () => false },
    append(...nodes) { this.children.push(...nodes); }, appendChild(n) { this.children.push(n); return n; },
    replaceChildren(...nodes) { this.children = nodes; }, prepend(...nodes) { this.children.unshift(...nodes); },
    setAttribute(k, v) { this.attributes[k] = v; }, getAttribute(k) { return this.attributes[k]; },
    removeAttribute(k) { delete this.attributes[k]; }, addEventListener() {}, removeEventListener() {},
    querySelector: () => null, querySelectorAll: () => [], closest: () => null, remove() {}, focus() {}, click() {},
    scrollIntoView() {}, insertBefore(n) { this.children.push(n); return n; }, cloneNode() { return element(tag); },
  });
  Object.defineProperty(el, "textContent", {
    get() { return this.children.map((c) => (typeof c === "string" ? c : c.textContent || "")).join(""); },
    set(v) { this.children = [String(v)]; },
  });
  return el;
}

function boot(hash) {
  const nodes = { app: element("main"), toast: element("div") };
  const errors = [];
  const ctx = {
    console: { log() {}, warn() {}, error: (...a) => errors.push(a.join(" ")) },
    location: { hash, pathname: "/", search: "" }, history: { replaceState() {} },
    localStorage: { getItem: () => "tok", setItem() {}, removeItem() {} },
    sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} }, Node,
    document: {
      getElementById: (id) => nodes[id] || element("div"), createElement: element,
      createTextNode: (t) => String(t), querySelector: () => null, querySelectorAll: () => [],
      addEventListener() {}, body: element("body"),
    },
    fetch: async (url) => ({ ok: true, status: 200, json: async () => (String(url).startsWith("/api/workdirs") ? { dirs: [] } : {}) }),
    setInterval: () => 0, clearInterval() {}, setTimeout: () => 0, clearTimeout() {},
    addEventListener() {}, confirm: () => false, alert() {}, navigator: { clipboard: { writeText: async () => {} } },
    URLSearchParams, Date, Math, JSON, Promise, Set, Map, Object, Array, String, Number, Intl, encodeURIComponent,
    decodeURIComponent, isNaN, parseInt, parseFloat, RegExp, Error, Symbol,
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  for (const name of scripts) {
    vm.runInContext(fs.readFileSync(path.join(dir, name), "utf8"), ctx, { filename: name });
  }
  return { ctx, nodes, errors };
}

test("脚本按顺序加载，路由表中的页面函数都已定义", () => {
  assert.equal(scripts.at(-1), "app.js");
  assert.ok(scripts.indexOf("app-core.js") < scripts.indexOf("main-detail.js"));
  const { ctx } = boot("#/overview");
  const routes = vm.runInContext("routes()", ctx);
  for (const [name, fn] of Object.entries(routes)) assert.equal(typeof fn, "function", name);
});

for (const hash of ["#/overview", "#/tasks", "#/executions", "#/decisions", "#/new", "#/config", "#/steering",
  "#/main/20261224-100000-kiro-aaaaaa", "#/tasks/20261224-100000-kiro-aaaaaa"]) {
  test(`刷新 ${hash} 进入同一页面并渲染内容`, async () => {
    const { nodes, errors } = boot(hash);
    await new Promise((r) => setImmediate(r));
    assert.ok(nodes.app.children.length > 0, hash);
    assert.deepEqual(errors, []);
  });
}
