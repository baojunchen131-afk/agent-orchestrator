// web_smoke_check.cjs 的场景测试：为每种数据场景建一个临时 Hub（假任务记录，不调用模型），
// 启动网页服务后运行巡检，核对结果符合预期。最后用一份故意出错的前端代码确认巡检会失败。
// 用法：node scripts/web_smoke_scenarios.cjs
const { spawn } = require("node:child_process");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const ROOT = path.resolve(__dirname, "..");
const PY = path.join(ROOT, ".venv/bin/python");
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
let seq = 0;

function task(home, fields, result = { status: "succeeded" }) {
  const id = `20261225-1200${String(seq).padStart(2, "0")}-${fields.worker || "kiro"}-${String(++seq).padStart(6, "0")}`;
  const dir = path.join(home, "tasks", id);
  fs.mkdirSync(dir, { recursive: true });
  fs.writeFileSync(path.join(dir, "meta.json"), JSON.stringify({ worker: "kiro", prompt: "场景任务 " + seq, cwd: home,
    created_at: 1798000000 + seq, timeout_s: 60, ...fields }));
  fs.writeFileSync(path.join(dir, "result.json"), JSON.stringify({ finished_at: 1798000100 + seq, ...result }));
  return id;
}
const lead = (home, result) => task(home, { role: "lead", source: "web" }, result);

const SCENARIOS = {
  "完全没有任务": () => {},
  "只有一个任务": (h) => { task(h, { worker: "dsh", role: "worker", source: "web" }); },
  "只有两个直接派发的 Worker 任务": (h) => { task(h, { worker: "dsh", role: "worker" }); task(h, { worker: "claude", role: "worker" }); },
  "主任务包含多个子任务": (h) => { const l = lead(h); for (const w of ["dsh", "codex", "kiro"]) task(h, { worker: w, role: "worker", parent_id: l, budget_root: l }); },
  "只有已归档任务": (h) => { const l = lead(h); fs.writeFileSync(path.join(h, "main-archives.json"), JSON.stringify([l])); },
  "只有异常或未验收任务": (h) => { lead(h, { status: "failed", error: "模拟失败" }); task(h, { worker: "dsh", role: "worker" }, { status: "timeout" }); },
  "超过一页（分页）": (h) => { for (let i = 0; i < 25; i++) task(h, { worker: "dsh", role: "worker" }); },
};

async function serve(home, root) {
  const env = { ...process.env, AGENT_HUB_HOME: home, AGENT_HUB_ALLOWED_ROOTS: home, AGENT_HUB_ENV_FILE: "/nonexistent",
    AGENT_HUB_KIRO_SANDBOX: "false", AGENT_HUB_KIRO_WORKSPACE: home };
  for (const k of Object.keys(env)) if (/^(https?|all)_proxy$/i.test(k) || k === "AGENT_HUB_PARENT_TASK") delete env[k];
  const port = 8850 + Math.floor(Math.random() * 100);
  const web = spawn(PY, ["-m", "agent_hub.web", "--port", String(port)], { cwd: root, env, stdio: "ignore" });
  for (let i = 0; i < 75; i++) {
    if (fs.existsSync(path.join(home, "web-token")) && await fetch(`http://127.0.0.1:${port}/static/app.js`).then((r) => r.ok).catch(() => false)) break;
    await sleep(200);
  }
  return { web, port };
}

function check(port, home, during) {
  return new Promise((resolve) => {
    const child = spawn("node", [path.join(__dirname, "web_smoke_check.cjs"), String(port)], { env: { ...process.env, AGENT_HUB_HOME: home } });
    let out = "";
    child.stdout.on("data", (d) => (out += d)); child.stderr.on("data", (d) => (out += d));
    if (during) setTimeout(during, 3000);
    child.on("close", (status) => resolve({ status, stdout: out, stderr: "" }));
  });
}

async function run(name, build, root = ROOT, during = null) {
  const home = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), "hub-smoke-scn-")));
  build(home);
  const { web, port } = await serve(home, root);
  try {
    const r = await check(port, home, during && (() => during(home)));
    const summary = (r.stdout.match(/PASS \d+ · FAIL \d+ · SKIP \d+/) || ["无汇总"])[0];
    const fails = r.stdout.split("\n").filter((l) => l.startsWith("FAIL ") && !/^FAIL$/.test(l));
    const skips = r.stdout.split("\n").filter((l) => l.startsWith("SKIP "));
    return { name, code: r.status, summary, fails, skips, out: r.stdout + r.stderr };
  } finally { web.kill(); }
}

function brokenCopy() {
  // 复制一份代码，让任务中心渲染主任务卡片时抛错（模拟渲染异常）
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "hub-broken-"));
  fs.cpSync(path.join(ROOT, "agent_hub"), path.join(dir, "agent_hub"), { recursive: true,
    filter: (src) => !src.includes("__pycache__") });
  const file = path.join(dir, "agent_hub/static/app-tasks.js");
  const src = fs.readFileSync(file, "utf8");
  fs.writeFileSync(file, src.replace("function mainCard(row, expanded, reload) {",
    "function mainCard(row, expanded, reload) { throw new Error(\"模拟渲染异常\");"));
  if (fs.readFileSync(file, "utf8") === src) throw new Error("没有找到 mainCard，无法制造渲染异常");
  return dir;
}

(async () => {
  const rows = [];
  for (const [name, build] of Object.entries(SCENARIOS)) {
    const r = await run(name, build);
    const ok = r.code === 0;
    rows.push([ok ? "通过" : "失败", name, r.summary, ...r.skips.map((s) => s.slice(5)), ...r.fails]);
    if (!ok) console.error(r.out.slice(-1500));
  }
  const broken = await run("故意制造渲染异常（应失败）", SCENARIOS["主任务包含多个子任务"], brokenCopy());
  rows.push([broken.code === 1 && broken.fails.length ? "通过" : "失败", broken.name, broken.summary, ...broken.fails]);
  // 巡检期间有人改了已结束任务的记录：只读校验必须失败
  const touched = await run("巡检期间数据被修改（应失败）", SCENARIOS["只有一个任务"], ROOT, (home) => {
    const dir = path.join(home, "tasks", fs.readdirSync(path.join(home, "tasks")).find((n) => !n.startsWith(".")));
    fs.appendFileSync(path.join(dir, "result.json"), " ");
  });
  const readonlyFail = touched.fails.some((l) => l.includes("只读"));
  rows.push([touched.code === 1 && readonlyFail ? "通过" : "失败", touched.name, touched.summary, ...touched.fails]);
  for (const r of rows) console.log(r.join(" · "));
  const bad = rows.filter((r) => r[0] === "失败").length;
  console.log(bad ? "FAIL" : "PASS");
  process.exit(bad ? 1 : 0);
})();
