// 只读巡检一个正在运行的 Hub 网页：逐页打开并按稳定的 DOM 属性核对，记录脚本错误、失败的资源和接口。
// 不点击会写入的按钮，不派发任务；派发页只调用只读的预览接口。结束时核对任务目录没有变化。
// 每项结果为 PASS / FAIL / SKIP（没有可检查的数据时 SKIP 并说明原因），存在 FAIL 时退出码为 1。
// 用法：node scripts/web_smoke_check.cjs [端口，默认 8765]   环境变量 AGENT_HUB_HOME 指定数据目录（读取 web-token）
const { spawn } = require("node:child_process");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome";
const port = Number(process.argv[2] || 8765);
const home = process.env.AGENT_HUB_HOME || path.join(os.homedir(), ".agent-hub");
const PAGE_SIZE = 20;  // 与任务中心 viewMainTasks 的 limit 一致
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// 只读校验分两层：
// 1. 浏览器侧：记录巡检页面发出的全部请求，除只读的派发预览 POST 外，任何非 GET 请求都判失败（主要保证）。
// 2. 数据侧：比较巡检前后都存在的文件。服务自身会正常写入的内容不计入：日志、链计划（tasks/<链根>/plan/）、
//    开始或结束时仍有任务在运行的整条任务链、巡检期间新建的任务目录（单独列出，不判失败）。
function readMeta(dir) { try { return JSON.parse(fs.readFileSync(path.join(dir, "meta.json"), "utf8")); } catch (_) { return {}; } }
function homeSnapshot() {
  const files = new Map(), chains = new Map(), activeChains = new Set();
  // 服务原子写会短暂留下 .hub-*.tmp，随即改名；跳过它们，并容忍快照期间文件消失
  const skipFile = (f) => f.endsWith(".log") || /^\.hub-.*\.tmp$/.test(f);
  const stat = (file) => { try { const st = fs.statSync(file); return `${st.size}@${st.mtimeMs}`; } catch (_) { return null; } };
  const put = (key, file) => { const sig = stat(file); if (sig) files.set(key, sig); };
  for (const name of fs.existsSync(home) ? fs.readdirSync(home) : []) {
    const file = path.join(home, name);
    if (!skipFile(name) && fs.existsSync(file) && fs.statSync(file).isFile()) put(name, file);
  }
  const dir = path.join(home, "tasks");
  for (const name of fs.existsSync(dir) ? fs.readdirSync(dir) : []) {
    const task = path.join(dir, name);
    if (!fs.statSync(task).isDirectory()) continue;
    const meta = readMeta(task);
    // 与 tasks/plan.chain_of 的归链规则一致：审查归原链，续跑和子任务归链根
    const chain = meta.review_root || meta.agent_root || meta.budget_root || meta.review_of || name;
    chains.set(name, chain);
    if (!fs.existsSync(path.join(task, "result.json"))) activeChains.add(chain);
    const walk = (d, rel) => { for (const f of fs.readdirSync(d)) { const p = path.join(d, f), r = rel + "/" + f;
      if (skipFile(f) || !fs.existsSync(p)) continue;
      if (fs.statSync(p).isDirectory()) { if (!(rel === name && f === "plan")) walk(p, r); }
      else put("tasks/" + r, p); } };
    walk(task, name);
  }
  return { files, chains, activeChains };
}
function compareSnapshots(before, after) {
  const active = new Set([...before.activeChains, ...after.activeChains]);
  const changed = [];
  for (const [file, sig] of before.files) {
    const task = file.startsWith("tasks/") ? file.split("/")[1] : null;
    if (task && active.has(before.chains.get(task))) continue;
    if (after.files.get(file) !== sig) changed.push(after.files.has(file) ? "修改 " + file : "删除 " + file);
  }
  const created = [...after.chains.keys()].filter((t) => !before.chains.has(t));
  return { changed, created, checked: [...before.files.keys()].length };
}

