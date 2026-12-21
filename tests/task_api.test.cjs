const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const source = fs.readFileSync(path.join(__dirname, "../agent_hub/static/app.js"), "utf8");
const apiSource = source.slice(source.indexOf("async function api("), source.indexOf("let toastTimer"));
function request(status, body) {
  const fetch = async () => ({ok: status === 200, status, json: async () => body});
  return vm.runInNewContext(apiSource + "\napi('/api/tasks/test')", {fetch, TOKEN: () => ""});
}

test("failed task details retain error and validation output", async () => {
  const detail = {status: "failed", error: "test failed", validation_tail: "diagnostics"};
  assert.deepEqual(await request(200, detail), detail);
  await assert.rejects(request(404, {error: "missing task"}), /missing task/);
});

test("lead detail renders persisted plan", () => {
  const planSource = source.slice(source.indexOf("function renderPlan("), source.indexOf("function viewTask("));
  const h = (tag, attrs, ...children) => ({tag, attrs, children: children.flat()});
  const card = {hidden: false, replaceChildren(...nodes) { this.nodes = nodes; }};
  const ctx = {h, card};
  vm.runInNewContext(planSource + "\nthis.renderPlan = renderPlan;", ctx);
  const plan = {revision: 3, markdown: "# 执行计划", progress: {required: 2, required_done: 1, percent: 50, running: ["a"], blocking: []},
    handover: {next_step: "主控 x 正在执行"}, recovered: [{backup: "plan.json.corrupt-1"}]};
  ctx.renderPlan(card, {role: "lead", plan});
  assert.equal(card.hidden, false);
  const text = JSON.stringify(card.nodes);
  assert.match(text, /执行计划（r3）/);
  assert.match(text, /必需子任务 1\/2（50%）/);
  assert.match(text, /plan.json.corrupt-1/);
  assert.match(text, /# 执行计划/);
  ctx.renderPlan(card, {role: "worker"});
  assert.equal(card.hidden, true);
  ctx.renderPlan(card, {role: "lead", plan: {error: "计划不可用：x"}});
  assert.match(JSON.stringify(card.nodes), /计划不可用/);
});

test("dispatch form sends optional planner and keeps single-stage default", () => {
  const form = source.slice(source.indexOf("async function viewNew("), source.indexOf("// ---------- 配置 ----------"));
  assert.match(form, /planner\.value = draft\.planner \|\| "none"/);
  assert.match(form, /planner:isLead\(\) \? planner\.value : "none"/);
  assert.match(form, /planner\.value = "codex"; preferred\.value = "auto"; reviewer\.value = "claude";\s*worker\.value = "kiro"/);
});

test("lead detail renders patrol evidence and stopped state", () => {
  const src = source.slice(source.indexOf("const PATROL_LEVEL"), source.indexOf("function viewTask("));
  const h = (tag, attrs, ...children) => ({tag, attrs, children: children.flat()});
  const card = {hidden: false, replaceChildren(...nodes) { this.nodes = nodes; }};
  const ctx = {h, card, Date, JSON, Object, String};
  vm.runInNewContext(src + "\nthis.renderPatrol = renderPatrol;", ctx);
  const patrol = {ticks: 4, config: {interval_s: 60, stall_s: 600, fail_threshold: 3, cooldown_s: 600, notify: true},
    stopped_at: 2, stop_reason: "cancelled", recovered: [{backup: "patrol.json.corrupt-1"}],
    open: [{message: "x 的日志 700 秒没有增长", since: 1, count: 1}],
    last_check: {tasks: [{task_id: "lead-1", role: "lead", status: "running", log_bytes: 10, quiet_s: 700}]},
    events: [{at: 1, level: "anomaly", message: "子任务反复失败", notify: true, evidence: {failed: ["a", "b"]}}]};
  ctx.renderPatrol(card, {role: "lead", patrol});
  assert.equal(card.hidden, false);
  const text = JSON.stringify(card.nodes);
  for (const s of [/自动巡检（4 次）/, /已停止（cancelled/, /未恢复/, /已提醒主控/, /patrol.json.corrupt-1/, /lead-1/, /failed/]) assert.match(text, s);
  ctx.renderPatrol(card, {role: "worker"});
  assert.equal(card.hidden, true);
  ctx.renderPatrol(card, {role: "lead", patrol: {error: "巡检记录不可用：x"}});
  assert.match(JSON.stringify(card.nodes), /巡检记录不可用/);
});

test("config page saves patrol settings", () => {
  const cfg = source.slice(source.indexOf("function renderConfig("), source.indexOf("// ---------- 编排规则 ----------"));
  for (const name of ["patrol_interval_s", "patrol_stall_s", "patrol_fail_threshold", "patrol_cooldown_s"]) {
    assert.match(cfg, new RegExp(`${name}: Number\\(inputs\\.${name}\\.value\\)`));
  }
  assert.match(cfg, /patrol_notify: inputs\.patrol_notify\.value === "true"/);
});

test("controller and executor selections preserve direct dispatch and random modes", () => {
  const code = source.slice(source.indexOf("  const roles =", source.indexOf("async function viewNew(")),
    source.indexOf("  const roleHint =", source.indexOf("async function viewNew(")));
  const h = (tag, attrs, ...children) => ({tag, ...attrs, children});
  for (const [id, value] of [["kiro-worker","kiro"], ["random-worker","random"], ["auto-worker","auto"], ["dsh","dsh"]]) {
    const ctx = {h, draft:{worker:id}};
    vm.runInNewContext(code + "\nthis.form = {worker, preferred, target};", ctx);
    assert.equal(ctx.form.worker.value, "direct");
    assert.equal(ctx.form.preferred.value, value);
    assert.equal(ctx.form.target(), id);
    ctx.form.worker.value = "random";
    assert.equal(ctx.form.target(), "random");
    assert.equal(ctx.form.preferred.value, value);
  }
});

test("main preview groups retries and links every attempt to its original record", () => {
  const code = source.slice(source.indexOf("function mainCard("), source.indexOf("function viewMainTasks("));
  const h = (tag, attrs, ...children) => ({tag, attrs, children: children.flat()});
  const helper = x => x;
  const render = vm.runInNewContext(code + "\nmainCard", {h, actorName:helper, badge:helper, fmtShort:helper, fmtTime:helper,
    shortPath:helper, workerTag:helper, centerLabels:{attention:"待我处理"}, STATUS_CN:{running:"执行中"}});
  const attempts = ["lead", "job", "retry"].map((id, i) => ({
    task_id:id, unit_id:i ? "job" : null, role:i ? "worker" : "lead", prompt:id, links:{}
  }));
  const card = render({main_id:"lead", attempts, unit_count:1, state:"attention", needs_attention:true, lead_id:"lead",
    progress:{required:1, done:0, percent:0, running:1}, units:[
      {task_id:"retry", unit_id:"job", status:"running", title:"重试", attempt_count:2}]}, true, () => {});
  assert.equal(card.attrs.open, true);
  assert.equal(JSON.stringify(card).match(/"tag":"section"/g).length, 1);
  assert.match(JSON.stringify(card), /必需任务 0\/1/);
  assert.match(JSON.stringify(card), /待我处理/);
  assert.match(JSON.stringify(card), /1 项执行中/);
  const text = JSON.stringify(card);
  for (const id of ["lead", "job", "retry"]) assert.ok(text.includes("#/tasks/" + id));
});

test("only the current rejected review offers a repair action", () => {
  const code = source.slice(source.indexOf("function renderReview("), source.indexOf("// ---------- 派发 ----------"));
  const h = (tag, attrs, ...children) => ({tag, attrs, children:children.flat()});
  const render = vm.runInNewContext(code + "\nrenderReview", {h, VERDICT_CN:{pass:"通过",fail:"驳回"}, STATUS_CN:{}});
  const card = {replaceChildren(...children){this.nodes=children;}};
  const review = (id, verdict) => ({task_id:id, status:"succeeded", verdict:{verdict, issues:[{severity:"high", problem:id+"问题"}]}});
  const base = {role:"lead", task_id:"original", latest_lead_id:"fix", review_history:[review("old","fail")]};
  for (const delivery of ["passed","rejected","fixing","needs_human","unverified"]) {
    const current = delivery === "fixing" ? null : review("new", delivery === "passed" ? "pass" : "fail");
    render(card, {...base, delivery, review:current});
    const text = JSON.stringify(card.nodes);
    assert.match(text, /历史审查/);
    assert.match(text, /#\/tasks\/old/);
    assert.doesNotMatch(text, /old问题/);
    assert.equal(text.includes("按审查意见继续修改"), delivery === "rejected");
    if (current) assert.match(text, /new问题/);
  }
});

test("manual continuation and skipped re-review never offer a stale repair", () => {
  const code = source.slice(source.indexOf("function renderReview("), source.indexOf("// ---------- 派发 ----------"));
  const h = (tag, attrs, ...children) => ({tag, attrs, children:children.flat()});
  const render = vm.runInNewContext(code + "\nrenderReview", {h, deliveryBadge: t => t.delivery, VERDICT_CN:{fail:"驳回"}});
  const card = {replaceChildren(...children){this.nodes=children;}};
  const review = {task_id:"old", status:"succeeded", verdict:{verdict:"fail", issues:[]}};
  render(card, {role:"lead", delivery:"rejected", review, superseded_by:"next", main_delivery:"passed"});
  assert.match(JSON.stringify(card.nodes), /#\/tasks\/next/);
  assert.doesNotMatch(JSON.stringify(card.nodes), /按审查意见继续修改/);
  render(card, {role:"lead", delivery:"unverified", review_history:[review], latest_review_skipped:"没有代码改动"});
  assert.match(JSON.stringify(card.nodes), /返工后未复审：没有代码改动/);
});


test("saver checkbox locks controller and executor selections", () => {
  const code = source.slice(source.indexOf("async function viewNew("), source.indexOf("// ---------- 配置 ----------"));
  // 验证 saver 复选框存在并锁定选项
  assert.match(code, /const saver = h\("input", \{type:"checkbox"\}/);
  assert.match(code, /syncSaver/);
  assert.match(code, /saver\.checked/);
  // 验证锁定逻辑：saver 勾选时禁用其他选项
  assert.match(code, /worker\.disabled = true/);
  assert.match(code, /preferred\.disabled = true/);
  assert.match(code, /reviewer\.disabled = true/);
  assert.match(code, /planner\.disabled = true/);
  assert.match(code, /economy\.disabled = true/);
  // 验证锁定值
  assert.match(code, /worker\.value = "kiro"/);
  assert.match(code, /preferred\.value = "kiro"/);
  assert.match(code, /reviewer\.value = "claude"/);
  assert.match(code, /planner\.value = "none"/);
});

test("saver parameter is sent in dispatch request", () => {
  const code = source.slice(source.indexOf("async function viewNew("), source.indexOf("// ---------- 配置 ----------"));
  assert.match(code, /saver:isLead\(\) && saver\.checked/);
});

test("saver status displays in task detail", () => {
  // saver 显示在第 532 行附近，在 viewTask 函数内
  const code = source.slice(source.indexOf("function viewTask("), source.indexOf("function renderReview("));
  // 检查 t.saver 在任务详情中的显示
  assert.match(code, /t\.saver/);
  assert.match(code, /极致省额/);
});
