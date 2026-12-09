// 真执行生产客户端：状态读取、确认请求、明确回执和安全文本。
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
import {Element,walk} from './helpers/workflow-dom.mjs';
import { ensureUtilInContext } from './helpers/load-util.mjs';
const source=fs.readFileSync(process.env.WORKFLOW_APPROVAL_CLIENT_SOURCE || new URL('../js/workflow-client.js',import.meta.url),'utf8');
const approval={request_id:'token-one',step_id:'review',state:'waiting',expires_at:1791649999,
 preview:{state:'partial',redacted:true,reasons:['长文本截断'],value:{measured:.25,prompt:'<img src=x onerror=alert(1)>',api_key:'[已打码]'}}};
const live={run_id:'saved',name:'probe',status:'running',steps:[{id:'review',status:'running',human_decision:{state:'waiting'}}],approval};
const finished={...live,status:'ok',approval:null,steps:[{id:'review',status:'ok',accept:'not_declared',human_decision:{state:'approved'}}]};
const response=(data,status=200)=>({ok:status<400,status,json:async()=>data});
function harness(handler){
 const doc=new Element('document'),list=new Element(); list.id='wf-list';doc.appendChild(list);
 doc.getElementById=id=>walk(doc).find(n=>n.id===id)||null; doc.createElement=t=>new Element(t);
 const calls=[],context=ensureUtilInContext(vm.createContext({window:{},document:doc,Date,Math,console,CSS:{escape:x=>x},
 setTimeout:fn=>{queueMicrotask(fn);return 1;},clearTimeout(){},setInterval:()=>1,clearInterval(){},
 fetch:async(url,options={})=>{calls.push({url,options});return handler(url,options);}}));
 vm.runInContext(source,context);for(const fn of doc.events.DOMContentLoaded||[])fn();
 return {api:context.window.WorkflowClient,doc,calls,host:()=>doc.querySelector('.wf-approval-host')};
}
function ack(body){return response({status:'decision_received',run_id:'saved',decision:{request_id:body.request_id,step_id:body.step_id,state:body.approved?'approved':'rejected'}});}

test('历史读取挂真实等待面板但不自动确认，预览只作安全文本',async()=>{
 const h=harness(()=>response(live));await h.api.viewRun('saved'); // 详情容器必须由历史列表创建。
 const detail=new Element();detail.id='wf-history-detail';h.doc.appendChild(detail);await h.api.viewRun('saved');
 const pre=h.host().querySelector('pre');assert.match(pre.textContent,/0\.25/);assert.match(pre.textContent,/含打码/);assert.match(pre.textContent,/长文本截断/);
 assert.match(pre.textContent,/<img src=x onerror=alert\(1\)>/);assert.equal(pre.children.length,0);
 assert.equal(h.calls.filter(c=>c.options.method==='POST').length,0);
});

test('真实按钮提交绑定运行节点请求，布尔类型正确，收到回执不宣称完成',async()=>{
 const h=harness((url,options)=>ack(JSON.parse(options.body))),host=new Element();h.doc.appendChild(host);
 h.api.mountApproval(host,'saved',live);const buttons=host.querySelectorAll('.wf-approval-choice');
 await buttons[0].emit('click');await buttons[0].emit('click');
 assert.equal(h.calls.length,1);assert.equal(h.calls[0].url,'/api/workflows/runs/saved/approval');
 assert.deepEqual(JSON.parse(h.calls[0].options.body),{step_id:'review',request_id:'token-one',approved:true});
 assert.ok(buttons.every(b=>b.disabled));assert.match(host.textContent,/决定已接收.*等待后续实际/);
 assert.doesNotMatch(host.textContent,/执行完成|验收通过/);
 h.api.mountApproval(host,'saved',finished);assert.equal(host.children.length,0);
});

test('拒绝使用 false，旧节点请求不会从新预览补造',async()=>{
 const h=harness((url,options)=>ack(JSON.parse(options.body))),host=new Element();h.doc.appendChild(host);
 h.api.mountApproval(host,'saved',live);const old=host.querySelectorAll('.wf-approval-choice')[1];
 await old.emit('click');assert.equal(JSON.parse(h.calls[0].options.body).approved,false);
 h.api.mountApproval(host,'saved',{...live,approval:{...approval,step_id:'second',request_id:'token-two'}});
 const next=host.querySelector('.wf-approval-choice');assert.equal(next.dataset.requestId,'token-two');assert.equal(next.dataset.stepId,'second');
});

test('错误或不匹配回执不能当同意成功，允许读取最新状态',async()=>{
 for(const result of [response({detail:'确认过期'},409),response({status:'decision_received',run_id:'another',decision:{...approval,state:'approved'}})]){
  const h=harness(()=>result),host=new Element();h.doc.appendChild(host);h.api.mountApproval(host,'saved',live);
  const button=host.querySelector('.wf-approval-choice');await button.emit('click');assert.equal(button.disabled,false);
  assert.match(host.textContent,/决定未确认/);assert.doesNotMatch(host.textContent,/决定已接收/);
 }
});

test('不可读预览不能同意，停止或终态收回确认控件，同一请求刷新不重建',()=>{
 const h=harness(()=>response({})),host=new Element();h.doc.appendChild(host);h.api.mountApproval(host,'saved',live);
 const button=host.querySelector('.wf-approval-choice');h.api.mountApproval(host,'saved',live);assert.equal(host.querySelector('.wf-approval-choice'),button);
 h.api.mountApproval(host,'saved',{...live,approval:{...approval,request_id:'unreadable',preview:{state:'unavailable',reason:'容量不足'}}});
 assert.equal(host.querySelectorAll('.wf-approval-choice')[0].disabled,true);assert.equal(host.querySelectorAll('.wf-approval-choice')[1].disabled,false);
 assert.match(host.textContent,/容量不足/);h.api.mountApproval(host,'saved',{...live,stop_requested:true});assert.equal(host.children.length,0);
 assert.match(h.api.humanDecisionText({human_decision:{state:'interrupted'}}),/未自动放行/);
});

test('面板真实运行发送交互模式，轮询挂确认控件，决定后才显示真实终态',async()=>{
 let polls=0,seen=null;let h;
 h=harness(async(url,options)=>{
  if(url==='/api/workflows')return response({templates:[{name:'probe',params:[],steps:[{id:'review',type:'human'}]}]});
  if(url==='/api/workflows/probe/run')return response({status:'accepted',run_id:'saved'});
  if(url.endsWith('/approval'))return ack(JSON.parse(options.body));
  if(!polls++)return response(live);
  if(polls===2){const button=h.host()?.querySelector('.wf-approval-choice');if(button)await button.emit('click');seen=h.host()?.textContent;return response({...live,approval:null});}
  return response(finished);
 });
 await h.api.refresh();await h.doc.querySelector('.wf-card-head').emit('click');await h.api.run('probe');
 assert.equal(JSON.parse(h.calls.find(c=>c.url.endsWith('/run')).options.body).interactive_human,true);
 assert.match(seen,/决定已接收/);assert.equal(h.calls.filter(c=>c.url.endsWith('/approval')).length,1);
 assert.match(h.doc.textContent,/已同意当前节点/);assert.equal(h.host().children.length,0);
});
