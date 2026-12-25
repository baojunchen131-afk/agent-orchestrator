"use strict";
// 主任务决策卡与全局待办。在 app.js 注册路由前引入。
// 文本只通过 h() 写入，不拼接 HTML。提交成功只表示服务器收下了答复。

const DC_STATE = Object.freeze({
  pending: "待答复",
  deferred: "已搁置",
  answered: "已答复",
  queued: "等待主控接收",
  dispatched: "已投递",
  failed: "投递失败",
  closed: "已关闭",
});

const DC_RANK = Object.freeze({ pending: 0, deferred: 1, failed: 2, answered: 3, queued: 3, dispatched: 4, closed: 5 });
const dcInflight = new Set();
const dcRequestIds = new Map();

function dcShowText(value) {
  if (value === null || value === undefined) return "";
  if (typeof value === "string") return value;
  if (typeof value === "number" || typeof value === "boolean") return String(value);
  try { return JSON.stringify(value, null, 2); } catch (_) { return String(value); }
}

// 汇报里的 Markdown 只做纯文本化（去掉 **、`、行首 #），内容始终以文本节点写入，不解析 HTML
function dcPlain(value) {
  return dcShowText(value).replace(/\*\*|__|`/g, "").replace(/^\s{0,3}#{1,6}\s+/gm, "");
}

const DC_BLOCKER = Object.freeze({ decision: "待业务决策", approval: "待操作授权", environment: "待环境配置", execution: "执行异常" });
const dcSelections = new Map();  // decision_id -> 选中的方案，供“一次提交”使用

function dcStateLabel(state) {
  if (typeof state === "string" && Object.prototype.hasOwnProperty.call(DC_STATE, state)) return DC_STATE[state];
  if (state === null || state === undefined || state === "") return "未知";
  return String(state);
}

function dcRevision(value) {
  if (typeof value === "number" && Number.isInteger(value)) return value;
  if (typeof value === "string" && /^-?\d+$/.test(value)) return Number(value);
  return null;
}

function dcTransient(err) {
  if (!err) return false;
  const msg = String(err.message || "");
  if (/^HTTP \d+/.test(msg)) return false;
  if (err.name === "TypeError" && /fetch|network|load failed/i.test(msg)) return true;
  return /failed to fetch|networkerror|network request failed|econnreset|etimedout|the network connection was lost/i.test(msg);
}

function dcBlock(label, value) {
  const text = dcShowText(value);
  if (!text.trim()) return null;
  return h("div", { class: "dc-block" },
    h("div", { class: "dc-k" }, label),
    h("div", { class: "dc-text" }, dcPlain(text)));
}

// 待环境配置：显示需要的目录和最近一次检测结果；修改配置后重新检测，通过才能按新配置重新派发
function dcEnvironment(item, button, go) {
  const paths = Array.isArray(item.paths) ? item.paths.filter((p) => typeof p === "string") : [];
  const pre = item.preflight && typeof item.preflight === "object" ? item.preflight : null;
  const checks = pre && Array.isArray(pre.checks) ? pre.checks : [];
  return h("div", { class: "dc-form dc-env" },
    paths.length ? h("div", { class: "dc-block" }, h("div", { class: "dc-k" }, "需要可写的目录"),
      h("ul", {}, paths.map((p) => h("li", { class: "mono" }, p)))) : null,
    pre ? h("div", { class: "dc-block" },
      h("div", { class: "dc-k" }, pre.ok ? "最近一次检测：已满足" : "最近一次检测：仍不满足"),
      h("ul", { class: "dc-checks" }, checks.map((c) => h("li", { class: c.ok ? "ok" : "bad" },
        (c.ok ? "✓ " : "✗ ") + dcShowText(c.name) + (c.detail ? "：" + dcShowText(c.detail) : "")))))
      : h("p", { class: "muted small" }, "还没有检测。修改配置后点“重新检测”。"),
    h("div", { class: "dc-actions" },
      h("a", { class: "btn", href: "#/config" }, "前往配置"),
      button("重新检测", "", () => go("recheck", "")),
      (() => { const b = button("按新配置重新派发", "primary", () => go("redispatch", ""));
        if (!(pre && pre.ok)) { b.disabled = true; b.title = "重新检测通过后才能派发"; } return b; })(),
      button("暂时搁置", "", () => go("defer", ""))));
}

function dcReport(data) {
  const src = data && typeof data === "object" ? data : {};
  const nested = src.decision && typeof src.decision === "object" ? src.decision : {};
  const state = src.state || nested.state || "";
  const error = dcShowText(src.error || nested.error || "");
  const label = dcStateLabel(state);
  if (error || state === "failed") {
    toast((state ? label : "未完成") + (error ? "：" + error : "：服务器未确认执行完成"), true);
    return;
  }
  if (state) toast("已提交。当前状态：" + label + "。还不能当作执行完成。");
  else toast("已提交。服务器没有返回状态，不能当作执行完成。");
}

async function dcPost(decisionId, body) {
  const path = "/api/decisions/" + encodeURIComponent(decisionId) + "/responses";
  let last;
  for (let attempt = 0; attempt < 2; attempt += 1) {
    try {
      return await api(path, { method: "POST", body });
    } catch (err) {
      last = err;
      if (attempt === 1 || !dcTransient(err)) throw err;
    }
  }
  throw last;
}

async function dcSubmit(item, action, answer, extra, reload, setBusy) {
  if (typeof item.decision_id !== "string" || item.decision_id === "") {
    toast("缺少决策编号", true);
    return;
  }
  if (typeof item.main_id !== "string" || item.main_id === "") {
    toast("缺少主任务编号", true);
    return;
  }
  const revision = dcRevision(item.revision);
  if (revision === null) {
    toast("决策版本无效，请刷新", true);
    return;
  }
  if (dcInflight.has(item.decision_id)) return;
  if (typeof crypto === "undefined" || !crypto || typeof crypto.randomUUID !== "function") {
    toast("无法生成请求编号，已取消提交", true);
    return;
  }
  const key = revision + ":" + item.decision_id + "\0" + action + "\0" + answer + "\0" + (extra?.scope || "session");
  if (!dcRequestIds.has(key)) dcRequestIds.set(key, crypto.randomUUID());
  const body = {
    main_id: item.main_id,
    revision,
    request_id: dcRequestIds.get(key),
    action,
    answer,
  };
  // 添加决策范围（L3 不传 scope，由后端强制设为 session）
  if (extra && extra.scope && item.level !== "L3") {
    body.scope = extra.scope;
  }
  if (extra && extra.confirmed === true) body.confirmed = true;
  dcInflight.add(item.decision_id);
  setBusy(true);
  let data;
  try {
    data = await dcPost(item.decision_id, body);
  } catch (err) {
    toast((err && err.message) || "提交失败", true);
    setBusy(false);
    dcInflight.delete(item.decision_id);
    return;
  }
  dcRequestIds.delete(key);
  dcReport(data);
  if (data?.memory_warning) toast(data.memory_warning, true);
  try {
    if (typeof reload === "function") await reload();
  } catch (err) {
    toast((err && err.message) || "已提交，刷新失败，请手动刷新", true);
  } finally {
    dcInflight.delete(item.decision_id);
  }
}

function dcCard(item, reload, index) {
  if (!item || typeof item !== "object") return h("p", { class: "warn" }, "有一条决策无法显示");
  const level = item.level === "L2" || item.level === "L3" ? item.level : "other";
  const knownState = typeof item.state === "string" && Object.prototype.hasOwnProperty.call(DC_STATE, item.state);
  const state = knownState ? item.state : "other";
  const open = state === "pending" || state === "deferred" || state === "failed";
  const l3 = level === "L3";
  const options = Array.isArray(item.options) ? item.options.filter((opt) => typeof opt === "string") : [];
  const buttons = [];
  let selected = "";
  let confirmBox = null;
  const setBusy = (on) => { for (const btn of buttons) btn.disabled = on; };
  const go = (action, answer, extra) => dcSubmit(item, action, answer, extra, reload, setBusy);
  const button = (label, className, onClick) => {
    const btn = h("button", { type: "button", class: className || undefined, onclick: () => onClick() }, label);
    buttons.push(btn);
    return btn;
  };

  const note = state === "deferred" ? "已搁置，可以继续处理。搁置不是同意。"
    : state === "queued" ? "答复已保存，等待当前主控领取或本轮结束后自动续跑。"
    : state === "answered" ? "答复已记录，还不能当作执行完成。"
    : state === "dispatched" ? "已交给主控，还不能当作执行完成。"
    : state === "failed" ? "投递失败。重新投递后仍以服务器状态为准。"
    : "";

  let controls = null;
  const env = item.blocker === "environment";
  if (env && open && state !== "failed") {
    controls = dcEnvironment(item, button, go);
  } else if (state === "failed") {
    controls = button("重新投递", "primary", () => go("retry", dcShowText(item.answer).trim()));
  } else if (open) {
    const draft = h("textarea", {
      rows: "3",
      placeholder: l3 ? "请手写明确授权，写明允许执行的操作" : "补充说明、追问或拒绝理由",
    });
    const text = () => draft.value.trim();
    // 决策范围选择（L3 不显示）
    const scopeSelect = l3 ? null : h("select", { class: "dc-scope" },
      h("option", { value: "task" }, "本任务有效"),
      h("option", { value: "project" }, "本项目有效"),
      h("option", { value: "session", selected: true }, "仅本次"),
    );
    const getScope = () => scopeSelect ? scopeSelect.value : "session";
    const actions = [];
    // 历史匹配决策显示
    if (!l3 && item.matched_decision) {
      const md = item.matched_decision;
      const scopeText = md.scope === "project" ? "本项目" : md.scope === "task" ? "本任务" : "仅本次";
      actions.push(h("div", { class: "dc-matched" },
        h("div", { class: "dc-k" }, "历史建议"),
        h("div", { class: "dc-text" }, md.answer),
        h("div", { class: "muted small" }, `来源：${md.source === "user" ? "用户决策" : "主控建议"} · 范围：${scopeText} · 来自 ${md.main_id || "历史记录"} · 有效至 ${new Date(md.expires_at * 1000).toLocaleString()}`),
        button("填入建议", "", () => { draft.value = md.answer; }),
        button("撤销记忆", "", async () => {
          try { await api("/api/preferences/" + encodeURIComponent(md.id), {method:"DELETE"}); await reload(); }
          catch (e) { toast(e.message, true); }
        })));
    }
    if (!l3 && dcShowText(item.recommendation).trim()) {
      actions.push(button("采纳建议", "primary", () => go("accept", dcShowText(item.recommendation).trim(), { scope: getScope() })));
    }
    if (!l3 && options.length) {
      actions.push(h("fieldset", { class: "dc-options" },
        h("legend", {}, "可选方案"),
        options.map((opt) => h("label", { class: "dc-option" },
          h("input", {
            type: "radio",
            name: "dc-" + index + "-" + item.decision_id,
            onchange: () => { selected = opt; dcSelections.set(item.decision_id, opt); },
          }),
          opt)),
        h("p", { class: "muted small" }, "选中一项后再提交。"),
        button("提交所选方案", "", () => {
          if (!selected) { toast("请先选择一个方案", true); return; }
          return go("choose", selected, { scope: getScope() });
        })));
    } else if (options.length) {
      actions.push(h("div", { class: "dc-block" },
        h("div", { class: "dc-k" }, "可选方案"),
        h("ul", { class: "dc-options" }, options.map((opt) => h("li", {}, opt)))));
    }
    if (l3) {
      confirmBox = h("input", { type: "checkbox" });
      actions.push(h("p", { class: "dc-note" }, "操作审批不能一键采纳或点选。请手写授权并勾选确认。拒绝、追问或搁置不会执行。"));
      actions.push(h("label", { class: "dc-check" }, confirmBox, "我确认授权执行上面写明的操作"));
    }
    actions.push(draft);
    // 范围选择放在文本框下面
    if (scopeSelect) {
      actions.push(h("div", { class: "dc-scope-row" },
        h("span", { class: "muted small" }, "决策有效期："), scopeSelect));
    }
    actions.push(h("div", { class: "dc-actions" },
      l3
        ? button("提交授权", "primary", () => {
          if (!text()) { toast("请手写明确授权", true); return; }
          if (!confirmBox.checked) { toast("请勾选确认授权", true); return; }
          return go("answer", text(), { confirmed: true });
        })
        : button("提交说明", "", () => {
          if (!text()) { toast("请填写内容", true); return; }
          return go("answer", text(), { scope: getScope() });
        }),
      button("追问", "", () => {
        if (!text()) { toast("请填写追问", true); return; }
        return go("ask", text());
      }),
      button("拒绝", "danger", () => go("reject", text())),
      button("暂时搁置", "", () => go("defer", ""))));
    controls = h("div", { class: "dc-form" }, actions);
  } else if (options.length) {
    controls = h("div", { class: "dc-block" },
      h("div", { class: "dc-k" }, "可选方案"),
      h("ul", { class: "dc-options" }, options.map((opt) => h("li", {}, opt))));
  }

  return h("article", {
    class: "card dc-card dc-" + level + " dc-" + state,
    "data-level": level,
    "data-state": state,
  },
    h("div", { class: "dc-meta" },
      h("span", { class: "pill" + (l3 ? " pill-bad" : " pill-warn"), "data-blocker": item.blocker || "" },
        DC_BLOCKER[item.blocker] || (level === "other" ? "未分级" : (level === "L3" ? "待操作授权" : "待业务决策"))),
      level !== "other" ? h("span", { class: "muted small" }, level) : null,
      h("span", { class: "pill" + (state === "failed" ? " pill-bad" : state === "pending" || state === "deferred" ? " pill-warn" : "") }, dcStateLabel(item.state)),
      dcRevision(item.revision) !== null ? h("span", { class: "muted small" }, "修订 " + dcRevision(item.revision)) : null),
    dcShowText(item.main_title).trim() ? h("div", { class: "dc-task muted small" }, dcPlain(item.main_title).trim()) : null,
    h("h3", {}, dcPlain(item.question).trim() || "未填写问题"),
    item.previous && dcShowText(item.previous.answer).trim()
      ? h("p", { class: "dc-note" }, "上一轮已确认：" + dcPlain(item.previous.answer)
        + (item.level === "L3" || env ? "。操作授权和配置需要重新确认。" : "")) : null,
    h("div", { class: "dc-links" },
      typeof item.main_id === "string" && item.main_id
        ? h("a", { href: "#/main/" + encodeURIComponent(item.main_id) + "/decisions" }, dcPlain(item.main_title).trim() || item.main_id)
        : null,
      typeof item.task_id === "string" && item.task_id
        ? h("a", { href: "#/tasks/" + encodeURIComponent(item.task_id) }, "查看执行")
        : null),
    note ? h("p", { class: "dc-note" }, note) : null,
    Array.isArray(item.confirmed) && item.confirmed.length ? h("div", { class: "dc-block" }, h("div", { class: "dc-k" }, "已确认的决定"),
      h("ul", {}, item.confirmed.map((c) => h("li", {}, dcPlain(c.answer) + " ← " + dcPlain(c.question))))) : null,
    (item.sources || []).map(tid => h("a", {href: "#/tasks/" + encodeURIComponent(tid)}, "子任务上报 " + tid)),
    dcBlock("证据", item.evidence),
    dcBlock("已尝试", item.tried),
    dcBlock("影响", item.impact),
    dcBlock("建议", item.recommendation),
    dcBlock("理由", item.reason),
    dcBlock("已记录答复", item.answer),
    Array.isArray(item.report_notes) && item.report_notes.length
      ? h("details", { class: "dc-notes" }, h("summary", {}, "主控汇报原文（" + item.report_notes.length + " 段）"),
        item.report_notes.map((t) => h("pre", { class: "dc-text" }, dcShowText(t)))) : null,
    item.error ? h("p", { class: "bad dc-error" }, dcShowText(item.error)) : null,
    dcShowText(item.resume_id).trim() ? h("p", { class: "muted small" }, "续跑 " + dcShowText(item.resume_id).trim()) : null,
    controls);
}

function renderDecisions(items, reload) {
  if (!Array.isArray(items)) return h("p", { class: "warn" }, "决策数据无效");
  if (!items.length) return h("p", { class: "muted dc-empty" }, "没有待处理的决策。");
  const ordered = items.map((item, index) => ({ item, index }))
    .sort((a, b) => (DC_RANK[a.item && a.item.state] ?? 6) - (DC_RANK[b.item && b.item.state] ?? 6) || a.index - b.index);
  const cards = ordered.map(({ item, index }) => dcCard(item, reload, index));
  return h("div", { class: "dc-list" }, dcGroupBars(items, reload), cards);
}

// 同一主任务有多张可点选的业务决策卡时，提供一次提交（后端逐项记录，L3 与环境卡不在此列）
function dcGroupBars(items, reload) {
  const groups = new Map();
  for (const item of items) {
    if (!item || item.state !== "pending" || item.level === "L3" || item.blocker === "environment" || !item.main_id) continue;
    if (!Array.isArray(item.options) || !item.options.length) continue;
    if (!groups.has(item.main_id)) groups.set(item.main_id, []);
    groups.get(item.main_id).push(item);
  }
  return [...groups.entries()].filter(([, g]) => g.length > 1).map(([main, group]) => {
    const btn = h("button", { type: "button", class: "primary", onclick: async () => {
      const missing = group.filter((i) => !dcSelections.has(i.decision_id));
      if (missing.length) { toast(`还有 ${missing.length} 项没有选择方案`, true); return; }
      btn.disabled = true;
      try {
        const answers = group.map((i) => ({ decision_id: i.decision_id, revision: dcRevision(i.revision), action: "choose",
          answer: dcSelections.get(i.decision_id) }));
        await api("/api/main-tasks/" + encodeURIComponent(main) + "/responses",
          { method: "POST", body: { answers, request_id: crypto.randomUUID() } });
        toast("已一次提交 " + group.length + " 项");
        group.forEach((i) => dcSelections.delete(i.decision_id));
        await reload();
      } catch (e) { toast((e && e.message) || "提交失败", true); btn.disabled = false; }
    } }, `一次提交这 ${group.length} 项`);
    return h("div", { class: "card dc-group", "data-main": main },
      h("span", {}, dcPlain(group[0].main_title || main) + `：${group.length} 项相关决策，可逐项选择后一次提交`), btn);
  });
}

function viewDecisions() {
  if (typeof app === "undefined" || !app) {
    toast("页面还没准备好", true);
    return;
  }
  const box = h("div", { class: "dc-page" });
  let ticket = 0;
  async function reload() {
    const mine = ++ticket;
    try {
      const data = await api("/api/decisions");
      if (mine !== ticket) return;
      if (!data || !Array.isArray(data.decisions)) {
        box.replaceChildren(h("p", { class: "warn" }, "待办数据无效"));
        return;
      }
      box.replaceChildren(renderDecisions(data.decisions, reload));
    } catch (err) {
      if (mine !== ticket) return;
      box.replaceChildren(h("p", { class: "warn" }, (err && err.message) || "待办加载失败"));
    }
  }
  if (typeof app.replaceChildren === "function") app.replaceChildren();
  app.append(
    pageHead("待办决策", "提交后以服务器返回的状态和错误为准。",
      h("button", { type: "button", onclick: () => reload() }, "刷新")),
    box);
  return reload();
}

globalThis.renderDecisions = renderDecisions;
globalThis.viewDecisions = viewDecisions;
