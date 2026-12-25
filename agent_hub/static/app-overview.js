"use strict";
// 总览：执行者状态、统计与工作环境。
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
  // 待办数与待办页、主任务详情同源（后端同一聚合结果）
  const todo = Number.isInteger(data.decisions_open) && data.decisions_open > 0
    ? h("a", { class: "card warn overview-todo", href: "#/decisions", "data-testid": "overview-todo" }, `需要你处理 ${data.decisions_open} 项`) : null;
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
    ...(todo ? [todo] : []),
    h("div", { class: "grid grid-3" }, agentCard("kiro"), agentCard("codex"), agentCard("claude"), agentCard("dsh"), agentCard("workbuddy")),
    h("div", { class: "grid grid-2" }, chart, envCard),
    renderTemplateStats(data.stats));
}
