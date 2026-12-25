"use strict";
// 派发页配置状态：模板、执行模式、角色集中管理，不操作 DOM。
// 优先级：后端安全与身份限制（预览接口返回） > 执行模式强制约束 > 用户手动选择 > 模板预填 > 系统默认。

const DISPATCH_MODES = {
  standard: { name: "标准模式", lines: ["自由配置角色", "适合复杂任务"], economy: false, saver: false,
    rules: ["沿用全局预算和项目预算", "允许自由选择 Agent", "不额外限制派发次数"] },
  economy: { name: "节省模式", lines: ["最多派发两次", "自动修复一次"], economy: true, saver: false,
    rules: ["整条任务链最多派发两次子任务", "自动修复最多一次", "Codex 使用低推理强度",
      "全局或项目预算更严格时以更严格的为准"] },
  saver: { name: "极致省额", lines: ["Kiro 主控执行", "百炼独立终审", "不使用 Codex"], economy: false, saver: true,
    recommended: true,
    rules: ["锁定 Kiro 主控、Kiro 执行、claude-bailian 裁判", "不启用独立规划阶段，禁止隐式调用 Codex",
      "保留 Kiro 多子任务拆解和并行", "不套用节省模式的两次派发限制，沿用全局预算、安全策略和验收规则"] },
};
const SAVER_LOCK = { planner: "none", controller: "kiro", worker: "kiro", reviewer: "claude" };
const ROLE_DEFAULTS = { planner: "none", controller: "kiro", worker: "kiro", reviewer: "claude" };
const DEFAULT_TEMPLATE = "daily-coding";
const DIRECT_WORKERS = ["dsh", "codex", "claude", "workbuddy", "kiro-worker", "auto-worker", "random-worker"];

function templateMode(t) {
  return t && DISPATCH_MODES[t.mode] ? t.mode : t && t.economy ? "economy" : "standard";
}

// 模板对应的完整配置（与后端 template_stats.dispatch_fields 一致）
function templateConfig(t) {
  const controller = t.controller || "kiro";
  return { mode: templateMode(t), roles: { planner: t.planner || "none",
    controller: controller === "kiro" ? "kiro" : controller + "-lead",
    worker: t.preferred_worker || "auto", reviewer: t.reviewer || "auto" } };
}

function sameConfig(a, b) {
  return a.mode === b.mode && Object.keys(ROLE_DEFAULTS).every((k) => a.roles[k] === b.roles[k]);
}

// 初始状态：草稿（重新派发、按审查意见继续）优先，其次默认模板，最后系统默认。
function initDispatchState(templates, draft) {
  draft = draft || {};
  const state = { templates: templates || {}, template: "", mode: "saver", roles: { ...ROLE_DEFAULTS }, saved: null };
  const hasDraft = draft.worker !== undefined;
  if (hasDraft) {
    const direct = DIRECT_WORKERS.includes(draft.worker);
    state.roles = {
      planner: draft.planner || "none",
      controller: direct ? "direct" : draft.worker || "kiro",
      worker: direct ? draft.worker.replace(/-worker$/, "") : draft.preferred_worker || "auto",
      reviewer: draft.reviewer || "auto",
    };
    state.mode = draft.saver ? "saver" : draft.economy ? "economy" : "standard";
    if (state.mode === "saver") state.roles = { ...SAVER_LOCK };
    if (draft.template && state.templates[draft.template] &&
        sameConfig(templateConfig(state.templates[draft.template]), state)) state.template = draft.template;
    return state;
  }
  if (state.templates[DEFAULT_TEMPLATE]) return applyTemplate(state, DEFAULT_TEMPLATE);
  return state;
}

function isDirect(state) { return state.roles.controller === "direct"; }

// 选模板：预填整套配置，不动任务内容、目录和验收要求（它们不在这个状态里）。
function applyTemplate(state, id) {
  const t = state.templates[id];
  if (!t) return { ...state, template: "" };
  const cfg = templateConfig(t);
  // 从用户自定义的配置套用极致省额模板时记住原角色，之后切回其他模式可以恢复；原配置来自未修改的模板时不记
  const custom = !templateStatus(state).id;
  const saved = cfg.mode !== "saver" ? null : state.mode === "saver" ? state.saved : custom ? { ...state.roles } : null;
  return { ...state, template: id, mode: cfg.mode, roles: { ...cfg.roles }, saved };
}

// 切换模式：进入极致省额前记住当前角色，退出时恢复。
function setMode(state, mode) {
  if (!DISPATCH_MODES[mode] || isDirect(state) || mode === state.mode) return state;
  if (mode === "saver") return { ...state, mode, saved: { ...state.roles }, roles: { ...SAVER_LOCK } };
  const roles = state.mode === "saver" && state.saved ? { ...state.saved } : { ...state.roles };
  return { ...state, mode, roles, saved: null };
}

function lockedRoles(state) {
  return state.mode === "saver" && !isDirect(state) ? { ...SAVER_LOCK } : {};
}

function setRole(state, role, value) {
  if (lockedRoles(state)[role] !== undefined) return state;  // 极致省额锁定的角色不能改
  const roles = { ...state.roles, [role]: value };
  if (role === "controller" && value === "direct") {
    // 直接派发不经主控：不套用主控模式，执行者沿用当前选择（Kiro 执行者对应 kiro-worker）
    return { ...state, roles, mode: "standard", saved: null };
  }
  return { ...state, roles };
}

// 当前配置是否仍与所选模板一致；不一致时按自定义派发，统计不归入模板。
function templateStatus(state) {
  const t = state.templates[state.template];
  if (!t) return { id: "", name: "自定义", modified: false };
  const modified = isDirect(state) || !sameConfig(templateConfig(t), state);
  return { id: modified ? "" : state.template, name: t.name || state.template, modified };
}

// 直接派发时提交给 /api/tasks 的 worker
function directTarget(worker) {
  return ["auto", "random", "kiro"].includes(worker) ? worker + "-worker" : worker;
}

// 预览与提交共用的请求体：两者完全相同，保证页面显示与实际派发一致。
function dispatchBody(state, form) {
  const base = { cwd: (form.cwd || "").trim(), prompt: form.prompt || "", timeout_retries: form.timeout_retries,
    timeout_s: form.timeout_s };
  if (isDirect(state)) return { ...base, worker: directTarget(state.roles.worker) };
  const mode = DISPATCH_MODES[state.mode];
  const body = { ...base, worker: state.roles.controller, preferred_worker: state.roles.worker,
    reviewer: state.roles.reviewer, planner: state.roles.planner, mode: state.mode,
    economy: mode.economy, saver: mode.saver };
  const tpl = templateStatus(state);
  if (tpl.id) body.template = tpl.id;
  if (form.acceptance && form.acceptance.length) body.acceptance = form.acceptance;
  return body;
}

if (typeof module !== "undefined") {
  module.exports = { DISPATCH_MODES, SAVER_LOCK, initDispatchState, applyTemplate, setMode, setRole, lockedRoles,
    templateStatus, dispatchBody, isDirect, templateConfig };
}
