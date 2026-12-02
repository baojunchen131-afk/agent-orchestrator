"use strict";
// agent-hub 前端：原生 JS，无第三方依赖。所有数据都通过 textContent 渲染，不拼接 HTML。

// ---------- token ----------
(function captureToken() {
  const m = location.hash.match(/token=([A-Za-z0-9_\-]+)/);
  if (m) {
    localStorage.setItem("agentHubToken", m[1]);
    const r = location.hash.match(/[&]r=(\/[A-Za-z0-9_\-\/]*)/);
    history.replaceState(null, "", location.pathname + "#" + (r ? r[1] : "/overview"));
  }
})();
const TOKEN = () => localStorage.getItem("agentHubToken") || "";

// ---------- 工具函数 ----------
function h(tag, attrs, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === undefined || v === null || v === false) continue;
    if (k === "class") el.className = v;
    else if (k === "style") el.style.cssText = v;  // CSSOM 赋值不受 CSP style-src 限制
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "value") el.value = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children.flat()) {
    if (c === null || c === undefined || c === false) continue;
    el.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return el;
}

async function api(path, opts = {}) {
  const init = { method: opts.method || "GET", headers: { Authorization: "Bearer " + TOKEN() } };
  if (opts.body !== undefined) {
    init.headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(opts.body);
  }
  const res = await fetch(path, init);
  let data = {};
  try { data = await res.json(); } catch (_) { /* 非 JSON */ }
  if (!res.ok || data.error) throw new Error(data.error || `HTTP ${res.status}`);
  return data;
}

let toastTimer;
function toast(msg, isError) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.className = isError ? "error" : "";
  el.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (el.hidden = true), isError ? 6000 : 2500);
}

const fmtTime = (ts) => (ts ? new Date(ts * 1000).toLocaleString("zh-CN", { hour12: false }) : "-");
const fmtDur = (s) => {
  if (s === null || s === undefined) return "-";
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  return m < 60 ? `${m}m${Math.round(s % 60)}s` : `${Math.floor(m / 60)}h${m % 60}m`;
};
const STATUS_CN = { running: "运行中", succeeded: "成功", failed: "失败", timeout: "超时", cancelled: "已取消", lost: "丢失" };
const badge = (s) => h("span", { class: `badge s-${s}` }, STATUS_CN[s] || s);
// 键值网格：每一项都包成元素，否则相邻的纯文本会合并成一个格子，造成错位
const kv = (...items) => h("div", { class: "kv" },
  items.flat().filter((x) => x !== null && x !== undefined).map((x) => (x instanceof Node ? x : h("span", {}, x))));
const SOURCE_CN = (t) => (t.source === "web" ? "网页" : t.source === "verify" ? "手动验证" : t.parent_id ? "Kiro 主控任务" : "Kiro (MCP)");
const workerTag = (w) => h("span", { class: `w-${w}` }, w);

// ---------- 路由 ----------
let timers = [];
function every(ms, fn) { timers.push(setInterval(fn, ms)); }
function clearTimers() { timers.forEach(clearInterval); timers = []; }

const app = document.getElementById("app");
const routes = { overview: viewOverview, tasks: viewTasks, task: viewTask, new: viewNew, config: viewConfig, steering: viewSteering };

