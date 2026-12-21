const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

test("追加需求先展示影响，再提交确认，失败时保留重试入口", async () => {
  let dialog;
  const calls = [];
  function h(tag, attrs, ...children) {
    return {tag, attrs, children, append(...args){children.push(...args);},
      replaceChildren(...args){children.splice(0,children.length,...args);},
      addEventListener(){}, showModal(){}};
  }
  const window = {};
  const document = {body:{append(el){dialog=el;}}};
  const api = async (url, opts) => {
    calls.push({url,opts});
    if (!opts) return {pending:null};
    if (url.endsWith("/confirm")) {
      if (calls.length===3) throw Error("网络异常");
      return {version:2};
    }
    return {id:"abc",diff:"+ 新需求",affected_units:["U1"],invalidated_acceptance_items:["A1"],
      preserved_acceptance_items:["A2"],cost_estimate:{possible_rework:1}};
  };
  vm.runInNewContext(fs.readFileSync(require.resolve("../agent_hub/static/changes.js"),"utf8"),
                     {window,h,api,document});
  await window.ChangeManager.showDialog("m");
  const [,body,status] = dialog.children;
  const [text,reason,preview] = body.children;
  text.value="新需求"; reason.value="业务变动";
  await preview.attrs.onclick();
  assert.equal(calls[1].opts.body.reason,reason.value);
  assert.equal(calls.length,2);
  assert.match(body.children.map(e=>e.children.join("")).join(" "),/U1.*A1.*A2/);
  const confirm = body.children.find(e=>e.children[0]==="确认追加");
  await confirm.attrs.onclick();
  assert.equal(status.textContent,"网络异常");
  assert.equal(confirm.disabled,false);
  await confirm.attrs.onclick();
  assert.equal(calls[3].url,"/api/main-tasks/m/changes/abc/confirm");
  assert.match(status.textContent,/v2 已确认/);
});
