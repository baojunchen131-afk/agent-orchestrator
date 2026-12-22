const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const source = fs.readFileSync(require.resolve("../agent_hub/static/app.js"), "utf8");

function h(tag, attrs, ...children) {
  return {tag,...attrs,children:children.flat(),replaceChildren(...kids){this.children=kids;}};
}
function load(extra={}) {
  const ctx = {h, stat:(value,label)=>h("stat",{},value,label),toast(){},...extra};
  vm.runInNewContext(source.slice(source.indexOf("const TEMPLATE_ORDER"),source.lastIndexOf("route();")),ctx);
  return ctx;
}
function find(el, tag) {
  return [ ...(el?.tag===tag?[el]:[]), ...(el?.children||[]).flatMap(n=>find(n,tag)) ];
}

test("模板统计分列交付率、执行失败率、已知费用和未知费用",()=>{
  const stats=load().renderTemplateStats({templates:{"daily-coding":{
    name:"编码",total:4,delivery_rate:.75,failure_rate:.125,rework_count:1,
    executions:8,cost_usd_known:.5,cost_unknown_count:2}}});
  const rows=find(stats,"tr");
  assert.equal(rows.length,7);
  const cells=find(rows[1],"td").map(e=>e.children[0]);
  assert.deepEqual(cells.slice(0,6),["编码",4,"75%","13%",1,"$0.5000"]);
  assert.equal(cells[6].children[0],"2 项未知");
  assert.equal(find(rows[2],"td")[5].children[0],"-");
});

test("模板配置可保存编辑后的角色，接口失败后仍能再次点击",async()=>{
  const box=h("div"), calls=[], messages=[];
  load({api:async(url,opts)=>{calls.push({url,...opts});throw Error("保存失败");},
        toast:msg=>messages.push(msg)}).renderTemplates(box,{"daily-coding":{name:"编码"}});
  assert.equal(box.children.length,7);
  const row=box.children[1];
  const [lead,worker]=find(row,"select");
  lead.value="claude";worker.value="dsh";
  const [save]=find(row,"button");
  await save.onclick();
  assert.equal(calls[0].url,"/api/templates/daily-coding");
  assert.equal(calls[0].method,"PUT");
  assert.equal(calls[0].body.preferred_worker,"dsh");
  assert.equal(calls[0].body.controller,"claude");
  assert.equal(save.disabled,false);
  assert.equal(messages[0],"保存失败");
});

test("派发模板应用主控、执行、裁判与经济模式，保留手写需求",()=>{
  const ctx={template:{value:"custom",dataset:{}},presets:{custom:{controller:"codex",preferred_worker:"kiro",
    reviewer:"claude",economy:true,description:"默认描述"}},prompt:{value:"我的需求"},planner:{},worker:{},
    preferred:{},reviewer:{},economy:{},syncSaver(){},sync(){},syncSeg(){},loadDirs(){}};
  const start=source.indexOf("template.onchange =");
  vm.runInNewContext(source.slice(start,source.indexOf("const submit =",start)),ctx);
  ctx.template.onchange();
  assert.equal(ctx.worker.value,"codex-lead");
  assert.equal(ctx.preferred.value,"kiro");
  assert.equal(ctx.reviewer.value,"claude");
  assert.equal(ctx.economy.checked,true);
  assert.equal(ctx.prompt.value,"我的需求");
});
