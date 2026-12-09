// 实际客户端与实际图模型，通过定义 API 同步；不靠静态源码字符串宣称接线。
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
import {Element,walk} from './helpers/workflow-dom.mjs';
import { ensureUtilInContext } from './helpers/load-util.mjs';
const client=fs.readFileSync(process.env.WORKFLOW_CANVAS_CLIENT_SOURCE || new URL('../js/workflow-client.js',import.meta.url),'utf8');
const graph=fs.readFileSync(process.env.WORKFLOW_GRAPH_SOURCE || new URL('../js/workflow-graph.js',import.meta.url),'utf8');
const spec={name:'custom_workflow',params:{paper:{type:'string',default:'0704.0001'}},steps:[{id:'convert',skill:'unit_convert',params:{value:25,from_unit:'cm',to_unit:'m'}}]};
function harness(responder) {
  const doc=new Element('document');doc.body=new Element('body');doc.appendChild(doc.body);
  const list=new Element();list.id='wf-list';doc.body.appendChild(list);
  doc.getElementById=id=>walk(doc).find(n=>n.id===id);doc.createElement=tag=>new Element(tag);doc.createElementNS=(_,tag)=>new Element(tag);
  const calls=[];const context=ensureUtilInContext(vm.createContext({window:{},document:doc,console,Date,Math,CSS:{escape:x=>x},setTimeout,clearTimeout,setInterval,clearInterval,
    fetch:async(url,options={})=>{const body=options.body?JSON.parse(options.body):null;calls.push({url,options,body});
      const override=responder?await responder(url,options,body):null;if(override)return override;
      const data=url.endsWith('/canvas')?{spec:body.spec || spec,yaml:body.spec?JSON.stringify(body.spec):body.yaml}:
        url==='/api/workflows'?{templates:[]} : options.method==='PUT'?{definition:{name:'custom_workflow',revision:'saved'}}:{message:'已校验，尚未执行'};
      return {ok:true,json:async()=>data};}}));
  vm.runInContext(graph,context);vm.runInContext(client,context);
  const h={api:context.window.WorkflowClient,doc,calls,field:id=>doc.getElementById('wf-definition-'+id)};h.api.newDraft();return h;
}
test('产品入口打开真实可编辑画布，新增节点同步后再保存，不发送运行',async()=>{
  const h=harness();await h.field('visual').emit('click');
  assert.equal(h.field('canvas').hidden,false);assert.equal(h.field('yaml').hidden,true);
  const add=h.field('canvas').querySelector('[data-wf-add]');await add.emit('click');assert.equal(h.field('canvas').querySelectorAll('.wf-graph-node').length,2);
  await h.api.editDefinition('save');const saved=h.calls.find(c=>c.options.method==='PUT');
  assert.equal(JSON.parse(saved.body.yaml).steps.length,2);assert.ok(JSON.parse(saved.body.yaml).editor.layout);
  assert.ok(h.calls.every(c=>!c.url.endsWith('/run')));
  assert.match(h.field('canvas').querySelector('.wf-graph-message').textContent,/已保存.*尚未执行/);
});
test('返回 YAML 会应用画布，原文修改后重开使用新定义',async()=>{
  const h=harness();await h.api.showCanvas();await h.field('source').emit('click');assert.equal(h.field('canvas').hidden,true);assert.equal(h.field('yaml').hidden,false);
  assert.ok(JSON.parse(h.field('yaml').value).editor.layout);
  await h.api.showCanvas();assert.equal(h.field('canvas').events.click.length,1,'重开不能累积旧画布监听');
});
test('画布转化失败不写原文、不保存且保留节点',async()=>{
  const h=harness(async(url,options,body)=>url.endsWith('/canvas')&&body.spec?{ok:false,status:422,json:async()=>({detail:'依赖不存在'})}:null);
  const source=h.field('yaml').value;await h.api.showCanvas();await h.api.editDefinition('save');
  assert.equal(h.field('yaml').value,source);assert.equal(h.calls.filter(c=>c.options.method==='PUT').length,0);assert.equal(h.field('canvas').hidden,false);
  assert.match(h.field('status').textContent,/画布未应用.*依赖不存在/);assert.equal(h.field('save').disabled,false);
});
test('节点属性非法时保留 JSON 草稿，不能越过转换直接保存',async()=>{
  const h=harness();await h.api.showCanvas();await h.field('canvas').querySelector('.wf-graph-node-head').emit('click');
  const field=h.field('canvas').querySelector('.wf-graph-inspector').querySelector('textarea');field.value='{invalid';await h.api.editDefinition('save');
  assert.equal(field.value,'{invalid');assert.match(h.field('status').textContent,/画布未应用/);assert.equal(h.calls.length,1);
});
test('异步转换期间原文改变不会被旧响应覆盖',async()=>{
  let release;const gate=new Promise(resolve=>{release=resolve;});
  const h=harness(async(url,options,body)=>url.endsWith('/canvas')&&body.spec?await gate:null);
  await h.api.showCanvas();const work=h.api.applyCanvas();h.field('yaml').value='新原文';
  release({ok:true,json:async()=>({yaml:'旧响应'})});assert.equal(await work,false);assert.equal(h.field('yaml').value,'新原文');
});
test('切换选中节点保留未应用属性，保存前同步所有草稿',async()=>{
  const h=harness();await h.api.showCanvas();await h.field('canvas').querySelector('[data-wf-add]').emit('click');
  const property=h.field('canvas').querySelector('.wf-graph-inspector').querySelector('textarea');const edited=JSON.parse(property.value);edited.params.value=41;property.value=JSON.stringify(edited);
  await h.field('canvas').querySelector('.wf-graph-node-head').emit('click');await h.api.editDefinition('save');
  const put=h.calls.find(c=>c.options.method==='PUT');assert.equal(JSON.parse(put.body.yaml).steps[1].params.value,41);
});
test('端口新增依赖不能被未改过的属性窗口旧文本抹掉，删除也不能复活',async()=>{
  const h=harness();await h.api.showCanvas();await h.field('canvas').querySelector('[data-wf-add]').emit('click');
  const nodes=h.field('canvas').querySelectorAll('.wf-graph-node');
  await nodes[0].querySelector('.out').emit('click');await nodes[1].querySelector('.in').emit('click');
  await h.api.editDefinition('save');let put=h.calls.filter(c=>c.options.method==='PUT').at(-1);
  assert.deepEqual(JSON.parse(put.body.yaml).steps[1].depends_on,['convert']);
  await h.field('canvas').querySelector('[data-wf-disconnect]').emit('click');await h.api.editDefinition('save');
  put=h.calls.filter(c=>c.options.method==='PUT').at(-1);assert.deepEqual(JSON.parse(put.body.yaml).steps[1].depends_on,[]);
});
test('连线与重命名同步到其他节点尚未应用的属性草稿',async()=>{
  const h=harness();await h.api.showCanvas();await h.field('canvas').querySelector('[data-wf-add]').emit('click');
  let field=h.field('canvas').querySelector('.wf-graph-inspector').querySelector('textarea');
  const candidate=JSON.parse(field.value);candidate.params.value='${steps.convert.result.value}';field.value=JSON.stringify(candidate);
  let nodes=h.field('canvas').querySelectorAll('.wf-graph-node');await nodes[0].querySelector('.out').emit('click');await nodes[1].querySelector('.in').emit('click');
  await h.field('canvas').querySelector('.wf-graph-node-head').emit('click');field=h.field('canvas').querySelector('.wf-graph-inspector').querySelector('textarea');
  const upstream=JSON.parse(field.value);upstream.id='renamed';field.value=JSON.stringify(upstream);await h.field('canvas').querySelector('[data-wf-graph-action]').emit('click');
  await h.api.editDefinition('save');const put=h.calls.find(c=>c.options.method==='PUT');assert.ok(put,'有效的重命名草稿应能保存');const saved=JSON.parse(put.body.yaml);
  assert.deepEqual(saved.steps[1].depends_on,['renamed']);assert.equal(saved.steps[1].params.value,'${steps.renamed.result.value}');
});
test('读取保存定义期间禁止打开旧画布或保存旧文本，读完再启用',async()=>{
  let release;const gate=new Promise(resolve=>{release=resolve;});
  const h=harness(async(url)=>url==='/api/workflows/definitions/saved_flow'?await gate:null);
  const reading=h.api.openDefinition('saved_flow');
  assert.equal(h.field('visual').disabled,true);assert.equal(h.field('save').disabled,true);assert.equal(h.field('yaml').disabled,true);
  await h.api.showCanvas();await h.api.editDefinition('save');assert.equal(h.calls.length,1);
  release({ok:true,json:async()=>({definition:{editable:true,revision:'rev1',yaml:'name: saved_flow\nsteps: []\n'}})});await reading;
  assert.equal(h.field('yaml').value,'name: saved_flow\nsteps: []\n');assert.equal(h.field('visual').disabled,false);assert.equal(h.field('yaml').disabled,false);
});
