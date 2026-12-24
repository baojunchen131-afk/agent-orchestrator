"use strict";
// 派发页：主控与执行者、模板、验收清单、目录选择和提交。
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
