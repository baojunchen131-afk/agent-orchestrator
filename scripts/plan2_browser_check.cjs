// E1 浏览器验收：用无头 Chrome（DevTools 协议）在桌面与窄屏两种宽度下操作真实页面，
// 完成派发、人工答复、失败重投、查看报告和撤销偏好。Hub 使用临时数据目录和 tests/ 下的假 CLI，不调用模型。
// 用法：node scripts/plan2_browser_check.cjs
const { spawn, execFileSync } = require("node:child_process");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const ROOT = path.resolve(__dirname, "..");
const PY = path.join(ROOT, ".venv/bin/python");
const CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome";
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function setup() {
  const base = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), "hub-browser-")));
  const home = path.join(base, "home"), work = path.join(base, "work"), ws = path.join(base, "ws");
  const project = path.join(work, "proj");
  fs.mkdirSync(project, { recursive: true });
  fs.mkdirSync(path.join(ws, ".kiro/agents"), { recursive: true });
  fs.writeFileSync(path.join(ws, ".kiro/agents/orchestrator.json"), "{}");
  execFileSync("git", ["init", "-q", project]);
  const fake = (n) => `${PY} ${path.join(ROOT, "tests", n)}`;
  const env = { ...process.env, AGENT_HUB_HOME: home, AGENT_HUB_ALLOWED_ROOTS: work, AGENT_HUB_ENV_FILE: "/nonexistent",
    AGENT_HUB_KIRO_CMD: fake("fake_kiro.py"), AGENT_HUB_KIRO_WORKSPACE: ws, AGENT_HUB_KIRO_SANDBOX: "false",
    AGENT_HUB_DSH_CMD: fake("fake_worker.py"), AGENT_HUB_WB_CMD: fake("fake_worker.py"),
    AGENT_HUB_CODEX_CMD: fake("fake_codex.py"), AGENT_HUB_CLAUDE_CMD: fake("fake_claude.py"),
    AGENT_HUB_REVIEW_MODE: "off", FAKE_HUB_HOME: home, FAKE_HUB_WORK: project,
    FAKE_WORKER: path.join(ROOT, "tests/fake_worker.py") };
  for (const k of Object.keys(env)) if (/^(https?|all)_proxy$/i.test(k) || k === "AGENT_HUB_PARENT_TASK") delete env[k];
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
  async waitFor(expr, ms = 15000) { const end = Date.now() + ms;
    while (Date.now() < end) { if (await this.eval(expr).catch(() => false)) return true; await sleep(200); }
    throw new Error("等待超时：" + expr); }
  async go(url) { await this.send("Page.navigate", { url }); await sleep(800); }
}

