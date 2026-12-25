"use strict";
// 路由：按地址栏切换页面并清理定时刷新。
// ---------- 路由 ----------
let timers = [];
function every(ms, fn) { timers.push(setInterval(fn, ms)); }
function clearTimers() { timers.forEach(clearInterval); timers = []; }

const app = document.getElementById("app");
// 页面函数定义在后续脚本中，路由表在调用时取值
const routes = () => ({ main: viewMainDetail, decisions: viewDecisions, overview: viewOverview, tasks: viewMainTasks, executions: viewTasks, mains: viewMainTasks, task: viewTask, new: viewNew, config: viewConfig, steering: viewSteering, workspaces: viewWorkspaces });

function route() {
  clearTimers();
  const parts = location.hash.replace(/^#\/?/, "").split("/");
  let name = parts[0] || "overview";
  if (name === "tasks" && parts[1]) name = "task";
  document.querySelectorAll("nav a").forEach((a) =>
    a.classList.toggle("active", a.dataset.tab === (name === "main" || name === "task" || name === "mains" || name === "executions" ? "tasks" : name)));
  app.replaceChildren();
  if (!TOKEN()) {
    app.append(h("div", { class: "card bad" }, "缺少访问 token。请用 agent-hub-web 启动时打印的完整地址打开页面。"));
    return;
  }
  (routes()[name] || viewOverview)(decodeURIComponent(parts[1] || ""));
}
window.addEventListener("hashchange", route);
