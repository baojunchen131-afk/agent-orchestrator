const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const source = fs.readFileSync(path.join(__dirname, "../agent_hub/static/app.js"), "utf8");
const apiSource = source.slice(source.indexOf("async function api("), source.indexOf("let toastTimer"));
function request(status, body) {
  const fetch = async () => ({ok: status === 200, status, json: async () => body});
  return vm.runInNewContext(apiSource + "\napi('/api/tasks/test')", {fetch, TOKEN: () => ""});
}

test("failed task details retain error and validation output", async () => {
  const detail = {status: "failed", error: "test failed", validation_tail: "diagnostics"};
  assert.deepEqual(await request(200, detail), detail);
  await assert.rejects(request(404, {error: "missing task"}), /missing task/);
});
