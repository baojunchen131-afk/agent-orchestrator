"use strict";
// 成本策略表单：routing.json 与 budgets.json。依赖 app.js 的 h / api / toast，在 app.js 之前引入。
// 每类单独保存并带 revision；未识别的字段原样保留，避免悄悄覆盖旧值。

const PC_WORKERS = ["kiro", "dsh", "codex", "workbuddy", "claude"];
const PC_CONTROLLERS = ["kiro", "codex", "claude"];
const PC_ORDERS = [
  ["code_order", "编码任务", "含复杂、跨模块的编码任务"],
  ["docs_order", "文档任务", "文档类任务"],
  ["general_order", "常规任务", "其他常规任务"],
  ["controller_order", "主控（监工）", "只能选 kiro、codex、claude"],
];
const PC_LIMITS = [
  ["max_parallel", "同时运行的子任务数"],
  ["max_children", "子任务总次数（含重试）"],
  ["max_duration_s", "整链耗时上限（秒）"],
  ["max_autofix", "自动返工总次数"],
];
const PC_ROUTING_KEYS = PC_ORDERS.map((o) => o[0]).concat("weights");
const PC_BUDGET_KEYS = PC_LIMITS.map((l) => l[0]).concat("max_per_worker");

const pcIsObj = (v) => v !== null && typeof v === "object" && !Array.isArray(v);
const pcClone = (v) => (v === undefined ? undefined : JSON.parse(JSON.stringify(v)));
const pcObj = (v) => (pcIsObj(v) ? pcClone(v) : {});
// revision 只显示短版本给用户看，提交时仍用完整值
const pcShortRev = (r) => (r == null || r === "" ? "" : String(r).slice(0, 8));
const pcExtra = (obj, known) => (pcIsObj(obj) ? Object.keys(obj).filter((k) => !known.includes(k)) : []);

