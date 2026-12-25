"use strict";
// 配置页与编排规则页。
// ---------- 配置 ----------
const SRC_CN = { default: "默认值", env: "环境变量", config_file: "网页配置" };

async function viewConfig() {
  const box = h("div");
  const memory = h("div", {class:"card"});
  async function refreshMemory() {
    try {
      const {decisions} = await api("/api/preferences");
      memory.replaceChildren(h("h3", {}, "决策记忆"));
      for (const item of decisions.filter(x => !x.revoked)) {
        memory.append(h("p", {}, item.question + " · " + item.answer + " · " +
          ({project:"项目", task:"任务", session:"仅本次"}[item.scope] || "未知") + " · " + (item.project || item.main_id || "") +
          " · " + item.source + " · " + (item.expires_at ? new Date(item.expires_at*1000).toLocaleString() + " 到期 " : "仅本次 "),
          h("button", {onclick:async () => {
            try {
              await api("/api/preferences/"+encodeURIComponent(item.id),{method:"DELETE"});
              await refreshMemory();
            } catch(e) { memory.append(h("p",{},e.message)); }
          }}, "撤销")));
      }
      if (memory.childElementCount === 1) memory.append("暂无已保存的决策");
    } catch(e) { memory.textContent = e.message; }
  }
  refreshMemory();
  const templateBox = h("div");  // 模板配置区域
  app.append(pageHead("配置", "保存后立即生效，已经在运行的任务不受影响。"), box, templateBox, memory);
  if (typeof pcView === "function") app.append(pcView());  // 成本策略独立加载与保存，不随上方配置重绘
  const load = async (refreshModels = false) => {
    try {
      const [cfg, models, templates] = await Promise.all([
        api("/api/config"),
        api(refreshModels ? "/api/models?refresh=1" : "/api/models").catch((e) => ({ claude: { choices: [] }, kiro: { choices: [], error: e.message }, dsh: { choices: [], error: e.message }, workbuddy: { choices: [], error: e.message } })),
        api("/api/templates").catch(() => ({ templates: {} })),
      ]);
      renderConfig(box, cfg, load, models);
      renderTemplates(templateBox, templates.templates, load);
    } catch (e) { box.replaceChildren(h("div", { class: "card bad" }, e.message)); }
  };
  load();
}

// 模型下拉框：第一项是“默认”（空值）；当前值不在列表里时也保留，避免保存时被悄悄清掉
function modelSelect(current, info, defaultLabel) {
  const sel = h("select", { class: "mono" },
    h("option", { value: "" }, defaultLabel),
    (info.choices || []).map((c) => h("option", { value: c }, (info.labels || {})[c] || c)));
  if (current && !(info.choices || []).includes(current)) {
    sel.append(h("option", { value: current }, `${current}（当前值，不在可选列表中）`));
  }
  sel.value = current || "";
  return sel;
}

function kiroPicker(current, info, connectionChanged) {
  const label = "默认（Kiro 设置中的默认模型）";
  const select = modelSelect(current, info, label);
  const describe = (data) => data.error || (data.choices?.length
    ? `可选 ${data.choices.length} 项，括号内为计费倍率` : "未获取到可选模型，请检查 Kiro 登录和代理");
  const status = h("span", {role:"status"}, describe(info));
  const refresh = h("button", {type:"button", class:"link", onclick:async () => {
    if (connectionChanged()) return toast("请先保存代理或命令，保存后会自动刷新模型列表", true);
    refresh.disabled = true;
    status.textContent = "正在读取 Kiro 模型…";
    try {
      const {kiro} = await api("/api/models?refresh=1");
      if (!kiro || kiro.error || !kiro.choices?.length) throw new Error(describe(kiro || {}));
      const currentValue = select.value;
      const next = modelSelect(currentValue, kiro, label);
      select.replaceChildren(...next.children);
      select.value = currentValue;
      status.textContent = describe(kiro);
    } catch (e) { status.textContent = e.message + "，已保留原列表"; }
    finally { refresh.disabled = false; }
  }}, "刷新模型列表");
  return {select, hint:h("div", {}, status, "　", refresh)};
}

const REVIEW_CN = { changed: "有代码改动时审查（推荐）", off: "关闭" };
const VERDICT_CN = { pass: "审查通过", fail: "审查未通过", unknown: "审查结论不明" };
const SCOPE_CN = { target: "只能写目标项目目录（推荐）", allowed: "可以写所有允许的工作目录" };

