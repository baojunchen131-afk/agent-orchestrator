// 只读检查一个正在运行的 Hub 网页：逐页打开并核对关键内容，记录脚本错误、失败的静态资源和接口。
// 不点击会写入的按钮，不派发任务。用法：node scripts/web_smoke_check.cjs [端口，默认 8765]
const { spawn } = require("node:child_process");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome";
const port = Number(process.argv[2] || 8765);
const home = process.env.AGENT_HUB_HOME || path.join(os.homedir(), ".agent-hub");
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function main() {
  const token = fs.readFileSync(path.join(home, "web-token"), "utf8").trim();
  const origin = `http://127.0.0.1:${port}`;
  const api = async (p) => (await fetch(origin + p, { headers: { Authorization: "Bearer " + token } })).json();
  const profile = fs.mkdtempSync(path.join(os.tmpdir(), "hub-smoke-"));
  const chrome = spawn(CHROME, ["--headless=new", "--remote-debugging-port=9334", `--user-data-dir=${profile}`,
    "--no-first-run", "about:blank"], { stdio: "ignore" });
  const results = [], errors = [], failed = [];
  try {
    let target;
    for (let i = 0; i < 50 && !target; i++) { await sleep(200);
      target = await fetch("http://127.0.0.1:9334/json").then((r) => r.json()).then((l) => l.find((t) => t.type === "page")).catch(() => null); }
    const ws = new WebSocket(target.webSocketDebuggerUrl);
    await new Promise((r) => (ws.onopen = r));
    let id = 0; const pending = new Map();
    ws.onmessage = (m) => { const d = JSON.parse(m.data);
      if (d.id && pending.has(d.id)) { pending.get(d.id)(d); pending.delete(d.id); }
      if (d.method === "Runtime.exceptionThrown") errors.push(d.params.exceptionDetails.exception?.description || "exception");
      if (d.method === "Runtime.consoleAPICalled" && d.params.type === "error") errors.push(JSON.stringify(d.params.args).slice(0, 200));
      if (d.method === "Network.responseReceived" && d.params.response.status >= 400
          && !d.params.response.url.endsWith("/favicon.ico")) failed.push(`${d.params.response.status} ${d.params.response.url}`);
      if (d.method === "Network.loadingFailed" && !d.params.canceled) failed.push(`失败 ${d.params.errorText}`); };
    const send = (method, params = {}) => { const n = ++id; ws.send(JSON.stringify({ id: n, method, params }));
      return new Promise((r) => pending.set(n, r)); };
    const evaluate = async (expr) => (await send("Runtime.evaluate", { expression: expr, awaitPromise: true, returnByValue: true })).result.result?.value;
    const waitFor = async (expr, ms = 15000) => { const end = Date.now() + ms;
      while (Date.now() < end) { if (await evaluate(expr).catch(() => false)) return true; await sleep(250); } return false; };
    await send("Runtime.enable"); await send("Page.enable"); await send("Network.enable");
    await send("Page.navigate", { url: `${origin}/#token=${token}&r=/overview` }); await sleep(1500);
    const rows = (await api("/api/main-tasks?scope=all&limit=50")).tasks || [];
    const main = rows.find((r) => (r.units || []).length) || rows[0];
    const lead = main && (main.lead_id || main.current_id);
    const text = `document.querySelector("#app").innerText`;
    const pages = [
      ["总览", "#/overview", `${text}.includes("Kiro")`],
      ["主任务列表", "#/tasks", `${text}.includes("${main ? main.main_id.slice(-6) : ""}") || document.querySelectorAll(".main-card, .card").length > 2`],
      ["主任务详情", `#/main/${main?.main_id}`, `${text}.length > 200`],
      ["时间线", `#/main/${main?.main_id}/timeline`, `${text}.length > 200`],
      ["交付报告", `#/main/${main?.main_id}/report`, `${text}.includes("交付")`],
      ["执行详情（历史任务）", `#/tasks/${lead}`, `${text}.includes("${lead}")`],
      ["原始执行列表", "#/executions", `document.querySelectorAll("tbody tr").length > 0`],
      ["人工决策入口", "#/decisions", `${text}.includes("待办") || ${text}.includes("决策")`],
      ["派发页面", "#/new", `[...document.querySelectorAll("select")].some(s => [...s.options].some(o => o.textContent.includes("Kiro")))`],
      ["配置页面", "#/config", `${text}.includes("保存")`],
      ["编排规则页面", "#/steering", `${text}.length > 50`],
    ];
    for (const [name, hash, check] of pages) {
      await send("Page.navigate", { url: `${origin}/${hash}` });
      await sleep(600);
      await send("Page.reload");  // 原链接刷新
      results.push([name, (await waitFor(check)) ? "通过" : "失败"]);
    }
    await send("Page.navigate", { url: `${origin}/#/tasks` });
    await waitFor(`document.querySelectorAll("details.main-task").length > 0`);
    const expanded = await evaluate(`(async () => { const d = [...document.querySelectorAll("details.main-task")].find(x => !x.open);
      if (!d) return "没有可展开的主任务"; d.querySelector("summary").click();
      await new Promise(r => setTimeout(r, 800)); return d.open && d.innerText.length > d.querySelector("summary").innerText.length ? "通过" : "失败"; })()`);
    results.push(["主任务展开子任务", expanded]);
    const workers = await evaluate(`(() => { location.hash = "#/new"; return true; })()`) && await waitFor(
      `[...document.querySelectorAll("select")].length >= 3`) && await evaluate(`[...document.querySelectorAll("select")].map(s => [...s.options].map(o => o.textContent).join("/")).join(" | ")`);
    results.push(["派发页主控与执行者选项", workers && /Kiro/.test(workers) && /DSH|dsh/.test(workers) ? "通过" : "失败"]);
  } finally {
    chrome.kill(); await sleep(300); fs.rmSync(profile, { recursive: true, force: true });
  }
  for (const r of results) console.log(r.join(" · "));
  console.log("脚本错误", errors.length ? errors.join("；") : "无");
  console.log("失败的请求", failed.length ? failed.join("；") : "无");
  const bad = results.some((r) => r[1] === "失败") || errors.length || failed.length;
  console.log(bad ? "FAIL" : "PASS");
  process.exit(bad ? 1 : 0);
}

main().catch((e) => { console.error(e); process.exit(1); });
