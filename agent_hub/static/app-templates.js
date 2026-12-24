"use strict";
// 任务模板统计与编辑。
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
