"use strict";
// 千机工作区：列出千机管理的开发、审查、验收副本与临时目录，查看盘点结果，归档、删除原目录、恢复、保留。
// 每个写操作都需要确认；删除原目录只对已归档并校验通过的工作区开放。
// ---------- 工作区 ----------
const WS_STATE = { active: "使用中", released: "已释放", archived: "已归档", removed: "原目录已删除" };
const wsSize = (n) => !Number.isFinite(n) ? "-" : n > 1 << 30 ? (n / (1 << 30)).toFixed(1) + " GB" : n > 1 << 20 ? (n / (1 << 20)).toFixed(1) + " MB" : Math.ceil(n / 1024) + " KB";

function wsRow(w, kinds, reload) {
  const info = w.info || {};
  const act = (label, action, body, confirmText, cls) => h("button", { type: "button", class: cls || "", onclick: async () => {
    if (confirmText && !confirm(confirmText)) return;
    try { await api(`/api/workspaces/${encodeURIComponent(w.id)}/${action}`, { method: "POST", body: body || {} }); toast(label + "完成"); reload(); }
    catch (e) { toast(e.message, true); }
  } }, label);
  const buttons = [];
  if (w.state === "active" || w.state === "released") {
    buttons.push(h("button", { type: "button", onclick: async () => {
      try {  // 先取预览（含完整清单摘要），执行时核对预览之后没有变化
        const { workspace: pv } = await api(`/api/workspaces/${encodeURIComponent(w.id)}/preview`, { method: "POST", body: {} });
        if (!confirm(`归档 ${w.path}？\n会打包并校验，原目录保留。` + (w.reasons.length ? "\n注意：" + w.reasons.join("；") : ""))) return;
        await api(`/api/workspaces/${encodeURIComponent(w.id)}/archive`, { method: "POST", body: { confirm_state: pv } });
        toast("归档完成"); reload();
      } catch (e) { toast(e.message, true); }
    } }, "归档"));
    buttons.push(act(w.keep ? "取消保留" : "保留", "keep", { keep: !w.keep }));
  }
  if (w.state === "archived") buttons.push(act("删除原目录", "remove", { confirmed: true }, `删除原目录 ${w.path}？\n归档已校验，删除前会再次核对目录未变化。此操作不可撤销。`, "danger"));
  if (w.state === "archived" || w.state === "removed") buttons.push(act("恢复", "restore", {}, w.state === "removed" ? `从归档恢复到 ${w.path}？` : null));
  return h("tr", { "data-workspace": w.id },
    h("td", { class: "mono small", title: w.path }, shortPath(w.path)),
    h("td", {}, kinds[w.kind] || w.kind),
    h("td", { class: "small" }, w.main_id ? h("a", { href: "#/main/" + encodeURIComponent(w.main_id) }, w.main_id.slice(-6)) : "-",
      w.purpose ? h("div", { class: "muted" }, w.purpose) : null),
    h("td", {}, WS_STATE[w.state] || w.state, w.keep ? h("span", { class: "pill" }, "保留") : null),
    h("td", { class: "nowrap" }, wsSize(info.size)),
    h("td", { class: "nowrap muted small" }, fmtShort(w.created_at), h("div", {}, fmtShort(info.mtime || w.last_used))),
    h("td", { class: "small" }, info.git ? `${(info.dirty || []).length} 项未提交 · ${info.unpushed ?? "?"} 个独有提交` : "非 Git"),
    h("td", { class: "small" }, w.reclaimable ? h("span", { class: "pill pill-ok" }, "可清理") : (w.reasons || []).join("；") || "-"),
    h("td", { class: "nowrap" }, buttons));
}

function viewWorkspaces() {
  const box = h("div");
  app.append(pageHead("工作区", "千机管理的开发、审查、验收副本与临时目录。正式项目目录不在这里列出，也不会被清理。",
    h("button", { type: "button", onclick: () => load() }, "刷新")), box);
  async function load() {
    try {
      const data = await api("/api/workspaces");
      if (!data.root) { box.replaceChildren(h("div", { class: "card warn" }, "尚未配置千机工作根目录。", h("a", { href: "#/config" }, "前往配置"))); return; }
      box.replaceChildren(h("p", { class: "muted small" }, "根目录：" + data.root + " · 归档目录只读，不作为派发目标"),
        h("div", { class: "card flush" }, h("table", {},
          h("thead", {}, h("tr", {}, ["位置", "用途", "主任务", "状态", "占用", "创建 / 最后使用", "Git", "能否清理", "操作"].map((x) => h("th", { class: "nowrap" }, x)))),
          h("tbody", {}, data.workspaces.length ? data.workspaces.map((w) => wsRow(w, data.kinds, load))
            : h("tr", {}, h("td", { colspan: 9, class: "muted", "data-testid": "workspaces-empty" }, "还没有登记的工作区"))))),
        (data.legacy || []).length ? h("div", { class: "card" }, h("h3", {}, "历史归档（只读）"),
          h("ul", {}, data.legacy.map((b) => h("li", { "data-legacy": b.batch }, b.error ? `${b.batch}：${b.error}`
            : `${b.batch}：${b.repositories} 个目录，现存 ${b.present} 个 · 来源 ${b.source || "-"}`)))) : null);
    } catch (e) { box.replaceChildren(h("div", { class: "card bad" }, e.message)); }
  }
  load();
}
