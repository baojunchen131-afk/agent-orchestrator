// 派发页重构的浏览器验收：无头 Chrome 在桌面与窄屏两种宽度下操作真实页面。
// Hub 使用临时数据目录和 tests/ 下的假 CLI，不调用模型，不写入正式任务列表。
// 用法：
//   node scripts/dispatch_ui_check.cjs                       # 交互验收 + 修改后截图
//   node scripts/dispatch_ui_check.cjs --shots-only --root <旧版本仓库> --prefix before   # 只截图（修改前对照）
const { spawn, execFileSync } = require("node:child_process");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const args = process.argv.slice(2);
const opt = (name, dflt) => { const i = args.indexOf(name); return i >= 0 ? args[i + 1] : dflt; };
const ROOT = path.resolve(opt("--root", path.resolve(__dirname, "..")));
const PY = path.join(path.resolve(__dirname, ".."), ".venv/bin/python");
const SHOTS = path.resolve(__dirname, "../docs/screenshots");
const PREFIX = opt("--prefix", "after");
const SHOTS_ONLY = args.includes("--shots-only");
const CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome";
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function setup() {
  const base = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), "hub-dispatch-ui-")));
  const home = path.join(base, "home"), work = path.join(base, "work"), ws = path.join(base, "ws");
  const project = path.join(work, "proj");
  fs.mkdirSync(project, { recursive: true });
  fs.mkdirSync(path.join(ws, ".kiro/agents"), { recursive: true });
  fs.writeFileSync(path.join(ws, ".kiro/agents/orchestrator.json"), "{}");
  execFileSync("git", ["init", "-q", project]);
  const tests = path.resolve(__dirname, "../tests");
  const fake = (n) => `${PY} ${path.join(tests, n)}`;
  const env = { ...process.env, AGENT_HUB_HOME: home, AGENT_HUB_ALLOWED_ROOTS: work, AGENT_HUB_ENV_FILE: "/nonexistent",
    AGENT_HUB_KIRO_CMD: fake("fake_kiro.py"), AGENT_HUB_KIRO_WORKSPACE: ws, AGENT_HUB_KIRO_SANDBOX: "false",
    AGENT_HUB_DSH_CMD: fake("fake_worker.py"), AGENT_HUB_WB_CMD: fake("fake_worker.py"),
    AGENT_HUB_CODEX_CMD: fake("fake_codex.py"), AGENT_HUB_CLAUDE_CMD: fake("fake_claude.py"),
    FAKE_HUB_HOME: home, FAKE_HUB_WORK: project, FAKE_WORKER: path.join(tests, "fake_worker.py") };
  for (const k of Object.keys(env)) if (/^(https?|all)_proxy$/i.test(k) || k === "AGENT_HUB_PARENT_TASK" || k === "AGENT_HUB_REVIEW_MODE") delete env[k];
  return { base, home, project, env };
}

class Page {
  constructor(ws) { this.ws = ws; this.id = 0; this.pending = new Map(); this.errors = [];
    ws.onmessage = (m) => { const d = JSON.parse(m.data);
      if (d.id && this.pending.has(d.id)) { this.pending.get(d.id)(d); this.pending.delete(d.id); }
      if (d.method === "Runtime.exceptionThrown") this.errors.push(d.params.exceptionDetails.exception?.description || "exception");
      if (d.method === "Runtime.consoleAPICalled" && d.params.type === "error") this.errors.push(JSON.stringify(d.params.args)); }; }
  send(method, params = {}) { const id = ++this.id; this.ws.send(JSON.stringify({ id, method, params }));
    return new Promise((r) => this.pending.set(id, r)); }
  async eval(expr) { const r = await this.send("Runtime.evaluate", { expression: expr, awaitPromise: true, returnByValue: true });
    if (r.result.exceptionDetails) throw new Error(r.result.exceptionDetails.exception?.description || expr);
    return r.result.result.value; }
  async waitFor(expr, ms = 10000) { const end = Date.now() + ms;
    while (Date.now() < end) { if (await this.eval(expr).catch(() => false)) return true; await sleep(150); }
    throw new Error("等待超时：" + expr); }
  async go(url) { await this.send("Page.navigate", { url }); await sleep(800); }
  async shot(file) {
    const { result } = await this.send("Page.captureScreenshot", { format: "png", captureBeyondViewport: true });
    fs.mkdirSync(path.dirname(file), { recursive: true });
    fs.writeFileSync(file, Buffer.from(result.data, "base64"));
  }
}

