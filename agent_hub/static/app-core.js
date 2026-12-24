"use strict";
// 公共工具：访问令牌、元素构造、接口请求、提示、格式化与通用展示组件。

// ---------- token ----------
(function captureToken() {
  const m = location.hash.match(/token=([A-Za-z0-9_\-]+)/);
  if (m) {
    localStorage.setItem("agentHubToken", m[1]);
    const r = location.hash.match(/[&]r=(\/[A-Za-z0-9_\-\/]*)/);
    history.replaceState(null, "", location.pathname + "#" + (r ? r[1] : "/overview"));
  }
})();
const TOKEN = () => localStorage.getItem("agentHubToken") || "";

// ---------- 工具函数 ----------
function h(tag, attrs, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === undefined || v === null || v === false) continue;
    if (k === "class") el.className = v;
    else if (k === "style") el.style.cssText = v;  // CSSOM 赋值不受 CSP style-src 限制
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "value") el.value = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children.flat()) {
    if (c === null || c === undefined || c === false) continue;
    el.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return el;
}

async function api(path, opts = {}) {
  const init = { method: opts.method || "GET", headers: { Authorization: "Bearer " + TOKEN() } };
  if (opts.body !== undefined) {
    init.headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(opts.body);
  }
  const res = await fetch(path, init);
  let data = {};
  try { data = await res.json(); } catch (_) { /* 非 JSON */ }
  if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
  return data;
}

// 逐行验收清单：每行一项，去掉空行
function acceptanceLines(text) {
  return String(text || "").split(/\r?\n/).map((x) => x.trim()).filter(Boolean);
}
function acceptanceTexts(acc) {
  return Array.isArray(acc && acc.items) ? acc.items.map((i) => String((i && i.text) || "").trim()).filter(Boolean) : [];
}
// 继续主控时的请求体：清单有修改才带 acceptance 与原因；无修改不传
function continueBody(prompt, original, text, reason) {
  const body = { prompt };
  const next = acceptanceLines(text);
  if (next.length === original.length && next.every((x, i) => x === original[i])) return body;
  if (!String(reason || "").trim()) throw new Error("修改验收清单须填写原因");
  return { ...body, acceptance: next, acceptance_reason: String(reason).trim() };
}

let toastTimer;
function toast(msg, isError) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.className = isError ? "error" : "";
  el.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (el.hidden = true), isError ? 6000 : 2500);
}

const fmtTime = (ts) => (ts ? new Date(ts * 1000).toLocaleString("zh-CN", { hour12: false }) : "-");
const fmtShort = (ts) => {
  if (!ts) return "-";
  const d = new Date(ts * 1000), p = (n) => String(n).padStart(2, "0");
  return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
};
const shortPath = (path) => { const parts = (path || "").split("/").filter(Boolean); return parts.length > 2 ? "…/" + parts.slice(-2).join("/") : path; };
const fmtDur = (s) => {
  if (s === null || s === undefined) return "-";
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  return m < 60 ? `${m}m${Math.round(s % 60)}s` : `${Math.floor(m / 60)}h${m % 60}m`;
};
const STATUS_CN = { running: "运行中", succeeded: "成功", failed: "失败", timeout: "超时", cancelled: "已取消", lost: "丢失" };
const DELIVERY_CN = {validating:"测试中", reviewing:"审查中", fixing:"修复中", needs_human:"待人工处理",
  unverified:"未验收", reviewed:"审查通过（未测试）", rejected:"审查未通过", passed:"验收通过"};
const deliveryBadge = t => DELIVERY_CN[t.delivery]
  ? h("span", {class: "badge s-" + (t.delivery === "passed" ? "succeeded" :
      t.delivery === "rejected" ? "failed" : "running")}, DELIVERY_CN[t.delivery])
  : badge(t.delivery || t.status);
const badge = (s) => h("span", { class: `badge s-${s}` }, STATUS_CN[s] || s);
// 键值网格：每一项都包成元素，否则相邻的纯文本会合并成一个格子，造成错位
const kv = (...items) => h("div", { class: "kv" },
  items.flat().filter((x) => x !== null && x !== undefined).map((x) => (x instanceof Node ? x : h("span", {}, x))));
const SOURCE_CN = (t) => (t.source === "web" ? "网页" : t.source === "verify" ? "手动验证" : t.source === "review" ? "独立审查" : t.source === "plan" ? "规划完成后由 Hub 启动" : t.source === "autofix" ? `自动修复 第 ${t.fix_round || "?"} 轮` : t.parent_id ? "主控派发" : "MCP");
const stat = (value, label) => h("div", { class: "stat" }, h("div", { class: "stat-v" }, value), h("div", { class: "stat-l" }, label));
function pageHead(title, desc, ...actions) {
  return h("div", { class: "page-head" },
    h("div", {}, h("h2", {}, title), desc ? h("p", { class: "muted" }, desc) : null),
    h("div", { class: "row" }, ...actions));
}
// ID 单元格：显示缩写，悬停看完整值，点击复制完整值（不触发整行跳转）
function idCell(full, short) {
  return h("span", { class: "id-cell mono small", title: `${full}\n点击复制`, onclick: async (ev) => {
    ev.stopPropagation();
    try { await navigator.clipboard.writeText(full); toast("已复制：" + full); }
    catch (_) { toast(full); }
  } }, short);
}
const workerTag = (w) => h("span", { class: `w-${w}` }, w);
