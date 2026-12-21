"use strict";
window.ChangeManager = (() => {
  async function showDialog(mainId) {
    const base = "/api/main-tasks/" + encodeURIComponent(mainId) + "/changes";
    const dialog = h("dialog", {class:"card"});
    const close = () => dialog.close();
    dialog.addEventListener("close", () => dialog.remove());
    const status = h("p", {role:"status"});
    const body = h("div");
    dialog.append(h("h3", {}, "追加需求"), body, status, h("button", {onclick:close}, "关闭"));
    document.body.append(dialog);
    dialog.showModal();
    const action = (name, fn) => {
      const btn = h("button", {type:"button", onclick:async () => {
        btn.disabled = true;
        try { await fn(); } catch(e) {status.textContent = e.message;}
        finally {btn.disabled = false;}
      }}, name);
      return btn;
    };
    const preview = item => {
      const path = base + "/" + encodeURIComponent(item.id);
      const cost = item.cost_estimate;
      body.replaceChildren(h("pre", {class:"md-summary"}, item.diff),
        h("p", {}, "预计增加 1 轮主控与 1 次终审，可能返工 " + cost.possible_rework + " 项。实际费用未知。"),
        h("p", {}, "受影响任务 " + (item.affected_units.join("、") || "无")),
        h("p", {}, "需核验 " + (item.invalidated_acceptance_items.join("、") || "新增需求")),
        h("p", {}, "历史证据保留 " + (item.preserved_acceptance_items.join("、") || "无")),
        action("确认追加", async () => {
          const r = await api(path+"/confirm",{method:"POST",body:{}});
          body.replaceChildren();
          status.textContent = "v" + r.version + " 已确认。当前主控正常收尾后自动续接。";
        }),
        action("撤销提案", async () => {await api(path+"/reject",{method:"POST",body:{}});close();}));
    };
    try {
      const {pending} = await api(base+"/pending");
      if (pending) return preview(pending);
      const text = h("textarea", {placeholder:"新增要求或验收标准，可注明受影响的验收项编号"});
      const reason = h("textarea", {placeholder:"变更原因"});
      body.replaceChildren(text, reason, action("预览影响", async () => {
        preview(await api(base,{method:"POST",body:{requirement_text:text.value,reason:reason.value}}));
      }));
    } catch(e) {status.textContent = e.message;}
  }
  return {showDialog};
})();
