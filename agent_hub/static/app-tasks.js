"use strict";
// 任务中心、原始执行列表、单次执行详情（计划、巡检、终审）。
// 任务中心。保留筛选和展开位置，便于从执行详情返回。
const centerFilters = {q:"", project:"", lead:"", days:"", tab:"active", offset:0};
const expandedMains = new Set();
const centerLabels = {active:"全部", running:"执行中", attention:"待我处理", validating:"验收中",
  reviewing:"审查中", completed:"已完成", abnormal:"异常", unverified:"待验收", succeeded:"执行成功", archived:"已归档"};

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
  const info = h("div", {class:"muted small center-count", "aria-live":"polite", "data-testid":"center-count", "data-state":"loading"}, "正在汇总任务…");
  let serial = 0, timer, previous = "", shown = [];
  // C5：批量归档本页已结束的主任务 / 在已归档页签批量恢复（只改展示状态，不删除执行记录）
  const batch = h("button", {type: "button", onclick: async () => {
    const restore = f.tab === "archived";
    const ids = shown.filter((r) => restore || ["completed", "succeeded"].includes(r.state)).map((r) => r.main_id);
    if (!ids.length) { toast(restore ? "本页没有已归档的主任务" : "本页没有已完成或执行成功的主任务", true); return; }
    if (!confirm((restore ? "恢复" : "归档") + " 本页 " + ids.length + " 个主任务？只改变展示状态，不删除执行记录。")) return;
    try { await api("/api/main-tasks/archive", {method: "POST", body: {main_ids: ids, archived: !restore}}); load(); }
    catch (e) { toast(e.message, true); }
  }}, "批量归档本页已完成");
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
      shown = data.tasks;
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
      info.dataset.total = String(data.total);
      batch.textContent = f.tab === "archived" ? "批量恢复本页" : "批量归档本页已完成";
      const exceptions = data.exceptions.length ? [h("details", {class:"card main-task"},
        h("summary", {class:"warn"}, "全局关联待核对 · " + data.exceptions.length),
        ...data.exceptions.map(e => h("p", {}, h("a", {href:"#/tasks/" + encodeURIComponent(e.task_id)}, e.task_id), " · ", e.reason)))] : [];
      const opened = new Set(Array.from(body.querySelectorAll("details[data-attempts][open]"), el=>el.dataset.attempts));
      body.replaceChildren(...exceptions, ...data.tasks.map(row => mainCard(row,
        expandedMains.has(row.main_id) || !!f.q.trim() || f.tab === "attention", load)));
      for (const el of body.querySelectorAll("details[data-attempts]")) {
        if (opened.has(el.dataset.attempts)) el.open = true;
      }
      if (!data.total) body.append(h("p", {class:"card muted", "data-testid":"center-empty"}, "当前筛选下没有主任务"));
      info.dataset.state = "loaded";  // 巡检脚本按此判断列表已渲染完成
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
      if (request === serial) { previous=""; info.textContent = "加载失败，点击刷新重试。"; info.dataset.state = "error"; toast(e.message,true); }
    }
  }
  for (const [key, el] of Object.entries({project,lead,days})) el.addEventListener("change", () => {
    f[key] = el.value; load(0);
  });
  q.addEventListener("input", () => { clearTimeout(timer); timer=setTimeout(()=>{ if(q.isConnected){f.q=q.value; load(0);} },250); });
  app.append(h("div", {class:"center-page"},
    pageHead("任务中心", null, h("a", {class:"btn", href:"#/executions"}, "原始执行列表"),
      batch, h("button", {onclick:()=>load()}, "刷新"), h("a", {class:"btn primary", href:"#/new"}, "派发任务")),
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
      ? h("button", { onclick: () => { sessionStorage.setItem("agentHubDraft", JSON.stringify(t.role === "planner" && t.stage ? { worker: t.stage.worker, planner: t.worker, reviewer: t.stage.reviewer, preferred_worker: t.stage.preferred_worker, economy: t.stage.economy, saver: t.stage.saver, template: t.template, prompt: t.prompt, cwd: t.cwd, timeout_retries: t.stage.timeout_retries, timeout_s: t.stage.timeout_s } : { worker: t.role === "worker" && t.parent_id ? (t.worker === "kiro" ? "kiro-worker" : t.worker) : t.requested || t.worker, planner: t.planner || "none", reviewer: t.reviewer, preferred_worker:t.preferred_worker, economy: t.economy, saver: t.role === "lead" && t.saver, template: t.template, prompt: t.prompt, cwd: t.project || t.cwd, timeout_retries: t.timeout_retries, timeout_s: t.timeout_s })); location.hash = "#/new"; } }, "以此为模板重新派发") : null;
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