async function main() {
  const { base, home, project, env } = setup();
  const port = 8790 + Math.floor(Math.random() * 5);
  const web = spawn(PY, ["-m", "agent_hub.web", "--port", String(port)], { cwd: ROOT, env, stdio: "ignore" });
  const chrome = spawn(CHROME, ["--headless=new", "--remote-debugging-port=9333", `--user-data-dir=${base}/chrome`,
    "--no-first-run", "about:blank"], { stdio: "ignore" });
  const results = [];
  try {
    for (let i = 0; i < 50 && !fs.existsSync(path.join(home, "web-token")); i++) await sleep(200);
    const token = fs.readFileSync(path.join(home, "web-token"), "utf8").trim();
    const origin = `http://127.0.0.1:${port}`;
    const api = async (p, opts = {}) => (await fetch(origin + p, { ...opts, headers: { Authorization: "Bearer " + token,
      "Content-Type": "application/json" }, body: opts.body && JSON.stringify(opts.body) })).json();
    let target;
    for (let i = 0; i < 50 && !target; i++) { await sleep(200);
      target = await fetch("http://127.0.0.1:9333/json").then((r) => r.json()).then((l) => l.find((t) => t.type === "page")).catch(() => null); }
    const page = new Page(new WebSocket(target.webSocketDebuggerUrl));
    await new Promise((r) => (page.ws.onopen = r));
    await page.send("Runtime.enable"); await page.send("Page.enable");
    await page.go(`${origin}/#token=${token}&r=/overview`);
    for (const [label, width] of [["桌面", 1440], ["窄屏", 390]]) {
      await page.send("Emulation.setDeviceMetricsOverride", { width, height: 1000, deviceScaleFactor: 1, mobile: width < 600 });
      const step = async (name, fn) => { try { await fn(); results.push([label, name, "通过"]); }
        catch (e) { results.push([label, name, "失败：" + e.message]); } };
      let lead;
      await step("派发", async () => {
        await page.go(`${origin}/#/new`);
        await page.waitFor(`[...document.querySelectorAll("select")].some(s => [...s.options].some(o => o.value === ${JSON.stringify(project)}))`);
        await page.eval(`(() => { const sel = [...document.querySelectorAll("select")].find(s => [...s.options].some(o => o.value === ${JSON.stringify(project)}));
          sel.value = ${JSON.stringify(project)}; sel.dispatchEvent(new Event("change"));
          document.querySelector('input[name="dispatch-mode"][value="standard"]').click();  // 本脚本关闭了独立审查，极致省额不可用
          const ta = document.querySelector("textarea"); ta.value = "PORTQUESTION WAITDECISION ${label}"; ta.dispatchEvent(new Event("input"));
          [...document.querySelectorAll("button")].find(b => b.textContent === "提交任务").click(); return true; })()`);
        await page.waitFor(`location.hash.startsWith("#/tasks/")`);
        lead = await page.eval(`decodeURIComponent(location.hash.split("/")[2])`);
        const info = await api(`/api/tasks/${lead}`);
        if (info.role !== "lead" || !info.prompt.includes(label)) throw new Error(JSON.stringify(info).slice(0, 200));
      });
      await step("人工答复", async () => {
        const end = Date.now() + 20000;
        while (Date.now() < end && !((await api("/api/decisions")).items || []).some((i) => i.main_id === lead)) await sleep(300);
        await page.go(`${origin}/#/decisions`);
        await page.waitFor(`[...document.querySelectorAll("button")].some(b => b.textContent === "提交说明")`);
        await page.eval(`(() => { const ta = [...document.querySelectorAll("textarea")].at(0); ta.value = "用 8080"; ta.dispatchEvent(new Event("input"));
          [...document.querySelectorAll("button")].find(b => b.textContent === "提交说明").click(); return true; })()`);
        const end2 = Date.now() + 10000; let item;
        while (Date.now() < end2) { item = ((await api(`/api/main-tasks/${lead}`)).decisions || []).find((d) => d.question === "使用哪个端口？");
          if (item && item.state !== "pending") break; await sleep(300); }
        if (!item || item.state === "pending" || item.answer !== "用 8080") throw new Error(JSON.stringify(item).slice(0, 200));
      });
      await step("失败重投", async () => {
        const failed = (await api("/api/tasks", { method: "POST", body: { worker: "dsh", prompt: `FAIL ${label}`, cwd: project } })).task_id;
        const end = Date.now() + 15000;
        while (Date.now() < end && (await api(`/api/tasks/${failed}`)).status === "running") await sleep(300);
        await page.go(`${origin}/#/tasks/${failed}`);
        await page.waitFor(`[...document.querySelectorAll("button")].some(b => b.textContent === "以此为模板重新派发")`);
        await page.eval(`[...document.querySelectorAll("button")].find(b => b.textContent === "以此为模板重新派发").click(), true`);
        await page.waitFor(`location.hash === "#/new" && document.querySelector("textarea")?.value === "FAIL ${label}"`);
        await page.eval(`(() => { const ta = document.querySelector("textarea"); ta.value = "重投 ${label}"; ta.dispatchEvent(new Event("input"));
          [...document.querySelectorAll("button")].find(b => b.textContent === "提交任务").click(); return true; })()`);
        await page.waitFor(`location.hash.startsWith("#/tasks/") && !location.hash.includes(${JSON.stringify(failed)})`);
        const again = await page.eval(`decodeURIComponent(location.hash.split("/")[2])`);
        const info = await api(`/api/tasks/${again}`);
        if (info.worker !== "dsh" || info.prompt !== `重投 ${label}`) throw new Error(JSON.stringify(info).slice(0, 200));
      });
      await step("查看报告", async () => {
        await page.go(`${origin}/#/main/${lead}/report`);
        await page.waitFor(`document.querySelector("#app").innerText.includes("交付")`);
        await page.go(`${origin}/#/main/${lead}/report`);  // 原链接刷新后仍进入报告
        await page.waitFor(`location.hash.endsWith("/report") && document.querySelector("#app").innerText.includes("交付")`);
      });
      await step("撤销偏好", async () => {
        const q = `演示偏好 ${label}`;
        const entry = (await api("/api/preferences", { method: "POST", body: { question: q, answer: "是", scope: "project", project } })).entry;
        await page.go(`${origin}/#/config`);
        await page.waitFor(`[...document.querySelectorAll("p")].some(p => p.textContent.includes(${JSON.stringify(q)}))`);
        await page.eval(`[...document.querySelectorAll("p")].find(p => p.textContent.includes(${JSON.stringify(q)})).querySelector("button").click(), true`);
        const end = Date.now() + 5000; let gone = false;
        while (Date.now() < end && !gone) {  // 已撤销的记录不再出现在列表中
          gone = !(await api("/api/preferences")).decisions.some((d) => d.id === entry.id); await sleep(200); }
        await page.waitFor(`![...document.querySelectorAll("p")].some(p => p.textContent.includes(${JSON.stringify(q)}))`);
        if (!gone) throw new Error("偏好未撤销");
      });
      const overflow = await page.eval(`document.documentElement.scrollWidth - window.innerWidth`);
      results.push([label, `页面横向溢出 ${overflow}px`, overflow <= 0 ? "无" : "有（迁移前已存在，见 plan2.md E1 记录）"]);
    }
    if (page.errors.length) results.push(["全部", "脚本错误", page.errors.join("；").slice(0, 500)]);
  } finally {
    web.kill(); chrome.kill();
    await sleep(500);
    fs.rmSync(base, { recursive: true, force: true });
  }
  for (const r of results) console.log(r.join(" · "));
  const failed = results.filter((r) => r[2].startsWith("失败") || r[1] === "脚本错误");
  console.log(failed.length ? "FAIL" : "PASS");
  process.exit(failed.length ? 1 : 0);
}

main().catch((e) => { console.error(e); process.exit(1); });
