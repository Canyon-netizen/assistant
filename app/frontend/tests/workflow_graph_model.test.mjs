// 真执行生产模型和坐标换算；视觉、端口几何由实际浏览器另验。
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
const source=fs.readFileSync(process.env.WORKFLOW_GRAPH_SOURCE || new URL('../js/workflow-graph.js',import.meta.url),'utf8');
const context=vm.createContext({window:{},console});vm.runInContext(source,context);
const {Model,Viewport}=context.window.WorkflowGraph;
const plain=x=>JSON.parse(JSON.stringify(x));
const spec={name:'lab',params:{paper:{type:'string',default:'0704.0001'},reuse:{type:'boolean',default:false},paths:{type:'array',default:['a,b.pdf']}},extra:{source:'实验'},
  steps:[{id:'first',skill:'unit_convert',params:{value:25,from_unit:'cm',to_unit:'m'},accept:{output_contains:'"value": 0.25'}},
    {id:'second',skill:'unit_convert',depends_on:['first'],params:{value:'${steps.first.result.value}',from_unit:'m',to_unit:'cm'}}]};
test('画布往返保持真实步骤、参数类型、验收及扩展字段',()=>{
  const model=new Model(spec);model.move('first',161,-41);
  const result=plain(model.export());assert.deepEqual(result.steps,spec.steps);assert.deepEqual(result.params,spec.params);assert.deepEqual(result.extra,spec.extra);
  assert.deepEqual(result.editor.layout.first,{x:160,y:-40});assert.equal(spec.editor,undefined);
  assert.deepEqual(plain(new Model(result).positions.get('first')),{x:160,y:-40});
});
test('允许多个真实依赖，拒绝自连、重复、缺失及成环',()=>{
  const m=new Model(spec);const third=m.add('skill');m.connect('first',third);m.connect('second',third);
  assert.deepEqual(plain(m.step(third).depends_on),['first','second']);
  for(const [a,b] of [['first','first'],['first','second'],['second','first'],['absent','first']])assert.throws(()=>m.connect(a,b));
  assert.deepEqual(plain(m.step('first')),spec.steps[0]);
});
test('重命名同步依赖、上下游表达式和布局扩展，普通文本保留',()=>{
  const s=plain(spec);s.editor={custom:'保留',layout:{first:{x:5,y:6,note:'保留布局说明'}}};
  s.steps[1].prompt='用 ${steps.first.result.value}，first 是普通文本';
  const m=new Model(s);m.update('first',{...plain(m.step('first')),id:'renamed'});
  assert.deepEqual(plain(m.step('second').depends_on),['renamed']);
  assert.equal(m.step('second').params.value,'${steps.renamed.result.value}');
  assert.equal(m.step('second').prompt,'用 ${steps.renamed.result.value}，first 是普通文本');
  const exported=m.export();assert.equal(exported.editor.layout.renamed.note,'保留布局说明');assert.equal(exported.editor.custom,'保留');
});
test('属性编辑不能制造重复 ID 或循环，失败不替换原图',()=>{
  const m=new Model(spec),before=plain(m.export());
  assert.throws(()=>m.update('first',{...plain(m.step('first')),id:'second'}));
  assert.throws(()=>m.update('first',{...plain(m.step('first')),depends_on:['second']}));
  assert.deepEqual(plain(m.export()),before);
});
test('删除结果被引用的节点先拒绝；纯依赖删除会移除对应边',()=>{
  const m=new Model(spec);assert.throws(()=>m.remove('first'),/引用/);
  m.update('second',{id:'second',skill:'unit_convert',depends_on:['first'],params:{value:1,from_unit:'m',to_unit:'cm'}});
  m.remove('first');assert.deepEqual(plain(m.step('second').depends_on),[]);assert.equal(m.positions.has('first'),false);
  assert.throws(()=>m.remove('second'),/保留/);
});
test('节点顺序和删除连线直接改变真实步骤数组',()=>{
  const m=new Model(spec);m.reorder('second',-1);assert.equal(m.export().steps[0].id,'second');m.disconnect('first','second');assert.deepEqual(plain(m.edges()),[]);
});
test('仅支持真实引擎四类节点且 ID 唯一',()=>{
  const m=new Model(spec);assert.throws(()=>m.add('branch'));
  for(const type of ['skill','prompt','human','agent'])assert.equal(m.step(m.add(type)).type,type);
  assert.equal(new Set(m.spec.steps.map(s=>s.id)).size,6);
});
test('非对象布局扩展拒绝画布编辑，避免被展开后改写',()=>{
  const s=plain(spec);s.editor={layout:'用户自己的字段'};assert.throws(()=>new Model(s),/layout/);
});
test('移动按世界坐标吸附，Alt 对应关闭吸附，非有限坐标拒绝',()=>{
  const m=new Model(spec);m.move('first',101,99,false);assert.deepEqual(plain(m.positions.get('first')),{x:101,y:99});assert.throws(()=>m.move('first',Infinity,0));
});
function viewport(){const world={style:{}},vp={getBoundingClientRect:()=>({left:100,top:40,width:900,height:400})};return new Viewport(vp,world);}
test('非零视口原点与缩放平移正确反解世界坐标',()=>{
  const v=viewport();v.scale=2;v.tx=30;v.ty=-20;assert.deepEqual(plain(v.screenToWorld(330,180)),{x:100,y:80});
});
test('画布边框纳入世界原点，缩放后端口不偏移',()=>{
  const vp={clientLeft:2,clientTop:3,getBoundingClientRect:()=>({left:100,top:40,width:900,height:400})};
  const v=new Viewport(vp,{style:{}});v.scale=2;v.tx=30;v.ty=-20;
  assert.deepEqual(plain(v.screenToWorld(332,183)),{x:100,y:80});
});
test('锚点缩放保证光标下世界位置不动，并限制缩放范围',()=>{
  const v=viewport();v.pan(34,17);const before=plain(v.screenToWorld(410,240));v.zoom(1.8,410,240);const after=v.screenToWorld(410,240);assert.ok(Math.abs(after.x-before.x)<1e-9&&Math.abs(after.y-before.y)<1e-9);
  v.zoom(100,410,240);assert.equal(v.scale,2.5);v.zoom(.001,410,240);assert.equal(v.scale,.25);
});
test('适应内容把真实节点边界放入画布可视范围',()=>{
  const v=viewport();v.fit([{x:-240,y:10},{x:400,y:200}]);
  for(const p of [{x:-240,y:10},{x:620,y:296}]){const x=p.x*v.scale+v.tx,y=p.y*v.scale+v.ty;assert.ok(x>=20&&x<=880&&y>=20&&y<=380);}
  assert.match(v.world.style.transform,/translate.*scale/);
});