// ---------- 纯数据转换 ----------
// 限额单元：mode "" 为空（默认里表示不限制，项目里表示继承），"set" 为数值（0 也是限制），"null" 为取消限制
function pcLimitState(v) {
  if (v === undefined) return { mode: "", text: "" };
  if (v === null) return { mode: "null", text: "" };
  return { mode: "set", text: String(v) };
}
function pcLimitValue(s, label) {
  if (s.mode === "") return undefined;
  if (s.mode === "null") return null;
  const t = String(s.text).trim();
  if (!/^\d+$/.test(t)) throw new Error(`${label}：请填写非负整数（0 表示不允许）`);
  return Number(t);
}
function pcLimitsState(obj) {
  const o = pcIsObj(obj) ? obj : {}, per = pcIsObj(o.max_per_worker) ? o.max_per_worker : {};
  const fields = {}, workers = {};
  for (const [k] of PC_LIMITS) fields[k] = pcLimitState(o[k]);
  for (const w of new Set(PC_WORKERS.concat(Object.keys(per)))) workers[w] = pcLimitState(per[w]);
  return { fields, workers };
}
function pcLimitsValue(state, base, where) {
  const out = pcObj(base), per = pcObj(out.max_per_worker);
  const put = (obj, k, v) => { if (v === undefined) delete obj[k]; else obj[k] = v; };
  for (const [k, label] of PC_LIMITS) put(out, k, pcLimitValue(state.fields[k], `${where} · ${label}`));
  for (const w of Object.keys(state.workers)) put(per, w, pcLimitValue(state.workers[w], `${where} · ${w} 派发次数`));
  put(out, "max_per_worker", Object.keys(per).length ? per : undefined);
  return out;
}
function pcBudgetState(value) {
  const v = pcIsObj(value) ? value : {}, projects = pcIsObj(v.projects) ? v.projects : {};
  return { default: pcLimitsState(v.default), projects: Object.keys(projects).map((path) => ({ path, limits: pcLimitsState(projects[path]) })) };
}
function pcBudgetValue(state, original) {
  const out = pcObj(original), oldProjects = pcIsObj(out.projects) ? out.projects : {};
  const def = pcLimitsValue(state.default, out.default, "默认");
  if (Object.keys(def).length) out.default = def; else delete out.default;
  const projects = {};
  for (const p of state.projects) {
    const path = p.path.trim();
    if (!path.startsWith("/")) throw new Error(`项目路径必须是绝对路径：${path || "（空）"}`);
    if (projects[path]) throw new Error(`项目路径重复：${path}`);
    projects[path] = pcLimitsValue(p.limits, oldProjects[path], path);
  }
  if (Object.keys(projects).length) out.projects = projects; else delete out.projects;
  return out;
}
function pcRoutingState(value) {
  const v = pcIsObj(value) ? value : {}, orders = {}, weights = {};
  for (const [k] of PC_ORDERS) orders[k] = Array.isArray(v[k]) ? v[k].map(String) : [];
  const wv = pcIsObj(v.weights) ? v.weights : {};
  for (const w of new Set(PC_WORKERS.concat(Object.keys(wv)))) weights[w] = wv[w] === undefined ? "" : String(wv[w]);
  return { orders, weights };
}
function pcRoutingValue(state, original) {
  const out = pcObj(original);
  for (const [k, label] of PC_ORDERS) {
    const list = state.orders[k];
    if (new Set(list).size !== list.length) throw new Error(`${label}：候选重复`);
    if (list.length) out[k] = list.slice(); else delete out[k];
  }
  const weights = {};
  for (const [w, raw] of Object.entries(state.weights)) {
    const t = String(raw).trim();
    if (!t) continue;
    if (!/^[1-9]\d*$/.test(t)) throw new Error(`随机权重 ${w}：请填写正整数，留空表示 1`);
    weights[w] = Number(t);
  }
  if (Object.keys(weights).length) out.weights = weights; else delete out.weights;
  return out;
}
function pcMoveItem(list, i, delta) {
  const j = i + delta;
  if (j < 0 || j >= list.length) return list;
  const next = list.slice();
  [next[i], next[j]] = [next[j], next[i]];
  return next;
}

