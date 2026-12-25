// Plan3 A5/A6 浏览器验收：临时 Hub 载入脱敏的目录归档案例（三轮主控），桌面与窄屏下核对待办页。
// - 只出现一张“待环境配置”卡，不显示 ** 等 Markdown 标记；总览、主任务详情、待办页计数一致；
// - 配置未变时“重新检测”不通过，“按新配置重新派发”不可点；修改配置（模拟）后检测通过，派发一次（假 Kiro，不调用模型）。
// 用法：node scripts/plan3_decision_ui_check.cjs
const { spawn, execFileSync } = require("node:child_process");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const ROOT = path.resolve(__dirname, "..");
const PY = path.join(ROOT, ".venv/bin/python");
const CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome";
const CASE = path.join(ROOT, "tests/fixtures/plan3_archive_case");
const SHOTS = path.join(ROOT, "docs/screenshots");
const MAIN = "20261225-153958-kiro-90d520";
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function setup() {
  const base = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), "hub-plan3-ui-")));
  const home = path.join(base, "home"), user = path.join(base, "u"), ws = path.join(base, "ws");
  const work = path.join(user, "baojun/workspace"), archive = path.join(user, "baojun/archive");
  fs.mkdirSync(path.join(work, "hub-p2-review"), { recursive: true });
  execFileSync("git", ["init", "-q", path.join(work, "hub-p2-review")]);
  fs.mkdirSync(path.join(ws, ".kiro/agents"), { recursive: true });
  fs.writeFileSync(path.join(ws, ".kiro/agents/orchestrator.json"), "{}");
  const fix = (t) => t.split("/Users/tester").join(user);
  for (const tid of fs.readdirSync(path.join(CASE, "tasks"))) {
    fs.mkdirSync(path.join(home, "tasks", tid), { recursive: true });
    for (const f of fs.readdirSync(path.join(CASE, "tasks", tid)))
      fs.writeFileSync(path.join(home, "tasks", tid, f), fix(fs.readFileSync(path.join(CASE, "tasks", tid, f), "utf8")));
  }
  fs.mkdirSync(path.join(home, "decisions"));
  fs.writeFileSync(path.join(home, "decisions", MAIN + ".json"), fix(fs.readFileSync(path.join(CASE, "decisions", MAIN + ".json"), "utf8")));
  const fake = (n) => `${PY} ${path.join(ROOT, "tests", n)}`;
  const env = { ...process.env, AGENT_HUB_HOME: home, AGENT_HUB_ALLOWED_ROOTS: work, AGENT_HUB_ENV_FILE: "/nonexistent",
    AGENT_HUB_KIRO_CMD: fake("fake_kiro.py"), AGENT_HUB_KIRO_WORKSPACE: ws, AGENT_HUB_KIRO_SANDBOX: "false",
    AGENT_HUB_KIRO_WRITE_SCOPE: "target", AGENT_HUB_CLAUDE_CMD: fake("fake_claude.py"), AGENT_HUB_CODEX_CMD: fake("fake_codex.py"),
    AGENT_HUB_DSH_CMD: fake("fake_worker.py"), AGENT_HUB_WB_CMD: fake("fake_worker.py"), FAKE_HUB_HOME: home };
  for (const k of Object.keys(env)) if (/^(https?|all)_proxy$/i.test(k) || k === "AGENT_HUB_PARENT_TASK") delete env[k];
  return { base, home, work, archive, env };
}

