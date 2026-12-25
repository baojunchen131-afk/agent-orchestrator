const test = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const source = require("./app_source.cjs").appSource();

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
function texts(el) {
  if (el === null || el === undefined) return [String(el)];
  if (typeof el !== "object") return [String(el)];
  return (el.children||[]).flatMap(texts);
}

test("模板统计分列交付率、执行失败率、已知费用和未知费用",()=>{
  const stats=load().renderTemplateStats({templates:{"daily-coding":{
    name:"编码",total:4,delivery_rate:.75,failure_rate:.125,rework_count:1,
    executions:8,cost_usd_known:.5,cost_unknown_count:2}}});
  const rows=find(stats,"tr");
  assert.equal(rows.length,1+9);
  const cells=find(rows[1],"td").map(e=>e.children[0]);
  assert.deepEqual(cells.slice(0,6),["编码",4,"75%","13%",1,"$0.5000"]);
  assert.equal(cells[6].children[0],"2 项未知");
  assert.deepEqual(rows.slice(1).map(r=>find(r,"td")[0].children[0]),
    ["编码","simple-task","complex-codex-plan","complex-kiro","complex-refactor","bug-fix","code-review","docs","economy"]);
  assert.equal(find(rows[2],"td")[2].children[0],"-");
  assert.equal(find(rows[2],"td")[5].children[0],"-");
  assert.ok(!texts(stats).some(x=>/null|undefined|NaN/.test(x)));
});

test("模板配置可保存编辑后的角色，接口失败后仍能再次点击",async()=>{
  const box=h("div"), calls=[], messages=[];
  load({api:async(url,opts)=>{calls.push({url,...opts});throw Error("保存失败");},
        toast:msg=>messages.push(msg)}).renderTemplates(box,{"daily-coding":{name:"编码"}});
  assert.equal(box.children.length,1+9);
  assert.ok(!texts(box).some(x=>/null|undefined/.test(x)));
  const row=box.children[1];
  const [mode,planner,lead,worker,reviewer]=find(row,"select");
  assert.equal(mode.value,"standard");
  assert.equal(planner.value,"none");
  assert.equal(reviewer.value,"auto");
  planner.value="codex";lead.value="claude";worker.value="dsh";reviewer.value="claude";
  const [save]=find(row,"button");
  await save.onclick();
  assert.equal(calls[0].url,"/api/templates/daily-coding");
  assert.equal(calls[0].method,"PUT");
  assert.deepEqual(JSON.parse(JSON.stringify(calls[0].body)),{name:"编码",description:"",mode:"standard",planner:"codex",
    controller:"claude",preferred_worker:"dsh",reviewer:"claude"});
  assert.ok(!("economy" in calls[0].body));
  assert.equal(save.disabled,false);
  assert.equal(messages[0],"保存失败");
});

test("选择极致省额锁定四个角色，切回标准模式恢复原值",()=>{
  const box=h("div");
  load().renderTemplates(box,{"complex-codex-plan":{name:"规划",mode:"standard",planner:"codex",
    controller:"codex",preferred_worker:"auto",reviewer:"claude"}});
  const row=box.children[3];
  const [mode,...roles]=find(row,"select");
  const note=find(row,"span").find(s=>s.children[0]==="极致省额锁定");
  assert.equal(note.hidden,true);
  mode.value="saver";mode.onchange();
  assert.deepEqual([...roles.map(s=>s.value)],["none","kiro","kiro","claude"]);
  assert.ok(roles.every(s=>s.disabled));
  assert.equal(note.hidden,false);
  assert.ok(find(row.children[0],"span").some(s=>s.children[0]==="极致省额"));
  mode.value="standard";mode.onchange();
  assert.deepEqual([...roles.map(s=>s.value)],["codex","codex","auto","claude"]);
  assert.ok(roles.every(s=>!s.disabled));
  assert.equal(note.hidden,true);
  assert.equal(find(row.children[0],"span").length,0);
});

test("旧数据只有 economy:true 时模式为节省模式",()=>{
  const box=h("div");
  load().renderTemplates(box,{"bug-fix":{economy:true}});
  const row=box.children[6];
  assert.equal(find(row,"select")[0].value,"economy");
  assert.equal(find(row.children[0],"span")[0].children[0],"节省");
});