// ---------- 表单控件 ----------
function pcLimitInput(s, label, modes) {
  const num = h("input", { type: "number", min: "0", step: "1", class: "pc-num", value: s.text, disabled: s.mode !== "set", "aria-label": label,
    oninput: () => { s.text = num.value; } });
  const sel = h("select", { "aria-label": label + " 方式", onchange: () => {
    s.mode = sel.value; num.disabled = s.mode !== "set";
    if (s.mode === "set" && num.value === "") { num.value = "0"; s.text = "0"; }
  } }, modes.map(([m, t]) => h("option", { value: m }, t)));
  if (!modes.some(([m]) => m === s.mode)) sel.append(h("option", { value: s.mode }, "取消限制（null，当前值）"));
  sel.value = s.mode;
  return h("div", { class: "pc-limit" }, h("span", { class: "pc-label" }, label), h("div", { class: "pc-inline" }, sel, num));
}
function pcLimitsBlock(st, isProject) {
  const modes = isProject ? [["", "继承默认"], ["set", "限制为"], ["null", "取消限制"]] : [["", "不限制"], ["set", "限制为"]];
  return h("div", {},
    h("div", { class: "pc-grid" }, PC_LIMITS.map(([k, label]) => pcLimitInput(st.fields[k], label, modes))),
    h("div", { class: "pc-sub" }, "各 Worker 派发次数"),
    h("div", { class: "pc-grid" }, Object.keys(st.workers).map((w) => pcLimitInput(st.workers[w], w, modes))));
}
function pcOrderEditor(state, key, label, desc, rerender) {
  const list = state.orders[key], pool = key === "controller_order" ? PC_CONTROLLERS : PC_WORKERS;
  const set = (next) => rerender(() => { state.orders[key] = next; });
  const add = h("select", { "aria-label": label + " 添加候选", onchange: () => { if (add.value) set(list.concat(add.value)); } },
    h("option", { value: "" }, "+ 添加候选"), pool.filter((w) => !list.includes(w)).map((w) => h("option", { value: w }, w)));
  const chips = list.map((w, i) => h("span", { class: "pc-chip" },
    h("span", { class: `w-${w}` }, `${i + 1}. ${w}`),
    h("button", { class: "pc-mini", title: "前移", disabled: i === 0, onclick: () => set(pcMoveItem(list, i, -1)) }, "↑"),
    h("button", { class: "pc-mini", title: "后移", disabled: i === list.length - 1, onclick: () => set(pcMoveItem(list, i, 1)) }, "↓"),
    h("button", { class: "pc-mini", title: "移除", onclick: () => set(list.filter((_, j) => j !== i)) }, "×")));
  return h("div", { class: "pc-order" },
    h("div", {}, h("b", {}, label), h("span", { class: "muted small" }, " · " + desc)),
    h("div", { class: "pc-chips" }, chips.length ? chips : h("span", { class: "muted small" }, "未设置，使用内置顺序"), add));
}
function pcRoutingBody(state, rerender) {
  return h("div", {},
    PC_ORDERS.map(([k, label, desc]) => pcOrderEditor(state, k, label, desc, rerender)),
    h("div", { class: "pc-sub" }, "random 模式权重（留空为 1，必须是正整数）"),
    h("div", { class: "pc-grid" }, Object.keys(state.weights).map((w) => {
      const el = h("input", { type: "number", min: "1", step: "1", class: "pc-num", placeholder: "1", value: state.weights[w], "aria-label": w + " 权重",
        oninput: () => { state.weights[w] = el.value; } });
      return h("div", { class: "pc-limit" }, h("span", { class: "pc-label" }, w), el);
    })));
}
function pcBudgetBody(state, rerender) {
  const projects = state.projects.map((p, i) => {
    const path = h("input", { class: "mono", value: p.path, placeholder: "/abs/project", "aria-label": "项目路径", oninput: () => { p.path = path.value; } });
    return h("div", { class: "pc-project" },
      h("div", { class: "pc-inline" }, path, h("button", { class: "danger", onclick: () => rerender(() => { state.projects.splice(i, 1); }) }, "删除项目")),
      pcLimitsBlock(p.limits, true));
  });
  return h("div", {},
    h("div", { class: "pc-sub" }, "默认限额（空表示不限制，0 表示不允许）"), pcLimitsBlock(state.default, false),
    h("div", { class: "pc-sub" }, "项目覆盖（继承默认 / 限制为 / 取消限制 = null）"), projects,
    h("button", { onclick: () => rerender(() => { state.projects.push({ path: "", limits: pcLimitsState({}) }); }) }, "+ 添加项目"));
}

// ---------- 面板：加载、保存、恢复内置 ----------
const PC_KINDS = {
  routing: { title: "自动路由", desc: "routing.json：auto 模式各类任务的候选顺序与 random 模式权重。指定了执行者的任务不受影响。",
    known: PC_ROUTING_KEYS, toState: pcRoutingState, toValue: pcRoutingValue, body: pcRoutingBody },
  budgets: { title: "任务预算", desc: "budgets.json：派发时快照到任务，修改只影响新任务。",
    known: ["default", "projects"], toState: pcBudgetState, toValue: pcBudgetValue, body: pcBudgetBody },
};