async function main() {
  const token = fs.readFileSync(path.join(home, "web-token"), "utf8").trim();
  const origin = `http://127.0.0.1:${port}`;
  const api = async (p) => { const r = await fetch(origin + p, { headers: { Authorization: "Bearer " + token } });
    const data = await r.json().catch(() => ({})); if (!r.ok) throw new Error(`${r.status} ${p}：${data.error || ""}`); return data; };
  const before = homeSnapshot();
  const profile = fs.mkdtempSync(path.join(os.tmpdir(), "hub-smoke-"));
  const dbg = 9334 + Math.floor(Math.random() * 40);
  const chrome = spawn(CHROME, ["--headless=new", `--remote-debugging-port=${dbg}`, `--user-data-dir=${profile}`,
    "--no-first-run", "about:blank"], { stdio: "ignore" });
  const results = [], errors = [], failed = [], writes = [];
  const record = (name, status, reason = "") => results.push([name, status, reason]);
  try {
    let target;
    for (let i = 0; i < 50 && !target; i++) { await sleep(200);
      target = await fetch(`http://127.0.0.1:${dbg}/json`).then((r) => r.json()).then((l) => l.find((t) => t.type === "page")).catch(() => null); }
    const ws = new WebSocket(target.webSocketDebuggerUrl);
    await new Promise((r) => (ws.onopen = r));
    let id = 0; const pending = new Map();
    ws.onmessage = (m) => { const d = JSON.parse(m.data);
      if (d.id && pending.has(d.id)) { pending.get(d.id)(d); pending.delete(d.id); }
      if (d.method === "Runtime.exceptionThrown") errors.push(d.params.exceptionDetails.exception?.description || "exception");
      if (d.method === "Runtime.consoleAPICalled" && d.params.type === "error") errors.push(JSON.stringify(d.params.args).slice(0, 200));
      if (d.method === "Network.responseReceived" && d.params.response.status >= 400
          && !d.params.response.url.endsWith("/favicon.ico")) failed.push(`${d.params.response.status} ${d.params.response.url}`);
      if (d.method === "Network.loadingFailed" && !d.params.canceled) failed.push(`失败 ${d.params.errorText}`);
      if (d.method === "Network.requestWillBeSent") { const { method, url } = d.params.request;
        if (method !== "GET" && !(method === "POST" && new URL(url).pathname === "/api/dispatch/preview")) writes.push(`${method} ${url}`); } };
    const send = (method, params = {}) => { const n = ++id; ws.send(JSON.stringify({ id: n, method, params }));
      return new Promise((r) => pending.set(n, r)); };
    const evaluate = async (expr) => {
      const r = await send("Runtime.evaluate", { expression: expr, awaitPromise: true, returnByValue: true });
      if (r.result.exceptionDetails) throw new Error(r.result.exceptionDetails.exception?.description || "页面求值失败");
      return r.result.result?.value; };
    const waitFor = async (expr, ms = 15000) => { const end = Date.now() + ms;
      while (Date.now() < end) { if (await evaluate(expr).catch(() => false)) return true; await sleep(200); } return false; };
    const open = async (hash) => { await send("Page.navigate", { url: `${origin}/${hash}` });
      await waitFor(`location.hash === ${JSON.stringify(hash)} && document.readyState === "complete"`);
      await send("Page.reload"); await waitFor(`document.readyState === "complete" && !!document.querySelector("#app")`); };
    const abnormal = [];  // 页面上出现 undefined / NaN 等异常文本（null 在预算说明中是合法字样，不计）
    const scan = async (name) => { const hit = await evaluate(`(document.querySelector("#app").innerText.match(/.{0,20}\\b(undefined|NaN)\\b.{0,20}/) || [""])[0]`);
      if (hit) abnormal.push(`${name}：${hit}`); };
    // 执行详情、主任务详情、时间线、交付报告会原样显示 Agent 输出和用户输入，其中可能本来就有 undefined 等字样，不做异常文本扫描
    const RAW_TEXT_PAGES = new Set(["主任务详情", "时间线", "交付报告", "执行详情", "原始执行列表"]);
    const check = async (name, hash, ready, ms) => {
      await open(hash);
      const ok = await waitFor(ready, ms);
      record(name, ok ? "PASS" : "FAIL", ok ? "" : "等待超时：" + ready.replace(/\s+/g, " ").slice(0, 120));
      if (!RAW_TEXT_PAGES.has(name)) await scan(name);
    };
    await send("Runtime.enable"); await send("Page.enable"); await send("Network.enable");
    await send("Page.navigate", { url: `${origin}/#token=${token}&r=/overview` });
    await waitFor(`location.hash === "#/overview"`);
    const text = `document.querySelector("#app").innerText`;
    const loaded = `document.querySelector('[data-testid="center-count"]')?.dataset.state`;

    // 与页面相同的 scope、筛选和分页参数
    const params = (scope) => new URLSearchParams({ q: "", project: "", lead: "", scope, state: "", offset: 0, limit: PAGE_SIZE });
    const active = await api("/api/main-tasks?" + params("active"));
    const archived = await api("/api/main-tasks?" + params("archived"));
    const main = active.tasks.find((r) => (r.units || []).length) || active.tasks[0];
    const lead = main && (main.lead_id || main.current_id);

    await check("总览", "#/overview", `${text}.includes("Kiro")`);

    // 任务中心：列表渲染完成后，卡片数量与接口一致；空列表显示空状态
    await open("#/tasks");
    if (!(await waitFor(`["loaded", "error"].includes(${loaded})`))) record("任务中心列表", "FAIL", "列表没有完成渲染");
    else if ((await evaluate(loaded)) === "error") record("任务中心列表", "FAIL", "页面显示加载失败");
    else {
      const dom = await evaluate(`({ cards: document.querySelectorAll("details.main-task[data-main]").length,
        total: document.querySelector('[data-testid="center-count"]').dataset.total,
        empty: !!document.querySelector('[data-testid="center-empty"]'),
        ids: [...document.querySelectorAll("details.main-task[data-main]")].map(d => d.dataset.main) })`);
      const want = active.tasks.map((t) => t.main_id);
      const ok = dom.cards === want.length && dom.total === String(active.total) && dom.empty === (active.total === 0)
        && want.every((x, i) => dom.ids[i] === x);
      record("任务中心列表", ok ? "PASS" : "FAIL", ok ? `${active.total} 个主任务${active.total ? "" : "（空列表）"}`
        : `页面 ${dom.cards} 张卡片 / 总数 ${dom.total}，接口 ${want.length} / ${active.total}`);
    }
    // 主任务展开：点击第一个折叠的主任务，内容区应显示其编号
    const closed = await evaluate(`[...document.querySelectorAll("details.main-task[data-main]")].find(d => !d.open)?.dataset.main || ""`).catch(() => "");
    if (!closed) record("主任务展开", "SKIP", active.total ? "所有主任务都已展开" : archived.total ? "只有已归档的主任务" : "没有主任务");
    else {
      await evaluate(`document.querySelector('details.main-task[data-main="${closed}"] > summary').click(), true`);
      const ok = await waitFor(`(() => { const d = document.querySelector('details.main-task[data-main="${closed}"]');
        return d.open && d.querySelector(".main-content").innerText.includes("${closed}"); })()`, 5000);
      record("主任务展开", ok ? "PASS" : "FAIL", ok ? closed.slice(-6) : "展开后没有显示内容");
    }
    // 归档页签：与接口的归档总数一致
    await evaluate(`[...document.querySelectorAll(".center-tabs button")].find(b => b.textContent.startsWith("已归档"))?.click(), true`);
    const archivedOk = await waitFor(`${loaded} === "loaded" && document.querySelector('[data-testid="center-count"]').dataset.total === "${archived.total}"
      && document.querySelectorAll("details.main-task[data-main]").length === ${archived.tasks.length}`);
    record("已归档列表", archivedOk ? "PASS" : "FAIL", archivedOk ? `${archived.total} 个` : "与接口不一致");
    // 筛选导致当前列表为空：搜索一个不存在的关键词，应显示空状态而不是报错（只改页面筛选，不写数据）
    await evaluate(`[...document.querySelectorAll(".center-tabs button")].find(b => b.textContent.startsWith("全部"))?.click(), true`);
    await evaluate(`(() => { const q = document.querySelector('input[type="search"]'); q.value = "巡检-不存在-${Date.now()}";
      q.dispatchEvent(new Event("input")); return true; })()`);
    const emptyOk = await waitFor(`${loaded} === "loaded" && document.querySelector('[data-testid="center-count"]').dataset.total === "0"
      && !!document.querySelector('[data-testid="center-empty"]') && !document.querySelector("details.main-task[data-main]")`);
    record("筛选后为空的列表", emptyOk ? "PASS" : "FAIL", emptyOk ? "显示空状态" : "没有显示空状态");

    if (main) {
      await check("主任务详情", `#/main/${main.main_id}`, `${text}.includes("${main.main_id}") || ${text}.length > 200`);
      await check("时间线", `#/main/${main.main_id}/timeline`, `${text}.length > 100 && !${text}.includes("加载失败")`);
      await check("交付报告", `#/main/${main.main_id}/report`, `${text}.includes("交付")`);
    } else for (const name of ["主任务详情", "时间线", "交付报告"]) record(name, "SKIP", archived.total ? "只有已归档的主任务" : "没有主任务");
    if (lead) await check("执行详情", `#/tasks/${lead}`, `${text}.includes("${lead}")`);
    else record("执行详情", "SKIP", "没有执行记录");
    const executions = (await api("/api/tasks?limit=200")).tasks || [];
    await check("原始执行列表", "#/executions", executions.length
      ? `document.querySelectorAll("tbody tr.clickable").length === ${executions.length}`
      : `[...document.querySelectorAll("tbody td")].some(td => td.textContent === "没有任务")`);
    await check("人工决策入口", "#/decisions", `${text}.includes("待办") || ${text}.includes("决策")`);
    await check("派发页面", "#/new", `document.querySelectorAll(".mode-card").length === 3 && !!document.querySelector("#dispatch-template")
      && [...document.querySelector("#role-controller").options].some(o => o.textContent.includes("Kiro"))
      && document.querySelector(".dispatch-preview").innerText.trim() !== "" && !document.querySelector(".dispatch-preview").innerText.includes("正在计算")`);
    await check("配置页面", "#/config", `${text}.includes("保存") && ${text}.includes("任务模板")`);
    await check("编排规则页面", "#/steering", `${text}.length > 50`);
    record("页面异常文本", abnormal.length ? "FAIL" : "PASS", abnormal.join("；").slice(0, 300));
  } catch (e) {
    record("巡检执行", "FAIL", e.message);
  } finally {
    chrome.kill(); await sleep(300); fs.rmSync(profile, { recursive: true, force: true });
  }
  record("脚本错误", errors.length ? "FAIL" : "PASS", errors.join("；").slice(0, 300));
  record("失败的请求", failed.length ? "FAIL" : "PASS", failed.join("；").slice(0, 300));
  record("只读（未发出写请求）", writes.length ? "FAIL" : "PASS", writes.join("；").slice(0, 300));
  const diff = compareSnapshots(before, homeSnapshot());
  record("只读（数据目录未变化）", diff.changed.length ? "FAIL" : "PASS", diff.changed.length
    ? diff.changed.slice(0, 5).join("；") : `核对 ${diff.checked} 个文件${diff.created.length ? `；期间服务新建 ${diff.created.length} 个任务目录（非巡检写入）` : ""}`);
  for (const [name, status, reason] of results) console.log(`${status} ${name}${reason ? " · " + reason : ""}`);
  const count = (s) => results.filter((r) => r[1] === s).length;
  console.log(`PASS ${count("PASS")} · FAIL ${count("FAIL")} · SKIP ${count("SKIP")}`);
  console.log(count("FAIL") ? "FAIL" : "PASS");
  process.exit(count("FAIL") ? 1 : 0);
}

main().catch((e) => { console.error(e); process.exit(1); });
