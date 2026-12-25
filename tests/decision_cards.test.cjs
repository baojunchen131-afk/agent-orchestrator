const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const jsPath = path.join(__dirname, "../agent_hub/static/decision-cards.js");
const cssPath = path.join(__dirname, "../agent_hub/static/decision-cards.css");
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
    replaceChildren(...nodes) { this.children = nodes; },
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

function boot() {
  const toasts = [];
  const app = {
    children: [],
    append(...nodes) { this.children.push(...nodes); },
    replaceChildren(...nodes) { this.children = [...nodes]; },
  };
  let seq = 0;
  const context = {
    h,
    app,
    toasts,
    pageHead: (title, desc, ...actions) => h("div", { class: "page-head" }, title, desc || null, ...actions),
    toast: (msg, isError) => { toasts.push({ msg: String(msg), isError: !!isError }); },
    api: async () => ({ decisions: [] }),
    crypto: { randomUUID: () => "req-" + (++seq) },
  };
  vm.runInNewContext(source, context);
  return context;
}

function walk(node, visit) {
  if (!node || typeof node !== "object") return;
  visit(node);
  for (const child of node.children || []) walk(child, visit);
}

function textOf(node) {
  if (node === null || node === undefined || node === false) return "";
  if (typeof node !== "object") return String(node);
  return (node.children || []).map(textOf).join("");
}

function buttons(node) {
  const found = [];
  walk(node, (el) => { if (el.tag === "button") found.push(el); });
  return found;
}

function buttonText(node, label) {
  return buttons(node).find((el) => textOf(el) === label);
}

function fields(node, tag, type) {
  const found = [];
  walk(node, (el) => { if (el.tag === tag && (!type || el.type === type)) found.push(el); });
  return found;
}

function hrefs(node) {
  const found = [];
  walk(node, (el) => { if (el.attrs && el.attrs.href) found.push(el.attrs.href); });
  return found;
}

function sample(extra) {
  return Object.assign({
    main_id: "m1",
    main_title: "官网改版",
    decision_id: "d1",
    revision: 4,
    task_id: "task-1",
    question: "价格表是否保留月付？",
    evidence: "现有用户按月结算",
    tried: "已核对账单",
    impact: "影响价格展示",
    recommendation: "保留月付",
    options: ["保留月付", "改为年付"],
    reason: "兼容已有用户",
    level: "L2",
    state: "pending",
    answer: "",
    error: "",
    resume_id: "resume-1",
  }, extra);
}

