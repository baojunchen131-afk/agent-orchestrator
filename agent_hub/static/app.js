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
  if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
  return data;
}

// 逐行验收清单：每行一项，去掉空行
function acceptanceLines(text) {
  return String(text || "").split(/\r?\n/).map((x) => x.trim()).filter(Boolean);
}
function acceptanceTexts(acc) {
  return Array.isArray(acc && acc.items) ? acc.items.map((i) => String((i && i.text) || "").trim()).filter(Boolean) : [];
}
// 继续主控时的请求体：清单有修改才带 acceptance 与原因；无修改不传
function continueBody(prompt, original, text, reason) {
  const body = { prompt };
  const next = acceptanceLines(text);
  if (next.length === original.length && next.every((x, i) => x === original[i])) return body;
  if (!String(reason || "").trim()) throw new Error("修改验收清单须填写原因");
  return { ...body, acceptance: next, acceptance_reason: String(reason).trim() };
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
const fmtShort = (ts) => {
  if (!ts) return "-";
  const d = new Date(ts * 1000), p = (n) => String(n).padStart(2, "0");
  return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
};
const shortPath = (path) => { const parts = (path || "").split("/").filter(Boolean); return parts.length > 2 ? "…/" + parts.slice(-2).join("/") : path; };
const fmtDur = (s) => {
  if (s === null || s === undefined) return "-";
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  return m < 60 ? `${m}m${Math.round(s % 60)}s` : `${Math.floor(m / 60)}h${m % 60}m`;
};
const STATUS_CN = { running: "运行中", succeeded: "成功", failed: "失败", timeout: "超时", cancelled: "已取消", lost: "丢失" };
const DELIVERY_CN = {validating:"测试中", reviewing:"审查中", fixing:"修复中", needs_human:"待人工处理",
  unverified:"未验收", reviewed:"审查通过（未测试）", rejected:"审查未通过", passed:"验收通过"};
const deliveryBadge = t => DELIVERY_CN[t.delivery]
  ? h("span", {class: "badge s-" + (t.delivery === "passed" ? "succeeded" :
      t.delivery === "rejected" ? "failed" : "running")}, DELIVERY_CN[t.delivery])
  : badge(t.delivery || t.status);
const badge = (s) => h("span", { class: `badge s-${s}` }, STATUS_CN[s] || s);
// 键值网格：每一项都包成元素，否则相邻的纯文本会合并成一个格子，造成错位
const kv = (...items) => h("div", { class: "kv" },
  items.flat().filter((x) => x !== null && x !== undefined).map((x) => (x instanceof Node ? x : h("span", {}, x))));
const SOURCE_CN = (t) => (t.source === "web" ? "网页" : t.source === "verify" ? "手动验证" : t.source === "review" ? "独立审查" : t.source === "plan" ? "规划完成后由 Hub 启动" : t.source === "autofix" ? `自动修复 第 ${t.fix_round || "?"} 轮` : t.parent_id ? "主控派发" : "MCP");
const stat = (value, label) => h("div", { class: "stat" }, h("div", { class: "stat-v" }, value), h("div", { class: "stat-l" }, label));
function pageHead(title, desc, ...actions) {
  return h("div", { class: "page-head" },
    h("div", {}, h("h2", {}, title), desc ? h("p", { class: "muted" }, desc) : null),
    h("div", { class: "row" }, ...actions));
}
// ID 单元格：显示缩写，悬停看完整值，点击复制完整值（不触发整行跳转）
function idCell(full, short) {
  return h("span", { class: "id-cell mono small", title: `${full}\n点击复制`, onclick: async (ev) => {
    ev.stopPropagation();
    try { await navigator.clipboard.writeText(full); toast("已复制：" + full); }
    catch (_) { toast(full); }
  } }, short);
}
const workerTag = (w) => h("span", { class: `w-${w}` }, w);

// ---------- 路由 ----------
let timers = [];
function every(ms, fn) { timers.push(setInterval(fn, ms)); }
function clearTimers() { timers.forEach(clearInterval); timers = []; }

const app = document.getElementById("app");
const routes = { main: viewMainDetail, decisions: viewDecisions, overview: viewOverview, tasks: viewMainTasks, executions: viewTasks, mains: viewMainTasks, task: viewTask, new: viewNew, config: viewConfig, steering: viewSteering };

function route() {
  clearTimers();
  const parts = location.hash.replace(/^#\/?/, "").split("/");
  let name = parts[0] || "overview";
  if (name === "tasks" && parts[1]) name = "task";
  document.querySelectorAll("nav a").forEach((a) =>
    a.classList.toggle("active", a.dataset.tab === (name === "main" || name === "task" || name === "mains" || name === "executions" ? "tasks" : name)));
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
  app.append(pageHead("总览", null, h("a", { class: "btn primary", href: "#/new" }, "派发任务")), box);
  const load = async () => {
    try { renderOverview(box, await api("/api/overview")); } catch (e) { box.replaceChildren(h("div", { class: "card bad" }, e.message)); }
  };
  load();
  every(5000, load);
}

const actorName = name => ({kiro:"Kiro",claude:"claude-bailian",codex:"Codex",workbuddy:"WorkBuddy",auto:"自动",random:"随机",dsh:"DSH"}[name] || name || "自动");
const ROLE = { claude:"主控、执行、裁判", codex: "主控、编码、只读审查", kiro: "主控：拆解、派发、验收", dsh: "编码、测试、批量修改", workbuddy: "文档、报告、数据整理" };
const KEY_CN = { process_env: "已配置", env_file: "已配置", missing: "未配置" };

function renderOverview(box, data) {
  const w = data.workers, st = data.stats.workers;
  const keyOk = (v) => v && v !== "missing";
  // 每个 agent 是否就绪，以及不就绪的原因
  const ready = {
    kiro: !w.kiro.found ? "找不到 kiro-cli" : !w.kiro.agent_found ? "缺少 .kiro/agents/orchestrator.json" : null,
    dsh: !w.dsh.found ? "找不到 dsh" : !keyOk(w.dsh.BAILIAN_API_KEY) && !keyOk(w.dsh.DEEPSEEK_API_KEY) ? "没有配置百炼或 DeepSeek key" : null,
    claude: !w.claude.found ? "找不到 claude-bailian" : null,
    codex: !w.codex.found ? "找不到 Codex CLI" : null,
    workbuddy: !w.workbuddy.found ? "找不到 codebuddy" : null,
  };
  const facts = {
    kiro: [["模型", w.kiro.model], ["运行中", `${w.kiro.running} / ${w.kiro.max_running}`]],
    dsh: [["百炼 key", KEY_CN[w.dsh.BAILIAN_API_KEY]], ["DeepSeek key", KEY_CN[w.dsh.DEEPSEEK_API_KEY]]],
    claude: [["主控 / 执行", w.claude.model || "默认"], ["裁判", w.claude.review_model || "默认"]],
    codex: [["模型", w.codex.model], ["推理强度", w.codex.effort]],
    workbuddy: [["权限模式", w.workbuddy.permission_mode], ["运行中", `${w.running} / ${w.max_running}（Worker 合计）`]],
  };
  const agentCard = (name) => {
    const x = st[name], problem = ready[name];
    return h("div", { class: `card agent agent-${name}` },
      h("div", { class: "agent-head" },
        h("div", {}, h("div", { class: "agent-name" }, name === "kiro" ? "Kiro" : name === "dsh" ? "dsh" : name === "codex" ? "Codex" : name === "claude" ? "claude-bailian" : "WorkBuddy"),
          h("div", { class: "muted small" }, ROLE[name])),
        h("span", { class: `pill ${problem ? "pill-bad" : "pill-ok"}` }, problem ? "需要处理" : "就绪")),
      problem ? h("div", { class: "alert" }, problem, " · ", h("a", { href: "#/config" }, "去配置")) : null,
      h("dl", { class: "facts" }, facts[name].flatMap(([k, v]) => [h("dt", {}, k), h("dd", { class: "mono" }, v)])),
      h("div", { class: "stats" },
        stat(x.total, "近 7 天执行次数"),
        stat(x.success_rate === null ? "-" : `${Math.round(x.success_rate * 100)}%`, "执行成功率"),
        x.deliveries ? stat(Math.round(x.delivery_rate * 100) + "%", `主任务交付率（${x.passed}/${x.deliveries}）`) : null,
        stat(fmtDur(x.avg_duration_s), "平均耗时"),
        x.running ? stat(x.running, "运行中") : null));
  };

  const env = w.kiro;
  const envCard = h("div", { class: "card" },
    h("div", { class: "card-head" }, h("h3", {}, "工作环境"), h("a", { href: "#/config" }, "修改")),
    h("dl", { class: "facts" },
      h("dt", {}, "Kiro 运行目录"), h("dd", { class: "mono" }, env.workspace),
      h("dt", {}, "允许的工作目录"), h("dd", { class: "mono" }, w.allowed_roots.join("\n")),
      h("dt", {}, "只读参考目录"), h("dd", { class: "mono" }, env.read_only_roots.length ? env.read_only_roots.join("\n") : "无"),
      h("dt", {}, "Kiro 可写"), h("dd", {}, SCOPE_CN[env.write_scope] || env.write_scope)));

  const days = data.stats.per_day;
  const max = Math.max(1, ...days.map((d) => (d.kiro || 0) + d.dsh + (d.codex || 0) + d.workbuddy + (d.claude || 0)));
  const chart = h("div", { class: "card" },
    h("div", { class: "card-head" }, h("h3", {}, "每日任务数"),
      h("div", { class: "legend" }, ["kiro", "codex", "claude", "dsh", "workbuddy"].map((n) => h("span", {}, h("i", { class: `bg-${n}` }), n)))),
    h("div", { class: "bars" }, days.map((d) => {
      const total = (d.kiro || 0) + d.dsh + (d.codex || 0) + d.workbuddy + (d.claude || 0);
      return h("div", { class: "bar-col", title: `${d.date}  kiro ${d.kiro || 0} / codex ${d.codex || 0} / 百炼 ${d.claude || 0} / dsh ${d.dsh} / workbuddy ${d.workbuddy}` },
        h("div", { class: "bar-num" }, total || ""),
        h("div", { class: "bar-stack" },
          ["kiro", "codex", "claude", "dsh", "workbuddy"].map((n) => h("div", { class: `bg-${n}`, style: `height:${((d[n] || 0) / max) * 100}%` }))),
        h("div", { class: "bar-label" }, d.date.slice(5)));
    })));

  box.replaceChildren(
    h("div", { class: "grid grid-3" }, agentCard("kiro"), agentCard("codex"), agentCard("claude"), agentCard("dsh"), agentCard("workbuddy")),
    h("div", { class: "grid grid-2" }, chart, envCard),
    renderTemplateStats(data.stats));
}

// 任务中心。保留筛选和展开位置，便于从执行详情返回。
const centerFilters = {q:"", project:"", lead:"", days:"", tab:"active", offset:0};
const expandedMains = new Set();
const centerLabels = {active:"全部", running:"执行中", attention:"待我处理", validating:"验收中",
  reviewing:"审查中", completed:"已完成", abnormal:"异常", unverified:"未验收", archived:"已归档"};

function mainCard(row, expanded, reload) {
  const byUnit = new Map(), roles = {planner:"规划", lead:"主控", review:"审查", worker:"执行"};
  const link = (id, text) => h("a", {href:"#/tasks/" + encodeURIComponent(id)}, text);
  for (const a of row.attempts) {
    if (!byUnit.has(a.unit_id)) byUnit.set(a.unit_id, []);
    byUnit.get(a.unit_id).push(a);
  }
  const relation = {retry_of:"重试", parent_id:"主控", continue_of:"续跑", review_of:"审查对象", planner_id:"规划",
    review_id:"审查来源", supervisor_id:"规划来源", autofix_id:"返工来源", adopts:"接管"};
  const attempt = a => h("div", {class:"attempt-line" + (a.matched ? " match" : "")},
    badge(a.status), h("span", {}, roles[a.role] || a.role, " · ", actorName(a.worker)),
    link(a.task_id, a.task_id), h("span", {class:"muted small"}, fmtShort(a.created_at)),
    a.needs_human ? h("span", {class:"pill pill-warn"}, "曾标记人工处理") : null,
    h("div", {class:"muted small attempt-links"}, Object.entries(a.links).filter(([k]) => relation[k]).map(([k,v]) => relation[k] + " " + v).join(" · ") || "首次执行"));
  const unitCard = unit => {
    const items = byUnit.get(unit.unit_id) || [];
    const matched = items.some(a => a.matched);
    const waiting = unit.status === "succeeded" && !unit.done;
    const label = unit.needs_human ? "待主控处理" : unit.done ? "已完成" :
      waiting ? (unit.error ? "未合入" : unit.optional ? "执行成功 · 未验收" : "待确认") : STATUS_CN[unit.status] || unit.status;
    return h("section", {class:"unit-card" + (matched ? " match" : "")},
      h("div", {class:"card-head"}, workerTag(unit.worker),
        h("span", {class:"badge s-" + (unit.needs_human || waiting ? "timeout" : unit.status)}, label)),
      h("h3", {}, unit.optional ? "可选 · " : "", unit.title || unit.unit_id),
      unit.error ? h("p", {class:"warn"}, unit.error) : null,
      unit.branch ? h("div", {class:"muted small mono"}, unit.branch) : null,
      unit.depends_on?.length ? h("div", {class:"muted small"}, "依赖 ", unit.depends_on.join("、")) : null,
      h("div", {class:"row small"}, link(unit.task_id, unit.status === "running" ? "查看进度" : "结果与日志"),
        h("span", {class:"muted"}, fmtShort(items.at(-1)?.created_at))),
      h("details", {open:matched, "data-attempts":unit.unit_id}, h("summary", {}, unit.attempt_count + " 次执行"), ...items.map(attempt)));
  };
  const archive = h("button", {onclick:async () => {
    archive.disabled = true;
    try {
      await api("/api/main-tasks/" + encodeURIComponent(row.main_id) + "/archive",
        {method:"POST", body:{archived:!row.archived}});
      await reload();
    } catch (e) { toast(e.message, true); }
    finally { archive.disabled = false; }
  }}, row.archived ? "恢复显示" : "归档");
  const p = row.progress, controls = row.attempts.filter(a => !a.unit_id || row.direct);
  const note = row.delivery === "reviewed" ? "审查通过，未验证测试" :
    row.delivery === "passed" && row.state === "unverified" ? "未确认终审或集成" :
    row.delivery === "rejected" ? "审查驳回" : row.delivery === "fixing" ? "返工中" :
    row.direct ? "直接执行 · " + STATUS_CN[row.attempts.at(-1).status] :
    !row.lead_id ? "规划 · " + STATUS_CN[row.attempts.at(-1).status] : "";
  return h("details", {class:"card main-task", open:expanded, "data-main":row.main_id},
    h("summary", {}, h("div", {class:"main-line"},
      h("div", {class:"main-title"}, h("strong", {}, row.prompt || row.main_id),
        h("div", {class:"row muted small"}, h("span", {title:row.project}, shortPath(row.project)),
          row.lead_worker ? h("span", {}, actorName(row.lead_worker) + " 主控") : null,
          note ? h("span", {}, note) : null, h("time", {title:fmtTime(row.updated_at)}, fmtShort(row.updated_at)))),
      h("div", {class:"unit-progress small"}, p.required ?
        [h("span", {}, `必需任务 ${p.done}/${p.required} · ${p.percent}%`),
          h("progress", {max:p.required, value:p.done, "aria-label":"必需子任务完成进度"})] :
        h("span", {class:"muted"}, row.units.length ? "仅可选任务" : row.attempts.length + " 条执行")),
      h("div", {class:"main-state"}, h("span", {class:"pill state-" + row.state}, centerLabels[row.state]),
        p.running ? h("small", {}, p.running + " 项执行中") : null,
        p.blocked ? h("small", {class:"warn"}, p.blocked + " 项阻塞") : null))),
    h("div", {class:"main-content"},
      h("div", {class:"row"}, h("a", {href:"#/main/" + encodeURIComponent(row.main_id)}, "查看主任务"),
        row.needs_attention ? h("a", {href:"#/main/" + encodeURIComponent(row.main_id) + "/decisions"}, "查看待决定事项") : null,
        link(row.current_id, "当前执行"),
        row.review_id ? link(row.review_id, "查看审查") : null,
        h("span", {class:"muted small mono"}, row.main_id), h("span", {class:"spacer"}), archive),
      row.error ? h("p", {class:"warn"}, row.error) : null,
      row.units.length ? h("div", {class:"unit-grid"}, row.units.map(unitCard)) : null,
      h("details", {class:"control-attempts", "data-attempts":"control-" + row.main_id, open:controls.some(a=>a.matched)},
        h("summary", {}, row.direct ? "直接执行记录" : "规划、主控与审查", " · ", controls.length),
        ...controls.map(attempt))));
}

function viewMainTasks() {
  const f = centerFilters, limit = 20;
  if (history.state?.taskCenter) Object.assign(f, history.state.taskCenter.filters);
  const select = (label, options) => h("select", {"aria-label":label},
    Object.entries(options).map(([value, text]) => h("option", {value}, text)));
  const q = h("input", {type:"search", value:f.q, placeholder:"搜索需求、子任务或执行 ID", "aria-label":"搜索任务"});
  const project = select("项目", {"":"全部项目"});
  const lead = select("主控", {"":"全部主控", kiro:"Kiro", codex:"Codex", claude:"百炼"});
  const days = select("更新时间", {"":"全部时间", 1:"近 24 小时", 7:"近 7 天", 30:"近 30 天"});
  lead.value = f.lead;
  days.value = f.days;
  const tabs = h("div", {class:"center-tabs"}), body = h("div"), pager = h("div", {class:"row"});
  const info = h("div", {class:"muted small center-count", "aria-live":"polite"}, "正在汇总任务…");
  let serial = 0, timer, previous = "";
  let restore = history.state?.taskCenter;
  body.addEventListener("click", e => {
    if (!e.target.closest('a[href^="#/"]')) return;
    const opened = [...body.querySelectorAll("details[open]")].map(el => el.dataset.attempts || el.dataset.main);
    history.replaceState({taskCenter: {opened, scrollY: window.scrollY, filters: {...f}}}, "");
  });
  function toggle(e) {
    if (!e.target.dataset.main || !e.target.isConnected || f.q.trim() || f.tab === "attention") return;
    if (e.target.open) expandedMains.add(e.target.dataset.main);
    else expandedMains.delete(e.target.dataset.main);
  }
  body.addEventListener("toggle", toggle, true);
  async function load(start = f.offset, auto = false) {
    const request = ++serial;
    const scope = f.tab === "archived" ? "archived" : "active";
    const state = ["active","archived"].includes(f.tab) ? "" : f.tab;
    const params = new URLSearchParams({q:f.q, project:f.project, lead:f.lead, scope, state, offset:start, limit});
    if (f.days) params.set("since", Math.floor(Date.now()/1000) - Number(f.days)*86400);
    try {
      const data = await api("/api/main-tasks?" + params);
      if (request !== serial || !body.isConnected) return;
      if (start && start >= data.total) return load(Math.max(0, start - limit));
      f.offset = start;
      const snapshot = JSON.stringify(data);
      if (auto && snapshot === previous) return;
      previous = snapshot;
      project.replaceChildren(h("option", {value:""}, "全部项目"), ...data.projects.map(path =>
        h("option", {value:path}, path + "（" + (data.project_counts[path] || 0) + "）")));
      project.value = f.project;
      tabs.replaceChildren(...Object.entries(centerLabels).map(([id, title]) =>
        h("button", {"aria-pressed":id === f.tab ? "true" : "false", onclick:()=>{ f.tab=id; load(0); }},
          h("span", {}, title), h("b", {}, data.facets[id]))));
      info.textContent = `当前 ${data.total} 个主任务 · 全库 ${data.counts.records} 条执行 · 执行中与待我处理可重叠`;
      const exceptions = data.exceptions.length ? [h("details", {class:"card main-task"},
        h("summary", {class:"warn"}, "全局关联待核对 · " + data.exceptions.length),
        ...data.exceptions.map(e => h("p", {}, h("a", {href:"#/tasks/" + encodeURIComponent(e.task_id)}, e.task_id), " · ", e.reason)))] : [];
      const opened = new Set(Array.from(body.querySelectorAll("details[data-attempts][open]"), el=>el.dataset.attempts));
      body.replaceChildren(...exceptions, ...data.tasks.map(row => mainCard(row,
        expandedMains.has(row.main_id) || !!f.q.trim() || f.tab === "attention", load)));
      for (const el of body.querySelectorAll("details[data-attempts]")) {
        if (opened.has(el.dataset.attempts)) el.open = true;
      }
      if (!data.total) body.append(h("p", {class:"card muted"}, "当前筛选下没有主任务"));
      if (restore) {
        for (const el of body.querySelectorAll("details[data-attempts], details[data-main]"))
          el.open = restore.opened.includes(el.dataset.attempts || el.dataset.main);
        window.scrollTo(0, restore.scrollY);
        restore = null;
      }
      pager.replaceChildren(h("button", {disabled:!start, onclick:()=>load(start-limit)}, "上一页"),
        h("span", {}, `第 ${Math.floor(start/limit)+1} 页 · 共 ${data.total} 个主任务`),
        h("button", {disabled:start+limit >= data.total, onclick:()=>load(start+limit)}, "下一页"));
    } catch(e) {
      if (request === serial) { previous=""; info.textContent = "加载失败，点击刷新重试。"; toast(e.message,true); }
    }
  }
  for (const [key, el] of Object.entries({project,lead,days})) el.addEventListener("change", () => {
    f[key] = el.value; load(0);
  });
  q.addEventListener("input", () => { clearTimeout(timer); timer=setTimeout(()=>{ if(q.isConnected){f.q=q.value; load(0);} },250); });
  app.append(h("div", {class:"center-page"},
    pageHead("任务中心", null, h("a", {class:"btn", href:"#/executions"}, "原始执行列表"),
      h("button", {onclick:()=>load()}, "刷新"), h("a", {class:"btn primary", href:"#/new"}, "派发任务")),
    tabs, h("div", {class:"center-tools"}, q, project, lead, days), info, body, pager));
  load();
  every(8000, () => { if (!document.hidden && !body.querySelector("button:disabled")) load(f.offset, true); });
}

// ---------- 任务列表 ----------
function viewTasks() {
  const worker = h("select", {}, h("option", { value: "" }, "全部 worker"), h("option", { value: "kiro" }, "kiro"), h("option", { value: "codex" }, "Codex"), h("option", { value: "dsh" }, "dsh"), h("option", { value: "workbuddy" }, "workbuddy"), h("option", { value: "claude" }, "claude-bailian"));
  const status = h("select", {}, h("option", { value: "" }, "全部状态"),
    Object.entries({...STATUS_CN, succeeded: "执行成功（非主控）", ...DELIVERY_CN}).map(([k, v]) => h("option", { value: k }, v)));
  const q = h("input", { class: "search", placeholder: "搜索任务内容、任务 ID 或会话 ID", type: "search" });
  const tbody = h("tbody");
  const load = async () => {
    const params = new URLSearchParams({ worker: worker.value, status: status.value, q: q.value, limit: "200" });
    try {
      const { tasks } = await api("/api/tasks?" + params);
      tbody.replaceChildren(...(tasks.length ? tasks.map((t) =>
        h("tr", { class: t.parent_id ? "clickable child" : "clickable", title: t.parent_id ? `由主控任务 ${t.parent_id} 派发` : null,
            onclick: () => (location.hash = `#/tasks/${encodeURIComponent(t.task_id)}`) },
          h("td", {}, deliveryBadge(t)),
          h("td", {}, workerTag(t.worker), t.role === "lead" ? " 主控" : t.role === "review" ? " 审查" : t.role === "planner" ? " 规划" : ""),
          h("td", {}, t.parent_id ? "↳ " : "", t.needs_human ? h("span", { class: "pill pill-warn", style: "margin-right:6px" }, "待你决定") : null, t.prompt),
          h("td", {}, idCell(t.task_id, t.task_id.replace(/^\d{8}-/, ""))),
          h("td", {}, t.session_id ? idCell(t.session_id, t.session_id.slice(0, 8)) : h("span", { class: "muted" }, "-")),
          h("td", { class: "mono muted small", title: t.cwd }, shortPath(t.cwd)),
          h("td", { class: "muted nowrap" }, SOURCE_CN(t)),
          h("td", { class: "muted nowrap", title: fmtTime(t.created_at) }, fmtShort(t.created_at)),
          h("td", { class: "nowrap" }, fmtDur(t.duration_s)))) : [h("tr", {}, h("td", { colspan: 9, class: "muted" }, "没有任务"))]));
    } catch (e) { toast(e.message, true); }
  };
  [worker, status].forEach((el) => el.addEventListener("change", load));
  let debounce;
  q.addEventListener("input", () => { clearTimeout(debounce); debounce = setTimeout(load, 300); });
  app.append(
    pageHead("原始执行列表", null, h("a", { class: "btn", href: "#/tasks" }, "任务中心"), h("a", { class: "btn primary", href: "#/new" }, "派发任务")),
    h("div", { class: "toolbar" }, q, worker, status),
    h("div", { class: "card flush" }, h("table", {}, h("thead", {}, h("tr", {}, ["状态", "worker", "任务", "任务 ID", "会话 ID", "目录", "来源", "创建时间", "耗时"].map((x) => h("th", { class: "nowrap" }, x)))), tbody)));
  load();
  every(3000, load);
}

// ---------- 任务详情 ----------
// 主控链的持久化计划（Hub 维护，存在任务目录里，不写进项目）
function renderPlan(card, t) {
  const plan = t.plan;
  card.hidden = t.role !== "lead" || !plan;
  if (card.hidden) return;
  if (plan.error) { card.replaceChildren(h("h3", {}, "执行计划"), h("p", { class: "warn" }, plan.error)); return; }
  const p = plan.progress || {};
  const done = p.required ? `必需子任务 ${p.required_done}/${p.required}（${p.percent}%）` : "暂无必需子任务";
  card.replaceChildren(
    h("h3", {}, `执行计划（r${plan.revision}）`),
    h("p", { class: "muted section-desc" }, `${done} · 运行中 ${(p.running || []).length} · 阻断 ${(p.blocking || []).length} · 下一步：${plan.handover?.next_step || "-"}`),
    ...(plan.recovered || []).map((r) => h("p", { class: "warn" }, "计划文件曾损坏，已从任务记录重建" + (r.backup ? `，原文件备份为 ${r.backup}` : ""))),
    ...(plan.pending_refresh ? [planRefresh(card, t, plan)] : []),
    h("pre", {}, plan.markdown || ""));
}

// 详情查询只读：计划损坏或有未保存的更新时，由用户显式刷新
function planRefresh(card, t, plan) {
  const btn = h("button", { class: "btn" }, plan.damaged ? "修复计划文件" : "保存最新计划");
  btn.onclick = async () => {
    btn.disabled = true;
    try {
      t.plan = await api(`/api/tasks/${t.task_id}/plan/refresh`, { method: "POST" });
      toast("计划已刷新");
      renderPlan(card, t);
    } catch (e) { toast(e.message, true); btn.disabled = false; }
  };
  const note = plan.damaged ? `计划文件 ${plan.damaged.join("、")} 损坏或未同步，当前内容按任务记录生成。` : "计划有尚未保存的更新，当前内容按任务记录实时生成。";
  return h("p", { class: plan.damaged ? "warn" : "muted" }, note, " ", btn);
}

// 自动巡检（Hub 在主控 Runner 里定时做本地检查，只记录和提醒，不杀进程、不派发）
const PATROL_LEVEL = { anomaly: "warn", milestone: "", recovered: "muted", info: "muted" };
function renderPatrol(card, t) {
  const p = t.patrol;
  card.hidden = t.role !== "lead" || !p;
  if (card.hidden) return;
  if (p.error) { card.replaceChildren(h("h3", {}, "自动巡检"), h("p", { class: "warn" }, p.error)); return; }
  const c = p.config || {};
  const when = (ts) => (ts ? new Date(ts * 1000).toLocaleString() : "-");
  const state = p.stopped_at ? `已停止（${p.stop_reason || "-"}，${when(p.stopped_at)}）` : `下次检查 ${when(p.next_due)}`;
  const last = p.last_check || {};
  card.replaceChildren(
    h("h3", {}, `自动巡检（${p.ticks} 次）`),
    h("p", { class: "muted section-desc" },
      `每 ${c.interval_s}s 检查一次 · 日志 ${c.stall_s}s 无进展算停滞 · 失败 ${c.fail_threshold} 次算反复失败 · 冷却 ${c.cooldown_s}s · ${c.notify ? "异常和里程碑提醒主控" : "不提醒主控"} · ${state}`),
    ...(p.recovered || []).map((r) => h("p", { class: "warn" }, "巡检记录曾损坏，已重新开始" + (r.backup ? `，原文件备份为 ${r.backup}` : ""))),
    (p.open || []).length
      ? h("ul", { class: "human-list" }, p.open.map((o) => h("li", { class: "warn" }, `[未恢复] ${o.message}（自 ${when(o.since)}，提醒 ${o.count} 次）`)))
      : h("p", { class: "muted" }, "当前没有未恢复的异常"),
    last.tasks ? h("table", {},
      h("thead", {}, h("tr", {}, ["任务", "角色", "状态", "日志字节", "无进展（秒）"].map((x) => h("th", { class: "nowrap" }, x)))),
      h("tbody", {}, last.tasks.map((x) => h("tr", {}, h("td", { class: "mono small" }, x.task_id), h("td", {}, x.role === "lead" ? "主控" : "子任务"),
        h("td", {}, x.status), h("td", {}, String(x.log_bytes)), h("td", {}, String(x.quiet_s)))))) : h("p", { class: "muted" }, "暂无巡检快照"),
    h("h4", {}, "巡检记录"),
    (p.events || []).length
      ? h("ul", { class: "human-list" }, p.events.map((e) => h("li", { class: PATROL_LEVEL[e.level] || "" },
          `${when(e.at)} ${e.message}` + (e.notify ? " · 已提醒主控" : e.suppressed ? " · 冷却中未提醒" : ""),
          Object.keys(e.evidence || {}).length ? h("div", { class: "mono small muted" }, JSON.stringify(e.evidence)) : null)))
      : h("p", { class: "muted" }, "暂无"));
}

function viewTask(taskId) {
  const head = h("div"), body = h("div");
  const out = h("pre", {}, ""), err = h("pre", {}, "");
  const resultCard = h("div", { class: "card", hidden: true });
  const childCard = h("div", { class: "card", hidden: true });
  const planCard = h("div", { class: "card", hidden: true });
  const patrolCard = h("div", { class: "card", hidden: true });
  const reviewCard = h("div", { class: "card", hidden: true });
  const humanCard = h("div", { class: "card attention", hidden: true });
  const repoCard = h("div", { class: "card danger-card", hidden: true });
  // 继续任务：在原 Kiro 会话上追加要求，Kiro 保留之前读过的代码和做过的事
  const contText = h("textarea", { rows: 4, placeholder: "可选：补充要求。留空则让 Kiro 接着完成上一轮没做完的工作。" });
  const contAcc = h("textarea", { rows: 4, class: "mono", placeholder: "每行一条验收项；不改则沿用当前清单" });
  const contReason = h("input", { class: "full", placeholder: "修改清单的原因（修改时必填）" });
  const contAccBox = h("div", { class: "field", hidden: true },
    h("div", { class: "field-head" }, h("label", {}, "验收清单（可选，逐行）")), contAcc,
    h("div", { class: "field-head" }, h("label", {}, "修改原因")), contReason,
    h("div", { class: "hint" }, "未修改清单时不会提交清单和原因。"));
  let contOriginal = [];
  const contSubmit = h("button", { class: "primary", onclick: async () => {
    contSubmit.disabled = true;
    try {
      const body = contAccBox.hidden ? { prompt: contText.value } : continueBody(contText.value, contOriginal, contAcc.value, contReason.value);
      const r = await api(`/api/tasks/${encodeURIComponent(taskId)}/continue`, { method: "POST", body });
      toast("已继续：" + r.task_id);
      location.hash = `#/tasks/${encodeURIComponent(r.task_id)}`;
    } catch (e) { toast(e.message, true); contSubmit.disabled = false; }
  } }, "在原会话上继续");
  const contBox = h("div", { class: "card", hidden: true },
    h("h3", {}, "继续这个任务"),
    h("p", { class: "muted section-desc" }, "将使用原工作目录和会话继续执行。"),
    contText, contAccBox, h("div", { class: "form-foot" }, h("span", { class: "spacer" }), contSubmit));
  let offsets = { stdout: 0, stderr: 0 }, lastStatus = null;
  app.append(h("p", { class: "back" }, h("a", { href: "#/tasks" }, "← 任务列表")), head, body);

  const renderHead = (t) => {
    if (t.role === "lead" && contAccBox.hidden) {  // 只在首次渲染时填入，避免覆盖用户输入
      contOriginal = acceptanceTexts(t.acceptance);
      contAcc.value = contOriginal.join("\n");
      contAccBox.hidden = false;
    }
    const cancelBtn = t.status === "running"
      ? h("button", { class: "danger", onclick: async (ev) => {
          if (!confirm("确定取消这个任务？worker 进程会被终止。")) return;
          ev.target.disabled = true;
          try { await api(`/api/tasks/${encodeURIComponent(taskId)}/cancel`, { method: "POST" }); toast("已取消"); loadDetail(); }
          catch (e) { toast(e.message, true); ev.target.disabled = false; }
        } }, "取消任务") : null;
    const contBtn = t.can_continue && !t.superseded_by
      ? h("button", { class: t.resumable ? "primary" : "", onclick: () => { contBox.hidden = !contBox.hidden; if (!contBox.hidden) contText.focus(); } }, "继续这个任务") : null;
    const rerunBtn = t.review_of
      ? (t.review_of ? h("a", { class: "btn", href: `#/tasks/${encodeURIComponent(t.review_of)}` }, "打开被审查的主控任务") : null)
      : t.status !== "running"
      ? h("button", { onclick: () => { sessionStorage.setItem("agentHubDraft", JSON.stringify(t.role === "planner" && t.stage ? { worker: t.stage.worker, planner: t.worker, reviewer: t.stage.reviewer, preferred_worker: t.stage.preferred_worker, economy: t.stage.economy, saver: t.stage.saver, prompt: t.prompt, cwd: t.cwd, timeout_retries: t.stage.timeout_retries, timeout_s: t.stage.timeout_s } : { worker: t.role === "worker" && t.parent_id ? (t.worker === "kiro" ? "kiro-worker" : t.worker) : t.requested || t.worker, planner: t.planner || "none", reviewer: t.reviewer, preferred_worker:t.preferred_worker, economy: t.economy, saver: t.role === "lead" && t.saver, prompt: t.prompt, cwd: t.project || t.cwd, timeout_retries: t.timeout_retries, timeout_s: t.timeout_s })); location.hash = "#/new"; } }, "以此为模板重新派发") : null;
    head.replaceChildren(
      h("div", { class: "page-head" },
        h("div", {}, h("div", { class: "row" }, workerTag(t.worker), deliveryBadge(t)),
          h("h2", { class: "task-title" }, (t.prompt || "").split("\n")[0].slice(0, 80) || taskId),
          h("p", { class: "muted mono small" }, taskId)),
        h("div", { class: "row" }, contBtn, rerunBtn, cancelBtn)),
      contBox,
      h("div", { class: "card" }, kv(
        "worker", workerTag(t.worker),
        "模型", h("span", { class: "mono" }, t.model || "默认"),
        ...((t.kiro_session_id || t.session_id) ? ["会话 ID", idCell(t.kiro_session_id || t.session_id, t.kiro_session_id || t.session_id)] : []),
        "来源", SOURCE_CN(t),
        ...(t.role ? ["角色", {lead: t.planner_id ? "监工" : "主控", worker:"执行", review:"独立审查", planner:"规划者（只读）"}[t.role]] : []),
        ...(t.planner_id ? ["规划任务", h("a", { href: `#/tasks/${encodeURIComponent(t.planner_id)}`, class: "mono" }, `${t.planner_id}（${actorName(t.planner)}）`)] : []),
        ...(t.role === "planner" && t.stage ? ["监工", actorName(t.stage.worker.replace(/-lead$/, "")), "指定执行者", actorName(t.stage.preferred_worker), "裁判", actorName(t.stage.reviewer)] : []),
        ...(t.supervisor_id ? ["已启动监工", h("a", { href: `#/tasks/${encodeURIComponent(t.supervisor_id)}`, class: "mono" }, t.supervisor_id)] : []),
        ...(t.supervisor_skipped ? ["未启动监工", h("span", { class: "warn" }, t.supervisor_skipped)] : []),
        ...(t.route_reason ? ["路由", t.route_reason] : []),
        ...(t.role === "lead" ? ["指定执行者", actorName(t.preferred_worker), "裁判", actorName(t.review_worker || t.reviewer)] : []),
        ...(t.review_pair ? ["审查模型家族", t.review_pair] : []),
        ...(t.saver ? ["策略", "极致省额（已锁定 Kiro 主控、百炼终审）"] : []),
        ...(t.budget ? ["派发次数", t.budget.dispatched + (t.economy ? " / 2（节省模式）" : "（标准模式）"),
          "任务链用量", t.budget.metered ? `已上报 ${t.budget.metered} 项 · 输入 ${t.budget.input} / 输出 ${t.budget.output} / 缓存读取 ${t.budget.cached}` : "暂无上报",
          "已上报费用", t.budget.priced ? `$${t.budget.usd.toFixed(4)}（仅含 ${t.budget.priced} 项）` : "暂无报价"] : []),
        ...(t.parent_id ? ["主控任务", h("a", { href: `#/tasks/${encodeURIComponent(t.parent_id)}`, class: "mono" }, t.parent_id)] : []),
        t.worker === "kiro" ? "目标项目" : "工作目录", h("span", { class: "mono" }, t.cwd),
        ...(t.worker === "kiro" ? ["Kiro 运行目录", h("span", { class: "mono" }, t.run_dir)] : []),
        "创建时间", fmtTime(t.created_at),
        "耗时", t.status === "running" ? `${fmtDur(t.elapsed_s)}（进行中）` : fmtDur(t.duration_s),
        "单轮超时", `${t.timeout_s}s`, "超时恢复", t.timeout_retries ? `最多 ${t.timeout_retries} 次` : "关闭",
        ...(t.validation ? ["测试", t.validation, "测试日志", h("pre", {}, t.validation_tail || "无输出")] : []),
        ...(t.worker === "codex" && t.usage ? ["Token", "输入 " + (t.usage.input_tokens ?? "-") + " / 输出 " + (t.usage.output_tokens ?? "-") + " / 缓存 " + (t.usage.cached_input_tokens ?? "-")] : []),
        "退出码", t.exit_code ?? "-",
        ...(t.total_cost_usd !== undefined ? ["费用", `$${t.total_cost_usd}`] : []),
        ...(t.num_turns !== undefined ? ["轮数", t.num_turns] : []),
        ...(t.missing_task ? ["缺失任务记录", t.missing_task] : []),
        ...(t.pending_children?.length ? ["未确认停止", t.pending_children.join(", ")] : []),
        ...(t.error ? ["错误", h("span", { class: "bad" }, t.error)] : []),
        ...(t.continue_of ? ["继续自", h("a", { href: `#/tasks/${encodeURIComponent(t.continue_of)}`, class: "mono" }, t.continue_of)] : []),
        ...(t.continued_by?.length ? ["已继续为", h("span", {}, t.continued_by.map((id) => h("a", { href: `#/tasks/${encodeURIComponent(id)}`, class: "mono", style: "margin-right:8px" }, id)))] : []),
        ...(t.resumes?.length ? ["自动续跑", h("span", { class: "warn" }, `已自动恢复 ${t.resumes.length} 次（${t.resumes.map((r) => r.reason).join("；")}）`)] : []),
        ...(t.resumable ? ["子任务", h("span", { class: "warn" }, "因网络中断退出，子任务没有取消；点“继续这个任务”让 Kiro 接着处理")] : []),
        ...(t.adopts ? ["接管子任务自", h("a", { href: `#/tasks/${encodeURIComponent(t.adopts)}`, class: "mono" }, t.adopts)] : []),
        ...(t.handed_over_to ? ["子任务已移交", h("a", { href: `#/tasks/${encodeURIComponent(t.handed_over_to)}`, class: "mono" }, t.handed_over_to)] : []),
        ...(t.fix_round ? ["自动修复", `第 ${t.fix_round} 轮（按独立审查意见）`] : []),
        ...(t.autofix_id ? ["已自动交回修复", h("a", { href: `#/tasks/${encodeURIComponent(t.autofix_id)}`, class: "mono" }, `${t.autofix_id}（第 ${t.autofix_round} 轮）`)] : []),
        ...(t.autofix_skipped ? ["未自动修复", h("span", { class: "warn" }, t.autofix_skipped)] : []),
        ...(t.review_of ? ["审查的任务", h("a", { href: `#/tasks/${encodeURIComponent(t.review_of)}`, class: "mono" }, t.review_of)] : []),
        ...(t.models?.length ? ["实际模型", h("span", { class: "mono" }, t.models.join(", "))] : []),
        ...(t.cancelled_children?.length ? ["级联取消", h("span", { class: "warn mono" }, t.cancelled_children.join(", "))] : []),
        ...(t.log_dir ? ["日志目录", h("span", { class: "mono" }, t.log_dir)] : []),
        "命令", h("span", { class: "mono" }, !["codex", "workbuddy", "claude"].includes(t.worker)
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
          repoCard,
          humanCard,
          planCard,
          patrolCard,
          resultCard,
          reviewCard,
          childCard,
          h("div", { class: "card" }, h("h3", {}, t.worker === "kiro" ? "Kiro 执行过程（实时）" : "stdout（实时）"), out),
          h("div", { class: "card" }, h("h3", {}, "stderr"), err));
      }
      resultCard.hidden = t.output === undefined;
      if (t.output !== undefined) {
        resultCard.replaceChildren(...[h("h3", {}, t.worker === "kiro" ? "Kiro 汇报" : "最终输出"),
          t.worker === "kiro" && t.report_found === false
            ? h("p", { class: "warn" }, "没有找到“## 结论”开头的汇报，下面是 Kiro 的完整输出。") : null,
          h("pre", {}, t.output || "(空)")].filter(Boolean));
      }
      renderReview(reviewCard, t);
      const rc = t.repo_changes;
      repoCard.hidden = !(rc && rc.warnings && rc.warnings.length);
      if (!repoCard.hidden) {
        repoCard.replaceChildren(
          h("h3", {}, "仓库状态有变化"),
          h("p", { class: "muted section-desc" }, `和派发前的恢复点对比发现以下变化。恢复点保存在目标仓库的 ${t.snapshot?.ref || "refs/agent-hub/snapshots/…"}，下面的恢复命令需要你确认后手动执行。`),
          h("ul", { class: "human-list" }, rc.warnings.map((w) => h("li", {}, w))),
          rc.restore.length ? h("pre", {}, rc.restore.join("\n")) : null);
      }
      humanCard.hidden = !(t.human_items || []).length;
      if (!humanCard.hidden) {
        humanCard.replaceChildren(
          h("h3", {}, `需要你决定（${t.human_items.length}）`),
          h("p", { class: "muted section-desc" }, "这些事项 agent 没有处理，其余不需要判断的部分已经继续完成。决定后点“继续这个任务”，把你的决定写进补充要求。"),
          h("ol", { class: "human-list" }, t.human_items.map((x) => h("li", { class: "pre-line" }, h("span", { class: "muted small" }, `[${x.source}] `), x.text))));
      }
      renderPlan(planCard, t);
      renderPatrol(patrolCard, t);
      childCard.hidden = t.role !== "lead";
      if (t.role === "lead") {
        const kids = t.children || [];
        childCard.replaceChildren(h("h3", {}, `派发的子任务（${kids.length}）`),
          kids.length ? h("table", {},
            h("thead", {}, h("tr", {}, ["状态", "worker", "模型", "任务", "耗时"].map((x) => h("th", { class: "nowrap" }, x)))),
            h("tbody", {}, kids.map((c) => h("tr", { class: "clickable", onclick: () => (location.hash = `#/tasks/${encodeURIComponent(c.task_id)}`) },
              h("td", {}, badge(c.status)), h("td", {}, workerTag(c.worker)), h("td", { class: "mono small nowrap" }, c.model || "默认"),
              h("td", {}, (c.optional ? "[可选] " : "") + (c.retry_of ? "[重试 " + c.retry_of + "] " : "") + c.prompt), h("td", { class: "nowrap" }, fmtDur(c.duration_s))))))
            : h("p", { class: "muted" }, t.status === "running" ? "暂无。Kiro 派发子任务后会显示在这里。" : "主控没有派发子任务。"));
      }
      lastStatus = ["reviewing", "fixing", "validating"].includes(t.delivery) ? "running" : t.status;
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
        if (r.offset === offsets[stream]) return false;
        offsets[stream] = r.offset;
        if (r.offset >= r.size) return false;
      }
      return true;
    } catch (_) { /* 详情加载失败时已经提示过 */ }
  };

  let polling = false, backlog = true;
  const tick = async () => {
    if (polling) return;
    polling = true;
    try {
      if (lastStatus === "running" || lastStatus === null) await loadDetail();
      const remaining = await Promise.all([pollLog("stdout", out), pollLog("stderr", err)]);
      backlog = remaining.some(Boolean);
    } finally { polling = false; }
  };
  tick();
  every(1500, () => { if (lastStatus === "running" || backlog) tick(); });
}

// 审查结果：Kiro 任务显示审查状态和问题列表；审查任务本身显示结论
function renderReview(card, t) {
  if (t.role !== "lead" && !t.review_of) { card.hidden = true; return; }
  const v = t.review_of ? t.verdict : t.review?.verdict;
  const reviewTask = t.review_of ? null : t.review;
  const history = (t.review_history || []).filter(Boolean);
  const skipped = t.latest_review_skipped || t.review_skipped;
  if (t.superseded_by) {
    card.hidden = false;
    card.replaceChildren(h("h3", {}, "本轮已被后续执行替代"),
      h("div", {class:"row"}, deliveryBadge({delivery:t.main_delivery}),
        h("a", {href:"#/tasks/" + encodeURIComponent(t.superseded_by)}, "查看当前主控和审查")),
      ...[...history, reviewTask].filter(Boolean).map(r => h("p", {},
        h("a", {href:"#/tasks/" + encodeURIComponent(r.task_id)}, "历史审查 · " + r.task_id))));
    return;
  }
  const current = t.latest_lead_id || t.task_id;
  if (t.role === "lead" && !reviewTask && !skipped && !history.length && !t.missing_task) {
    card.hidden = true;
    return;
  }
  card.hidden = false;
  const link = (id, text) => h("a", {href: "#/tasks/" + encodeURIComponent(id)}, text);
  const head = h("div", { class: "card-head" }, h("h3", {}, "独立审查"),
    reviewTask ? link(reviewTask.task_id, "查看审查任务") : null);
  const previous = history.length ? h("details", {},
    h("summary", {}, `历史审查（${history.length}）`),
    ...history.map(r => h("p", {}, link(r.task_id, r.task_id), " · ",
      VERDICT_CN[r.verdict?.verdict] || STATUS_CN[r.status] || "无有效结论"))) : null;
  const top = [head, current !== t.task_id ? link(current, "查看最新修复执行") : null, previous].filter(Boolean);
  if (!v || reviewTask && reviewTask.status !== "succeeded") {
    const st = reviewTask?.status || t.status;
    const reason = t.missing_task ? "记录缺失，无法确认最新审查结果。"
      : skipped ? (history.length ? "返工后未复审：" : "未审查：") + skipped
      : t.delivery === "fixing" ? "自动修复中，等待复审。"
      : t.delivery === "validating" ? "正在验证修复结果。"
      : st === "running" ? "审查中…"
      : "当前执行没有有效审查结论，请查看执行记录。";
    card.replaceChildren(...top, h("p", { class: "muted" }, reason));
    return;
  }
  const sev = { high: "pill-bad", medium: "pill-warn", low: "" };
  const fixBtn = t.role === "lead" && t.delivery === "rejected" && v.verdict === "fail" ? h("button", { class: "primary", onclick: () => {
    const issues = v.issues.map((i, n) => `${n + 1}. [${i.severity}] ${i.file || ""}${i.line ? ":" + i.line : ""} ${i.problem}\n   证据：${i.evidence || ""}`).join("\n");
    sessionStorage.setItem("agentHubDraft", JSON.stringify({ worker: t.worker === "kiro" ? "kiro" : t.worker + "-lead", reviewer:t.reviewer, preferred_worker:t.preferred_worker, economy:t.economy, saver:t.saver, cwd: t.cwd, timeout_retries: t.timeout_retries, timeout_s: t.timeout_s,
      prompt: `${t.prompt}\n\n---\n上一轮（任务 ${current}）完成后，独立审查发现以下问题。先逐条复现确认是否真实存在，再修复真实的问题，不属实的说明理由：\n${issues}` }));
    location.hash = "#/new";
  } }, "按审查意见继续修改") : null;
  card.replaceChildren(...[...top,
    h("div", { class: "row" }, h("span", { class: `pill ${v.verdict === "pass" ? "pill-ok" : "pill-bad"}` }, VERDICT_CN[v.verdict] || v.verdict),
      reviewTask?.models?.length ? h("span", { class: "muted small mono" }, reviewTask.models.join(", ")) : null),
    v.summary ? h("p", {}, v.summary) : null,
    v.issues.length ? h("table", { class: "plain" }, h("tbody", {}, v.issues.map((i) => h("tr", {},
      h("td", {}, h("span", { class: `pill ${sev[i.severity] || ""}` }, i.severity || "-")),
      h("td", {}, h("div", {}, i.problem), h("div", { class: "muted mono small" }, [i.file, i.line].filter(Boolean).join(":")),
        i.evidence ? h("pre", { class: "evidence" }, i.evidence) : null))))) : h("p", { class: "muted" }, "没有发现问题。"),
    fixBtn ? h("div", { class: "form-foot" }, h("span", { class: "muted small" }, "审查员也可能误报，Kiro 会先复现再修改"), h("span", { class: "spacer" }), fixBtn) : null,
  ].filter(Boolean));
}

// ---------- 派发 ----------
async function viewNew() {
  const root = h("div");
  app.append(root);
  let draft = {};
  try { draft = JSON.parse(sessionStorage.getItem("agentHubDraft") || "{}"); } catch (_) { /* ignore */ }
  sessionStorage.removeItem("agentHubDraft");
  let roots = [], defTimeout = 1800, maxTimeout = 7200, scope = "target", readOnly = [];
  try {
    const cfg = await api("/api/config");
    roots = cfg.fields.allowed_roots.value;
    scope = cfg.fields.kiro_write_scope.value;
    readOnly = cfg.fields.read_only_roots.value || [];
    defTimeout = cfg.fields.default_timeout_s.value;
    maxTimeout = cfg.fields.max_timeout_s.value;
  } catch (e) { toast(e.message, true); }

  const roles = (options) => h("select", {class:"full"}, options.map(([value,label]) => h("option", {value}, label)));
  const worker = roles([["auto","自动 · 优先 Kiro"],["random","随机选择主控"],["kiro","Kiro"],
    ["codex-lead","Codex"],["claude-lead","百炼"],["direct","无主控 · 直接执行"]]);
  const preferred = roles([["auto","自动 · 编码优先 Kiro"],["random","随机选择执行者"],
    ["kiro","Kiro · 订阅"],["codex","Codex"],["claude","百炼"],["dsh","DSH"],["workbuddy","WorkBuddy"]]);
  const directDraft = ["dsh","codex","claude","workbuddy","kiro-worker","auto-worker","random-worker"].includes(draft.worker);
  worker.value = directDraft ? "direct" : draft.worker || "auto";
  preferred.value = directDraft ? draft.worker.replace(/-worker$/, "") : draft.preferred_worker || "auto";
  const isLead = () => worker.value !== "direct";
  const target = () => isLead() ? worker.value : ["auto","random","kiro"].includes(preferred.value)
    ? preferred.value + "-worker" : preferred.value;
  const roleHint = h("div", {class:"hint"});
  const selectors = h("div", {class:"field"},
    h("div", {class:"cols"}, h("label", {}, "主控", worker), h("label", {}, "执行者", preferred)), roleHint);
  const reviewer = h("select", {}, h("option", {value:"auto"}, "自动选择不同模型家族"),
    h("option", {value:"claude"}, "claude-bailian（只读）"),
    h("option", {value:"codex"}, "Codex（只读）"));
  reviewer.value = draft.reviewer || "auto";
  const economy = h("input", {type:"checkbox"});
  economy.checked = !!draft.economy;
  // 极致省额模式：锁定 Kiro 主控执行、百炼终审
  const saver = h("input", {type:"checkbox"});
  saver.checked = !!draft.saver;
  const syncSaver = () => {
    recommend.disabled = saver.checked;
    if (saver.checked) {
      worker.value = "kiro";
      preferred.value = "kiro";
      reviewer.value = "claude";
      planner.value = "none";
      economy.checked = false;
      worker.disabled = true;
      preferred.disabled = true;
      reviewer.disabled = true;
      planner.disabled = true;
      economy.disabled = true;
    } else {
      worker.disabled = false;
      preferred.disabled = false;
      reviewer.disabled = false;
      planner.disabled = false;
      economy.disabled = false;
    }
  };
  saver.addEventListener("change", () => { syncSaver(); sync(); syncSeg(); loadDirs(); });
  // 可选的规划阶段：规划者只读输出执行计划后退出，Hub 再启动上面选的主控作为监工
  const planner = h("select", {}, h("option", {value:"none"}, "不规划（单阶段，原模式）"),
    h("option", {value:"codex"}, "Codex（只读规划）"), h("option", {value:"claude"}, "claude-bailian（只读规划）"),
    h("option", {value:"auto"}, "自动选择规划者"));
  planner.value = draft.planner || "none";
  const recommend = h("button", {type:"button", class:"link", onclick: () => {
    planner.value = "codex"; preferred.value = "auto"; reviewer.value = "claude";
    worker.value = "kiro"; worker.dispatchEvent(new Event("change"));
  }}, "使用推荐配置：Codex 规划 · Kiro 监工 · 自动选 Worker · 百炼终审");
  const policies = h("div", {class:"field"},
    h("div", {class:"cols"},
      h("label", {}, "规划者", planner),
      h("label", {}, "裁判", reviewer)),
    recommend,
    h("label", {}, economy, " 节省模式 · 最多派发两次、自动修复一次，Codex 使用低推理强度"),
    h("label", {}, saver, " 极致省额 · 锁定 Kiro 主控执行、百炼终审，禁用隐式 Codex"),
    h("div", {class:"hint"}, "选了规划者时先只读规划，计划通过校验后 Hub 再启动主控作为监工；规划失败不会启动监工。裁判不能与规划者或主控相同。自动裁判优先使用百炼，避开相同模型家族。沿用全局审查开关。"));
  // 目标目录：下拉选择（来自“允许的工作目录”下一层的项目），最后一项“自定义路径”可以手填
  const cwd = h("input", { class: "full mono", value: draft.cwd || "", placeholder: "/Users/...", hidden: true });
  const cwdSel = h("select", { class: "mono" });
  const cwdInfo = h("div", { class: "hint" });
  const CUSTOM = "__custom__";
  let dirs = [], cwdMissing = false;
  const syncCwd = () => {
    const custom = cwdSel.value === CUSTOM;
    cwd.hidden = !custom;
    if (!custom) cwd.value = cwdSel.value;
    const d = dirs.find((x) => x.path === cwdSel.value);
    cwdInfo.classList.toggle("warn", custom && cwdMissing);
    cwdInfo.textContent = custom ? (cwdMissing ? `目录 ${cwd.value} 不存在（可能已被删除），请重新选择` : `必须在允许的工作目录内：${roots.join("、")}`)
      : d ? [d.git ? (d.worktree ? `git worktree · 分支 ${d.branch}` : `git 仓库 · 分支 ${d.branch || "?"}`) : "不是 git 仓库（不会做独立审查）",
             d.last_used ? `上次使用 ${fmtTime(d.last_used)}` : ""].filter(Boolean).join(" · ") : "";
  };
  const loadDirs = async () => {
    try { dirs = (await api(`/api/workdirs?worker=${encodeURIComponent(target())}`)).dirs; } catch (e) { toast(e.message, true); dirs = []; }
    const want = cwd.value || draft.cwd || "";
    const usable = dirs.filter((d) => d.usable), blocked = dirs.filter((d) => !d.usable);
    const opt = (d) => h("option", { value: d.path, disabled: !d.usable },
      `${d.name}${d.branch ? `  [${d.branch}]` : ""}${d.usable ? "" : `  — ${d.reason}`}`);
    cwdSel.replaceChildren(
      h("optgroup", { label: "可用的项目" }, usable.map(opt)),
      blocked.length ? h("optgroup", { label: "不可用" }, blocked.map(opt)) : null,
      h("option", { value: CUSTOM }, "自定义路径…"));
    if (want && usable.some((d) => d.path === want)) cwdSel.value = want;
    else if (want && !dirs.some((d) => d.path === want)) {
      cwdSel.value = CUSTOM; cwd.value = want;
      // 不在列表里：可能是子目录，也可能已经不存在；问一下后端
      try { cwdMissing = !(await api(`/api/workdirs/check?path=${encodeURIComponent(want)}`)).exists; } catch (_) { cwdMissing = false; }
    }
    else cwdSel.value = usable[0]?.path || CUSTOM;
    syncCwd();
  };
  cwd.addEventListener("input", () => { cwdMissing = false; syncCwd(); });
  cwdSel.addEventListener("change", () => { cwdMissing = false; if (cwdSel.value === CUSTOM) { cwd.value = ""; } syncCwd(); if (cwdSel.value === CUSTOM) cwd.focus(); });
  const timeout = h("input", { type: "number", min: 1, max: maxTimeout, value: draft.timeout_s ?? defTimeout });
  const retries = h("select", { "aria-label": "超时自动恢复" },
    ...[2, 1, 0].map(n => h("option", { value: String(n) }, n ? `最多 ${n} 次` : "关闭")));
  retries.value = String(draft.timeout_retries ?? 2);
  const PH = {
    kiro: "描述你要做成什么，主控会自己读项目、拆解、派发和验收。例如：\n给 agent-orchestrator 的任务列表页加一个按工作目录筛选的下拉框，并补测试。\n\n不清楚或需要你决定的地方，主控会停下来写在汇报里，不会自己猜。",
    other: "目标：\n相关文件：\n约束：\n验收标准：",
  };
  const HINT = {
    kiro: "像对同事一样描述目标即可；主控无人值守运行，中途不能向你提问",
    other: "worker 看不到其他上下文，请写清目标、相关文件、约束和验收标准；不会有人验收",
  };
  const prompt = h("textarea", { rows: 14, class: "mono" }, draft.prompt || "");
  const promptHint = h("span", {});
  const acceptance = h("textarea", { rows: 4, class: "mono", placeholder: "可选：每行一条验收项，例如\n列表页支持按目录筛选\n新增测试通过" },
    Array.isArray(draft.acceptance) ? draft.acceptance.join("\n") : "");
  const acceptanceField = h("div", { class: "field" }, h("div", { class: "field-head" }, h("label", {}, "验收清单（可选，逐行）")),
    acceptance, h("div", { class: "hint" }, "主控按清单逐项给出证据，独立审查另行终审。空行会被忽略。"));
  const cwdLabel = h("span", {});
  const sync = () => {
    policies.hidden = !isLead();
    acceptanceField.hidden = !isLead();
    const k = isLead() ? "kiro" : "other";
    prompt.placeholder = PH[k];
    promptHint.textContent = HINT[k];
    cwdLabel.textContent = isLead() ? "目标项目目录" : "工作目录";
  };
  worker.addEventListener("change", sync);
  const scopeNote = h("div", { class: "hint" });
  const syncSeg = () => {
    roleHint.textContent = (worker.value === "random" ? "派发时随机选一次主控。" : "") + (!isLead()
      ? "仅运行选定的执行者，不经过主控验收。"
      : preferred.value === "random" ? "每个子任务独立随机选择可用执行者。"
      : preferred.value === "auto" ? "自动路由优先让 Kiro 编码，文档优先 WorkBuddy。"
      : "主控派发的所有子任务固定使用 " + actorName(preferred.value) + "，主控也可自行处理。");
    scopeNote.replaceChildren(worker.value === "kiro"
      ? `Kiro ${scope === "target" ? "只能修改这个目录" : "可以修改所有允许的工作目录"}${readOnly.length ? `；只读参考：${readOnly.join("、")}` : ""}`
      : isLead() ? "主控可以派发子任务，项目改动会进入配置的验收流程。" : "直接派给 worker 不会经过验收。worker 看不到其他上下文，请写清目标、相关文件、约束和验收标准");
  };
  worker.addEventListener("change", syncSeg);
  preferred.addEventListener("change", () => { syncSeg(); if (!isLead()) loadDirs(); });
  const presets = (await api("/api/templates").catch(() => ({}))).templates || {};
  const template = roles([["","自定义"], ...Object.entries(presets).map(([id,t])=>[id,t.name])]);
  template.onchange = () => {
    const t = presets[template.value];
    if (!t) return;
    worker.value = ["claude","codex"].includes(t.controller) ? t.controller+"-lead" : t.controller;
    preferred.value = t.preferred_worker;
    reviewer.value = t.reviewer || "auto";
    planner.value = "none";
    economy.checked = !!t.economy;
    if (!prompt.value.trim() || prompt.value === template.dataset.last) prompt.value = t.description || "";
    template.dataset.last = t.description || "";
    syncSaver(); sync(); syncSeg(); loadDirs();
  };
  const submit = h("button", { class: "primary", onclick: async () => {
    submit.disabled = true;
    try {
      const body = { template:template.value || undefined, worker: target(), preferred_worker:isLead() ? preferred.value : "auto", reviewer:isLead() ? reviewer.value : "auto", planner:isLead() ? planner.value : "none", economy:isLead() && economy.checked, saver:isLead() && saver.checked, cwd: cwd.value.trim(), prompt: prompt.value, timeout_retries: Number(retries.value), timeout_s: timeout.value === "" ? null : Number(timeout.value) };
      const items = isLead() ? acceptanceLines(acceptance.value) : [];
      if (items.length) body.acceptance = items;
      const r = await api("/api/tasks", { method: "POST", body });
      toast("已派发：" + r.task_id);
      location.hash = `#/tasks/${encodeURIComponent(r.task_id)}`;
    } catch (e) { toast(e.message, true); submit.disabled = false; }
  } }, "派发");

  root.append(pageHead("派发任务"),
    h("div", { class: "card form" },
      h("datalist", { id: "roots" }, roots.map((r) => h("option", { value: r }))),
      h("label", {}, "任务模板", template),
      selectors,
      policies,
      h("div", { class: "field" }, h("div", { class: "field-head" }, h("label", {}, cwdLabel),
          h("button", { class: "link", type: "button", onclick: (ev) => { ev.preventDefault(); loadDirs(); } }, "刷新")),
        cwdSel, cwd, cwdInfo),
      h("div", { class: "field" }, h("div", { class: "field-head" }, h("label", {}, "任务内容")), prompt, h("div", { class: "hint" }, promptHint)),
      acceptanceField,
      h("details", { class: "adv" }, h("summary", {}, "更多选项"),
        h("div", { class: "field" }, h("div", { class: "field-head" }, h("label", {}, "单轮超时（秒）")), timeout),
        h("div", { class: "field" }, h("label", {}, "超时自动恢复"), retries,
          h("div", { class: "hint" }, `主控与执行者分别计次，单任务累计上限 ${maxTimeout} 秒，受预算限制。涉及付款、部署等不可重复操作时请关闭。`))),
      h("div", { class: "form-foot" }, scopeNote, h("span", { class: "spacer" }), submit)));
  syncSaver();
  sync();
  syncSeg();  // 草稿恢复时锁定选项
  worker.addEventListener("change", loadDirs);  // 不同 worker 能用的目录不同（Kiro 可能允许运行目录）
  loadDirs();
}

// ---------- 配置 ----------
const SRC_CN = { default: "默认值", env: "环境变量", config_file: "网页配置" };

async function viewConfig() {
  const box = h("div");
  const memory = h("div", {class:"card"});
  async function refreshMemory() {
    try {
      const {decisions} = await api("/api/preferences");
      memory.replaceChildren(h("h3", {}, "决策记忆"));
      for (const item of decisions.filter(x => !x.revoked)) {
        memory.append(h("p", {}, item.question + " · " + item.answer + " · " +
          ({project:"项目", task:"任务", session:"仅本次"}[item.scope] || "未知") + " · " + (item.project || item.main_id || "") +
          " · " + item.source + " · " + (item.expires_at ? new Date(item.expires_at*1000).toLocaleString() + " 到期 " : "仅本次 "),
          h("button", {onclick:async () => {
            try {
              await api("/api/preferences/"+encodeURIComponent(item.id),{method:"DELETE"});
              await refreshMemory();
            } catch(e) { memory.append(h("p",{},e.message)); }
          }}, "撤销")));
      }
      if (memory.childElementCount === 1) memory.append("暂无已保存的决策");
    } catch(e) { memory.textContent = e.message; }
  }
  refreshMemory();
  const templateBox = h("div");  // 模板配置区域
  app.append(pageHead("配置", "保存后立即生效，已经在运行的任务不受影响。"), box, templateBox, memory);
  if (typeof pcView === "function") app.append(pcView());  // 成本策略独立加载与保存，不随上方配置重绘
  const load = async () => {
    try {
      const [cfg, models, templates] = await Promise.all([
        api("/api/config"),
        api("/api/models").catch((e) => ({ claude: { choices: [] }, kiro: { choices: [], error: e.message }, dsh: { choices: [], error: e.message }, workbuddy: { choices: [], error: e.message } })),
        api("/api/templates").catch(() => ({ templates: {} })),
      ]);
      renderConfig(box, cfg, load, models);
      renderTemplates(templateBox, templates.templates, load);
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

const REVIEW_CN = { changed: "有代码改动时审查（推荐）", off: "关闭" };
const VERDICT_CN = { pass: "审查通过", fail: "审查未通过", unknown: "审查结论不明" };
const SCOPE_CN = { target: "只能写目标项目目录（推荐）", allowed: "可以写所有允许的工作目录" };

function renderConfig(box, cfg, reload, models) {
  const f = cfg.fields, inputs = {};
  const lines = (v) => (v || []).join("\n");
  const field = (name, input, hint) => {
    inputs[name] = input;
    const reset = f[name].source === "config_file"
      ? h("button", { class: "link", title: "删除网页上的覆盖，恢复到环境变量或默认值", onclick: async (ev) => {
          ev.preventDefault();
          try { await api("/api/config", { method: "PUT", body: { [name]: null } }); toast("已恢复默认"); reload(); } catch (e) { toast(e.message, true); }
        } }, "恢复默认") : null;
    return h("div", { class: "field" },
      h("div", { class: "field-head" }, h("label", {}, f[name].label), h("span", { class: `src src-${f[name].source}` }, SRC_CN[f[name].source]), reset),
      input,
      hint ? h("div", { class: "hint" }, hint) : null);
  };
  const select = (name, labels) => {
    const el = h("select", {}, f[name].choices.map((c) => h("option", { value: c }, labels ? labels[c] || c : c)));
    el.value = f[name].value;
    return el;
  };
  const section = (title, desc, ...children) =>
    h("section", { class: "card" }, h("h3", {}, title), desc ? h("p", { class: "muted section-desc" }, desc) : null, ...children);
  const splitLines = (el) => el.value.split("\n").map((x) => x.trim()).filter(Boolean);

  const save = h("button", { class: "primary", onclick: async () => {
    const body = {
      kiro_workspace: inputs.kiro_workspace.value.trim(),
      allowed_roots: splitLines(inputs.allowed_roots),
      read_only_roots: splitLines(inputs.read_only_roots),
      protected_roots: splitLines(inputs.protected_roots),
      allow_workspace_target: inputs.allow_workspace_target.value === "true",
      kiro_sandbox: inputs.kiro_sandbox.value === "true",
      kiro_write_scope: inputs.kiro_write_scope.value,
      kiro_cmd: inputs.kiro_cmd.value, kiro_model: inputs.kiro_model.value, kiro_proxy: inputs.kiro_proxy.value.trim(),
      codex_proxy: inputs.codex_proxy.value.trim(), codex_cmd: inputs.codex_cmd.value, codex_model: inputs.codex_model.value.trim(), codex_effort: inputs.codex_effort.value,
      dsh_cmd: inputs.dsh_cmd.value, dsh_model: inputs.dsh_model.value,
      wb_cmd: inputs.wb_cmd.value, wb_model: inputs.wb_model.value, wb_permission_mode: inputs.wb_permission_mode.value,
      claude_model: inputs.claude_model.value, review_mode: inputs.review_mode.value, claude_cmd: inputs.claude_cmd.value, review_model: inputs.review_model.value,
      review_fix_rounds: Number(inputs.review_fix_rounds.value), review_timeout_s: Number(inputs.review_timeout_s.value),
      default_timeout_s: Number(inputs.default_timeout_s.value), max_timeout_s: Number(inputs.max_timeout_s.value),
      max_running: Number(inputs.max_running.value), max_kiro_running: Number(inputs.max_kiro_running.value),
      patrol_interval_s: Number(inputs.patrol_interval_s.value), patrol_stall_s: Number(inputs.patrol_stall_s.value),
      patrol_fail_threshold: Number(inputs.patrol_fail_threshold.value), patrol_cooldown_s: Number(inputs.patrol_cooldown_s.value),
      patrol_notify: inputs.patrol_notify.value === "true",
    };
    if (body.wb_permission_mode === "bypassPermissions" && f.wb_permission_mode.value !== "bypassPermissions" &&
        !confirm("bypassPermissions 会让 WorkBuddy 不经确认执行命令和修改文件。确定吗？")) return;
    if (body.allow_workspace_target && !f.allow_workspace_target.value &&
        !confirm("Kiro 主控任务将可以把 Kiro 运行目录作为目标项目目录。受保护目录仍会写进 Kiro 的权限配置，但 shell 的输出重定向能绕过这条规则。确定吗？")) return;
    if (!body.kiro_sandbox && f.kiro_sandbox.value &&
        !confirm("关闭系统沙箱后，Kiro 可以用 shell 重定向写到可写范围以外（包括受保护目录）。确定吗？")) return;
    if (!body.protected_roots.length && f.protected_roots.value.length &&
        !confirm("清空受保护目录后，agent 可以修改 agent-hub 自身和 .kiro 配置。确定吗？")) return;
    if (body.kiro_write_scope === "allowed" && f.kiro_write_scope.value !== "allowed" &&
        !confirm("Kiro 将可以修改所有允许的工作目录，而不只是派发时选的目标目录。确定吗？")) return;
    save.disabled = true;
    try { await api("/api/config", { method: "PUT", body }); toast("已保存，立即生效"); reload(); }
    catch (e) { toast(e.message, true); save.disabled = false; }
  } }, "保存配置");

  // 权限预览：把三项设置翻译成一句话，避免用户自己推导
  const preview = h("div", { class: "preview" });
  const updatePreview = () => {
    const allowed = splitLines(inputs.allowed_roots), ro = splitLines(inputs.read_only_roots);
    preview.replaceChildren(
      h("div", {}, h("b", {}, "Kiro 可写："), inputs.kiro_write_scope.value === "target" ? "派发时选的目标项目目录" : allowed.join("、") || "（无）"),
      h("div", {}, h("b", {}, "Codex / dsh / WorkBuddy 可运行："), allowed.join("、") || "（无）"),
      h("div", {}, h("b", {}, "只读（可读不可改，shell 不能访问）："), ro.join("、") || "（无）"),
      h("div", {}, h("b", {}, "受保护（任何 agent 不能写）："), splitLines(inputs.protected_roots).join("、") || "（无）"),
      h("div", {}, h("b", {}, "始终拒绝："), "rm -rf、sudo、git push、git reset --hard、全局安装、读写 .env"),
      h("div", {}, h("b", {}, "系统沙箱："), inputs.kiro_sandbox?.value === "false" ? "关闭：shell 重定向可以绕过以上写入限制" : "开启：以上写入限制对 shell 和子进程同样生效"));
  };

  const envSection = section("工作环境与权限", "决定主控和执行者能在哪里工作。每个 Kiro 任务派发时会按这里的设置生成专用的权限配置。",
    field("kiro_workspace", h("input", { class: "mono", value: f.kiro_workspace.value }),
      "Kiro 在这里运行，加载其中 .kiro/ 下的 agent、MCP 配置和编排规则"),
    field("allowed_roots", h("textarea", { rows: 3, class: "mono", placeholder: "/path/to/workspace\n/path/to/another-project" }, lines(f.allowed_roots.value)),
      "每行一个绝对路径，多个目录按回车换行，不要用逗号分隔。派发时的目标项目目录必须在这些目录内；不能是 / 或用户主目录"),
    field("read_only_roots", h("textarea", { rows: 3, class: "mono", placeholder: "/path/to/reference-project\n/path/to/another-reference" }, lines(f.read_only_roots.value)),
      "每行一个绝对路径，多个目录按回车换行，不要用逗号分隔。Kiro 可以读取这些目录作为参考，但不能修改；不能和允许的工作目录重叠（包括互为上下级）"),
    field("kiro_write_scope", select("kiro_write_scope", SCOPE_CN)),
    field("protected_roots", h("textarea", { rows: 2, class: "mono" }, lines(f.protected_roots.value)),
      "每行一个绝对路径。任何 agent 都不能写这些目录，worker 的工作目录也不能在它们里面。默认是 agent-hub 自身和 .kiro 配置，清空表示不保护"),
    field("allow_workspace_target", (() => {
      const el = h("select", {}, h("option", { value: "false" }, "不允许（推荐）"), h("option", { value: "true" }, "允许（只对 Kiro 主控任务）"));
      el.value = f.allow_workspace_target.value ? "true" : "false";
      return el;
    })(), "允许后，Kiro 主控任务可以把 Kiro 运行目录（或受保护目录的上级）作为目标项目目录；受保护目录仍禁止 Kiro 写入。Codex / dsh / WorkBuddy 不受影响，始终不能用这些目录"),
    field("kiro_sandbox", (() => {
      const el = h("select", {}, h("option", { value: "true" }, "开启（推荐）"), h("option", { value: "false" }, "关闭"));
      el.value = f.kiro_sandbox.value ? "true" : "false";
      return el;
    })(), "用 macOS sandbox-exec 在系统层面限制 Kiro 及其子进程（MCP、dsh、WorkBuddy）只能写可写范围和各 CLI 自己的状态目录；shell 重定向、脚本写文件都受限"),
    preview);
  ["allowed_roots", "read_only_roots", "kiro_write_scope", "protected_roots"].forEach((n) => inputs[n].addEventListener("input", updatePreview));
  inputs.kiro_write_scope.addEventListener("change", updatePreview);
  updatePreview();

  const kiroSection = section("Kiro 主控", "主控并发上限由 Kiro、Codex 和百炼共享",
    h("div", { class: "cols" },
      field("kiro_model", modelSelect(f.kiro_model.value, models.kiro, "默认（Kiro 设置中的默认模型）"),
        models.kiro.error || "括号里是计费倍率"),
      field("max_kiro_running", h("input", { type: "number", min: 1, max: 8, value: f.max_kiro_running.value }))),
    h("div", { class: "cols" },
      field("kiro_proxy", h("input", { class: "mono", value: f.kiro_proxy.value || "", placeholder: "http://127.0.0.1:7897" }),
        "只给 Kiro 使用（启动 Kiro 任务、读取模型列表）。不走代理时 Kiro 不提供 Claude、GPT 模型。dsh 和 WorkBuddy 始终直连"),
      field("kiro_cmd", h("input", { class: "mono", value: f.kiro_cmd.value }))));

  const workerSection = section("Worker", null,
    h("h4", {}, "claude-bailian"),
    field("claude_model", modelSelect(f.claude_model.value, models.claude || {choices:[]}, "命令默认模型"),
      "主控和执行者使用此模型。裁判使用独立审查中的模型。"),
    h("h4", {}, "Codex"),
    h("div", { class: "cols" },
      field("codex_model", h("input", {value: f.codex_model.value, placeholder: "本机默认"})),
      field("codex_effort", select("codex_effort", {"": "本机默认"}))),
    field("codex_proxy", h("input", {class: "mono", value: f.codex_proxy.value, placeholder: "可选，仅 Codex 使用"})),
    field("codex_cmd", h("input", {class: "mono", value: f.codex_cmd.value}), "使用本机 CLI 登录，工作目录需为 Git 仓库。"),
    h("h4", {}, "dsh"),
    h("div", { class: "cols" },
      field("dsh_model", modelSelect(f.dsh_model.value, models.dsh, `默认（${models.dsh.default || "headless profile"}）`),
        models.dsh.error || "选择后按任务叠加 --patch，不修改 cordis.patch.yml"),
      field("dsh_cmd", h("input", { class: "mono", value: f.dsh_cmd.value }))),
    h("h4", {}, "WorkBuddy"),
    h("div", { class: "cols" },
      field("wb_model", modelSelect(f.wb_model.value, models.workbuddy, "默认（账号默认模型）"),
        models.workbuddy.error || "体验版能用哪些、是否计费以账号页面为准"),
      field("wb_permission_mode", select("wb_permission_mode"), "acceptEdits：允许改文件；bypassPermissions：跳过所有确认（高风险）")),
    field("wb_cmd", h("input", { class: "mono", value: f.wb_cmd.value })));

  const reviewSection = section("独立审查", "主控任务成功且目标目录（git 仓库）有改动时，自动用另一个模型在新的上下文里只读审查 diff。审查员看不到 主控的汇报，目标是找出不通过的证据。",
    h("div", { class: "cols" },
      field("review_mode", select("review_mode", REVIEW_CN)),
      field("review_timeout_s", h("input", { type: "number", min: 60, max: 7200, value: f.review_timeout_s.value })),
      field("review_fix_rounds", h("input", { type: "number", min: 0, max: 5, value: f.review_fix_rounds.value }),
        "审查不通过时，自动把 agent 能修的问题交回原 Kiro 会话修复并重新审查；需要你决定的问题只记录不修")),
    field("review_model", modelSelect(f.review_model.value, models.claude || { choices: [] }, "默认（审查员命令配置的模型）"),
      "建议和 Kiro 用不同家族的模型（Kiro 用 Claude / GPT 时，审查员用千问）"),
    field("claude_cmd", h("input", { class: "mono", value: f.claude_cmd.value }),
      "百炼三种角色共用此命令。裁判使用独立模型配置。"));

  const limitSection = section("运行限制", null,
    h("div", { class: "cols cols-3" },
      field("default_timeout_s", h("input", { type: "number", min: 1, value: f.default_timeout_s.value })),
      field("max_timeout_s", h("input", { type: "number", min: 1, value: f.max_timeout_s.value })),
      field("max_running", h("input", { type: "number", min: 1, max: 32, value: f.max_running.value }))));

  const patrolSection = section("自动巡检", "主控运行时由它的 Runner 定时做本地检查（存活、日志进展、反复失败、停滞），不调用模型、不杀进程、不重复派发。发现异常或里程碑时，随主控下一次查询子任务的结果提醒它。",
    h("div", { class: "cols cols-3" },
      field("patrol_interval_s", h("input", { type: "number", min: 0, max: 3600, value: f.patrol_interval_s.value }), "0 表示关闭"),
      field("patrol_stall_s", h("input", { type: "number", min: 30, max: 86400, value: f.patrol_stall_s.value })),
      field("patrol_fail_threshold", h("input", { type: "number", min: 1, max: 20, value: f.patrol_fail_threshold.value }))),
    h("div", { class: "cols" },
      field("patrol_cooldown_s", h("input", { type: "number", min: 0, max: 86400, value: f.patrol_cooldown_s.value })),
      field("patrol_notify", (() => {
        const el = h("select", {}, h("option", { value: "true" }, "提醒主控（推荐）"), h("option", { value: "false" }, "只记录"));
        el.value = f.patrol_notify.value ? "true" : "false";
        return el;
      })(), "提醒附在主控已有的工具调用结果里，不额外消耗模型额度")));

  const KEYS = [
    ["BAILIAN_API_KEY", "百炼", "dsh 通过百炼调用模型"],
    ["DEEPSEEK_API_KEY", "DeepSeek", "dsh 使用 DeepSeek 官方接口时"],
    ["CODEBUDDY_API_KEY", "CodeBuddy", "WorkBuddy 不用 /login 时（可选）"],
  ];
  const keyRow = ([name, title, use]) => {
    const k = cfg.secrets[name];
    const keyInput = h("input", { type: "password", placeholder: "粘贴新的 key", autocomplete: "off" });
    return h("tr", {},
      h("td", {}, h("b", {}, title), h("div", { class: "muted mono small" }, name)),
      h("td", { class: "muted" }, use),
      h("td", {}, h("span", { class: `pill ${k === "missing" ? "pill-warn" : "pill-ok"}` },
        { process_env: "已配置（进程环境）", env_file: "已配置", missing: "未配置" }[k] || "未知")),
      h("td", {}, h("div", { class: "row nowrap" }, keyInput,
        h("button", { onclick: async () => {
          if (!keyInput.value.trim()) return toast("请输入 key", true);
          try { await api(`/api/secrets/${name}`, { method: "PUT", body: { value: keyInput.value } }); keyInput.value = ""; toast("已保存"); reload(); }
          catch (e) { toast(e.message, true); }
        } }, "保存"),
        k === "env_file" ? h("button", { class: "danger", onclick: async () => {
          if (!confirm(`确定删除已保存的 ${name}？`)) return;
          try { await api(`/api/secrets/${name}`, { method: "DELETE" }); toast("已删除"); reload(); } catch (e) { toast(e.message, true); }
        } }, "删除") : null)));
  };
  const keySection = section("密钥", `保存在 ${cfg.files.env}（权限 600，不提交到 git）。只能写入或删除，页面不会显示已保存的内容。单独保存，不需要点下方的“保存配置”。`,
    h("table", { class: "plain" }, h("tbody", {}, KEYS.map(keyRow))));

  box.replaceChildren(envSection, kiroSection, workerSection, reviewSection, limitSection, patrolSection,
    h("div", { class: "savebar" }, h("span", { class: "muted" }, `配置文件：${cfg.files.config}`), h("span", { class: "spacer" }), save),
    keySection);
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
  root.append(pageHead("编排规则", null, revert, save), info, h("div", { class: "card" }, area));
}

// ---------- 任务模板 ----------
const TEMPLATE_ORDER = ["daily-coding", "complex-refactor", "bug-fix", "code-review", "docs", "economy"];
const CONTROLLER_CN = { kiro: "Kiro", codex: "Codex", claude: "百炼" };
const WORKER_CN = { kiro: "Kiro", codex: "Codex", dsh: "DSH", claude: "百炼", workbuddy: "WorkBuddy" };

function renderTemplateStats(stats) {
  const templateStats = stats.templates || {};
  const saverStats = stats.saver || { total: 0, passed: 0, failed: 0, rework_count: 0, cost_usd_known: 0, cost_unknown_count: 0 };

  return h("div", { class: "card" },
    h("div", { class: "card-head" }, h("h3", {}, "模板统计")),
    h("table", { class: "plain" },
      h("thead", {}, h("tr", {},
        ["模板", "总数", "交付率", "执行失败率", "返工", "已知费用", "未知用量"].map((x) => h("th", {}, x)))),
      h("tbody", {}, TEMPLATE_ORDER.map((id) => {
        const t = templateStats[id] || { name: id, total: 0, passed: 0, failed: 0, rework_count: 0, cost_usd_known: 0, cost_unknown_count: 0, delivery_rate: null };
        return h("tr", {},
          h("td", {}, t.name || id),
          h("td", {}, t.total || 0),
          h("td", {}, t.delivery_rate !== null ? `${Math.round(t.delivery_rate * 100)}%` : "-"),
          h("td", {}, t.failure_rate == null ? "-" : Math.round(t.failure_rate * 100) + "%"),
          h("td", {}, t.rework_count || 0),
          h("td", { class: "mono" }, t.executions > t.cost_unknown_count ? `$${t.cost_usd_known.toFixed(4)}` : "-"),
          h("td", {}, t.cost_unknown_count ? h("span", { class: "muted" }, `${t.cost_unknown_count} 项未知`) : "-"));
      }))),
    h("div", { class: "card-head", style: "margin-top: 16px" }, h("h4", {}, "极致省额模式统计")),
    h("div", { class: "stats" },
      stat(saverStats.total || 0, "总任务数"),
      stat(saverStats.passed || 0, "通过"),
      stat(saverStats.failed || 0, "失败"),
      stat(saverStats.rework_count || 0, "返工次数"),
      stat(saverStats.executions > saverStats.cost_unknown_count ? `$${saverStats.cost_usd_known.toFixed(4)}` : "-", "已知费用"),
      stat(saverStats.cost_unknown_count ? `${saverStats.cost_unknown_count} 项` : "无", "未知用量")));
}

function renderTemplates(box, templates, reload) {
  const section = h("section", { class: "card" },
    h("h3", {}, "任务模板"),
    h("p", { class: "muted section-desc" }, "派发任务时可选择模板，系统会自动填充配置。模板保存在 settings.home/templates.json。"));

  const rows = TEMPLATE_ORDER.map((id) => {
    const t = templates[id] || {};
    const nameInput = h("input", { class: "full", value: t.name || id });
    const controllerSel = h("select", { class: "full" },
      ["kiro", "codex", "claude"].map((c) => h("option", { value: c, selected: t.controller === c }, CONTROLLER_CN[c] || c)));
    controllerSel.value = t.controller || "kiro";
    const workerSel = h("select", { class: "full" },
      ["kiro", "codex", "dsh", "claude", "workbuddy"].map((w) => h("option", { value: w, selected: t.preferred_worker === w }, WORKER_CN[w] || w)));
    workerSel.value = t.preferred_worker || "kiro";
    const economyBox = h("input", { type: "checkbox", checked: t.economy });
    const descInput = h("input", { class: "full", value: t.description || "" });

    const saveBtn = h("button", { onclick: async () => {
      saveBtn.disabled = true;
      try {
        await api(`/api/templates/${id}`, {
          method: "PUT",
          body: {
            name: nameInput.value,
            controller: controllerSel.value,
            preferred_worker: workerSel.value,
            economy: economyBox.checked,
            description: descInput.value,
          }
        });
        toast("已保存");
      } catch (e) { toast(e.message, true); }
      finally { saveBtn.disabled = false; }
    } }, "保存");

    return h("div", { class: "template-row" },
      h("div", { class: "template-head" },
        h("code", {}, id),
        economyBox.checked ? h("span", { class: "pill pill-ok" }, "节省") : null),
      h("div", { class: "grid grid-2" },
        h("div", { class: "field" }, h("label", {}, "名称"), nameInput),
        h("div", { class: "field" }, h("label", {}, "描述"), descInput)),
      h("div", { class: "grid grid-3" },
        h("div", { class: "field" }, h("label", {}, "主控"), controllerSel),
        h("div", { class: "field" }, h("label", {}, "执行者"), workerSel),
        h("div", { class: "field" }, h("label", {}, h("span", {}, "节省模式"), economyBox))),
      h("div", { class: "row" }, h("span", { class: "spacer" }), saveBtn));
  });

  box.replaceChildren(section, ...rows);
}

route();