function renderConfig(box, cfg, reload, models) {
  const f = cfg.fields, inputs = {};
  const lines = (v) => (v || []).join("\n");
  const field = (name, input, hint) => {
    inputs[name] = input;
    const reset = f[name].source === "config_file"
      ? h("button", { class: "link", title: "删除网页上的覆盖，恢复到环境变量或默认值", onclick: async (ev) => {
          ev.preventDefault();
          try { await api("/api/config", { method: "PUT", body: { [name]: null } }); toast("已恢复默认"); reload(name === "kiro_proxy" || name === "kiro_cmd"); } catch (e) { toast(e.message, true); }
        } }, "恢复默认") : null;
    return h("div", { class: "field" },
      h("div", { class: "field-head" }, h("label", {}, f[name].label), h("span", { class: `src src-${f[name].source}` }, SRC_CN[f[name].source]), reset),
      input,
      hint ? h("div", { class: "hint" }, hint) : null);
  };
  const select = (name, labels) => {
    const el = h("select", {}, f[name].choices.map((c) => h("option", { value: c }, labels ? labels[c] || c : c)));
    el.value = f[name].value;
    return el;
  };
  const section = (title, desc, ...children) =>
    h("section", { class: "card" }, h("h3", {}, title), desc ? h("p", { class: "muted section-desc" }, desc) : null, ...children);
  const splitLines = (el) => el.value.split("\n").map((x) => x.trim()).filter(Boolean);

  const save = h("button", { class: "primary", onclick: async () => {
    const body = {
      kiro_workspace: inputs.kiro_workspace.value.trim(),
      allowed_roots: splitLines(inputs.allowed_roots),
      read_only_roots: splitLines(inputs.read_only_roots),
      ...(inputs.agentpilot_root ? { agentpilot_root: inputs.agentpilot_root.value.trim() } : {}),
      protected_roots: splitLines(inputs.protected_roots),
      allow_workspace_target: inputs.allow_workspace_target.value === "true",
      kiro_sandbox: inputs.kiro_sandbox.value === "true",
      kiro_write_scope: inputs.kiro_write_scope.value,
      kiro_cmd: inputs.kiro_cmd.value, kiro_model: inputs.kiro_model.value, kiro_proxy: inputs.kiro_proxy.value.trim(),
      codex_proxy: inputs.codex_proxy.value.trim(), codex_cmd: inputs.codex_cmd.value, codex_model: inputs.codex_model.value.trim(), codex_effort: inputs.codex_effort.value,
      dsh_cmd: inputs.dsh_cmd.value, dsh_model: inputs.dsh_model.value,
      wb_cmd: inputs.wb_cmd.value, wb_model: inputs.wb_model.value, wb_permission_mode: inputs.wb_permission_mode.value,
      claude_model: inputs.claude_model.value, review_mode: inputs.review_mode.value, claude_cmd: inputs.claude_cmd.value, review_model: inputs.review_model.value,
      review_fix_rounds: Number(inputs.review_fix_rounds.value), review_timeout_s: Number(inputs.review_timeout_s.value),
      default_timeout_s: Number(inputs.default_timeout_s.value), max_timeout_s: Number(inputs.max_timeout_s.value),
      max_running: Number(inputs.max_running.value), max_kiro_running: Number(inputs.max_kiro_running.value),
      patrol_interval_s: Number(inputs.patrol_interval_s.value), patrol_stall_s: Number(inputs.patrol_stall_s.value),
      patrol_fail_threshold: Number(inputs.patrol_fail_threshold.value), patrol_cooldown_s: Number(inputs.patrol_cooldown_s.value),
      patrol_notify: inputs.patrol_notify.value === "true",
    };
    if (body.wb_permission_mode === "bypassPermissions" && f.wb_permission_mode.value !== "bypassPermissions" &&
        !confirm("bypassPermissions 会让 WorkBuddy 不经确认执行命令和修改文件。确定吗？")) return;
    if (body.allow_workspace_target && !f.allow_workspace_target.value &&
        !confirm("Kiro 主控任务将可以把 Kiro 运行目录作为目标项目目录。受保护目录仍会写进 Kiro 的权限配置，但 shell 的输出重定向能绕过这条规则。确定吗？")) return;
    if (!body.kiro_sandbox && f.kiro_sandbox.value &&
        !confirm("关闭系统沙箱后，Kiro 可以用 shell 重定向写到可写范围以外（包括受保护目录）。确定吗？")) return;
    if (!body.protected_roots.length && f.protected_roots.value.length &&
        !confirm("清空受保护目录后，agent 可以修改 千机 · AgentPilot 的项目目录和 .kiro 配置。确定吗？")) return;
    if (body.kiro_write_scope === "allowed" && f.kiro_write_scope.value !== "allowed" &&
        !confirm("Kiro 将可以修改所有允许的工作目录，而不只是派发时选的目标目录。确定吗？")) return;
    save.disabled = true;
    try { await api("/api/config", { method: "PUT", body }); toast("已保存，立即生效"); reload(body.kiro_proxy !== (f.kiro_proxy.value || "") || body.kiro_cmd !== f.kiro_cmd.value); }
    catch (e) { toast(e.message, true); save.disabled = false; }
  } }, "保存配置");

  // 权限预览：把三项设置翻译成一句话，避免用户自己推导
  const preview = h("div", { class: "preview" });
  const updatePreview = () => {
    const allowed = splitLines(inputs.allowed_roots), ro = splitLines(inputs.read_only_roots);
    preview.replaceChildren(
      h("div", {}, h("b", {}, "Kiro 可写："), inputs.kiro_write_scope.value === "target" ? "派发时选的目标项目目录" : allowed.join("、") || "（无）"),
      h("div", {}, h("b", {}, "Codex / dsh / WorkBuddy 可运行："), allowed.join("、") || "（无）"),
      h("div", {}, h("b", {}, "只读（可读不可改，shell 不能访问）："), ro.join("、") || "（无）"),
      h("div", {}, h("b", {}, "受保护（任何 agent 不能写）："), splitLines(inputs.protected_roots).join("、") || "（无）"),
      h("div", {}, h("b", {}, "始终拒绝："), "rm -rf、sudo、git push、git reset --hard、全局安装、读写 .env"),
      h("div", {}, h("b", {}, "系统沙箱："), inputs.kiro_sandbox?.value === "false" ? "关闭：shell 重定向可以绕过以上写入限制" : "开启：以上写入限制对 shell 和子进程同样生效"));
  };

  const envSection = section("工作环境与权限", "决定主控和执行者能在哪里工作。每个 Kiro 任务派发时会按这里的设置生成专用的权限配置。",
    field("kiro_workspace", h("input", { class: "mono", value: f.kiro_workspace.value }),
      "Kiro 在这里运行，加载其中 .kiro/ 下的 agent、MCP 配置和编排规则"),
    field("allowed_roots", h("textarea", { rows: 3, class: "mono", placeholder: "/path/to/workspace\n/path/to/another-project" }, lines(f.allowed_roots.value)),
      "每行一个绝对路径，多个目录按回车换行，不要用逗号分隔。派发时的目标项目目录必须在这些目录内；不能是 / 或用户主目录"),
    field("read_only_roots", h("textarea", { rows: 3, class: "mono", placeholder: "/path/to/reference-project\n/path/to/another-reference" }, lines(f.read_only_roots.value)),
      "每行一个绝对路径，多个目录按回车换行，不要用逗号分隔。Kiro 可以读取这些目录作为参考，但不能修改；不能和允许的工作目录重叠（包括互为上下级）"),
    f.agentpilot_root ? field("agentpilot_root", h("input", { class: "mono", value: f.agentpilot_root.value || "", placeholder: "/path/to/agentpilot" }),
      "千机管理的开发、审查、验收副本和临时文件放在这里的 development、review、acceptance、temp 子目录，archive 只读。不能和允许的工作目录、只读或受保护目录重叠；留空不启用") : null,
    field("kiro_write_scope", select("kiro_write_scope", SCOPE_CN)),
    field("protected_roots", h("textarea", { rows: 2, class: "mono" }, lines(f.protected_roots.value)),
      "每行一个绝对路径。任何 agent 都不能写这些目录，worker 的工作目录也不能在它们里面。默认是 千机 · AgentPilot 的项目目录和 .kiro 配置，清空表示不保护"),
    field("allow_workspace_target", (() => {
      const el = h("select", {}, h("option", { value: "false" }, "不允许（推荐）"), h("option", { value: "true" }, "允许（只对 Kiro 主控任务）"));
      el.value = f.allow_workspace_target.value ? "true" : "false";
      return el;
    })(), "允许后，Kiro 主控任务可以把 Kiro 运行目录（或受保护目录的上级）作为目标项目目录；受保护目录仍禁止 Kiro 写入。Codex / dsh / WorkBuddy 不受影响，始终不能用这些目录"),
    field("kiro_sandbox", (() => {
      const el = h("select", {}, h("option", { value: "true" }, "开启（推荐）"), h("option", { value: "false" }, "关闭"));
      el.value = f.kiro_sandbox.value ? "true" : "false";
      return el;
    })(), "用 macOS sandbox-exec 在系统层面限制 Kiro 及其子进程（MCP、dsh、WorkBuddy）只能写可写范围和各 CLI 自己的状态目录；shell 重定向、脚本写文件都受限"),
    preview);
  ["allowed_roots", "read_only_roots", "kiro_write_scope", "protected_roots"].forEach((n) => inputs[n].addEventListener("input", updatePreview));
  inputs.kiro_write_scope.addEventListener("change", updatePreview);
  updatePreview();

  const picker = kiroPicker(f.kiro_model.value, models.kiro, () =>
    inputs.kiro_proxy.value.trim() !== (f.kiro_proxy.value || "") || inputs.kiro_cmd.value !== f.kiro_cmd.value);
  const kiroSection = section("Kiro 主控", "主控并发上限由 Kiro、Codex 和百炼共享",
    h("div", { class: "cols" },
      field("kiro_model", picker.select, picker.hint),
      field("max_kiro_running", h("input", { type: "number", min: 1, max: 8, value: f.max_kiro_running.value }))),
    h("div", { class: "cols" },
      field("kiro_proxy", h("input", { class: "mono", value: f.kiro_proxy.value || "", placeholder: "http://127.0.0.1:7897" }),
        "仅用于 Kiro。保存代理后自动刷新可选列表，保留当前模型。若要切换，请从上方选择模型并保存。"),
      field("kiro_cmd", h("input", { class: "mono", value: f.kiro_cmd.value }))));

  const workerSection = section("Worker", null,
    h("h4", {}, "claude-bailian"),
    field("claude_model", modelSelect(f.claude_model.value, models.claude || {choices:[]}, "命令默认模型"),
      "主控和执行者使用此模型。裁判使用独立审查中的模型。"),
    h("h4", {}, "Codex"),
    h("div", { class: "cols" },
      field("codex_model", h("input", {value: f.codex_model.value, placeholder: "本机默认"})),
      field("codex_effort", select("codex_effort", {"": "本机默认"}))),
    field("codex_proxy", h("input", {class: "mono", value: f.codex_proxy.value, placeholder: "可选，仅 Codex 使用"})),
    field("codex_cmd", h("input", {class: "mono", value: f.codex_cmd.value}), "使用本机 CLI 登录，工作目录需为 Git 仓库。"),
    h("h4", {}, "dsh"),
    h("div", { class: "cols" },
      field("dsh_model", modelSelect(f.dsh_model.value, models.dsh, `默认（${models.dsh.default || "headless profile"}）`),
        models.dsh.error || "选择后按任务叠加 --patch，不修改 cordis.patch.yml"),
      field("dsh_cmd", h("input", { class: "mono", value: f.dsh_cmd.value }))),
    h("h4", {}, "WorkBuddy"),
    h("div", { class: "cols" },
      field("wb_model", modelSelect(f.wb_model.value, models.workbuddy, "默认（账号默认模型）"),
        models.workbuddy.error || "体验版能用哪些、是否计费以账号页面为准"),
      field("wb_permission_mode", select("wb_permission_mode"), "acceptEdits：允许改文件；bypassPermissions：跳过所有确认（高风险）")),
    field("wb_cmd", h("input", { class: "mono", value: f.wb_cmd.value })));

  const reviewSection = section("独立审查", "主控任务成功且目标目录（git 仓库）有改动时，自动用另一个模型在新的上下文里只读审查 diff。审查员看不到 主控的汇报，目标是找出不通过的证据。",
    h("div", { class: "cols" },
      field("review_mode", select("review_mode", REVIEW_CN)),
      field("review_timeout_s", h("input", { type: "number", min: 60, max: 7200, value: f.review_timeout_s.value })),
      field("review_fix_rounds", h("input", { type: "number", min: 0, max: 5, value: f.review_fix_rounds.value }),
        "审查不通过时，自动把 agent 能修的问题交回原 Kiro 会话修复并重新审查；需要你决定的问题只记录不修")),
    field("review_model", modelSelect(f.review_model.value, models.claude || { choices: [] }, "默认（审查员命令配置的模型）"),
      "建议和 Kiro 用不同家族的模型（Kiro 用 Claude / GPT 时，审查员用千问）"),
    field("claude_cmd", h("input", { class: "mono", value: f.claude_cmd.value }),
      "百炼三种角色共用此命令。裁判使用独立模型配置。"));

  const limitSection = section("运行限制", null,
    h("div", { class: "cols cols-3" },
      field("default_timeout_s", h("input", { type: "number", min: 1, value: f.default_timeout_s.value })),
      field("max_timeout_s", h("input", { type: "number", min: 1, value: f.max_timeout_s.value })),
      field("max_running", h("input", { type: "number", min: 1, max: 32, value: f.max_running.value }))));

  const patrolSection = section("自动巡检", "主控运行时由它的 Runner 定时做本地检查（存活、日志进展、反复失败、停滞），不调用模型、不杀进程、不重复派发。发现异常或里程碑时，随主控下一次查询子任务的结果提醒它。",
    h("div", { class: "cols cols-3" },
      field("patrol_interval_s", h("input", { type: "number", min: 0, max: 3600, value: f.patrol_interval_s.value }), "0 表示关闭"),
      field("patrol_stall_s", h("input", { type: "number", min: 30, max: 86400, value: f.patrol_stall_s.value })),
      field("patrol_fail_threshold", h("input", { type: "number", min: 1, max: 20, value: f.patrol_fail_threshold.value }))),
    h("div", { class: "cols" },
      field("patrol_cooldown_s", h("input", { type: "number", min: 0, max: 86400, value: f.patrol_cooldown_s.value })),
      field("patrol_notify", (() => {
        const el = h("select", {}, h("option", { value: "true" }, "提醒主控（推荐）"), h("option", { value: "false" }, "只记录"));
        el.value = f.patrol_notify.value ? "true" : "false";
        return el;
      })(), "提醒附在主控已有的工具调用结果里，不额外消耗模型额度")));

  const KEYS = [
    ["BAILIAN_API_KEY", "百炼", "dsh 通过百炼调用模型"],
    ["DEEPSEEK_API_KEY", "DeepSeek", "dsh 使用 DeepSeek 官方接口时"],
    ["CODEBUDDY_API_KEY", "CodeBuddy", "WorkBuddy 不用 /login 时（可选）"],
  ];
  const keyRow = ([name, title, use]) => {
    const k = cfg.secrets[name];
    const keyInput = h("input", { type: "password", placeholder: "粘贴新的 key", autocomplete: "off" });
    return h("tr", {},
      h("td", {}, h("b", {}, title), h("div", { class: "muted mono small" }, name)),
      h("td", { class: "muted" }, use),
      h("td", {}, h("span", { class: `pill ${k === "missing" ? "pill-warn" : "pill-ok"}` },
        { process_env: "已配置（进程环境）", env_file: "已配置", missing: "未配置" }[k] || "未知")),
      h("td", {}, h("div", { class: "row nowrap" }, keyInput,
        h("button", { onclick: async () => {
          if (!keyInput.value.trim()) return toast("请输入 key", true);
          try { await api(`/api/secrets/${name}`, { method: "PUT", body: { value: keyInput.value } }); keyInput.value = ""; toast("已保存"); reload(); }
          catch (e) { toast(e.message, true); }
        } }, "保存"),
        k === "env_file" ? h("button", { class: "danger", onclick: async () => {
          if (!confirm(`确定删除已保存的 ${name}？`)) return;
          try { await api(`/api/secrets/${name}`, { method: "DELETE" }); toast("已删除"); reload(); } catch (e) { toast(e.message, true); }
        } }, "删除") : null)));
  };
  const keySection = section("密钥", `保存在 ${cfg.files.env}（权限 600，不提交到 git）。只能写入或删除，页面不会显示已保存的内容。单独保存，不需要点下方的“保存配置”。`,
    h("table", { class: "plain" }, h("tbody", {}, KEYS.map(keyRow))));

  box.replaceChildren(envSection, kiroSection, workerSection, reviewSection, limitSection, patrolSection,
    h("div", { class: "savebar" }, h("span", { class: "muted" }, `配置文件：${cfg.files.config}`), h("span", { class: "spacer" }), save),
    keySection);
}

// ---------- 编排规则 ----------
async function viewSteering() {
  const root = h("div");
  app.append(root);
  const area = h("textarea", { rows: 32, class: "mono" });
  const info = h("p", { class: "muted" });
  let original = "";
  try {
    const r = await api("/api/steering");
    area.value = original = r.content;
    info.textContent = `文件：${r.path}。这是 Kiro 的 steering 规则，保存后 Kiro 在下一条消息起使用新规则。`;
  } catch (e) { toast(e.message, true); }
  const save = h("button", { class: "primary", onclick: async () => {
    try { await api("/api/steering", { method: "PUT", body: { content: area.value } }); original = area.value; toast("已保存"); }
    catch (e) { toast(e.message, true); }
  } }, "保存");
  const revert = h("button", { onclick: () => { area.value = original; } }, "撤销修改");
  root.append(pageHead("编排规则", null, revert, save), info, h("div", { class: "card" }, area));
}