class Page {
  constructor(ws) { this.ws = ws; this.id = 0; this.pending = new Map(); this.errors = [];
    ws.onmessage = (m) => { const d = JSON.parse(m.data);
      if (d.id && this.pending.has(d.id)) { this.pending.get(d.id)(d); this.pending.delete(d.id); }
      if (d.method === "Runtime.exceptionThrown") this.errors.push(d.params.exceptionDetails.exception?.description || "exception"); }; }
  send(method, params = {}) { const id = ++this.id; this.ws.send(JSON.stringify({ id, method, params }));
    return new Promise((r) => this.pending.set(id, r)); }
  async eval(expr) { const r = await this.send("Runtime.evaluate", { expression: expr, awaitPromise: true, returnByValue: true });
    if (r.result.exceptionDetails) throw new Error(r.result.exceptionDetails.exception?.description || expr);
    return r.result.result.value; }
  async waitFor(expr, ms = 10000) { const end = Date.now() + ms;
    while (Date.now() < end) { if (await this.eval(expr).catch(() => false)) return true; await sleep(150); }
    throw new Error("等待超时：" + expr); }
  async go(url) { await this.send("Page.navigate", { url }); await this.waitFor(`document.readyState === "complete"`); }
  async shot(file) { const { result } = await this.send("Page.captureScreenshot", { format: "png", captureBeyondViewport: true });
    fs.writeFileSync(file, Buffer.from(result.data, "base64")); }
}

async function start(env, home) {
  const free = () => new Promise((res) => { const s = require("node:net").createServer(); s.listen(0, "127.0.0.1", () => { const { port } = s.address(); s.close(() => res(port)); }); });
  const port = await free();
  const web = spawn(PY, ["-m", "agent_hub.web", "--port", String(port)], { cwd: ROOT, env, stdio: "ignore" });
  for (let i = 0; i < 100 && !fs.existsSync(path.join(home, "web-token")); i++) await sleep(150);
  const token = fs.readFileSync(path.join(home, "web-token"), "utf8").trim();
  for (let i = 0; i < 100; i++) { if (await fetch(`http://127.0.0.1:${port}/api/overview`, { headers: { Authorization: "Bearer " + token } }).then((r) => r.ok).catch(() => false)) break; await sleep(150); }
  return { web, port, token };
}