test("source stays text-safe and the stylesheet fits a phone", () => {
  assert.match(source, /function renderDecisions/);
  assert.match(source, /function viewDecisions/);
  assert.match(source, /crypto\.randomUUID/);
  assert.doesNotMatch(source, /innerHTML|outerHTML|insertAdjacentHTML|document\.write|eval\(/);
  const css = fs.readFileSync(cssPath, "utf8");
  assert.match(css, /@media\s*\(\s*max-width:\s*700px\s*\)/);
  assert.doesNotMatch(css, /url\(\s*https?:/);
});

test("renderDecisions is one node with safe text, state, and links", () => {
  const ctx = boot();
  const nasty = "<img src=x onerror=alert(1)>";
  const node = ctx.renderDecisions([
    sample({ question: nasty, main_id: "a/b c", task_id: "t/1", state: "failed", error: "主控不在" }),
    sample({ decision_id: "d2", state: "closed", question: "后一项" }),
  ], () => {});
  assert.equal(node.tag, "div");
  assert.equal(node.children.length, 2);
  assert.equal(node.children[0].attrs["data-state"], "failed");
  walk(node, (el) => {
    assert.notEqual(el.tag, "script");
    assert.notEqual(el.tag, "img");
  });
  const text = textOf(node);
  for (const part of [nasty, "现有用户按月结算", "已核对账单", "影响价格展示", "保留月付", "兼容已有用户", "主控不在", "投递失败", "续跑 resume-1"]) {
    assert.ok(text.includes(part), part);
  }
  assert.deepEqual(hrefs(node.children[0]), [
    "#/main/" + encodeURIComponent("a/b c") + "/decisions",
    "#/tasks/" + encodeURIComponent("t/1"),
  ]);
  assert.equal(ctx.renderDecisions([], () => {}).children[0], "没有待处理的决策。");
  assert.match(textOf(ctx.renderDecisions(null, () => {})), /决策数据无效/);
});

test("L2 accept, choose, answer, ask, reject, and defer post one body", async () => {
  const ctx = boot();
  const posts = [];
  ctx.api = async (path, opts) => {
    posts.push({ path, body: opts.body, method: opts.method });
    return { state: "answered", error: "" };
  };
  let reloaded = 0;
  const node = ctx.renderDecisions([sample()], async () => { reloaded += 1; });
  await buttonText(node, "采纳建议").listeners.click();
  assert.equal(posts.length, 1);
  assert.equal(posts[0].method, "POST");
  assert.equal(posts[0].path, "/api/decisions/d1/responses");
  assert.deepEqual(Object.keys(posts[0].body).sort(), ["action", "answer", "main_id", "request_id", "revision"]);
  assert.equal(posts[0].body.action, "accept");
  assert.equal(posts[0].body.answer, "保留月付");
  assert.equal(posts[0].body.main_id, "m1");
  assert.equal(posts[0].body.revision, 4);
  assert.equal(posts[0].body.request_id, "req-1");
  assert.equal(reloaded, 1);
  assert.match(ctx.toasts.at(-1).msg, /已答复/);
  assert.doesNotMatch(ctx.toasts.at(-1).msg, /执行成功/);

  const choose = ctx.renderDecisions([sample({ decision_id: "d-choose" })], async () => {});
  fields(choose, "input", "radio")[1].listeners.change();
  await buttonText(choose, "提交所选方案").listeners.click();
  assert.equal(posts.at(-1).body.action, "choose");
  assert.equal(posts.at(-1).body.answer, "改为年付");
  assert.equal("confirmed" in posts.at(-1).body, false);

  const free = ctx.renderDecisions([sample({ decision_id: "d-free", recommendation: "", options: [] })], async () => {});
  const area = fields(free, "textarea")[0];
  area.value = "请补充年付价格";
  await buttonText(free, "提交说明").listeners.click();
  assert.equal(posts.at(-1).body.action, "answer");
  assert.equal(posts.at(-1).body.answer, "请补充年付价格");
  area.value = "月付和年付能否并存？";
  await buttonText(free, "追问").listeners.click();
  assert.equal(posts.at(-1).body.action, "ask");
  area.value = "先不改价格";
  await buttonText(free, "拒绝").listeners.click();
  assert.equal(posts.at(-1).body.action, "reject");
  assert.equal(posts.at(-1).body.answer, "先不改价格");
  await buttonText(free, "暂时搁置").listeners.click();
  assert.equal(posts.at(-1).body.action, "defer");
  assert.equal(posts.at(-1).body.answer, "");
});

test("L3 rejects shortcuts and requires handwritten confirmation", async () => {
  const ctx = boot();
  const posts = [];
  ctx.api = async (path, opts) => {
    posts.push(opts.body);
    return { state: "dispatched", error: "" };
  };
  const node = ctx.renderDecisions([sample({
    level: "L3",
    question: "是否授权删除旧账单？",
    recommendation: "可以删除",
    options: ["删除", "保留"],
  })], async () => {});
  assert.equal(buttonText(node, "采纳建议"), undefined);
  assert.equal(buttonText(node, "提交所选方案"), undefined);
  assert.equal(fields(node, "input", "radio").length, 0);
  assert.match(textOf(node), /可以删除/);
  assert.match(textOf(node), /待操作授权/);
  assert.match(textOf(node), /L3/);
  const area = fields(node, "textarea")[0];
  const box = fields(node, "input", "checkbox")[0];
  await buttonText(node, "提交授权").listeners.click();
  area.value = "授权删除 2024 年旧账单";
  await buttonText(node, "提交授权").listeners.click();
  assert.equal(posts.length, 0);
  assert.match(ctx.toasts.at(-1).msg, /勾选确认/);
  box.checked = true;
  await buttonText(node, "提交授权").listeners.click();
  assert.equal(posts.length, 1);
  assert.equal(posts[0].action, "answer");
  assert.equal(posts[0].answer, "授权删除 2024 年旧账单");
  assert.equal(posts[0].confirmed, true);
  assert.match(ctx.toasts.at(-1).msg, /已投递/);
  assert.doesNotMatch(ctx.toasts.at(-1).msg, /执行成功/);
});

test("double click and network retry reuse one request id", async () => {
  const ctx = boot();
  let release;
  const gate = new Promise((resolve) => { release = resolve; });
  const bodies = [];
  ctx.api = async (path, opts) => {
    bodies.push(opts.body);
    await gate;
    return { state: "answered", error: "" };
  };
  const node = ctx.renderDecisions([sample({ decision_id: "d-lock" })], async () => {});
  const btn = buttonText(node, "采纳建议");
  const first = btn.listeners.click();
  const second = btn.listeners.click();
  assert.equal(bodies.length, 1);
  release();
  await first;
  await second;
  assert.equal(bodies.length, 1);

  const retryCtx = boot();
  const ids = [];
  let n = 0;
  retryCtx.api = async (path, opts) => {
    ids.push(opts.body.request_id);
    n += 1;
    if (n < 3) throw new TypeError("Failed to fetch");
    return { state: "failed", error: "仍失败" };
  };
  let reloaded = 0;
  const card = retryCtx.renderDecisions([sample({ decision_id: "d-net" })], async () => { reloaded += 1; });
  await buttonText(card, "采纳建议").listeners.click();
  assert.equal(n, 2);
  assert.equal(reloaded, 0);
  await buttonText(card, "采纳建议").listeners.click();
  assert.equal(n, 3);
  assert.equal(new Set(ids).size, 1);
  assert.equal(reloaded, 1);
  assert.match(retryCtx.toasts.at(-1).msg, /投递失败/);
  assert.match(retryCtx.toasts.at(-1).msg, /仍失败/);
  assert.doesNotMatch(retryCtx.toasts.at(-1).msg, /执行成功/);

  const httpCtx = boot();
  let httpCalls = 0;
  httpCtx.api = async () => {
    httpCalls += 1;
    throw new Error("版本已变化");
  };
  const httpCard = httpCtx.renderDecisions([sample({ decision_id: "d-http" })], async () => { throw new Error("不应刷新"); });
  await buttonText(httpCard, "采纳建议").listeners.click();
  assert.equal(httpCalls, 1);
  assert.match(httpCtx.toasts.at(-1).msg, /版本已变化/);
});

test("deferred stays actionable, retry exists only after failure, quiet states do not submit", () => {
  const ctx = boot();
  const deferred = ctx.renderDecisions([sample({ state: "deferred", decision_id: "d-def" })], () => {});
  assert.ok(buttonText(deferred, "采纳建议"));
  assert.equal(buttonText(deferred, "重新投递"), undefined);
  assert.match(textOf(deferred), /搁置不是同意/);

  const failed = ctx.renderDecisions([sample({ state: "failed", error: "会话中断", answer: "保留月付" })], () => {});
  assert.ok(buttonText(failed, "重新投递"));
  assert.match(textOf(failed), /会话中断/);

  for (const state of ["answered", "dispatched", "closed"]) {
    const node = ctx.renderDecisions([sample({ state, answer: "已选保留月付", decision_id: "d-" + state })], () => {});
    assert.equal(buttonText(node, "采纳建议"), undefined);
    assert.equal(buttonText(node, "重新投递"), undefined);
    assert.equal(fields(node, "textarea").length, 0);
    assert.match(textOf(node), new RegExp(state === "answered" ? "已答复" : state === "dispatched" ? "已投递" : "已关闭"));
    if (state !== "closed") assert.match(textOf(node), /还不能当作执行完成/);
  }
});

test("failed retry posts retry, and the global page loads decisions", async () => {
  const ctx = boot();
  const posts = [];
  ctx.api = async (path, opts) => {
    posts.push({ path, body: opts && opts.body });
    return { state: "dispatched", error: "排队中" };
  };
  const node = ctx.renderDecisions([sample({ state: "failed", answer: "保留月付" })], async () => {});
  await buttonText(node, "重新投递").listeners.click();
  assert.equal(posts[0].body.action, "retry");
  assert.equal(posts[0].body.answer, "保留月付");
  assert.equal("confirmed" in posts[0].body, false);
  assert.match(ctx.toasts.at(-1).msg, /排队中/);
  assert.match(ctx.toasts.at(-1).msg, /已投递/);

  const page = boot();
  const seen = [];
  page.api = async (path, opts) => {
    seen.push(path + (opts && opts.method ? " " + opts.method : ""));
    return { decisions: [sample({ question: "全局待办问题" })] };
  };
  await page.viewDecisions();
  assert.deepEqual(seen, ["/api/decisions"]);
  assert.match(textOf(page.app), /全局待办问题/);
  assert.match(textOf(page.app), /待办决策/);
  page.api = async () => ({ decisions: null });
  await buttonText(page.app, "刷新").listeners.click();
  assert.match(textOf(page.app), /待办数据无效/);
  page.api = async () => { throw new Error("未登录"); };
  await buttonText(page.app, "刷新").listeners.click();
  assert.match(textOf(page.app), /未登录/);
});

test("queued replies show waiting status and prevent duplicate delivery", () => {
  const ctx = boot();
  const node = ctx.renderDecisions([sample({ state: "queued", answer: "保留月付" })], () => {});
  assert.match(textOf(node), /等待主控接收/);
  assert.match(textOf(node), /保留月付/);
  assert.equal(buttonText(node, "重新投递"), undefined);
  assert.equal(fields(node, "textarea").length, 0);
});

test("业务建议可填入和撤销，提交范围随选择变化，L3 不显示记忆", async () => {
  const ctx = boot(), requests = [];
  ctx.api = async (url, opts) => { requests.push({url,...opts}); return {}; };
  const md = {id:"a/b", answer:"原答复", scope:"project", source:"user", expires_at:2000000000};
  const card = level => ctx.renderDecisions([sample({level,matched_decision:md})],async()=>{});
  const node = card("L2");
  assert.match(textOf(node),/用户决策.*本项目.*有效至/);
  await buttonText(node,"填入建议").listeners.click();
  assert.equal(fields(node,"textarea")[0].value,md.answer);
  assert.equal(requests.length,0);
  await buttonText(node,"撤销记忆").listeners.click();
  assert.equal(requests[0].url,"/api/preferences/a%2Fb");
  assert.equal(requests[0].method,"DELETE");
  const next = card("L2");
  fields(next,"select").find(x=>x.className==="dc-scope").value="project";
  await buttonText(next,"采纳建议").listeners.click();
  assert.equal(requests[1].body.scope,"project");
  assert.doesNotMatch(textOf(card("L3")),/原答复|撤销记忆|决策有效期/);
});

test("Plan3 A5：待环境配置卡提供配置入口、重新检测，检测通过前不能重新派发", async () => {
  const ctx = boot();
  const calls = [];
  ctx.api = async (url, opts) => { calls.push({ url, body: opts && opts.body }); return { state: "pending" }; };
  const base = { decision_id: "e1", main_id: "m1", main_title: "清理 **测试** 目录", revision: 1, state: "pending", level: "L2",
    blocker: "environment", question: "**归档暂停**：当前任务无法写入归档位置", paths: ["/w", "/archive"],
    previous: { answer: "A：全部归档" }, report_notes: ["在 Hub 新建任务时，请这样设置："] };
  const node = ctx.renderDecisions([base], async () => {});
  const text = textOf(node);
  for (const s of ["待环境配置", "归档暂停：当前任务无法写入归档位置", "清理 测试 目录", "/archive", "上一轮已确认：A：全部归档",
    "还没有检测", "主控汇报原文（1 段）"]) assert.ok(text.includes(s), s);
  assert.ok(!text.includes("**"));
  assert.equal(buttonText(node, "按新配置重新派发").disabled, true);
  assert.ok(!buttonText(node, "提交说明"), "环境卡不要求填写答复");
  let link = false; walk(node, (el) => { if (el.tag === "a" && el.attrs.href === "#/config") link = true; });
  assert.ok(link);
  await buttonText(node, "重新检测").listeners.click();
  assert.equal(calls[0].body.action, "recheck");
  const ok = ctx.renderDecisions([{ ...base, preflight: { ok: true, checks: [{ name: "可写：/archive", ok: true, detail: "可写" }] } }], async () => {});
  assert.equal(buttonText(ok, "按新配置重新派发").disabled, false);
  assert.match(textOf(ok), /已满足/);
});

test("Plan3 A4/A5：同一主任务多张业务决策卡可以一次提交", async () => {
  const ctx = boot();
  const calls = [];
  ctx.api = async (url, opts) => { calls.push({ url, body: opts && opts.body }); return { items: [] }; };
  const mk = (id) => ({ decision_id: id, main_id: "m1", main_title: "归档", revision: 1, state: "pending", level: "L2",
    blocker: "decision", question: "问题 " + id, options: ["A：一", "B：二"] });
  const node = ctx.renderDecisions([mk("d1"), mk("d2")], async () => {});
  const submit = buttonText(node, "一次提交这 2 项");
  assert.ok(submit);
  await submit.listeners.click();
  assert.equal(calls.length, 0, "未选择时不提交");
  const radios = []; walk(node, (el) => { if (el.tag === "input" && el.type === "radio") radios.push(el); });
  radios[0].listeners.change(); radios[2].listeners.change();
  await submit.listeners.click();
  assert.equal(calls[0].url, "/api/main-tasks/m1/responses");
  assert.equal(JSON.stringify(calls[0].body.answers.map((a) => [a.decision_id, a.answer])), JSON.stringify([["d1", "A：一"], ["d2", "A：一"]]));
});
