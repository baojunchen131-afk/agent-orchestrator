// E1 起 app.js 拆成多个脚本：按 index.html 的加载顺序拼接 app-*.js 与 app.js，供按源码切片的用例使用。
const fs = require("node:fs");
const path = require("node:path");

const dir = path.join(__dirname, "../agent_hub/static");

function appScripts() {
  const html = fs.readFileSync(path.join(dir, "index.html"), "utf8");
  return [...html.matchAll(/<script src="\/static\/(app[\w-]*\.js)"><\/script>/g)].map((m) => m[1]);
}

function appSource() {
  return appScripts().map((name) => fs.readFileSync(path.join(dir, name), "utf8")).join("\n");
}

module.exports = { appScripts, appSource };
