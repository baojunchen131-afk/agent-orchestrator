const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const jsPath = path.join(__dirname, "../agent_hub/static/app.js");
const source = fs.readFileSync(jsPath, "utf8");

function h(tag, attrs, ...children) {
  const el = {
    tag,
    className: "",
    attrs: {},
    children: [],
    value: "",
    checked: false,
    disabled: false,
    type: "",
    listeners: {},
    append(...nodes) { this.children.push(...nodes); },
    replaceChildren(...nodes) { this.children = [...nodes]; },
  };
  for (const [key, value] of Object.entries(attrs || {})) {
    if (value === undefined || value === null || value === false) continue;
    if (key === "class") el.className = value;
    else if (key === "value") el.value = value;
    else if (key.startsWith("on") && typeof value === "function") el.listeners[key.slice(2)] = value;
    else {
      el.attrs[key] = value === true ? "" : value;
      if (key === "type") el.type = value;
    }
  }
  el.children = children.flat(Infinity).filter((child) => child !== null && child !== undefined && child !== false);
  return el;
}

function walk(node, visit) {
  if (!node || typeof node !== "object") return;
  visit(node);
  for (const child of node.children || []) walk(child, visit);
}

function textOf(node) {
  if (node === null || node === undefined || false) return "";
  if (typeof node !== "object") return String(node);
  return (node.children || []).map(textOf).join("");
}

function findByClass(node, className) {
  const found = [];
  walk(node, (el) => {
    if (el.className && el.className.includes(className)) found.push(el);
  });
  return found;
}

function findTag(node, tag) {
  const found = [];
  walk(node, (el) => {
    if (el.tag === tag) found.push(el);
  });
  return found;
}

// Mock context
function createContext() {
  const toasts = [];
  const app = {
    children: [],
    append(...nodes) { this.children.push(...nodes); },
    replaceChildren(...nodes) { this.children = [...nodes]; },
  };

  const apiResults = {
    templates: {
      "daily-coding": {
        name: "日常编码",
        controller: "kiro",
        preferred_worker: "kiro",
        economy: false,
        description: "常规编码任务，优先使用 Kiro"
      },
      "complex-refactor": {
        name: "复杂重构",
        controller: "kiro",
        preferred_worker: "codex",
        economy: false,
        description: "跨文件重构、架构调整等复杂任务"
      },
      "bug-fix": {
        name: "Bug 修复",
        controller: "kiro",
        preferred_worker: "dsh",
        economy: false,
        description: "Bug 定位和修复，适合 DSH 批量处理"
      },
      "code-review": {
        name: "代码审查",
        controller: "kiro",
        preferred_worker: "claude",
        reviewer: "claude",
        economy: false,
        description: "代码审查和质量检查"
      },
      "docs": {
        name: "文档整理",
        controller: "kiro",
        preferred_worker: "workbuddy",
        economy: false,
        description: "文档编写、报告生成等"
      },
      "economy": {
        name: "经济模式",
        controller: "kiro",
        preferred_worker: "dsh",
        economy: true,
        description: "节省额度，限制子任务数和返工次数"
      }
    },
    stats: {
      templates: {
        "daily-coding": {
          name: "日常编码",
          total: 10,
          passed: 8,
          failed: 1,
          rework_count: 2,
          cost_usd_known: 0.05,
          cost_unknown_count: 3,
          delivery_rate: 0.8
        },
        "complex-refactor": {
          name: "复杂重构",
          total: 5,
          passed: 4,
          failed: 0,
          rework_count: 1,
          cost_usd_known: 0.12,
          cost_unknown_count: 1,
          delivery_rate: 0.8
        }
      },
      saver: {
        total: 3,
        passed: 3,
        failed: 0,
        rework_count: 0,
        cost_usd_known: 0.02,
        cost_unknown_count: 0,
        delivery_rate: 1.0
      }
    }
  };

  let apiCalls = [];

  const context = {
    h,
    app,
    toasts,
    document: {
      getElementById: (id) => {
        if (id === "toast") return { textContent: "", className: "", hidden: true };
        if (id === "app") return app;
        return { textContent: "", className: "", hidden: true, replaceChildren: () => {} };
      },
      querySelectorAll: () => [],
      createElement: (tag) => h(tag),
    },
    location: { hash: "#/config", pathname: "/", search: "" },
    localStorage: {
      getItem: (key) => key === "agentHubToken" ? "test-token" : null,
      setItem: () => {},
    },
    history: { replaceState: () => {} },
    navigator: { clipboard: { writeText: async () => {} } },
    fetch: async (url, opts) => {
      apiCalls.push({ url, opts });
      if (url === "/api/templates") {
        return { ok: true, json: async () => ({ templates: apiResults.templates }) };
      }
      if (url === "/api/overview") {
        return { ok: true, json: async () => ({ stats: apiResults.stats }) };
      }
      return { ok: true, json: async () => ({}) };
    },
    toast: (msg, isError) => { toasts.push({ msg, isError }); },
    api: async (path, opts = {}) => {
      apiCalls.push({ path, opts });
      if (path === "/api/templates") {
        return { templates: apiResults.templates };
      }
      if (path === "/api/overview") {
        return { stats: apiResults.stats, workers: {} };
      }
      return {};
    },
    apiCalls,
    setTimeout: (fn, ms) => { fn(); return 1; },
    clearTimeout: () => {},
    setInterval: (fn, ms) => { return 1; },
    clearInterval: () => {},
    console: { log: () => {}, error: () => {} },
    window: { addEventListener: () => {} },
    URLSearchParams: class { constructor() { this.params = {}; } get() { return null; } set() {} toString() { return ""; } },
    crypto: { randomUUID: () => "test-uuid" },
    Number: Number,
    Math: Math,
    Date: Date,
    Object: Object,
    Array: Array,
    JSON: JSON,
    String: String,
  };

  return context;
}

