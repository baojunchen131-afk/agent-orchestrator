"use strict";
// 派发页：任务模板、执行模式、角色分配、执行流程预览、目录、任务内容、验收、高级设置和提交。
// 配置状态集中在 dispatch-state.js；预览和提交使用同一个请求体，预览由后端按真实派发规则计算。
// ---------- 派发 ----------
const ROLE_INFO = {
  planner: ["规划者", "分析需求、制定计划，不直接修改代码"],
  controller: ["主控", "拆解任务、派发、监控、整合和验收"],
  worker: ["执行者", "负责具体开发、测试和文档工作"],
  reviewer: ["裁判", "独立审查交付结果"],
};
const ROLE_OPTIONS = {
  planner: [["none", "不启用"], ["codex", "Codex（只读规划）"], ["claude", "claude-bailian（只读规划）"], ["auto", "自动选择规划者"]],
  controller: [["kiro", "Kiro"], ["auto", "自动 · 优先 Kiro"], ["random", "随机选择主控"], ["codex-lead", "Codex"],
    ["claude-lead", "百炼"], ["direct", "无主控 · 直接派发执行者"]],
  worker: [["kiro", "Kiro · 订阅"], ["auto", "自动 · 编码优先 Kiro"], ["random", "随机选择执行者"], ["codex", "Codex"],
    ["claude", "百炼"], ["dsh", "DSH"], ["workbuddy", "WorkBuddy"]],
  reviewer: [["claude", "claude-bailian（只读）"], ["auto", "自动选择不同模型家族"], ["codex", "Codex（只读）"]],
};
const CODEX_CN = { forbidden: "禁止", must: "会使用", may: "可能使用", none: "不会使用" };
const LIMIT_CN = { max_children: (n) => `子任务最多 ${n} 次`, max_autofix: (n) => `自动修复最多 ${n} 次`,
  max_duration_s: (n) => `整链最长 ${n} 秒` };

function previewLimits(limits) {
  const budget = (limits && limits.budget) || {};
  const parts = Object.entries(budget).filter(([k]) => LIMIT_CN[k]).map(([k, v]) => LIMIT_CN[k](v));
  const per = Object.entries((limits && limits.per_worker) || {}).map(([w, n]) => `${w} 最多 ${n} 次`);
  if (per.length) parts.push("单 Worker 限额：" + per.join("、"));
  return parts.length ? "遵循实际预算：" + parts.join("，") : "遵循实际预算（未设置额外上限）";
}

// 系统并发、项目预算和主控共享上限分开显示，不把系统上限说成本任务一定能拿到的并发
function previewConcurrency(limits) {
  const budget = limits.budget || {};
  const caps = [`系统 Worker 共享上限 ${limits.max_running}`];
  if (budget.max_parallel !== undefined) caps.push(`项目预算并行上限 ${budget.max_parallel}`);
  const own = limits.serial ? "串行执行" : Number.isFinite(limits.task_parallel) ? `子任务最多同时 ${limits.task_parallel} 个` : "按预算并行";
  return `${own}（${caps.join("，")}）；主控共享并发上限 ${limits.max_kiro_running}（Kiro、Codex、百炼主控共用）`;
}

