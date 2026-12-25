"use strict";
// 任务模板统计与编辑。
// ---------- 任务模板 ----------
const TEMPLATE_ORDER = ["daily-coding", "simple-task", "complex-codex-plan", "complex-kiro", "complex-refactor",
  "bug-fix", "code-review", "docs", "economy"];
const ROLE_CN = { kiro: "Kiro", codex: "Codex", claude: "百炼", dsh: "DSH", workbuddy: "WorkBuddy",
  auto: "自动选择", random: "随机选择", none: "不启用" };
const MODE_CN = { standard: "标准模式", economy: "节省模式", saver: "极致省额" };
const MODE_PILL = { economy: "节省", saver: "极致省额" };
const TEMPLATE_CHOICES = {
  planner: ["none", "codex", "claude", "auto"],
  controller: ["kiro", "codex", "claude"],
  preferred_worker: ["auto", "random", "kiro", "codex", "claude", "dsh", "workbuddy"],
  reviewer: ["auto", "claude", "codex"],
};
const TEMPLATE_DEFAULTS = { planner: "none", controller: "kiro", preferred_worker: "auto", reviewer: "auto" };
const TEMPLATE_SAVER_LOCK = { planner: "none", controller: "kiro", preferred_worker: "kiro", reviewer: "claude" };
const ROLE_FIELDS = [["planner", "规划者"], ["controller", "主控"], ["preferred_worker", "执行者"], ["reviewer", "裁判"]];

// 旧数据只有 economy 时按它推导 mode
function templateEditMode(t) {
  if (MODE_CN[t.mode]) return t.mode;
  return t.economy === true ? "economy" : "standard";
}

// 下拉：当前值不在选项里时补一项，避免显示空白
function templateSelect(choices, labels, current) {
  const values = choices.includes(current) ? choices : [...choices, current];
  const sel = h("select", { class: "full" },
    values.map((v) => h("option", { value: v, selected: v === current }, labels[v] || v)));
  sel.value = current;
  return sel;
}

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
          h("td", {}, t.delivery_rate != null ? `${Math.round(t.delivery_rate * 100)}%` : "-"),
          h("td", {}, t.failure_rate == null ? "-" : Math.round(t.failure_rate * 100) + "%"),
          h("td", {}, t.rework_count || 0),
          h("td", { class: "mono" }, t.executions > t.cost_unknown_count ? `$${Number(t.cost_usd_known || 0).toFixed(4)}` : "-"),
          h("td", {}, t.cost_unknown_count ? h("span", { class: "muted" }, `${t.cost_unknown_count} 项未知`) : "-"));
      }))),
    h("div", { class: "card-head", style: "margin-top: 16px" }, h("h4", {}, "极致省额模式统计")),
    h("div", { class: "stats" },
      stat(saverStats.total || 0, "总任务数"),
      stat(saverStats.passed || 0, "通过"),
      stat(saverStats.failed || 0, "失败"),
      stat(saverStats.rework_count || 0, "返工次数"),
      stat(saverStats.executions > saverStats.cost_unknown_count ? `$${Number(saverStats.cost_usd_known || 0).toFixed(4)}` : "-", "已知费用"),
      stat(saverStats.cost_unknown_count ? `${saverStats.cost_unknown_count} 项` : "无", "未知用量")));
}

function renderTemplates(box, templates, reload) {
  const section = h("section", { class: "card" },
    h("h3", {}, "任务模板"),
    h("p", { class: "muted section-desc" }, "派发任务时可选择模板，系统会自动填充配置。模板保存在 settings.home/templates.json。"));

  const rows = TEMPLATE_ORDER.map((id) => {
    const t = templates[id] || {};
    const nameInput = h("input", { class: "full", value: t.name || id });
    const descInput = h("input", { class: "full", value: t.description || "" });
    const modeSel = templateSelect(Object.keys(MODE_CN), MODE_CN, templateEditMode(t));
    const roles = {};
    for (const [key] of ROLE_FIELDS) {
      const current = typeof t[key] === "string" && t[key] ? t[key] : TEMPLATE_DEFAULTS[key];
      roles[key] = templateSelect(TEMPLATE_CHOICES[key], ROLE_CN, current);
    }
    const lockNote = h("span", { class: "muted", hidden: true }, "极致省额锁定");
    const head = h("div", { class: "template-head" });
    let beforeSaver = null;  // 切到极致省额前的角色选择，切回时恢复

    const syncHead = () => {
      const pill = MODE_PILL[modeSel.value];
      head.replaceChildren(h("code", {}, id), ...(pill ? [h("span", { class: "pill pill-ok" }, pill)] : []));
    };
    const syncMode = () => {
      const saver = modeSel.value === "saver";
      if (saver && !beforeSaver) {
        beforeSaver = {};
        for (const [key, sel] of Object.entries(roles)) beforeSaver[key] = sel.value;
      }
      for (const [key, sel] of Object.entries(roles)) {
        if (saver) sel.value = TEMPLATE_SAVER_LOCK[key];
        else if (beforeSaver) sel.value = beforeSaver[key];
        sel.disabled = saver;
      }
      if (!saver) beforeSaver = null;
      lockNote.hidden = !saver;
      syncHead();
    };
    modeSel.onchange = syncMode;
    // 初始即为极致省额时只锁定，不记录切换前选择
    const initialSaver = modeSel.value === "saver";
    for (const sel of Object.values(roles)) sel.disabled = initialSaver;
    lockNote.hidden = !initialSaver;
    syncHead();

    const saveBtn = h("button", {}, "保存");
    saveBtn.onclick = async () => {
      saveBtn.disabled = true;
      try {
        await api(`/api/templates/${id}`, {
          method: "PUT",
          body: {
            name: nameInput.value,
            description: descInput.value,
            mode: modeSel.value,
            planner: roles.planner.value,
            controller: roles.controller.value,
            preferred_worker: roles.preferred_worker.value,
            reviewer: roles.reviewer.value,
          }
        });
        toast("已保存");
      } catch (e) { toast(e.message, true); }
      finally { saveBtn.disabled = false; }
    };

    return h("div", { class: "template-row" },
      head,
      h("div", { class: "grid grid-2" },
        h("div", { class: "field" }, h("label", {}, "名称"), nameInput),
        h("div", { class: "field" }, h("label", {}, "描述"), descInput)),
      h("div", { class: "field" }, h("label", {}, "执行模式"), modeSel, lockNote),
      h("div", { class: "grid grid-2" },
        ROLE_FIELDS.map(([key, label]) => h("div", { class: "field" }, h("label", {}, label), roles[key]))),
      h("div", { class: "row" }, h("span", { class: "spacer" }), saveBtn));
  });

  box.replaceChildren(section, ...rows);
}
