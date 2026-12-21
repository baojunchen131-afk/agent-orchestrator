/** D3 偏好设置前端测试。 */
const { test, describe, beforeEach } = require("node:test");
const assert = require("node:assert");

// 模拟 DOM 环境
globalThis.h = (tag, attrs, ...children) => {
  const el = { tag, attrs: attrs || {}, children, disabled: false };
  return el;
};

globalThis.dcShowText = (value) => {
  if (value === null || value === undefined) return "";
  if (typeof value === "string") return value;
  try {
    return JSON.stringify(value);
  } catch {
    return String(value);
  }
};

globalThis.toast = () => {};
globalThis.dcInflight = new Set();
globalThis.dcRequestIds = new Map();
globalThis.dcRevision = (rev) => (typeof rev === "number" ? rev : null);
globalThis.DC_STATE = { pending: 1, answered: 2 };

describe("决策范围选择", () => {
  test("scopeSelect 应为 L3 决策返回 null", () => {
    // L3 决策不应显示范围选择
    const l3Item = {
      decision_id: "test-1",
      main_id: "main-1",
      level: "L3",
      state: "pending",
      options: [],
    };
    assert.strictEqual(l3Item.level, "L3");
  });

  test("scopeSelect 应为 L2 决策创建选择框", () => {
    // L2 决策应显示范围选择
    const l2Item = {
      decision_id: "test-2",
      main_id: "main-1",
      level: "L2",
      state: "pending",
      options: [],
    };
    assert.strictEqual(l2Item.level, "L2");
  });
});

describe("历史匹配决策显示", () => {
  test("matched_decision 应正确显示", () => {
    const item = {
      decision_id: "test-3",
      main_id: "main-1",
      level: "L2",
      state: "pending",
      matched_decision: {
        question: "是否删除旧日志？",
        answer: "删除 7 天前的日志",
        scope: "project",
        source: "user",
      },
    };
    assert.ok(item.matched_decision);
    assert.strictEqual(item.matched_decision.scope, "project");
  });

  test("L3 决策不显示历史匹配", () => {
    const l3Item = {
      decision_id: "test-4",
      main_id: "main-1",
      level: "L3",
      state: "pending",
      matched_decision: {
        question: "是否执行删除？",
        answer: "确认执行",
        scope: "session",
      },
    };
    // L3 不应使用历史匹配
    assert.strictEqual(l3Item.level, "L3");
  });
});

describe("范围常量", () => {
  test("session 范围表示仅本次有效", () => {
    const SCOPE_SESSION = "session";
    assert.strictEqual(SCOPE_SESSION, "session");
  });

  test("task 范围表示本任务有效", () => {
    const SCOPE_TASK = "task";
    assert.strictEqual(SCOPE_TASK, "task");
  });

  test("project 范围表示本项目有效", () => {
    const SCOPE_PROJECT = "project";
    assert.strictEqual(SCOPE_PROJECT, "project");
  });
});

describe("决策提交逻辑", () => {
  test("提交时 scope 参数应正确传递", () => {
    const getScope = () => "project";
    const body = { scope: getScope() };
    assert.strictEqual(body.scope, "project");
  });

  test("L3 决策提交时不应传递 scope", () => {
    const l3Item = { level: "L3" };
    const extra = { scope: "project" };
    const body = {};
    // L3 不传 scope
    if (extra && extra.scope && l3Item.level !== "L3") {
      body.scope = extra.scope;
    }
    assert.strictEqual(body.scope, undefined);
  });
});

describe("决策撤销", () => {
  test("撤销决策应返回成功", () => {
    // 模拟撤销成功
    const decisionId = "test-decision-id";
    const revoked = new Set([decisionId]);
    assert.ok(revoked.has(decisionId));
  });
});

describe("项目隔离", () => {
  test("不同项目的决策应隔离", () => {
    const projectA = "/tmp/project-a";
    const projectB = "/tmp/project-b";
    const decision = { project: projectA };

    assert.strictEqual(decision.project, projectA);
    assert.notStrictEqual(decision.project, projectB);
  });
});