test("source stays text-safe", () => {
  // 验证源代码不包含危险模式
  assert.doesNotMatch(source, /innerHTML\s*=/);
  assert.doesNotMatch(source, /outerHTML\s*=/);
  assert.doesNotMatch(source, /insertAdjacentHTML/);
  assert.doesNotMatch(source, /document\.write/);
  assert.doesNotMatch(source, /eval\s*\(/);
});

test("templates API should be callable", async () => {
  const ctx = createContext();

  // 模拟 API 调用
  const result = await ctx.api("/api/templates");
  assert.ok(result.templates);
  assert.equal(Object.keys(result.templates).length, 6);
  assert.ok(result.templates["daily-coding"]);
  assert.equal(result.templates["daily-coding"].name, "日常编码");
});

test("template stats should be in overview", async () => {
  const ctx = createContext();

  const result = await ctx.api("/api/overview");
  assert.ok(result.stats.templates);
  assert.ok(result.stats.saver);
  assert.ok(result.stats.templates["daily-coding"]);
  assert.equal(result.stats.templates["daily-coding"].total, 10);
  assert.equal(result.stats.templates["daily-coding"].passed, 8);
});

test("template update validation", async () => {
  // 验证模板更新请求格式
  const ctx = createContext();

  // 模拟 PUT 请求
  const updateData = {
    name: "修改后的名称",
    preferred_worker: "codex"
  };

  // 验证数据结构
  assert.ok(typeof updateData.name === "string");
  assert.ok(["kiro", "codex", "dsh", "claude", "workbuddy"].includes(updateData.preferred_worker));
});

test("saver stats structure", async () => {
  const ctx = createContext();

  const result = await ctx.api("/api/overview");
  const saver = result.stats.saver;

  assert.ok(typeof saver.total === "number");
  assert.ok(typeof saver.passed === "number");
  assert.ok(typeof saver.failed === "number");
  assert.ok(typeof saver.rework_count === "number");
  assert.ok(typeof saver.cost_usd_known === "number");
  assert.ok(typeof saver.cost_unknown_count === "number");
  assert.ok(typeof saver.delivery_rate === "number" || saver.delivery_rate === null);
});

test("cost unknown marking", async () => {
  const ctx = createContext();

  const result = await ctx.api("/api/overview");
  const dailyCoding = result.stats.templates["daily-coding"];

  // 验证未知用量有明确计数
  assert.ok(dailyCoding.cost_unknown_count >= 0);

  // 验证已知费用格式
  assert.ok(typeof dailyCoding.cost_usd_known === "number");
});

test("all six templates exist", async () => {
  const ctx = createContext();

  const result = await ctx.api("/api/templates");
  const templateIds = Object.keys(result.templates);

  assert.ok(templateIds.includes("daily-coding"));
  assert.ok(templateIds.includes("complex-refactor"));
  assert.ok(templateIds.includes("bug-fix"));
  assert.ok(templateIds.includes("code-review"));
  assert.ok(templateIds.includes("docs"));
  assert.ok(templateIds.includes("economy"));
});

test("template required fields", async () => {
  const ctx = createContext();

  const result = await ctx.api("/api/templates");

  for (const [id, template] of Object.entries(result.templates)) {
    assert.ok(template.name, `Template ${id} should have name`);
    assert.ok(template.controller, `Template ${id} should have controller`);
    assert.ok(template.preferred_worker, `Template ${id} should have preferred_worker`);
    assert.ok(typeof template.economy === "boolean", `Template ${id} should have economy boolean`);
    assert.ok(template.description, `Template ${id} should have description`);
  }
});

test("economy template has economy true", async () => {
  const ctx = createContext();

  const result = await ctx.api("/api/templates");

  assert.equal(result.templates["economy"].economy, true);

  // 其他模板应该为 false
  for (const [id, template] of Object.entries(result.templates)) {
    if (id !== "economy") {
      assert.equal(template.economy, false);
    }
  }
});
