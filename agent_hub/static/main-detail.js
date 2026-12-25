"use strict";
// 主任务详情。在 app.js 注册路由前引入。路由调用 viewMainDetail(id)，仅在总览自动刷新。

(function () {
  const TABS = [
    ["overview", "总览"], ["units", "任务分解"], ["plan", "执行计划"], ["decisions", "人工决策"],
    ["changes", "代码变更"], ["tests", "测试验收"], ["review", "审查"], ["logs", "日志"], ["report", "交付报告"],
  ];
  const STATUS = {running: "运行中", succeeded: "成功", failed: "失败", timeout: "超时", cancelled: "已取消", lost: "丢失"};
  const ROLE = {planner: "规划", lead: "主控", review: "审查", worker: "执行"};
  const DELIVERY = {running: "执行中", validating: "测试中", reviewing: "审查中", fixing: "修复中", needs_human: "待人工处理",
    unverified: "未验收", reviewed: "审查通过（未测试）", rejected: "审查未通过", passed: "验收通过"};
  const KIND = {plan: "计划修订", revision: "计划修订", dispatch: "派发", delegate: "派发", handoff: "移交", handover: "移交",
    decision: "用户决策", integrate: "集成", merge: "集成", test: "测试", validation: "测试", reject: "驳回", rejected: "驳回", review: "复审"};
  const REL = {retry_of: "重试", continue_of: "续跑", parent_id: "主控", review_of: "审查对象", planner_id: "规划",
    review_id: "审查来源", supervisor_id: "规划来源", autofix_id: "返工来源", adopts: "接管"};

  const CHECK = {passed: ["通过", "pill-ok"], failed: ["未通过", "pill-bad"], skipped: ["已跳过", ""]};

  function checkPill(status) {
    const [text, cls] = CHECK[status] || ["未确认", "pill-warn"];
    return h("span", {class: "pill" + (cls ? " " + cls : "")}, text);
  }

  function integrationNode(intg, title) {
    if (!intg || typeof intg !== "object") return null;
    const files = Array.isArray(intg.files) ? intg.files : [];
    const checks = Array.isArray(intg.checks) ? intg.checks : [];
    return h("div", {class: "md-integration" + (intg.status === "failed" ? " bad" : "")},
      h("div", {class: "row"}, h("b", {}, title || "集成检查"), checkPill(intg.status)),
      fact("分支", intg.branch),
      intg.status === "failed" ? h("p", {class: "warn"}, "失败原因：" + (intg.error || "见未通过的检查项")) : intg.error ? h("p", {class: "muted"}, String(intg.error)) : null,
      checks.length ? h("ul", {class: "md-checks"}, checks.map((c) => h("li", {}, checkPill(c && c.status),
        h("span", {}, String((c && c.name) || "检查")), c && c.detail ? h("span", {class: "muted small"}, String(c.detail)) : null))) : null,
      files.length ? h("details", {}, h("summary", {}, "差异文件 " + files.length + " 个"),
        h("ul", {class: "md-files"}, files.map((f) => h("li", {class: "mono"}, String(f))))) : h("div", {class: "muted small"}, "没有差异文件"));
  }

  const NODE = {queued: ["排队", ""], running: ["运行中", "pill-warn"], succeeded: ["成功", "pill-ok"],
    failed: ["失败", "pill-bad"], blocked: ["阻塞", "pill-bad"]};

  function itemPill(item, reported) {
    if (item.passed === true) return h("span", {class: "pill pill-ok"}, "初审通过");
    if (item.passed === false) return h("span", {class: "pill pill-bad"}, "初审未通过");
    return h("span", {class: "pill pill-warn"}, reported ? "缺少证据" : "初审缺失");
  }

  function acceptanceVersion(v, current) {
    const items = Array.isArray(v.items) ? v.items : [];
    const passed = items.filter((i) => i.passed === true).length;
    return h("section", {class: "md-acc" + (current ? " current" : "")},
      h("div", {class: "row"}, h("b", {}, (current ? "当前" : "历史") + "清单" + (v.version !== null && v.version !== undefined ? " v" + v.version : "")),
        h("span", {class: "muted small"}, "初审 " + passed + "/" + items.length + " 项通过"),
        v.task_id ? taskLink(v.task_id, v.task_id) : null),
      v.reason ? h("p", {class: "muted small"}, "修改原因：" + v.reason) : null,
      v.evidence_version !== null && v.evidence_version !== undefined
        ? h("p", {class: "warn small"}, "证据属于清单 v" + v.evidence_version + "，与本版本不符，不计入本轮结论。") : null,
      items.length ? h("ol", {class: "md-acc-items"}, items.map((i) => h("li", {},
        h("div", {class: "md-acc-head"}, itemPill(i, v.reported), h("span", {}, String(i.text || i.id || ""))),
        i.evidence ? h("pre", {class: "evidence"}, String(i.evidence)) : null))) : h("p", {class: "muted"}, "清单为空。"));
  }

  function acceptanceNode(row) {
    const acc = row.acceptance;
    if (!acc || !acc.current) return null;
    const history = Array.isArray(acc.history) ? acc.history : [];
    return h("div", {class: "card"},
      h("h3", {}, "验收清单"),
      staleNode(row),
      h("p", {class: "muted small"}, "初审是主控按清单自查的逐项证据；独立终审由另一模型审查，当前：" + reviewText(row) + "。初审通过不等于终审通过。"),
      acceptanceVersion(acc.current, true),
      history.length ? h("details", {}, h("summary", {}, "历史版本 " + history.length + " 个"), history.map((v) => acceptanceVersion(v, false))) : null);
  }

  // 按依赖分层：没有依赖的在第 1 层，其余排在所有依赖之后；环或缺失依赖放到最后一层
  function layers(nodes) {
    const ids = new Map(nodes.map((n) => [n.id, n]));
    const depth = new Map();
    const visit = (n, seen) => {
      if (depth.has(n.id)) return depth.get(n.id);
      if (seen.has(n.id)) return Infinity;
      seen.add(n.id);
      let d = 0;
      for (const dep of n.depends_on || []) d = Math.max(d, ids.has(dep) ? visit(ids.get(dep), seen) + 1 : Infinity);
      seen.delete(n.id);
      depth.set(n.id, d);
      return d;
    };
    nodes.forEach((n) => visit(n, new Set()));
    const finite = [...depth.values()].filter(Number.isFinite);
    const last = finite.length ? Math.max(...finite) + 1 : 0;
    const out = [];
    for (const n of nodes) {
      const d = Number.isFinite(depth.get(n.id)) ? depth.get(n.id) : last;
      (out[d] = out[d] || []).push(n);
    }
    return out.filter(Boolean).map((l) => l.sort((a, b) => (b.priority || 0) - (a.priority || 0) || String(a.id).localeCompare(String(b.id))));
  }

  async function setPriority(mainId, nodeId, priority, reload) {
    try {
      await api("/api/main-tasks/" + encodeURIComponent(mainId) + "/schedule/" + encodeURIComponent(nodeId) + "/priority",
        {method: "POST", body: {priority}});
      if (typeof toast === "function") toast("已调整优先级");
    } catch (e) {
      if (typeof toast === "function") toast(e.message, true);
    }
    reload();
  }

  function scheduleNode(row, reload) {
    const sch = row.schedule;
    if (!sch) return null;
    const nodes = Array.isArray(sch.nodes) ? sch.nodes : [];
    const top = Math.max(0, ...nodes.filter((n) => n.status === "queued").map((n) => n.priority || 0));
    const nodeCard = (n) => {
      const [label, cls] = NODE[n.status] || ["未知", ""];
      const input = h("input", {type: "number", step: "1", value: String(n.priority || 0), "aria-label": "优先级 " + n.id});
      return h("li", {class: "md-node"},
        h("div", {class: "row"}, h("span", {class: "pill" + (cls ? " " + cls : "")}, label), h("b", {class: "mono"}, String(n.id)),
          h("span", {class: "muted small"}, "优先级 " + (n.priority || 0)), n.task_id ? taskLink(n.task_id, "执行") : null),
        n.prompt ? h("div", {class: "small md-node-prompt"}, String(n.prompt)) : null,
        (n.depends_on || []).length ? h("div", {class: "muted small"}, "依赖 " + n.depends_on.map(String).join("、")) : null,
        n.error ? h("div", {class: "warn small"}, String(n.error)) : null,
        n.status === "queued" ? h("div", {class: "row md-node-ops"}, input,
          h("button", {type: "button", onclick: () => {
            const v = Number(input.value);
            if (!Number.isInteger(v)) { if (typeof toast === "function") toast("优先级须为整数", true); return; }
            setPriority(row.main_id, n.id, v, reload);
          }}, "设定优先级"),
          h("button", {type: "button", class: "primary", onclick: () => setPriority(row.main_id, n.id, top + 1, reload)}, "插队")) : null);
    };
    return h("div", {class: "card"},
      h("h3", {}, "调度依赖图"),
      h("p", {class: "muted small"}, "按依赖分层，同层按优先级从高到低；只有排队中的节点能调整，数值越大越先执行。"),
      sch.error ? h("p", {class: "warn"}, String(sch.error)) : null,
      nodes.length ? h("ol", {class: "md-layers"}, layers(nodes).map((layer, i) => h("li", {},
        h("div", {class: "muted small"}, "第 " + (i + 1) + " 层"), h("ul", {class: "md-nodes"}, layer.map(nodeCard)))))
        : h("p", {class: "muted"}, "调度图没有节点。"));
  }

  function staleNode(row) {
    return row.review_stale ? h("p", {class: "warn md-stale"}, "独立审查结论已过期：" + row.review_stale + "。代码已变更，需重新审查，不能算完成。") : null;
  }

  function reviewText(row) {
    if (row.review_stale) return "结论已过期（" + row.review_stale + "），需重新审查";
    if (row.report && row.report.review) return row.report.review;
    const ev = (row.evidence || []).find((e) => e.role === "review" && e.task_id === row.review_id);
    if (ev && ev.verdict === "pass") return "通过";
    if (ev && ev.verdict === "fail") return "驳回";
    if (row.review_skipped) return "未终审（" + row.review_skipped + "）";
    return row.review_id ? "审查中，未终审" : "未终审";
  }

  function statusLine(row) {
    const cur = (row.evidence || []).find((e) => e.task_id === row.current_id) || {};
    const test = (row.report && row.report.test) || {passed: "通过", failed: "未通过"}[cur.validation] || "未确认";
    const intg = row.integration ? (CHECK[row.integration.status] || ["未确认"])[0] : "未提供";
    return h("div", {class: "md-status row"}, h("span", {}, "当前轮集成：" + intg), h("span", {}, "测试：" + test),
      h("span", {}, "独立审查：" + reviewText(row)), h("span", {class: "muted small"}, "测试通过不等于审查通过"));
  }

  function decodePart(value) {
    try { return decodeURIComponent(value); } catch (_) { return value; }
  }

  function initialTab(raw) {
    const extra = String(raw || "").split("/")[1];
    if (TABS.some(([id]) => id === extra)) return extra;
    const parts = location.hash.replace(/^#\/?/, "").split("/");
    return TABS.some(([id]) => id === parts[2]) ? parts[2] : "overview";
  }

  function taskLink(id, text) {
    return h("a", {href: "#/tasks/" + encodeURIComponent(id)}, text);
  }

  function back() {
    return h("p", {class: "back"}, h("a", {href: "#/tasks"}, "返回任务"));
  }

  function ownerText(row) {
    const attempts = row.attempts || [];
    const current = attempts.find((a) => a.task_id === row.current_id);
    if (row.direct) return "直接执行 · 未经主控验收" + (current && current.worker ? " · " + actorName(current.worker) : "");
    if (current && ROLE[current.role]) return actorName(current.worker) + " " + ROLE[current.role];
    if (row.lead_worker) return actorName(row.lead_worker) + " 主控";
    return "未指定";
  }

  function nextInfo(row) {
    const running = (row.progress || {}).running || 0;
    const blocked = (row.progress || {}).blocked || 0;
    if (row.decisions?.some(item => item.state === "queued") &&
        !row.decisions.some(item => ["pending", "failed", "deferred"].includes(item.state)))
      return ["", "答复已保存，等待主控接收。"];
    if (row.needs_attention || row.delivery === "needs_human" || row.state === "attention")
      return ["attention", "有事项等你决定。" + (running ? "另有 " + running + " 项仍在执行。" : "")];
    if (row.review_stale) return ["bad", "独立审查结论已过期：" + row.review_stale + "。需重新审查，不能算完成。"];
    if (row.integration && row.integration.status === "failed")
      return ["bad", "当前轮集成检查未通过，不能算完成。" + (row.integration.error || "")];
    if (row.delivery === "validating" || row.state === "validating") return ["", "等待约定测试结束。"];
    if (row.delivery === "reviewing" || row.state === "reviewing") return ["", "等待独立审查结论。"];
    if (row.delivery === "fixing") return ["attention", "正在按审查意见自动修复，完成后会再审查。"];
    if (row.delivery === "rejected") return ["bad", "审查驳回。" + (row.error || "请查看审查记录。")];
    if (row.state === "abnormal") return ["bad", row.error || "执行异常。请从任务分解和日志查看原因。"];
    if (row.is_running || row.state === "running") return ["", running ? "等待 " + running + " 项执行结束。" : "等待当前执行结束。"];
    if (blocked) return ["attention", "还有 " + blocked + " 项必需任务没有完成。"];
    if (row.report && row.report.completed === true) return ["", "交付报告已完成。"];
    if (row.state === "completed") return ["", "必需任务、测试和终审已通过。"];
    if (row.delivery === "reviewed") return ["attention", "审查已通过，但没有约定测试结果，不能算验收完成。"];
    if (row.direct) return ["", "这是直接执行，没有主控验收。"];
    if (!row.lead_id) return ["", "还在规划，校验通过后才会启动主控。"];
    if (row.review_skipped) return ["attention", "未终审：" + row.review_skipped];
    return ["attention", "还缺少验收证据，不能标为完成。"];
  }

  function progressNode(row) {
    const p = row.progress || {};
    if (!p.required) return h("div", {class: "md-v"}, (row.units || []).length ? "仅可选任务" : "未拆分");
    const pct = p.percent === null || p.percent === undefined ? "" : " · " + p.percent + "%";
    const running = p.running ? p.running + " 项执行中" : "没有执行中的子任务";
    return h("div", {},
      h("div", {class: "md-v"}, p.done + "/" + p.required + pct),
      h("progress", {max: p.required, value: p.done, "aria-label": "必需子任务完成进度"}),
      h("div", {class: "md-s"}, running + (p.blocked ? " · " + p.blocked + " 项阻塞" : "")));
  }

  function attemptLine(a) {
    const rel = Object.entries(a.links || {}).filter(([k]) => REL[k]).map(([k, v]) => REL[k] + " " + v).join(" · ");
    return h("div", {class: "attempt-line"},
      a.status ? badge(a.status) : null,
      h("span", {}, (ROLE[a.role] || a.role || "执行") + " · " + actorName(a.worker)),
      a.task_id ? taskLink(a.task_id, a.task_id) : null,
      h("time", {class: "muted small"}, fmtTime(a.created_at)),
      a.needs_human ? h("span", {class: "pill pill-warn"}, "曾标记人工处理") : null,
      a.prompt ? h("div", {class: "muted small attempt-links"}, a.prompt) : null,
      rel ? h("div", {class: "muted small attempt-links"}, rel) : null);
  }

  function evHead(e) {
    return h("div", {class: "card-head"},
      h("div", {class: "row"},
        h("span", {class: "pill"}, ROLE[e.role] || e.role || "执行"),
        e.worker ? workerTag(e.worker) : null,
        e.status ? badge(e.status) : null),
      e.task_id ? taskLink(e.task_id, "查看执行") : null);
  }

  function fact(label, value) {
    if (value === undefined || value === null || value === "") return null;
    return h("div", {class: "md-fact"}, h("span", {}, label), h("b", {}, String(value)));
  }

  function issueItem(issue) {
    if (!issue || typeof issue !== "object") return h("li", {}, String(issue));
    const sev = issue.severity ? String(issue.severity) : "";
    const where = [issue.file, issue.line].filter((v) => v !== undefined && v !== null && v !== "").join(":");
    return h("li", {},
      sev ? h("span", {class: "pill " + (sev === "high" ? "pill-bad" : sev === "medium" ? "pill-warn" : "")}, sev) : null,
      h("div", {}, issue.problem || issue.summary || "问题"),
      issue.unit_id ? taskLink(issue.unit_id, "责任子任务 " + issue.unit_id) : null,
      issue.acceptance ? fact("验收项", issue.acceptance) : null,
      where ? h("div", {class: "muted mono small"}, where) : null,
      issue.evidence ? h("pre", {class: "evidence"}, typeof issue.evidence === "string" ? issue.evidence : JSON.stringify(issue.evidence)) : null,
      issue.needs_human === true ? h("div", {class: "warn small"}, "需要人工决定") : null);
  }

  function issuesOf(e) {
    if (Array.isArray(e.issues) && e.issues.length) return e.issues;
    if (e.verdict && typeof e.verdict === "object" && Array.isArray(e.verdict.issues)) return e.verdict.issues;
    return [];
  }

  function verdictPill(e) {
    const raw = e.verdict && typeof e.verdict === "object" ? e.verdict.verdict : e.verdict;
    if (e.stale) return h("span", {class: "pill pill-warn"}, "结论已过期");
    if (!raw) return null;
    const ok = raw === "pass", bad = raw === "fail";
    return h("span", {class: "pill" + (ok ? " pill-ok" : bad ? " pill-bad" : "")}, ok ? "通过" : bad ? "驳回" : String(raw));
  }

  function timeline(events) {
    const list = events || [];
    if (!list.length) return h("p", {class: "muted"}, "还没有事件。");
    return h("ol", {class: "md-timeline"}, list.map((ev) => h("li", {},
      h("time", {}, fmtTime(ev.at)),
      h("div", {},
        h("div", {class: "md-ev-title"}, ev.title || KIND[ev.kind] || "事件"),
        ev.detail ? h("p", {class: "md-detail"}, ev.detail) : null,
        ev.task_id ? taskLink(ev.task_id, "查看执行") : null))));
  }

  function overview(row, select) {
    const blocked = (row.units || []).filter((u) => !u.optional && !u.done && u.status !== "running");
    const lead = row.attempts?.find(a => a.task_id === row.current_id && a.role === "lead");
    const command = (action, args={}) => api("/api/main-tasks/"+encodeURIComponent(row.main_id)+"/manual",
      {method:"POST", body:{owner:row.current_id,action,...args}});
    const control = (label, callback) => h("button", {type:"button", onclick:async e=>{
      e.currentTarget.disabled=true;
      try {if (await callback()) location.reload();} catch(err){toast(err.message,true);}
      finally {if(e.target) e.target.disabled=false;}
    }},label);
    const picker = h("select", {"aria-label":"归还给主控"}, (row.saver ? ["kiro"] : ["kiro","codex","claude"])
      .map(k => h("option",{value:k,selected:k===lead?.worker},actorName(k))));
    const takeoverBtn = !lead ? null : row.manual ? [
      h("b", {}, "人工接管中，归还给"), picker,
      control("预览并归还", async ()=>{
        const r=await command("preview");
        if(confirm("分支 "+r.branch+" · 变更 "+r.files.length+" 个文件\n"+r.files.slice(0,25).join("\n")+
          "\n确认交给 "+actorName(picker.value)+" 继续处理并重新验收？"))
          return command("return",{ticket:r.ticket,worker:picker.value,confirm:true});
      }),
      control("解除占用",()=>confirm("只解除人工占用，不启动主控？") && command("release",{confirm:true}))
    ] : !row.needs_attention && control("人工接管 / 切换主控", ()=>
      confirm("将停止当前执行并确认工作区释放。接管后可选择归还给原主控或切换主控。") && command("take",{confirm:true}));
    const appendBtn = lead && row.state==="running" && !row.manual ?
      control("追加需求",()=>window.ChangeManager.showDialog(row.main_id)) : null;
    return h("div", {},
      h("div", {class: "card"},
        h("h3", {}, "阻塞与操作"),
        row.error ? h("p", {class: "warn"}, row.error) : null,
        blocked.length ? h("ul", {class: "md-block"}, blocked.map((u) => h("li", {},
          u.task_id ? taskLink(u.task_id, u.title || u.unit_id) : (u.title || u.unit_id),
          " · ", u.needs_human ? "待处理" : (u.error || STATUS[u.status] || u.status || "未完成"))))
          : h("p", {class: "muted"}, "当前没有停住的必需子任务。"),
        h("div", {class: "row"},
          row.current_id ? h("a", {class: "btn", href: "#/tasks/" + encodeURIComponent(row.current_id)}, "当前执行") : null,
          row.needs_attention ? h("button", {type: "button", class: "primary", onclick: () => select("decisions")}, "去处理决策") : null,
          takeoverBtn,
          appendBtn),
        (row.requirements || []).map(c => h("p", {}, "需求 v"+(c.version || "-")+" · "+
          ({queued:"待续接",dispatched:"已投递",failed:"投递失败"}[c.delivery] || "已拒绝")+" · "+c.requirement_text+" · "+c.reason+" "+(c.error||""),
          c.delivery==="failed" && !row.is_running && !row.manual ?
            control("重试投递",()=>confirm("按当前主控和验收清单重试投递？") &&
              api("/api/main-tasks/"+encodeURIComponent(row.main_id)+"/changes/"+encodeURIComponent(c.id)+"/retry",
                  {method:"POST",body:{owner:row.current_id}})) : null))),
      h("div", {class: "card"}, h("h3", {}, "时间线"), timeline(row.events)));
  }

  function unitsPanel(row, reload) {
    const by = new Map();
    for (const a of row.attempts || []) {
      if (!a.unit_id) continue;
      if (!by.has(a.unit_id)) by.set(a.unit_id, []);
      by.get(a.unit_id).push(a);
    }
    const units = row.units || [];
    const controls = (row.attempts || []).filter((a) => !a.unit_id);
    const cards = units.map((unit) => {
      const items = by.get(unit.unit_id) || [];
      const waiting = unit.status === "succeeded" && !unit.done;
      let cls = unit.status || "lost", label = STATUS[unit.status] || unit.status || "未知";
      if (unit.needs_human) { cls = "timeout"; label = "待主控处理"; }
      else if (unit.done) { cls = "succeeded"; label = "已完成"; }
      else if (waiting) { cls = "timeout"; label = unit.error ? "未合入" : unit.optional ? "执行成功 · 未验收" : "待确认"; }
      const latest = items.find(a => a.task_id === unit.task_id), older = items.filter(a => a !== latest);
      return h("section", {class: "unit-card"},
        h("div", {class: "card-head"}, unit.worker ? workerTag(unit.worker) : null,
          h("span", {class: "badge s-" + cls}, label), unit.optional ? h("span", {class: "pill"}, "可选") : null),
        h("h3", {}, unit.title || unit.unit_id),
        unit.error ? h("p", {class: "warn"}, unit.error) : null,
        unit.branch ? h("div", {class: "muted small mono"}, unit.branch) : null,
        Array.isArray(unit.depends_on) && unit.depends_on.length ? h("div", {class: "muted small"}, "依赖 " + unit.depends_on.map(String).join("、")) : null,
        h("div", {class: "muted small"}, (unit.attempt_count || items.length) + " 次执行"),
        unit.task_id ? taskLink(unit.task_id, "结果与日志") : null,
        latest ? attemptLine(latest) : null,
        older.length ? h("details", {}, h("summary", {}, "更早 " + older.length + " 次"), older.map(attemptLine)) : null);
    });
    return h("div", {},
      scheduleNode(row, reload),
      units.length ? h("div", {class: "unit-grid"}, cards) : h("p", {class: "muted"}, row.direct ? "直接执行，没有拆分子任务。" : "尚未拆分子任务。"),
      controls.length ? h("details", {class: "card"}, h("summary", {}, "规划、主控与审查 · " + controls.length), controls.map(attemptLine)) : null);
  }

  function planPanel(plan) {
    if (!plan) return h("p", {class: "muted"}, "没有执行计划。");
    const rev = plan.revision === undefined || plan.revision === null ? "" : "修订 " + plan.revision;
    return h("div", {class: "card"}, rev ? h("p", {class: "muted small"}, rev) : null, h("pre", {}, plan.markdown || "计划正文为空"));
  }

  function decisionsPanel(row, reload) {
    if (typeof renderDecisions !== "function") return h("p", {class: "warn"}, "决策组件尚未接入。");
    try {
      const node = renderDecisions(row.decisions || [], reload);
      return node instanceof Node ? h("div", {class: "md-decisions"}, node) : h("p", {class: "muted"}, "没有可显示的决策。");
    } catch (e) {
      return h("p", {class: "warn"}, e.message || "决策区加载失败");
    }
  }

  function changesPanel(evidence) {
    const rows = (evidence || []).filter((e) => (Array.isArray(e.files) && e.files.length) || e.branch || e.git_base || e.integration);
    if (!rows.length) return h("p", {class: "muted"}, "还没有代码变更。");
    return h("div", {}, rows.map((e) => h("section", {class: "card"}, evHead(e), integrationNode(e.integration, "集成结果"),
      e.summary ? h("p", {}, e.summary) : null, e.error ? h("p", {class: "warn"}, e.error) : null,
      fact("分支", e.branch), fact("目录", e.cwd), fact("基线", e.git_base),
      Array.isArray(e.files) && e.files.length ? h("ul", {class: "md-files"}, e.files.map((f) => h("li", {class: "mono"}, String(f)))) : null)));
  }

  function testsPanel(row) {
    const rows = (row.evidence || []).filter((e) => e.validation || e.validation_tail || e.integration);
    const note = row.delivery === "validating" || row.state === "validating" ? h("p", {}, "约定测试正在运行。") : null;
    const head = h("div", {class: "card"}, statusLine(row), staleNode(row), integrationNode(row.integration, "当前轮集成检查"));
    const acc = acceptanceNode(row);
    if (!rows.length) return h("div", {}, note, head, acc, h("p", {class: "muted"}, "还没有测试记录。"));
    const text = {passed: "通过", failed: "未通过"};
    return h("div", {}, note, head, acc, rows.map((e) => h("section", {class: "card"}, evHead(e),
      h("p", {}, "测试结果：", e.validation ? (text[e.validation] || String(e.validation)) : "无结论"),
      e.task_id !== row.current_id ? integrationNode(e.integration, "集成检查（历史轮次）") : null,
      e.error ? h("p", {class: "warn"}, e.error) : null,
      e.validation_tail ? h("details", {}, h("summary", {}, "测试日志"), h("pre", {}, e.validation_tail)) : null)));
  }

  function reviewPanel(row) {
    const evidence = (row.evidence || []).filter((e) => e.role === "review" || e.verdict || (Array.isArray(e.issues) && e.issues.length));
    const attempts = (row.attempts || []).filter((a) => a.role === "review" && !evidence.some((e) => e.task_id === a.task_id));
    if (!evidence.length && !attempts.length && !row.review_id && !row.review_skipped)
      return h("div", {}, h("div", {class: "card"}, statusLine(row)), h("p", {class: "muted"}, "还没有审查记录，独立审查未终审。"));
    return h("div", {}, h("div", {class: "card"}, statusLine(row), staleNode(row)),
      row.review_skipped ? h("p", {class: "card"}, "未终审：", row.review_skipped) : null,
      row.review_id ? h("p", {}, taskLink(row.review_id, "当前审查任务")) : null,
      evidence.map((e) => {
        const issues = issuesOf(e);
        return h("section", {class: "card"}, evHead(e), verdictPill(e),
          e.stale ? h("p", {class: "warn"}, "代码已变更，此结论已过期：" + e.stale) : null,
          e.summary ? h("p", {}, e.summary) : null,
          e.review_skipped ? h("p", {class: "muted"}, "未审查：" + e.review_skipped) : null,
          e.error ? h("p", {class: "warn"}, e.error) : null,
          e.autofix_skipped ? h("p", {class:"warn"}, e.autofix_skipped) : null,
          issues.length ? h("ol", {class: "md-issues"}, issues.map(issueItem)) : null);
      }),
      attempts.map((a) => h("p", {}, taskLink(a.task_id, "审查执行 " + a.task_id), " · ", STATUS[a.status] || a.status || "无状态")));
  }

  function logsPanel(row) {
    const attempts = row.attempts || [];
    if (!attempts.length) return h("p", {class: "muted"}, "没有执行记录。");
    return h("div", {class: "card"},
      h("p", {class: "muted section-desc"}, "打开对应执行可看 stdout、stderr 和结果。"),
      attempts.map((a) => h("a", {class: "md-log", href: "#/tasks/" + encodeURIComponent(a.task_id)},
        h("time", {}, fmtTime(a.created_at)),
        h("span", {}, ROLE[a.role] || "执行"),
        a.worker ? workerTag(a.worker) : h("span", {}, "-"),
        a.status ? badge(a.status) : h("span", {}, "-"),
        h("span", {class: "md-log-title"}, a.prompt || a.task_id))));
  }

  function notify(msg, bad) {
    if (typeof toast === "function") toast(msg, bad);
  }

  async function copyText(value, label) {
    try {
      if (typeof navigator === "undefined" || !navigator.clipboard) throw new Error("浏览器不支持剪贴板");
      await navigator.clipboard.writeText(String(value));
      notify("已复制" + label);
      return true;
    } catch (e) {
      notify("复制失败：" + (e.message || e) + "，请手动选择文本复制", true);
      return false;
    }
  }

  function metricsNode(m) {
    if (!m?.calls || !m.duration) return null;
    const seconds = m.duration.wall_s;
    const entries = [
      ["执行耗时", seconds == null ? "未知" : seconds + " 秒"],
      ["执行次数", m.calls.total],
      ["自动返工", m.rework?.autofix],
      ["待处理决策", m.decisions?.open],
      ["累计变更文件", m.changes?.all_count],
      ["验收通过", m.acceptance ? m.acceptance.passed + " / " + m.acceptance.total : "无清单"]
    ];
    return h("div", {class: "md-metrics"}, h("h4", {}, "交付概览"),
      h("dl", {}, entries.map(([k, v]) => h("div", {class: "md-metric"}, h("dt", {}, k), h("dd", {}, String(v ?? "未知"))))));
  }

  const PREVIEW_LIMIT = 200;
  const PREVIEW_TTL = 10 * 60 * 1000; // 前端提示用；以服务端校验为准

  function checkpointUrl(mainId, taskId, op) {
    return "/api/main-tasks/" + encodeURIComponent(mainId) + "/checkpoints/" + encodeURIComponent(taskId) + "/" + op;
  }

  function checkpointItem(mainId, cp) {
    const box = h("div", {class: "md-cp-box", "aria-live": "polite"});
    const previewBtn = h("button", {type: "button"}, "预览恢复");
    let busy = false;
    function show(...nodes) { box.replaceChildren(...nodes.filter(Boolean)); }
    function failNode(msg) {
      const expired = /过期|失效|expired|token/i.test(msg);
      return h("div", {class: "md-cp-err"},
        h("p", {class: "warn"}, (expired ? "预览已过期或失效：" : "操作失败：") + msg),
        h("button", {type: "button", onclick: preview}, "重新预览"));
    }
    async function preview() {
      if (busy) return;
      busy = true; previewBtn.disabled = true;
      show(h("p", {class: "muted"}, "正在生成预览…"));
      try {
        const res = await api(checkpointUrl(mainId, cp.task_id, "preview"), {method: "POST", body: {}});
        showPreview(res, Date.now());
      } catch (e) {
        show(failNode(e.message || "预览失败"));
      } finally {
        busy = false; previewBtn.disabled = false;
      }
    }
    function showPreview(res, at) {
      const files = Array.isArray(res.files) ? res.files.map(String) : [];
      const total = Number.isInteger(res.total) ? res.total : files.length;
      const check = h("input", {type: "checkbox", "aria-label": "确认恢复到新目录"});
      const go = h("button", {type: "button", class: "primary", disabled: true}, "确认恢复");
      check.onchange = () => { go.disabled = !check.checked; };
      go.onclick = async () => {
        if (busy || !check.checked) return;
        if (Date.now() - at > PREVIEW_TTL) { show(failNode("预览超过 10 分钟，请重新预览后再恢复")); return; }
        busy = true; go.disabled = true; check.disabled = true; previewBtn.disabled = true;
        go.textContent = "正在恢复…";
        try {
          const out = await api(checkpointUrl(mainId, cp.task_id, "restore"), {method: "POST", body: {token: res.token, confirm: true}});
          const dir = String(out.path || "");
          show(h("div", {class: "md-cp-done"},
            h("p", {}, h("span", {class: "pill pill-ok"}, "已恢复"), " 文件已写入新目录，原项目未改动："),
            h("div", {class: "md-cp-path mono"}, dir),
            h("button", {type: "button", onclick: () => copyText(dir, "结果目录")}, "复制目录")));
        } catch (e) {
          show(failNode(e.message || "恢复失败"));
        } finally {
          busy = false; previewBtn.disabled = false;
        }
      };
      show(h("div", {class: "md-cp-preview"},
        h("p", {}, h("b", {}, "影响："), "将把 " + total + " 个文件（阶段 " + (res.stage || cp.stage || "-") + "，分支 " +
          (res.branch || cp.branch || "-") + "）导出到 Hub 私有的新目录。原项目目录、分支和工作区都不会被修改。只导出普通文件，不含 Git 历史、符号链接或子模块。"),
        files.length ? h("details", {}, h("summary", {}, "文件清单 " + total + " 个" + (total > files.length || files.length > PREVIEW_LIMIT ? "（仅显示前 " + Math.min(files.length, PREVIEW_LIMIT) + " 个）" : "")),
          h("ul", {class: "md-files"}, files.slice(0, PREVIEW_LIMIT).map((f) => h("li", {class: "mono"}, f)))) : h("p", {class: "muted"}, "没有可恢复的文件。"),
        h("p", {class: "muted small"}, "预览有时效，过期后需重新预览。"),
        h("label", {class: "md-cp-confirm"}, check, h("span", {}, "我已核对清单，确认恢复到新目录")),
        h("div", {class: "row md-cp-ops"}, go, h("button", {type: "button", onclick: () => show()}, "取消"))));
    }
    previewBtn.onclick = preview;
    const commit = cp.commit ? String(cp.commit) : "";
    return h("li", {class: "md-cp"},
      h("div", {class: "row md-cp-head"}, h("span", {class: "pill"}, String(cp.stage || "恢复点")),
        cp.task_id ? taskLink(cp.task_id.replace(/-final$/, ""), String(cp.task_id)) : null,
        h("time", {class: "muted small"}, fmtTime(cp.created_at))),
      fact("分支", cp.branch), commit ? h("div", {class: "md-fact"}, h("span", {}, "提交"), h("b", {class: "mono", title: commit}, commit.slice(0, 12))) : null,
      cp.task_id ? h("div", {class: "row md-cp-ops"}, previewBtn) : null, box);
  }

  function checkpointsNode(row) {
    const list = Array.isArray(row.checkpoints) ? row.checkpoints.filter((c) => c && typeof c === "object") : [];
    return h("section", {class: "md-cps"}, h("h4", {}, "恢复点"),
      h("p", {class: "muted small"}, "恢复只会导出到 Hub 私有的新目录，不会改动原项目。先预览，再勾选确认。"),
      list.length ? h("ul", {class: "md-cp-list"}, list.map((cp) => checkpointItem(row.main_id, cp))) : h("p", {class: "muted"}, "还没有恢复点。"));
  }

  function reportPanel(row) {
    const report = row.report;
    if (!report || typeof report !== "object") return h("div", {}, h("p", {class: "muted"}, "还没有交付报告。"), checkpointsNode(row));
    const intg = row.integration || report.integration;
    const done = report.completed === true && !(intg && intg.status === "failed") && !row.review_stale;
    const summary = typeof report.summary === "string" ? report.summary : "";
    return h("article", {class: "card"},
      h("div", {class: "card-head"}, h("h3", {}, report.title || "交付报告"),
        h("span", {class: done ? "pill pill-ok" : "pill"}, done ? "已完成" : "未完成")),
      report.brief ? h("div", {}, h("p", {class:"md-summary"}, report.brief),
        h("button", {type:"button", onclick:()=>copyText(report.brief, "交接摘要")}, "复制验收与交接摘要")) : null,
      metricsNode(report.metrics),
      statusLine(row), staleNode(row), integrationNode(intg, "当前轮集成检查"),
      h("div", {class: "row md-report-ops"}, summary ? h("button", {type: "button", onclick: () => copyText(summary, "完整报告")}, "复制完整报告") : null),
      h("p", {class: "md-summary"}, summary || "没有摘要"),
      checkpointsNode(row));
  }

  function panel(id, row, select, reload) {
    if (id === "overview") return overview(row, select);
    if (id === "units") return unitsPanel(row, reload);
    if (id === "plan") return planPanel(row.plan);
    if (id === "decisions") return decisionsPanel(row, reload);
    if (id === "changes") return changesPanel(row.evidence);
    if (id === "tests") return testsPanel(row);
    if (id === "review") return reviewPanel(row);
    if (id === "logs") return logsPanel(row);
    return reportPanel(row);
  }

  function viewMainDetail(raw) {
    const mainId = decodePart(String(raw || "").split("/")[0] || "");
    let active = initialTab(raw);
    const root = h("div", {class: "md-page"});
    app.replaceChildren(root);
    if (!mainId) {
      root.append(back(), h("div", {class: "card bad"}, "缺少主任务 ID"));
      return;
    }
    let shown = false, serial = 0;
    async function reload() {
      const ticket = ++serial;
      root.querySelectorAll(".md-err").forEach((n) => n.remove());
      try {
        const row = await api("/api/main-tasks/" + encodeURIComponent(mainId));
        if (!root.isConnected || ticket !== serial) return;
        if (shown && active !== "overview" && root.contains(document.activeElement)
            && document.activeElement.matches("textarea, input")) return;
        shown = true;
        paint(row);
      } catch (e) {
        if (ticket !== serial) return;
        if (!root.isConnected) return;
        const err = h("div", {class: "card bad md-err"}, e.message || "加载失败");
        if (!shown) root.replaceChildren(back(), err);
        else root.prepend(err);
      }
    }
    function paint(row) {
      const state = centerLabels[row.state] || row.state || "未知";
      const delivery = row.delivery === "passed" && row.state !== "completed" ? "" : DELIVERY[row.delivery] || "";
      const step = nextInfo(row);
      const buttons = [], panels = [];
      function select(id) {
        active = TABS.some(([k]) => k === id) ? id : "overview";
        for (const btn of buttons) btn.setAttribute("aria-selected", btn.dataset.tab === active ? "true" : "false");
        for (const el of panels) el.hidden = el.dataset.tab !== active;
        const hash = "#/main/" + encodeURIComponent(mainId) + (active === "overview" ? "" : "/" + active);
        if (location.hash !== hash) history.pushState(null, "", hash);
      }
      for (const [id, label] of TABS) {
        buttons.push(h("button", {type: "button", role: "tab", "data-tab": id, "aria-selected": active === id ? "true" : "false",
          onclick: () => select(id)}, label, id === "decisions" && row.needs_attention ? h("span", {class: "pill pill-warn"}, "待处理") : null));
        panels.push(h("section", {class: "md-panel", role: "tabpanel", "data-tab": id, hidden: active !== id}, panel(id, row, select, reload)));
      }
      root.replaceChildren(
        h("div", {class: "page-head"},
          h("div", {}, back(), h("h2", {}, row.prompt || mainId),
            h("p", {class: "muted md-sub"}, h("span", {class: "mono"}, row.main_id || mainId),
              row.project ? h("span", {}, row.project) : null,
              row.archived ? h("span", {class: "pill"}, "已归档") : null)),
          h("button", {onclick:reload}, "刷新")),
        h("div", {class: "md-kpis"},
          h("div", {class: "md-kpi"}, h("div", {class: "md-k"}, "状态"), h("div", {class: "md-v"}, state),
            delivery && delivery !== state ? h("div", {class: "md-s"}, delivery) : null),
          h("div", {class: "md-kpi"}, h("div", {class: "md-k"}, "负责人"), h("div", {class: "md-v"}, ownerText(row)),
            h("div", {class: "md-s"}, "更新 " + fmtTime(row.updated_at))),
          h("div", {class: "md-kpi"}, h("div", {class: "md-k"}, "进度"), progressNode(row))),
        h("p", {class: "md-next" + (step[0] ? " " + step[0] : "")}, step[1]),
        manualAcceptNode(row, reload),
        h("div", {class: "md-tabs", role: "tablist"}, buttons), ...panels);
    }
    root.append(h("p", {class: "muted"}, "正在加载…"));
    reload();
    every(8000, () => {
      if (root.isConnected && !document.hidden && active === "overview" && !root.contains(document.activeElement)) reload();
    });
  }

  // C5：人工补验收。只在待验收 / 执行成功时提供；记录确认内容、依据和跳过的步骤，与自动验收通过分开显示
  function manualAcceptNode(row, reload) {
    if (row.acceptance_mode === "manual" && row.manual_acceptance) {
      const m = row.manual_acceptance;
      return h("div", {class: "card md-manual", "data-testid": "manual-accepted"},
        h("strong", {}, "人工确认交付"), h("span", {class: "muted small"}, " · " + fmtTime(m.at) + "（不是自动验收通过）"),
        h("p", {}, "确认内容：" + m.note), h("p", {class: "muted"}, "验收依据：" + m.evidence),
        (m.skipped || []).length ? h("p", {class: "warn small"}, "跳过的步骤：" + m.skipped.join("、")) : null);
    }
    if (!["unverified", "succeeded"].includes(row.state)) return null;
    const note = h("textarea", {rows: 2, placeholder: "确认内容：核对了哪些成果"});
    const evidence = h("textarea", {rows: 2, placeholder: "验收依据：怎么核对的"});
    const steps = ["集成测试", "独立审查", "验收清单取证", "返工复审"].map((x) => [x, h("input", {type: "checkbox", value: x})]);
    const box = h("details", {class: "card md-manual"}, h("summary", {}, "人工确认交付（待验收原因：" + (row.error || row.delivery || "缺少自动验收证据") + "）"),
      note, evidence, h("div", {class: "small"}, "实际跳过的步骤：", steps.map(([x, el]) => h("label", {}, el, x))),
      h("button", {type: "button", class: "primary", onclick: async () => {
        try {
          await api("/api/main-tasks/" + encodeURIComponent(row.main_id) + "/acceptance", {method: "POST", body: {
            note: note.value, evidence: evidence.value, skipped: steps.filter(([, el]) => el.checked).map(([x]) => x),
            request_id: crypto.randomUUID()}});
          toast("已记录人工确认"); reload();
        } catch (e) { toast(e.message, true); }
      }}, "确认交付"));
    return box;
  }

  window.viewMainDetail = viewMainDetail;
  window.__mainDetailTest = {integrationNode, statusLine, nextInfo, reportPanel, testsPanel, changesPanel, reviewPanel,
    acceptanceNode, staleNode, scheduleNode, layers, unitsPanel, checkpointsNode, metricsNode};
})();