function pcPanel(kind) {
  const cfg = PC_KINDS[kind], url = `/api/policies/${kind}`;
  const root = h("section", { class: "card pc-panel" });
  const p = { original: null, revision: null, state: null, dirty: false, busy: false, error: "" };
  const fail = (msg) => { p.error = msg; render(); toast(msg, true); };
  const load = async () => {
    if (p.dirty && !confirm("有未保存的修改，重新加载会丢弃。确定吗？")) return;
    p.busy = true; render();
    try {
      const r = await api(url);
      Object.assign(p, { original: pcIsObj(r.value) ? r.value : {}, revision: r.revision, dirty: false, error: "" });
      p.state = cfg.toState(p.original);
    } catch (e) { p.error = "加载失败：" + e.message; }
    p.busy = false; render();
  };
  const put = async (value, okMsg) => {
    p.busy = true; render();
    try {
      const r = await api(url, { method: "PUT", body: { value, revision: p.revision } });
      const v = pcIsObj(r.value) ? r.value : value;
      Object.assign(p, { original: v, revision: r.revision, state: cfg.toState(v), dirty: false, error: "" });
      toast(okMsg);
    } catch (e) {
      p.error = `保存失败：${e.message}。修改仍保留在页面上；如果文件已被其他人修改，请记下改动后点“重新加载”。`;
      toast(e.message, true);
    }
    p.busy = false; render();
  };
  const save = () => {
    let value;
    try { value = cfg.toValue(p.state, p.original); } catch (e) { return fail(e.message); }
    if (JSON.stringify(value) === JSON.stringify(p.original)) return toast("没有修改");
    put(value, "已保存，新任务生效");
  };
  const reset = () => {
    if (!confirm(`恢复内置会清空 ${kind}.json 的全部设置（${kind === "routing" ? "使用内置路由" : "不限制预算"}）。确定吗？`)) return;
    put({}, "已恢复内置");
  };
  // 保存/加载中整个表单禁用，回调也忽略，避免结果回写吞掉期间的改动
  const rerender = (mutate) => { if (p.busy) return; if (mutate) mutate(); p.dirty = true; render(); };
  function render() {
    const loaded = p.state !== null, extra = loaded ? pcExtra(p.original, cfg.known) : [];
    const empty = loaded && !Object.keys(p.original).length;
    const body = loaded ? cfg.body(p.state, rerender) : h("p", { class: "muted" }, p.busy ? "加载中…" : "未加载");
    // fieldset disabled 会禁用全部后代控件，且不改动它们各自的 disabled 属性，解除后恢复原状态
    const form = h("fieldset", { class: "pc-body", disabled: p.busy, "aria-busy": p.busy ? "true" : undefined,
      oninput: () => { if (!p.busy) p.dirty = true; }, onchange: () => { if (!p.busy) p.dirty = true; } }, body);
    root.replaceChildren(
      h("div", { class: "card-head" }, h("h3", {}, cfg.title),
        loaded ? h("span", { class: `pill ${empty ? "pill-ok" : "pill-warn"}` }, empty ? "使用内置" : "已自定义") : null),
      h("p", { class: "muted section-desc" }, cfg.desc),
      ...(p.error ? [h("div", { class: "alert", role: "alert" }, p.error)] : []),
      ...(extra.length ? [h("div", { class: "muted small" }, "保留未识别字段（原样保存）：" + extra.join("、"))] : []),
      form,
      h("div", { class: "savebar pc-actions" },
        h("span", { class: "muted small mono pc-rev" }, loaded && pcShortRev(p.revision) ? `版本 ${pcShortRev(p.revision)}` : ""), h("span", { class: "spacer" }),
        h("button", { disabled: p.busy, onclick: load }, "重新加载"),
        h("button", { class: "danger", disabled: p.busy || !loaded, onclick: reset }, "恢复内置"),
        h("button", { class: "primary", disabled: p.busy || !loaded, onclick: save }, `保存${cfg.title}`)));
  }
  render();
  load();
  return Object.assign(root, { pc: p, pcLoad: load, pcSave: save, pcReset: reset });
}

function pcView() {
  return h("div", { class: "pc-wrap" },
    h("div", { class: "page-head" }, h("div", {}, h("h2", {}, "成本策略"),
      h("p", { class: "muted" }, "路由与预算各自独立保存，不需要点上方的“保存配置”。"))),
    pcPanel("routing"), pcPanel("budgets"));
}