// 页面内辅助：按文本或选择器操作
const H = `
  window.$ = (s) => document.querySelector(s);
  window.txt = () => document.querySelector("#app").innerText;
  window.setSel = (sel, v) => { const e = document.querySelector(sel); e.value = v; e.dispatchEvent(new Event("change")); return e.value === v; };
  window.mode = (v) => { document.querySelector('input[name="dispatch-mode"][value="' + v + '"]').click(); return true; };
  window.preview = () => document.querySelector(".dispatch-preview").innerText;
  window.calls = window.calls || [];
  if (!window.__wrapped) { window.__wrapped = true; const f = window.fetch;
    window.fetch = (u, o) => { if (/\\/api\\/(dispatch\\/preview|tasks)$/.test(String(u)) && o && o.method === "POST") window.calls.push([String(u), o.body]); return f(u, o); }; }
  true`;

async function main() {
  const { base, home, project, env } = setup();
  const port = 8800 + Math.floor(Math.random() * 50);
  const web = spawn(PY, ["-m", "agent_hub.web", "--port", String(port)], { cwd: ROOT, env, stdio: "ignore" });
  const dbg = 9400 + Math.floor(Math.random() * 50);
  const chrome = spawn(CHROME, ["--headless=new", `--remote-debugging-port=${dbg}`, `--user-data-dir=${base}/chrome`,
    "--no-first-run", "about:blank"], { stdio: "ignore" });
  const results = [];
  try {
    for (let i = 0; i < 50 && !fs.existsSync(path.join(home, "web-token")); i++) await sleep(200);
    const token = fs.readFileSync(path.join(home, "web-token"), "utf8").trim();
    const origin = `http://127.0.0.1:${port}`;
    let target;
    for (let i = 0; i < 50 && !target; i++) { await sleep(200);
      target = await fetch(`http://127.0.0.1:${dbg}/json`).then((r) => r.json()).then((l) => l.find((t) => t.type === "page")).catch(() => null); }
    const page = new Page(new WebSocket(target.webSocketDebuggerUrl));
    await new Promise((r) => (page.ws.onopen = r));
    await page.send("Runtime.enable"); await page.send("Page.enable");
    await page.go(`${origin}/#token=${token}&r=/overview`);
    const open = async () => {
      await page.go(`${origin}/#/new`);
      await page.waitFor(`[...document.querySelectorAll("select")].some(s => [...s.options].some(o => o.value === ${JSON.stringify(project)}))`);
      await page.eval(H);
      await page.eval(`setSel("select.mono", ${JSON.stringify(project)})`);  // 选 Git 项目，否则预览会如实显示不做终审
      await page.waitFor(`preview().trim() !== "" && !preview().includes("正在计算")`);
    };
    for (const [label, width] of [["桌面", 1440], ["窄屏", 390]]) {
      await page.send("Emulation.setDeviceMetricsOverride", { width, height: 1100, deviceScaleFactor: 1, mobile: width < 600 });
      const shotName = path.join(SHOTS, `dispatch-${PREFIX}-${width < 600 ? "narrow" : "desktop"}.png`);
      if (SHOTS_ONLY) { await page.go(`${origin}/#/new`); await sleep(2000); await page.shot(shotName); continue; }
      const step = async (name, fn) => { try { await fn(); results.push([label, name, "通过"]); }
        catch (e) { results.push([label, name, "失败：" + e.message.slice(0, 300)]); } };
      const expect = async (expr, what) => { if (!(await page.eval(expr))) throw new Error(what + "：" + expr); };
      const settle = () => sleep(700);

      await step("默认日常编码与极致省额，角色锁定，Codex 禁止", async () => {
        await open();
        await expect(`$("#dispatch-template").value === "daily-coding"`, "默认模板");
        await expect(`$('input[name="dispatch-mode"][value="saver"]').checked && $('.mode-card[data-mode="saver"]').classList.contains("selected")`, "默认极致省额");
        await expect(`["planner","controller","worker","reviewer"].every(r => $("#role-" + r).disabled)`, "角色锁定");
        await expect(`txt().includes("极致省额锁定") && txt().includes("推荐")`, "锁定标识与推荐");
        await page.waitFor(`preview().includes("Kiro 主控") && preview().includes("禁止") && preview().includes("claude-bailian 独立终审")`);
        await expect(`preview().includes("未配置测试命令")`, "未配置测试命令时不显示必定自动测试");
        await expect(`preview().includes("Kiro 按需执行") && preview().includes("满足条件时终审") && preview().includes("主控共享并发上限")`, "按需描述与共享并发");
        await expect(`!preview().includes("Kiro Worker 并行执行")`, "不再使用绝对描述");
        await page.shot(shotName);
      });
      await step("三种模式互斥，切换不清空任务内容、目录和验收要求", async () => {
        await page.eval(`(() => { setSel("select.mono", ${JSON.stringify(project)}); const [p, a] = document.querySelectorAll("textarea");
          p.value = "保留我的描述 ${label}"; a.value = "验收A"; return true; })()`);
        for (const m of ["standard", "economy", "saver", "standard"]) {
          await page.eval(`mode("${m}")`);
          await expect(`[...document.querySelectorAll('input[name="dispatch-mode"]')].filter(i => i.checked).map(i => i.value).join() === "${m}"`, "只选中一个");
          await expect(`document.querySelectorAll(".mode-card.selected").length === 1`, "只有一张卡片选中");
        }
        await expect(`document.querySelectorAll("textarea")[0].value === "保留我的描述 ${label}" && document.querySelectorAll("textarea")[1].value === "验收A"`, "内容保留");
        await expect(`$("select.mono").value === ${JSON.stringify(project)}`, "目录保留");
        await expect(`txt().includes("已基于「日常编码（推荐）」修改")`, "模板已修改提示");
        await expect(`!$("#role-worker").disabled`, "标准模式解锁");
      });
      await step("退出极致省额恢复之前的自定义角色", async () => {
        await page.eval(`setSel("#role-worker", "dsh") && setSel("#role-planner", "claude")`);
        await page.eval(`mode("saver")`);
        await expect(`$("#role-worker").value === "kiro" && $("#role-worker").disabled && $("#role-planner").value === "none"`, "锁定");
        await page.eval(`mode("standard")`);
        await expect(`$("#role-worker").value === "dsh" && $("#role-planner").value === "claude"`, "恢复");
      });
      await step("节省模式显示两次派发限制", async () => {
        await page.eval(`setSel("#dispatch-template", "simple-task")`); await settle();
        await expect(`$('input[name="dispatch-mode"][value="economy"]').checked`, "节省模式");
        await page.waitFor(`preview().includes("子任务最多 2 次") && preview().includes("自动修复最多 1 次")`);
        await expect(`document.querySelectorAll("textarea")[0].value === "保留我的描述 ${label}"`, "模板切换不覆盖描述");
      });
      await step("Codex 规划模板显示会使用 Codex", async () => {
        await page.eval(`setSel("#dispatch-template", "complex-codex-plan")`); await settle();
        await page.waitFor(`preview().includes("Codex 只读规划") && preview().includes("会使用") && preview().includes("规划者")`);
        if (width >= 600) await page.shot(path.join(SHOTS, `dispatch-${PREFIX}-codex-plan.png`));
      });
      await step("自动和随机路由显示可能使用 Codex", async () => {
        await page.eval(`setSel("#dispatch-template", "daily-coding")`); await page.eval(`mode("standard")`);
        await page.eval(`setSel("#role-controller", "random") && setSel("#role-worker", "random") && setSel("#role-reviewer", "claude")`); await settle();
        await page.waitFor(`preview().includes("随机选择（候选") && preview().includes("可能使用")`).catch(async (e) => {
          throw new Error(e.message + " 实际：" + (await page.eval("preview()")).slice(0, 300)); });
      });
      await step("非法角色组合被阻止", async () => {
        await page.eval(`setSel("#role-controller", "kiro") && setSel("#role-planner", "codex") && setSel("#role-reviewer", "codex")`); await settle();
        await page.waitFor(`preview().includes("禁止自审")`);
        await page.eval(`window.calls.length = 0; [...document.querySelectorAll("button")].find(b => b.textContent === "提交任务").click(); true`);
        await sleep(800);
        await expect(`!window.calls.some(c => c[0].endsWith("/api/tasks")) && location.hash === "#/new"`, "未提交");
      });
      await step("直接派发 Worker 不套用执行模式", async () => {
        await page.eval(`setSel("#role-reviewer", "claude") && setSel("#role-planner", "none") && setSel("#role-controller", "direct") && setSel("#role-worker", "dsh")`); await settle();
        await expect(`[...document.querySelectorAll('input[name="dispatch-mode"]')].every(i => i.disabled && !i.checked)`, "模式禁用");
        await page.waitFor(`preview().includes("DSH 直接执行")`);
        await expect(`document.querySelectorAll("textarea")[1].closest(".field").hidden`, "直接派发隐藏验收");
      });
      await step("键盘可切换执行模式", async () => {
        await page.eval(`setSel("#role-controller", "kiro")`); await page.eval(`mode("economy")`);
        await page.eval(`$('input[name="dispatch-mode"][value="economy"]').focus(), true`);
        await page.send("Input.dispatchKeyEvent", { type: "keyDown", key: "ArrowRight", code: "ArrowRight", windowsVirtualKeyCode: 39 });
        await page.send("Input.dispatchKeyEvent", { type: "keyUp", key: "ArrowRight", code: "ArrowRight", windowsVirtualKeyCode: 39 });
        await sleep(300);
        await expect(`$('input[name="dispatch-mode"][value="saver"]').checked && $("#role-worker").disabled`, "方向键选中极致省额");
      });
      await step("页面无异常文本与横向溢出", async () => {
        await expect(`!/\\b(null|undefined|NaN)\\b/.test(txt())`, "异常文本");
        await expect(`document.documentElement.scrollWidth <= innerWidth + 1`, "横向溢出");
        await expect(`document.title === "千机 · AgentPilot" && $("header h1").textContent === "千机 · AgentPilot"`, "品牌名称");
        await expect(`[...document.querySelectorAll("nav a")].every(a => { const r = a.getBoundingClientRect(); return r.right <= innerWidth + 1 && r.left >= 0; })`, "导航完整可见");
      });
      await step("流程预览与最终提交参数一致，后端记录与预览相同", async () => {
        await open();
        await page.eval(`(() => { setSel("select.mono", ${JSON.stringify(project)}); const p = document.querySelector("textarea");
          p.value = "派发验收 ${label}"; p.dispatchEvent(new Event("change")); return true; })()`);
        await page.waitFor(`preview().includes("禁止")`);
        await page.eval(`window.calls.length = 0; [...document.querySelectorAll("button")].find(b => b.textContent === "提交任务").click(); true`);
        await page.waitFor(`location.hash.startsWith("#/tasks/")`);
        const [pv, sub] = await page.eval(`(() => { const p = window.calls.filter(c => c[0].endsWith("/dispatch/preview")).at(-1);
          const t = window.calls.filter(c => c[0].endsWith("/api/tasks")).at(-1); return [p ? p[1] : (window.__last || null), t && t[1]]; })()`);
        const id = await page.eval(`decodeURIComponent(location.hash.split("/")[2])`);
        const meta = JSON.parse(fs.readFileSync(path.join(home, "tasks", id, "meta.json"), "utf8"));
        const body = JSON.parse(sub);
        if (pv && pv !== sub) throw new Error("预览与提交请求体不同");
        const got = [meta.worker, meta.preferred_worker, meta.reviewer, meta.saver, meta.economy, meta.template];
        const want = ["kiro", body.preferred_worker, body.reviewer, true, false, "daily-coding"];
        if (JSON.stringify(got) !== JSON.stringify(want)) throw new Error(JSON.stringify({ got, want }));
        await fetch(`${origin}/api/tasks/${id}/cancel`, { method: "POST", headers: { Authorization: "Bearer " + token } });
      });
      await step("全局审查关闭时极致省额给出原因和配置入口", async () => {
        await fetch(`${origin}/api/config`, { method: "PUT", headers: { Authorization: "Bearer " + token, "Content-Type": "application/json" },
          body: JSON.stringify({ review_mode: "off" }) });
        try {
          await open();
          await page.waitFor(`preview().includes("独立审查") && [...document.querySelectorAll(".dispatch-preview a")].some(a => a.getAttribute("href") === "#/config")`);
          await expect(`$('input[name="dispatch-mode"][value="saver"]').checked`, "不静默切换模式");
          await page.eval(`mode("standard")`);
          await page.waitFor(`preview().includes("独立审查已关闭")`);
        } finally {
          await fetch(`${origin}/api/config`, { method: "PUT", headers: { Authorization: "Bearer " + token, "Content-Type": "application/json" },
            body: JSON.stringify({ review_mode: null }) });
        }
      });
      await step("配置页模板编辑支持执行模式与锁定", async () => {
        await page.go(`${origin}/#/config`);
        await page.waitFor(`document.body.innerText.includes("complex-codex-plan")`);
        await expect(`(() => { const row = [...document.querySelectorAll(".template-row")].find(r => r.innerText.includes("daily-coding"));
          const sels = [...row.querySelectorAll("select")]; return sels.length === 5 && sels[0].value === "saver" && sels.slice(1).every(s => s.disabled); })()`, "极致省额模板锁定");
        const bad = await page.eval(`([...document.querySelectorAll(".template-row")].map(r => r.innerText).join("\\n").match(/.{0,40}\\b(null|undefined|NaN)\\b.{0,40}/g) || []).join(" | ")`);
        if (bad) throw new Error("配置页异常文本：" + bad);
      });
    }
    if (!SHOTS_ONLY) results.push(["全部", "页面脚本错误", page.errors.length ? "失败：" + page.errors.join(" | ").slice(0, 300) : "无"]);
  } finally {
    web.kill(); chrome.kill();
  }
  for (const r of results) console.log(r.join(" · "));
  const bad = results.filter((r) => r[2].startsWith("失败"));
  console.log(SHOTS_ONLY ? "截图完成" : bad.length ? "FAIL" : "PASS");
  process.exit(bad.length ? 1 : 0);
}

main().catch((e) => { console.error(e); process.exit(1); });
