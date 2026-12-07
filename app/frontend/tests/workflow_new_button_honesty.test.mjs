// 新建从提示变为真实编辑入口；保存/校验不得冒充执行或科研验收。
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
import { Element, walk } from './helpers/workflow-dom.mjs';

import { ensureUtilInContext } from './helpers/load-util.mjs';
const source=fs.readFileSync(process.env.WORKFLOW_DEFINITION_SOURCE||new URL('../js/workflow-client.js',import.meta.url),'utf8');
const yaml='# 原文注释\nname: paper_deep_read\nparams:\n  paper: {type: string, default: "0704.0001"}\nsteps:\n  - id: review\n    skill: paper_review\n    accept: {output_contains: evidence}\n';
function harness(responder) {
  const doc=new Element('document');doc.body=new Element('body');doc.appendChild(doc.body);
  const list=new Element(),search=new Element('input');list.id='wf-list';search.id='wf-search';
  doc.body.appendChild(list);doc.body.appendChild(search);
  doc.getElementById=id=>walk(doc).find(n=>n.id===id)||null;doc.createElement=tag=>new Element(tag);
  const calls=[],alerts=[];
  const context=ensureUtilInContext(vm.createContext({document:doc,window:{},console,Date,Math,CSS:{escape:x=>x},
    alert:message=>alerts.push(message),setTimeout,clearTimeout,setInterval,clearInterval,
    fetch:async(url,options={})=>{
      calls.push({url,options});const data=responder?await responder(url,options):null;
      return data||{ok:true,json:async()=>url==='/api/workflows'
        ?{templates:[{name:'mine',source:'custom',params:[],steps:[]}]}
        :url.endsWith('/validate')?{status:'ok',message:'定义校验通过，尚未执行节点'}
        :options.method==='PUT'?{status:'ok',definition:{name:'mine',revision:'new'}}
        :{status:'ok',definition:{yaml,editable:false,revision:'old'}}};
    }}));
  vm.runInContext(source,context);
  return {api:context.window.WorkflowClient,doc,calls,alerts,field:id=>doc.getElementById('wf-definition-'+id)};
}
test('新建实际打开可编辑定义，打开入口不发送运行请求',()=>{
  const h=harness();h.api.newDraft();assert.ok(h.doc.querySelector('.wf-editor'),'不能仍是只有提示的按钮');
  assert.ok(h.field('yaml').value.includes('skill: unit_convert'));
  assert.match(h.doc.querySelector('.wf-editor').textContent,/保存和校验不会执行/);
  assert.equal(h.calls.length,0);assert.equal(h.alerts.length,0);
});
test('关闭再打开保留尚未保存的编辑原文',async()=>{
  const h=harness();h.api.newDraft();h.field('yaml').value='未完成: [原文';
  await h.field('close').emit('click');assert.ok(h.doc.querySelector('.wf-editor').hidden);
  h.api.newDraft();assert.equal(h.field('yaml').value,'未完成: [原文');assert.equal(h.doc.querySelector('.wf-editor').hidden,false);
});
test('内置复制使用新 name，保留注释、参数文本及验收',async()=>{
  const h=harness();await h.api.openDefinition('paper_deep_read',true);
  assert.equal(h.field('name').value,'paper_deep_read_copy');
  assert.equal(h.field('yaml').value,yaml.replace('name: paper_deep_read','name: paper_deep_read_copy'));
  assert.equal(h.calls.length,1);assert.equal(h.calls[0].url,'/api/workflows/definitions/paper_deep_read');
});
test('校验与保存调用实际定义 API，保存后列表可用但不自动运行',async()=>{
  const h=harness();h.api.newDraft();h.field('name').value='mine';h.field('yaml').value='name: mine\nsteps: []';
  await h.api.editDefinition('validate');assert.match(h.field('status').textContent,/尚未执行/);
  await h.api.editDefinition('save');const put=h.calls.find(c=>c.options.method==='PUT');
  assert.equal(put.url,'/api/workflows/definitions/mine');
  assert.deepEqual(JSON.parse(put.options.body),{yaml:'name: mine\nsteps: []',revision:null});
  assert.ok(h.doc.querySelector('.wf-card'));assert.match(h.field('status').textContent,/已保存.*尚未执行/);
  assert.ok(h.calls.every(c=>!c.url.endsWith('/run')));
});
test('更新带读取版本，另存使用空版本避免覆盖原定义',async()=>{
  const h=harness(async(url,options)=>!options.method&&url!=='/api/workflows'
    ?{ok:true,json:async()=>({definition:{yaml:'name: mine\nsteps: []',editable:true,revision:'read-version'}})}:null);
  await h.api.openDefinition('mine');await h.api.editDefinition('save');
  assert.equal(JSON.parse(h.calls.find(c=>c.options.method==='PUT').options.body).revision,'read-version');
  h.field('name').value='another';await h.api.editDefinition('save');
  assert.equal(JSON.parse(h.calls.filter(c=>c.options.method==='PUT').at(-1).options.body).revision,null);
});
test('校验失败、版本冲突和磁盘错误均保留原文并解除按钮锁',async()=>{
  for(const code of [422,409,503]){
    const h=harness(async()=>({ok:false,status:code,json:async()=>({detail:'请修复或重新打开'})}));
    h.api.newDraft();h.field('yaml').value='未完成: [带逗号,原文';await h.api.editDefinition('save');
    assert.equal(h.field('yaml').value,'未完成: [带逗号,原文');assert.match(h.field('status').textContent,/未保存.*请修复/);
    assert.equal(h.field('save').disabled,false);assert.equal(h.field('validate').disabled,false);assert.equal(h.calls.length,1);
  }
});
test('保存未返回时重复操作不发送第二个请求',async()=>{
  let release;const gate=new Promise(resolve=>{release=resolve;});
  const h=harness(async(url,options)=>options.method==='PUT'?await gate:null);h.api.newDraft();
  const first=h.api.editDefinition('save');await h.api.editDefinition('save');assert.equal(h.calls.length,1);
  release({ok:true,json:async()=>({definition:{name:'mine',revision:'new'}})});await first;
  assert.equal(h.field('save').disabled,false);
});