function renderDispatchPreview(box, data, direct) {
  if (!data) return box.replaceChildren(h("div", { class: "muted" }, "正在计算执行流程…"));
  const rows = [];
  const add = (label, value, cls) => rows.push(h("div", { class: "preview-row" }, h("span", { class: "muted" }, label),
    h("span", { class: cls || "" }, value)));
  if (data.error) rows.push(h("div", { class: "alert", role: "alert" }, data.error,
    /独立审查|配置|命令/.test(data.error) ? h("a", { href: "#/config", class: "preview-link" }, "前往配置") : null));
  if (data.steps) {
    add("执行模式", direct ? "直接派发（不适用执行模式）" : data.mode_name);
    add("Codex 调用", CODEX_CN[data.codex] || "未知", `codex-${data.codex}`);
    for (const d of data.codex_detail || []) {
      add(`· ${d.role}`, `${d.level === "must" ? "会使用" : "可能使用"}：${d.reason}`);
    }
    if (!direct) {
      add("规划者", data.roles.planner);
      add("主控", data.roles.controller);
    }
    add("执行者", data.roles.worker);
    if (!direct) add("裁判", data.roles.reviewer);
    if (data.limits) {
      add("派发次数", previewLimits(data.limits));
      if (!direct) add("并发上限", previewConcurrency(data.limits));
    }
    for (const w of data.warnings || []) rows.push(h("div", { class: "hint warn" }, w));
  }
  const flow = (data.steps || []).flatMap((step, i) => [i ? h("div", { class: "flow-arrow", "aria-hidden": "true" }, "↓") : null,
    h("div", { class: "flow-step" }, step)]);
  box.replaceChildren(h("div", { class: "flow", "aria-label": "执行流程" }, flow), h("div", { class: "preview-info" }, rows));
}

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
  const templates = (await api("/api/templates").catch(() => ({}))).templates || {};
  let state = initDispatchState(templates, draft);

  // 1. 任务模板
  const template = h("select", { id: "dispatch-template", class: "full" }, h("option", { value: "" }, "自定义"),
    Object.entries(templates).map(([id, t]) => h("option", { value: id }, t.name || id)));
  const templateNote = h("div", { class: "hint", role: "status" });
  template.addEventListener("change", () => update(template.value ? applyTemplate(state, template.value) : { ...state, template: "" }));

  // 2. 执行模式：三张互斥单选卡片
  const modeInputs = {}, modeCardEls = {};
  const modeCards = Object.entries(DISPATCH_MODES).map(([key, m]) => {
    const input = h("input", { type: "radio", name: "dispatch-mode", value: key, class: "mode-radio" });
    input.addEventListener("change", () => { if (input.checked) update(setMode(state, key)); });
    modeInputs[key] = input;
    return modeCardEls[key] = h("label", { class: "mode-card", "data-mode": key }, input,
      h("span", { class: "mode-title" }, m.name, m.recommended ? h("span", { class: "pill pill-ok" }, "推荐") : null),
      m.lines.map((line) => h("span", { class: "mode-line" }, line)));
  });
  const modeNote = h("div", { class: "hint" });
  const modeRules = h("details", { class: "mode-rules" }, h("summary", {}, "模式规则说明"),
    Object.values(DISPATCH_MODES).map((m) => h("div", {}, h("strong", {}, m.name), h("ul", {}, m.rules.map((r) => h("li", {}, r))))));

  // 3. 角色分配
  const roleSel = {}, roleLock = {}, roleRows = {}, roleLabels = {};
  for (const role of Object.keys(ROLE_INFO)) {
    const sel = h("select", { id: `role-${role}`, class: "full" }, ROLE_OPTIONS[role].map(([v, label]) => h("option", { value: v }, label)));
    sel.addEventListener("change", () => {
      const wasDirect = isDirect(state);
      update(setRole(state, role, sel.value));
      if (role === "controller" || isDirect(state) !== wasDirect || (isDirect(state) && role === "worker")) loadDirs();
    });
    roleSel[role] = sel;
    roleLock[role] = h("span", { class: "role-lock" });
    roleLabels[role] = h("label", { for: `role-${role}` }, ROLE_INFO[role][0]);
    roleRows[role] = h("div", { class: "role-row" }, roleLabels[role], sel,
      h("span", { class: "role-desc muted" }, ROLE_INFO[role][1]), roleLock[role]);
  }
  const roleHint = h("div", { class: "hint" });

  // 4. 执行流程预览
  const previewBox = h("div", { class: "dispatch-preview", "aria-live": "polite" });

  // 5. 目标目录：下拉选择（来自“允许的工作目录”下一层的项目），最后一项“自定义路径”可以手填
  const cwd = h("input", { class: "full mono", value: draft.cwd || "", placeholder: "/Users/...", hidden: true });
  const cwdSel = h("select", { class: "mono" });
  const cwdInfo = h("div", { class: "hint" });
  const CUSTOM = "__custom__";
  let dirs = [], cwdMissing = false;
  const target = () => dispatchBody(state, {}).worker;
  const syncCwd = () => {
    const custom = cwdSel.value === CUSTOM;
    cwd.hidden = !custom;
    if (!custom) cwd.value = cwdSel.value;
    const d = dirs.find((x) => x.path === cwdSel.value);
    cwdInfo.classList.toggle("warn", custom && cwdMissing);
    cwdInfo.textContent = custom ? (cwdMissing ? `目录 ${cwd.value} 不存在（可能已被删除），请重新选择` : `必须在允许的工作目录内：${roots.join("、")}`)
      : d ? [d.git ? (d.worktree ? `git worktree · 分支 ${d.branch}` : `git 仓库 · 分支 ${d.branch || "?"}`) : "不是 git 仓库（不会做独立审查）",
             d.last_used ? `上次使用 ${fmtTime(d.last_used)}` : ""].filter(Boolean).join(" · ") : "";
    schedulePreview();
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
  const cwdLabel = h("span", {});

  // 6. 任务内容  7. 验收要求
  const PH = {
    kiro: "描述你要做成什么，主控会自己读项目、拆解、派发和验收。例如：\n给 agent-orchestrator 的任务列表页加一个按工作目录筛选的下拉框，并补测试。\n\n不清楚或需要你决定的地方，主控会停下来写在汇报里，不会自己猜。",
    other: "目标：\n相关文件：\n约束：\n验收标准：",
  };
  const HINT = {
    kiro: "像对同事一样描述目标即可；主控无人值守运行，中途不能向你提问",
    other: "worker 看不到其他上下文，请写清目标、相关文件、约束和验收标准；不会有人验收",
  };
  const prompt = h("textarea", { rows: 12, class: "mono" }, draft.prompt || "");
  const promptHint = h("span", {});
  prompt.addEventListener("change", schedulePreview);  // 自动路由按任务内容分类
  const acceptance = h("textarea", { rows: 4, class: "mono", placeholder: "可选：每行一条验收项，例如\n列表页支持按目录筛选\n新增测试通过" },
    Array.isArray(draft.acceptance) ? draft.acceptance.join("\n") : "");
  const acceptanceField = h("div", { class: "field" }, h("div", { class: "field-head" }, h("label", {}, "验收要求（可选，逐行）")),
    acceptance, h("div", { class: "hint" }, "主控按清单逐项给出证据，独立审查另行终审。空行会被忽略。"));

  // 8. 高级设置
  const timeout = h("input", { type: "number", min: 1, max: maxTimeout, value: draft.timeout_s ?? defTimeout });
  const retries = h("select", { "aria-label": "超时自动恢复" },
    ...[2, 1, 0].map(n => h("option", { value: String(n) }, n ? `最多 ${n} 次` : "关闭")));
  retries.value = String(draft.timeout_retries ?? 2);
  timeout.addEventListener("change", schedulePreview);

  const form = () => ({ cwd: cwd.value, prompt: prompt.value, timeout_retries: Number(retries.value),
    timeout_s: timeout.value === "" ? null : Number(timeout.value), acceptance: isDirect(state) ? [] : acceptanceLines(acceptance.value) });

  // 预览：与提交同一个请求体，过期的响应丢弃
  let last = { key: "", data: null }, seq = 0, timer = null;
  async function runPreview() {
    const body = dispatchBody(state, form()), key = JSON.stringify(body), mine = ++seq;
    let data;
    try { data = await api("/api/dispatch/preview", { method: "POST", body }); }
    catch (e) { data = { ok: false, error: "无法计算执行流程：" + e.message }; }
    if (mine === seq) { last = { key, data }; renderDispatchPreview(previewBox, data, isDirect(state)); syncSubmit(); }
    return { key, data };
  }
  function schedulePreview() { clearTimeout(timer); timer = setTimeout(runPreview, 250); }

  const scopeNote = h("div", { class: "hint" });
  const submit = h("button", { class: "primary", onclick: async () => {
    submit.disabled = true;
    try {
      const body = dispatchBody(state, form());
      const key = JSON.stringify(body);
      const checked = last.key === key ? last : await runPreview();
      if (checked.key !== key || !checked.data || checked.data.ok === false) {
        throw new Error((checked.data && checked.data.error) || "配置已变化，请确认执行流程后再派发");
      }
      const r = await api("/api/tasks", { method: "POST", body });
      toast("已派发：" + r.task_id);
      location.hash = `#/tasks/${encodeURIComponent(r.task_id)}`;
    } catch (e) { toast(e.message, true); submit.disabled = false; }
  } }, "提交任务");
  const syncSubmit = () => { submit.title = last.data && last.data.ok === false ? last.data.error : ""; };

  function render() {
    const direct = isDirect(state), locks = lockedRoles(state), tpl = templateStatus(state);
    template.value = state.template;
    templateNote.replaceChildren(...(tpl.modified ? [`已基于「${tpl.name}」修改，将按自定义派发，不计入该模板统计。`,
      h("button", { type: "button", class: "link", onclick: () => update(applyTemplate(state, state.template)) }, "恢复模板配置")]
      : state.template ? ["模板只预填配置，选择后仍可修改。"] : ["自定义配置。"]));
    for (const [key, input] of Object.entries(modeInputs)) {
      input.checked = !direct && key === state.mode;
      input.disabled = direct;
      modeCardEls[key].classList.toggle("selected", input.checked);
      modeCardEls[key].classList.toggle("disabled", direct);
    }
    modeNote.textContent = direct ? "直接派发执行者不经过主控，不适用执行模式。" : "";
    for (const role of Object.keys(ROLE_INFO)) {
      roleSel[role].value = state.roles[role];
      roleSel[role].disabled = locks[role] !== undefined;
      roleLock[role].textContent = locks[role] !== undefined ? "🔒 极致省额锁定" : "";
      roleLock[role].title = locks[role] !== undefined ? "极致省额模式固定使用 Kiro 主控与执行、百炼终审，不启用规划，避免消耗 Codex 额度" : "";
      roleRows[role].hidden = direct && (role === "planner" || role === "reviewer");
    }
    roleLabels.worker.textContent = direct ? "执行者（直接派发）" : "执行者";
    roleHint.textContent = direct ? "仅运行选定的执行者，不经过主控验收和独立审查。"
      : state.roles.worker === "random" ? "每个子任务独立随机选择可用执行者。"
      : state.roles.worker === "auto" ? "自动路由优先让 Kiro 编码，文档优先 WorkBuddy。" : "主控派发的子任务固定使用所选执行者，主控也可自行处理。";
    acceptanceField.hidden = direct;
    prompt.placeholder = PH[direct ? "other" : "kiro"];
    promptHint.textContent = HINT[direct ? "other" : "kiro"];
    cwdLabel.textContent = direct ? "工作目录" : "目标项目目录";
    scopeNote.textContent = state.roles.controller === "kiro" && !direct
      ? `Kiro ${scope === "target" ? "只能修改这个目录" : "可以修改所有允许的工作目录"}${readOnly.length ? `；只读参考：${readOnly.join("、")}` : ""}`
      : direct ? "直接派给 worker 不会经过验收。" : "主控可以派发子任务，项目改动会进入配置的验收流程。";
  }
  function update(next) { state = next; render(); renderDispatchPreview(previewBox, null); schedulePreview(); }

  const section = (title, ...children) => h("section", { class: "dispatch-section" }, h("h3", {}, title), ...children);
  root.append(pageHead("派发任务"),
    h("div", { class: "card form dispatch-form" },
      section("任务模板", template, templateNote),
      section("执行模式", h("div", { class: "mode-cards", role: "radiogroup", "aria-label": "执行模式" }, modeCards), modeNote, modeRules),
      section("Agent 角色分配", h("div", { class: "role-grid" }, Object.values(roleRows)), roleHint),
      section("实际执行流程", previewBox),
      h("div", { class: "field" }, h("div", { class: "field-head" }, h("label", {}, cwdLabel),
          h("button", { class: "link", type: "button", onclick: (ev) => { ev.preventDefault(); loadDirs(); } }, "刷新")),
        cwdSel, cwd, cwdInfo),
      h("div", { class: "field" }, h("div", { class: "field-head" }, h("label", {}, "任务内容")), prompt, h("div", { class: "hint" }, promptHint)),
      acceptanceField,
      h("details", { class: "adv" }, h("summary", {}, "高级设置"),
        h("div", { class: "field" }, h("div", { class: "field-head" }, h("label", {}, "单轮超时（秒）")), timeout),
        h("div", { class: "field" }, h("label", {}, "超时自动恢复"), retries,
          h("div", { class: "hint" }, `主控与执行者分别计次，单任务累计上限 ${maxTimeout} 秒，受预算限制。涉及付款、部署等不可重复操作时请关闭。`))),
      h("div", { class: "form-foot" }, scopeNote, h("span", { class: "spacer" }), submit)));
  render();
  renderDispatchPreview(previewBox, null);
  loadDirs();  // 目录加载完成后触发预览
}