(async () => {
  const s = setup();
  let srv = await start(s.env, s.home);
  const dbg = 9500 + Math.floor(Math.random() * 50);
  const chrome = spawn(CHROME, ["--headless=new", `--remote-debugging-port=${dbg}`, `--user-data-dir=${s.base}/chrome`, "--no-first-run", "about:blank"], { stdio: "ignore" });
  const results = [];
  const step = async (name, fn) => { try { await fn(); results.push(["PASS", name]); } catch (e) { results.push(["FAIL", name + "：" + e.message.slice(0, 240)]); } };
  const api = (p, opts = {}) => fetch(`http://127.0.0.1:${srv.port}${p}`, { ...opts, headers: { Authorization: "Bearer " + srv.token, "Content-Type": "application/json" },
    body: opts.body && JSON.stringify(opts.body) }).then((r) => r.json());
  try {
    let target;
    for (let i = 0; i < 50 && !target; i++) { await sleep(200);
      target = await fetch(`http://127.0.0.1:${dbg}/json`).then((r) => r.json()).then((l) => l.find((t) => t.type === "page")).catch(() => null); }
    const page = new Page(new WebSocket(target.webSocketDebuggerUrl));
    await new Promise((r) => (page.ws.onopen = r));
    await page.send("Runtime.enable"); await page.send("Page.enable");
    const origin = () => `http://127.0.0.1:${srv.port}`;
    await page.go(`${origin()}/#token=${srv.token}&r=/overview`);
    for (const [label, width] of [["桌面", 1280], ["窄屏", 390]]) {
      await page.send("Emulation.setDeviceMetricsOverride", { width, height: 1000, deviceScaleFactor: 1, mobile: width < 600 });
      await step(`${label} · 待办页只有一张待环境配置卡，无 Markdown 标记`, async () => {
        await page.go(`${origin()}/#/decisions`);
        await page.waitFor(`document.querySelectorAll(".dc-card").length > 0`);
        const info = await page.eval(`({ n: document.querySelectorAll(".dc-card[data-state=pending]").length,
          blocker: document.querySelector(".dc-card [data-blocker]")?.dataset.blocker, text: document.querySelector(".dc-list").innerText })`);
        if (info.n !== 1 || info.blocker !== "environment") throw new Error(JSON.stringify(info).slice(0, 200));
        if (/\*\*/.test(info.text)) throw new Error("显示了 ** 标记");
        for (const s2 of ["待环境配置", "前往配置", "重新检测", "按新配置重新派发", "/baojun/archive"]) if (!info.text.includes(s2)) throw new Error("缺少 " + s2);
        await page.shot(path.join(SHOTS, `plan3-decision-${width < 600 ? "narrow" : "desktop"}.png`));
      });
      await step(`${label} · 总览与主任务详情计数一致`, async () => {
        const ov = await api("/api/overview"), inbox = await api("/api/decisions"), main = await api(`/api/main-tasks/${MAIN}`);
        const open = (main.decisions || []).filter((d) => ["pending", "deferred", "failed"].includes(d.state)).length;
        if (!(ov.decisions_open === 1 && inbox.decisions.length === 1 && open === 1)) throw new Error(JSON.stringify([ov.decisions_open, inbox.decisions.length, open]));
        await page.go(`${origin()}/#/overview`);
        await page.waitFor(`document.querySelector('[data-testid="overview-todo"]')?.innerText.includes("1 项")`);
      });
      await step(`${label} · 页面无横向溢出`, async () => {
        await page.go(`${origin()}/#/decisions`);
        await page.waitFor(`document.querySelectorAll(".dc-card").length > 0`);
        if (!(await page.eval(`document.documentElement.scrollWidth <= innerWidth + 1`))) throw new Error("横向溢出");
      });
    }
    await step("配置未变：重新检测不通过，派发按钮不可用", async () => {
      await page.eval(`[...document.querySelectorAll("button")].find(b => b.textContent === "重新检测").click(), true`);
      await page.waitFor(`document.querySelector(".dc-list").innerText.includes("仍不满足")`);
      if (!(await page.eval(`[...document.querySelectorAll("button")].find(b => b.textContent === "按新配置重新派发").disabled`))) throw new Error("按钮可用");
      if (fs.readdirSync(path.join(s.home, "tasks")).length !== 3) throw new Error("产生了新执行");
    });
    await step("修改配置（模拟用户在配置页操作）后检测通过，派发一次，重复点击不重复派发", async () => {
      srv.web.kill(); await sleep(500);
      fs.mkdirSync(s.archive, { recursive: true });
      s.env.AGENT_HUB_ALLOWED_ROOTS = `${s.work}:${s.archive}`; s.env.AGENT_HUB_KIRO_WRITE_SCOPE = "allowed";
      srv = await start(s.env, s.home);  // 服务重启后状态从存储恢复（新端口需重新带令牌打开）
      await page.go(`${origin()}/#token=${srv.token}&r=/decisions`);
      await page.waitFor(`document.querySelectorAll(".dc-card").length > 0`);
      await page.eval(`[...document.querySelectorAll("button")].find(b => b.textContent === "重新检测").click(), true`);
      await page.waitFor(`document.querySelector(".dc-list").innerText.includes("已满足")`);
      await page.eval(`(() => { const b = [...document.querySelectorAll("button")].find(b => b.textContent === "按新配置重新派发"); b.click(); b.click(); return true; })()`);
      await page.waitFor(`!document.querySelector(".dc-card[data-state=pending]")`, 15000);
      const runs = fs.readdirSync(path.join(s.home, "tasks")).filter((t) => !t.startsWith("."));
      if (runs.length !== 4) throw new Error("执行数 " + runs.length);
    });
    results.push([page.errors.length ? "FAIL" : "PASS", "页面脚本错误" + (page.errors.length ? "：" + page.errors.join(" | ").slice(0, 200) : "")]);
  } catch (e) { results.push(["FAIL", "执行：" + e.message]); }
  finally { srv.web.kill(); chrome.kill(); }
  for (const r of results) console.log(r.join(" "));
  const bad = results.filter((r) => r[0] === "FAIL").length;
  console.log(`PASS ${results.length - bad} · FAIL ${bad}`);
  console.log(bad ? "FAIL" : "PASS");
  process.exit(bad ? 1 : 0);
})();