function route() {
  clearTimers();
  const parts = location.hash.replace(/^#\/?/, "").split("/");
  let name = parts[0] || "overview";
  if (name === "tasks" && parts[1]) name = "task";
  document.querySelectorAll("nav a").forEach((a) =>
    a.classList.toggle("active", a.dataset.tab === (name === "task" ? "tasks" : name)));
  app.replaceChildren();
  if (!TOKEN()) {
    app.append(h("div", { class: "card bad" }, "缺少访问 token。请用 agent-hub-web 启动时打印的完整地址打开页面。"));
    return;
  }
  (routes[name] || viewOverview)(decodeURIComponent(parts[1] || ""));
}
window.addEventListener("hashchange", route);

// ---------- 总览 ----------
function viewOverview() {
  const box = h("div");
  app.append(h("h2", {}, "总览"), box);
  const load = async () => {
    try { renderOverview(box, await api("/api/overview")); } catch (e) { box.replaceChildren(h("div", { class: "card bad" }, e.message)); }
  };
  load();
  every(5000, load);
}

function renderOverview(box, data) {
  const w = data.workers, st = data.stats;
  const ok = (b) => h("span", { class: b ? "ok" : "bad" }, b ? "✓ 已找到" : "✗ 未找到");
  const keyText = (v) => ({ process_env: "已配置（进程环境）", env_file: "已配置（env 文件）", missing: "未配置" }[v] || "未知");
  const keySpan = (v) => h("span", { class: v === "missing" ? "warn" : "ok" }, keyText(v));

  const workerCard = (name, info, extra) =>
    h("div", { class: "card" },
      h("h3", {}, workerTag(name)),
      kv(
        "命令", h("span", { class: "mono" }, info.command.join(" ")),
        "可执行文件", ok(info.found),
        ...extra),
      info.note ? h("p", { class: "muted" }, info.note) : null);

  const s = st.workers;
  const statCard = (name) => {
    const x = s[name];
    return h("div", { class: "card" },
      h("h3", {}, workerTag(name), ` 近 ${st.days} 天`),
      h("div", { class: "row" },
        h("div", {}, h("div", { class: "big" }, x.total), h("div", { class: "muted" }, "任务数")),
        h("div", {}, h("div", { class: "big" }, x.success_rate === null ? "-" : `${Math.round(x.success_rate * 100)}%`), h("div", { class: "muted" }, "成功率")),
        h("div", {}, h("div", { class: "big" }, fmtDur(x.avg_duration_s)), h("div", { class: "muted" }, "平均耗时")),
        name === "workbuddy" ? h("div", {}, h("div", { class: "big" }, `$${x.cost_usd}`), h("div", { class: "muted" }, "费用")) : null),
      h("p", { class: "muted" },
        `成功 ${x.succeeded} · 失败 ${x.failed} · 超时 ${x.timeout} · 取消 ${x.cancelled} · 丢失 ${x.lost} · 运行中 ${x.running}`));
  };

  const max = Math.max(1, ...st.per_day.map((d) => (d.kiro || 0) + d.dsh + d.workbuddy));
  const bars = h("div", { class: "bars" }, st.per_day.map((d) =>
    h("div", { class: "bar-col", title: `${d.date}  kiro ${d.kiro || 0} / dsh ${d.dsh} / workbuddy ${d.workbuddy}` },
      h("div", { class: "bar-stack" },
        h("div", { style: `height:${((d.kiro || 0) / max) * 100}%;background:var(--kiro)` }),
        h("div", { style: `height:${(d.dsh / max) * 100}%;background:var(--dsh)` }),
        h("div", { style: `height:${(d.workbuddy / max) * 100}%;background:var(--workbuddy)` })),
      h("div", { class: "bar-label" }, d.date.slice(5)))));

  box.replaceChildren(
    h("div", { class: "grid" },
      h("div", { class: "card" },
        h("h3", {}, "运行状态"),
        h("div", { class: "big" }, `${w.running} / ${w.max_running}`),
        h("div", { class: "muted" }, "dsh / WorkBuddy 正在运行 / 上限（Kiro 主控单独计数）"),
        h("p", {}, h("span", { class: "muted" }, "允许的目录："), h("span", { class: "mono" }, w.allowed_roots.join(", ")))),
      workerCard("kiro", w.kiro, [
        "主控 agent", h("span", { class: w.kiro.agent_found ? "ok" : "bad" }, w.kiro.agent_found ? "✓ orchestrator" : "✗ 缺少 orchestrator.json"),
        "模型", h("span", { class: "mono" }, w.kiro.model),
        "运行中", `${w.kiro.running} / ${w.kiro.max_running}`]),
      workerCard("dsh", w.dsh, [
        "百炼 key", keySpan(w.dsh.BAILIAN_API_KEY),
        "DeepSeek key", keySpan(w.dsh.DEEPSEEK_API_KEY)]),
      workerCard("workbuddy", w.workbuddy, [
        "权限模式", h("span", { class: "mono" }, w.workbuddy.permission_mode),
        "CodeBuddy key", w.workbuddy.CODEBUDDY_API_KEY === "missing"
          ? h("span", { class: "muted" }, "未配置（使用 /login 登录时不需要）") : keySpan(w.workbuddy.CODEBUDDY_API_KEY)])),
    h("div", { class: "grid" }, statCard("kiro"), statCard("dsh"), statCard("workbuddy")),
    h("div", { class: "card" },
      h("h3", {}, `每日任务数（近 ${st.days} 天）`),
      h("div", { class: "legend" }, h("span", {}, h("i", { style: "background:var(--kiro)" }), "kiro"),
        h("span", {}, h("i", { style: "background:var(--dsh)" }), "dsh"),
        h("span", {}, h("i", { style: "background:var(--workbuddy)" }), "workbuddy")),
      bars));
}

// ---------- 任务列表 ----------
function viewTasks() {
  const worker = h("select", {}, h("option", { value: "" }, "全部 worker"), h("option", { value: "kiro" }, "kiro"), h("option", { value: "dsh" }, "dsh"), h("option", { value: "workbuddy" }, "workbuddy"));
  const status = h("select", {}, h("option", { value: "" }, "全部状态"),
    Object.entries(STATUS_CN).map(([k, v]) => h("option", { value: k }, v)));
  const q = h("input", { placeholder: "搜索任务内容", size: 30 });
  const tbody = h("tbody");
  const load = async () => {
    const params = new URLSearchParams({ worker: worker.value, status: status.value, q: q.value, limit: "200" });
    try {
      const { tasks } = await api("/api/tasks?" + params);
      tbody.replaceChildren(...(tasks.length ? tasks.map((t) =>
        h("tr", { class: t.parent_id ? "clickable child" : "clickable", title: t.parent_id ? `由 Kiro 任务 ${t.parent_id} 派发` : null,
            onclick: () => (location.hash = `#/tasks/${encodeURIComponent(t.task_id)}`) },
          h("td", {}, badge(t.status)),
          h("td", {}, workerTag(t.worker)),
          h("td", {}, t.parent_id ? "↳ " : "", t.prompt),
          h("td", { class: "mono muted" }, t.cwd),
          h("td", { class: "muted" }, SOURCE_CN(t)),
          h("td", { class: "muted" }, fmtTime(t.created_at)),
          h("td", {}, fmtDur(t.duration_s)))) : [h("tr", {}, h("td", { colspan: 7, class: "muted" }, "没有任务"))]));
    } catch (e) { toast(e.message, true); }
  };
  [worker, status].forEach((el) => el.addEventListener("change", load));
  let debounce;
  q.addEventListener("input", () => { clearTimeout(debounce); debounce = setTimeout(load, 300); });
  app.append(
    h("div", { class: "row" }, h("h2", {}, "任务"), h("span", { class: "spacer" }), worker, status, q,
      h("button", { class: "primary", onclick: () => (location.hash = "#/new") }, "派发任务")),
    h("table", {}, h("thead", {}, h("tr", {}, ["状态", "worker", "任务", "工作目录", "来源", "创建时间", "耗时"].map((x) => h("th", {}, x)))), tbody));
  load();
  every(3000, load);
}

// ---------- 任务详情 ----------
function viewTask(taskId) {
  const head = h("div"), body = h("div");
  const out = h("pre", {}, ""), err = h("pre", {}, "");
  const resultCard = h("div", { class: "card", hidden: true });
  const childCard = h("div", { class: "card", hidden: true });
  let offsets = { stdout: 0, stderr: 0 }, lastStatus = null;
  app.append(h("p", {}, h("a", { href: "#/tasks" }, "← 返回任务列表")), head, body);

  const renderHead = (t) => {
    const cancelBtn = t.status === "running"
      ? h("button", { class: "danger", onclick: async (ev) => {
          if (!confirm("确定取消这个任务？worker 进程会被终止。")) return;
          ev.target.disabled = true;
          try { await api(`/api/tasks/${encodeURIComponent(taskId)}/cancel`, { method: "POST" }); toast("已取消"); loadDetail(); }
          catch (e) { toast(e.message, true); ev.target.disabled = false; }
        } }, "取消任务") : null;
    const rerunBtn = t.status !== "running"
      ? h("button", { onclick: () => { sessionStorage.setItem("agentHubDraft", JSON.stringify({ worker: t.worker, prompt: t.prompt, cwd: t.cwd, timeout_s: t.timeout_s })); location.hash = "#/new"; } }, "以此为模板重新派发") : null;
    head.replaceChildren(
      h("div", { class: "row" }, h("h2", { class: "mono" }, taskId), badge(t.status), h("span", { class: "spacer" }), rerunBtn, cancelBtn),
      h("div", { class: "card" }, kv(
        "worker", workerTag(t.worker),
        "来源", SOURCE_CN(t),
        ...(t.parent_id ? ["主控任务", h("a", { href: `#/tasks/${encodeURIComponent(t.parent_id)}`, class: "mono" }, t.parent_id)] : []),
        t.worker === "kiro" ? "目标项目" : "工作目录", h("span", { class: "mono" }, t.cwd),
        ...(t.worker === "kiro" ? ["Kiro 运行目录", h("span", { class: "mono" }, t.run_dir)] : []),
        "创建时间", fmtTime(t.created_at),
        "耗时", t.status === "running" ? `${fmtDur(t.elapsed_s)}（进行中）` : fmtDur(t.duration_s),
        "超时", `${t.timeout_s}s`,
        "退出码", t.exit_code ?? "-",
        ...(t.total_cost_usd !== undefined ? ["费用", `$${t.total_cost_usd}`] : []),
        ...(t.num_turns !== undefined ? ["轮数", t.num_turns] : []),
        ...(t.error ? ["错误", h("span", { class: "bad" }, t.error)] : []),
        ...(t.cancelled_children?.length ? ["级联取消", h("span", { class: "warn mono" }, t.cancelled_children.join(", "))] : []),
        ...(t.log_dir ? ["日志目录", h("span", { class: "mono" }, t.log_dir)] : []),
        "命令", h("span", { class: "mono" }, t.worker !== "workbuddy"
          ? t.argv.slice(0, -1).join(" ") + " <prompt>"
          : t.argv.join(" ") + "   (prompt 通过 stdin 传入)"))));
  };

  const loadDetail = async () => {
    try {
      const t = await api(`/api/tasks/${encodeURIComponent(taskId)}`);
      renderHead(t);
      if (!body.childElementCount) {
        body.append(
          h("div", { class: "card" }, h("h3", {}, "任务内容（prompt）"), h("pre", {}, t.prompt)),
          resultCard,
          childCard,
          h("div", { class: "card" }, h("h3", {}, t.worker === "kiro" ? "Kiro 执行过程（实时）" : "stdout（实时）"), out),
          h("div", { class: "card" }, h("h3", {}, "stderr"), err));
      }
      resultCard.hidden = t.output === undefined;
      if (t.output !== undefined) {
        resultCard.replaceChildren(h("h3", {}, t.worker === "kiro" ? "Kiro 汇报" : "最终输出"),
          t.worker === "kiro" && t.report_found === false
            ? h("p", { class: "warn" }, "没有找到“## 结论”开头的汇报，下面是 Kiro 的完整输出。") : null,
          h("pre", {}, t.output || "(空)"));
      }
      childCard.hidden = t.worker !== "kiro";
      if (t.worker === "kiro") {
        const kids = t.children || [];
        childCard.replaceChildren(h("h3", {}, `派发的子任务（${kids.length}）`),
          kids.length ? h("table", {},
            h("thead", {}, h("tr", {}, ["状态", "worker", "任务", "耗时"].map((x) => h("th", {}, x)))),
            h("tbody", {}, kids.map((c) => h("tr", { class: "clickable", onclick: () => (location.hash = `#/tasks/${encodeURIComponent(c.task_id)}`) },
              h("td", {}, badge(c.status)), h("td", {}, workerTag(c.worker)), h("td", {}, c.prompt), h("td", {}, fmtDur(c.duration_s))))))
            : h("p", { class: "muted" }, t.status === "running" ? "暂无。Kiro 派发子任务后会显示在这里。" : "Kiro 没有派发子任务（自己完成）。"));
      }
      lastStatus = t.status;
    } catch (e) { head.replaceChildren(h("div", { class: "card bad" }, e.message)); clearTimers(); }
  };

  const pollLog = async (stream, el) => {
    try {
      for (let i = 0; i < 20; i++) {  // 一次最多追 20 块，避免大日志卡住页面
        const r = await api(`/api/tasks/${encodeURIComponent(taskId)}/log?stream=${stream}&offset=${offsets[stream]}`);
        if (r.data) {
          const atBottom = el.scrollTop + el.clientHeight >= el.scrollHeight - 20;
          el.append(r.data);
          if (atBottom) el.scrollTop = el.scrollHeight;
        }
        offsets[stream] = r.offset;
        if (r.offset >= r.size) break;
      }
    } catch (_) { /* 详情加载失败时已经提示过 */ }
  };

  const tick = async () => {
    const before = lastStatus;
    await Promise.all([pollLog("stdout", out), pollLog("stderr", err)]);
    if (before === "running" || before === null) await loadDetail();
  };
  loadDetail().then(tick);
  every(1500, () => { if (lastStatus === "running") tick(); });
}

// ---------- 派发 ----------
async function viewNew() {
  const root = h("div");
  app.append(root);
  let draft = {};
  try { draft = JSON.parse(sessionStorage.getItem("agentHubDraft") || "{}"); } catch (_) { /* ignore */ }
  sessionStorage.removeItem("agentHubDraft");
  let roots = [], defTimeout = 1800, maxTimeout = 7200;
  try {
    const cfg = await api("/api/config");
    roots = cfg.fields.allowed_roots.value;
    defTimeout = cfg.fields.default_timeout_s.value;
    maxTimeout = cfg.fields.max_timeout_s.value;
  } catch (e) { toast(e.message, true); }

  const worker = h("select", {},
    h("option", { value: "kiro" }, "Kiro 主控 — 拆解任务、自己做或派给 worker、验收（推荐）"),
    h("option", { value: "dsh" }, "dsh — 直接派给 worker：编码、测试、批量任务"),
    h("option", { value: "workbuddy" }, "workbuddy — 直接派给 worker：文档、报告、数据整理"));
  worker.value = draft.worker || "kiro";
  const cwd = h("input", { class: "full mono", list: "roots", value: draft.cwd || roots[0] || "", placeholder: "/Users/..." });
  const timeout = h("input", { type: "number", min: 1, max: maxTimeout, value: draft.timeout_s || defTimeout });
  const PH = {
    kiro: "描述你要做成什么，Kiro 会自己读项目、拆解、派发和验收。例如：\n给 agent-orchestrator 的任务列表页加一个按工作目录筛选的下拉框，并补测试。\n\n不清楚或需要你决定的地方，Kiro 会停下来写在汇报里，不会自己猜。",
    other: "目标：\n相关文件：\n约束：\n验收标准：",
  };
  const HINT = {
    kiro: "像对同事一样描述目标即可；Kiro 无人值守运行，中途不能向你提问",
    other: "worker 看不到其他上下文，请写清目标、相关文件、约束和验收标准；不会有人验收",
  };
  const prompt = h("textarea", { rows: 14, class: "mono" }, draft.prompt || "");
  const promptHint = h("small", {});
  const cwdLabel = h("span", {});
  const sync = () => {
    const k = worker.value === "kiro" ? "kiro" : "other";
    prompt.placeholder = PH[k];
    promptHint.textContent = HINT[k];
    cwdLabel.textContent = worker.value === "kiro" ? "目标项目目录" : "工作目录";
  };
  worker.addEventListener("change", sync);
  const submit = h("button", { class: "primary", onclick: async () => {
    submit.disabled = true;
    try {
      const r = await api("/api/tasks", { method: "POST", body: { worker: worker.value, cwd: cwd.value.trim(), prompt: prompt.value, timeout_s: Number(timeout.value) || null } });
      toast("已派发：" + r.task_id);
      location.hash = `#/tasks/${encodeURIComponent(r.task_id)}`;
    } catch (e) { toast(e.message, true); submit.disabled = false; }
  } }, "派发");

  root.append(h("h2", {}, "派发任务"),
    h("div", { class: "card" },
      h("datalist", { id: "roots" }, roots.map((r) => h("option", { value: r }))),
      h("label", { class: "field" }, h("span", {}, "交给谁"), worker),
      h("label", { class: "field" }, h("span", {}, cwdLabel, h("small", {}, `必须在允许的目录之内：${roots.join(", ")}`)), cwd),
      h("label", { class: "field" }, h("span", {}, "超时（秒）", h("small", {}, `上限 ${maxTimeout}`)), timeout),
      h("label", { class: "field" }, h("span", {}, "任务内容", promptHint), prompt),
      submit));
  sync();
}

// ---------- 配置 ----------
const SRC_CN = { default: "默认值", env: "环境变量", config_file: "网页配置" };

async function viewConfig() {
  const box = h("div");
  app.append(h("h2", {}, "配置"),
    h("p", { class: "muted" }, "保存后立即生效：MCP server 和本页面每次调用都会重新读取配置。已经在运行的任务不受影响。"), box);
  const load = async () => {
    try {
      const [cfg, models] = await Promise.all([
        api("/api/config"),
        api("/api/models").catch((e) => ({ kiro: { choices: [], error: e.message }, dsh: { choices: [], error: e.message }, workbuddy: { choices: [], error: e.message } })),
      ]);
      renderConfig(box, cfg, load, models);
    } catch (e) { box.replaceChildren(h("div", { class: "card bad" }, e.message)); }
  };
  load();
}

// 模型下拉框：第一项是“默认”（空值）；当前值不在列表里时也保留，避免保存时被悄悄清掉
function modelSelect(current, info, defaultLabel) {
  const sel = h("select", { class: "mono" },
    h("option", { value: "" }, defaultLabel),
    (info.choices || []).map((c) => h("option", { value: c }, (info.labels || {})[c] || c)));
  if (current && !(info.choices || []).includes(current)) {
    sel.append(h("option", { value: current }, `${current}（当前值，不在可选列表中）`));
  }
  sel.value = current || "";
  return sel;
}

function renderConfig(box, cfg, reload, models) {
  const f = cfg.fields, inputs = {};
  const field = (name, input, hint) => {
    inputs[name] = input;
    const reset = f[name].source === "config_file"
      ? h("button", { onclick: async () => {
          try { await api("/api/config", { method: "PUT", body: { [name]: null } }); toast("已恢复"); reload(); } catch (e) { toast(e.message, true); }
        } }, "恢复默认") : null;
    return h("label", { class: "field" },
      h("span", {}, f[name].label, h("span", { class: "src" }, SRC_CN[f[name].source]), hint ? h("small", {}, hint) : null),
      h("div", { class: "row" }, input, reset));
  };
  const mode = h("select", {}, f.wb_permission_mode.choices.map((c) => h("option", { value: c }, c)));
  mode.value = f.wb_permission_mode.value;
  const save = h("button", { class: "primary", onclick: async () => {
    const body = {
      allowed_roots: inputs.allowed_roots.value.split("\n").map((s) => s.trim()).filter(Boolean),
      dsh_cmd: inputs.dsh_cmd.value, wb_cmd: inputs.wb_cmd.value, wb_permission_mode: inputs.wb_permission_mode.value,
      wb_model: inputs.wb_model.value, dsh_model: inputs.dsh_model.value,
      kiro_cmd: inputs.kiro_cmd.value, kiro_model: inputs.kiro_model.value,
      max_kiro_running: Number(inputs.max_kiro_running.value),
      default_timeout_s: Number(inputs.default_timeout_s.value), max_timeout_s: Number(inputs.max_timeout_s.value),
      max_running: Number(inputs.max_running.value),
    };
    if (body.wb_permission_mode === "bypassPermissions" && f.wb_permission_mode.value !== "bypassPermissions" &&
        !confirm("bypassPermissions 会让 WorkBuddy 不经确认执行命令和修改文件。确定吗？")) return;
    save.disabled = true;
    try { await api("/api/config", { method: "PUT", body }); toast("已保存，立即生效"); reload(); }
    catch (e) { toast(e.message, true); save.disabled = false; }
  } }, "保存");

  const keyCard = (name, title, hint) => {
    const k = cfg.secrets[name];
    const keyInput = h("input", { type: "password", placeholder: "sk-...", size: 40, autocomplete: "off" });
    return h("div", { class: "card" },
      h("h3", {}, title),
      h("p", {}, "状态：", h("span", { class: k === "missing" ? "warn" : "ok" },
        { process_env: "已配置（来自进程环境，网页无法覆盖）", env_file: "已配置（env 文件）", missing: "未配置" }[k] || "未知")),
      h("p", { class: "muted" }, `${hint} 保存位置：${cfg.files.env}（权限 600）。只能写入或删除，页面不会显示已保存的内容。`),
      h("div", { class: "row" }, keyInput,
        h("button", { class: "primary", onclick: async () => {
          if (!keyInput.value.trim()) return toast("请输入 key", true);
          try { await api(`/api/secrets/${name}`, { method: "PUT", body: { value: keyInput.value } }); keyInput.value = ""; toast("已保存"); reload(); }
          catch (e) { toast(e.message, true); }
        } }, "保存 key"),
        k === "env_file" ? h("button", { class: "danger", onclick: async () => {
          if (!confirm(`确定删除已保存的 ${name}？`)) return;
          try { await api(`/api/secrets/${name}`, { method: "DELETE" }); toast("已删除"); reload(); } catch (e) { toast(e.message, true); }
        } }, "删除") : null));
  };
  const keyCards = [
    keyCard("BAILIAN_API_KEY", "百炼 API key（dsh 使用）", "headless 当前通过百炼调用模型时需要。"),
    keyCard("DEEPSEEK_API_KEY", "DeepSeek API key（dsh 使用）", "只有 headless 改用 deepseek-official 时才需要。"),
    keyCard("CODEBUDDY_API_KEY", "CodeBuddy API key（WorkBuddy 使用，可选）", "已用 codebuddy /login 登录时不需要。"),
  ];

  box.replaceChildren(
    h("div", { class: "card" },
      field("allowed_roots", h("textarea", { rows: 3, class: "mono" }, f.allowed_roots.value.join("\n")), "每行一个绝对路径；worker 只能在这些目录之内工作"),
      h("h3", {}, "Kiro 主控"),
      field("kiro_cmd", h("input", { class: "full mono", value: f.kiro_cmd.value })),
      field("kiro_model", modelSelect(f.kiro_model.value, models.kiro, "默认（Kiro 设置中的默认模型）"),
        models.kiro.error || "列表来自 kiro-cli chat --list-models；括号里是计费倍率"),
      h("h3", {}, "Worker"),
      field("dsh_cmd", h("input", { class: "full mono", value: f.dsh_cmd.value })),
      field("dsh_model", modelSelect(f.dsh_model.value, models.dsh,
          `默认（headless profile：${models.dsh.default || "未知"}）`),
        models.dsh.error || "列表来自 ~/.dsh/profiles/headless 的 provider 配置；选择后按任务叠加 --patch，不修改 cordis.patch.yml"),
      field("wb_cmd", h("input", { class: "full mono", value: f.wb_cmd.value })),
      field("wb_model", modelSelect(f.wb_model.value, models.workbuddy, "默认（账号默认模型，体验版为 hy4flash-free）"),
        models.workbuddy.error || "列表来自已登录账号（codebuddy --help）；体验版能用哪些、是否计费以账号页面为准"),
      field("wb_permission_mode", mode, "acceptEdits：允许改文件；bypassPermissions：跳过所有确认（高风险）"),
      h("div", { class: "row" },
        field("default_timeout_s", h("input", { type: "number", min: 1, value: f.default_timeout_s.value })),
        field("max_timeout_s", h("input", { type: "number", min: 1, value: f.max_timeout_s.value })),
        field("max_running", h("input", { type: "number", min: 1, max: 32, value: f.max_running.value })),
        field("max_kiro_running", h("input", { type: "number", min: 1, max: 8, value: f.max_kiro_running.value }))),
      h("p", { class: "muted" }, `保存位置：${cfg.files.config}`),
      save),
    ...keyCards);
}

// ---------- 编排规则 ----------
async function viewSteering() {
  const root = h("div");
  app.append(root);
  const area = h("textarea", { rows: 32, class: "mono" });
  const info = h("p", { class: "muted" });
  let original = "";
  try {
    const r = await api("/api/steering");
    area.value = original = r.content;
    info.textContent = `文件：${r.path}。这是 Kiro 的 steering 规则，保存后 Kiro 在下一条消息起使用新规则。`;
  } catch (e) { toast(e.message, true); }
  const save = h("button", { class: "primary", onclick: async () => {
    try { await api("/api/steering", { method: "PUT", body: { content: area.value } }); original = area.value; toast("已保存"); }
    catch (e) { toast(e.message, true); }
  } }, "保存");
  const revert = h("button", { onclick: () => { area.value = original; } }, "撤销修改");
  root.append(h("div", { class: "row" }, h("h2", {}, "编排规则"), h("span", { class: "spacer" }), revert, save), info, area);
}

route();
