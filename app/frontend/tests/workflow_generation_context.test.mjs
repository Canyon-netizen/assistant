// 真执行工作流生产模块；只检验来源、调用记录和受理行为。
import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import {readFileSync} from 'node:fs';
import {Element,walk} from './helpers/workflow-dom.mjs';
import { ensureUtilInContext } from './helpers/load-util.mjs';
const source=readFileSync(process.env.TASK_WORKFLOW_CLIENT_SOURCE||new URL('../js/workflow-client.js',import.meta.url),'utf8');
const TID='a'.repeat(32),SHA='b'.repeat(64),LIT='c'.repeat(64);
const task={id:TID,title:'核对批准时材料',source:null,source_status:'none',plan_status:'available',plan_context:{
  project_title:'课题',project_revision:2,step_number:1,objective:'批准时目标',
  step:{instructions:'实际阅读对象由参数决定',output:'材料清单',acceptance:'缺项明确',workflow:'manual'},
  literature:{sha256:LIT,packet:{papers:[{label:'L1',paper_id:'fixture:1',title:'Original <script>unsafe()</script>',abstract_truncated:true}]}}}};
const background=(count=1)=>({state:count?'attempted':'not_used',task_id:TID,sha256:SHA,context_chars:1034,
  model_calls_attempted:count,literature_sha256:LIT,scope:'background_only'});
const result=(legacy=false)=>({run_id:'recorded',name:'probe',status:'partial',task_context:{id:TID,title:task.title,source:null,plan:task.plan_context},
  steps:[{id:'draft',status:'ok',accept:'not_declared',...(legacy?{}:{research_context:background()})},
    {id:'rule',status:'ok',accept:'not_declared',...(legacy?{}:{research_context:background(0)})}]});
const response=data=>({ok:true,status:200,json:async()=>structuredClone(data)});
async function harness({legacy=false,plain=false}={}){
  const doc=new Element('document'),list=new Element();list.id='wf-list';doc.appendChild(list);
  doc.getElementById=id=>walk(doc).find(n=>n.id===id)||null;doc.createElement=tag=>new Element(tag);
  const requests=[],window={crypto:{randomUUID:()=>'d'.repeat(32)},Chat:{setActivity(){}}};let polls=0;
  const fetch=async(url,options={})=>{
    requests.push({url,options});
    if(url==='/api/workflows')return response({templates:[{name:'probe',params:[],steps:[{id:'draft'},{id:'rule'}]}]});
    if(url==='/api/workflows/probe/run')return response({status:'accepted',name:'probe',run_id:JSON.parse(options.body).run_id,task_context:result().task_context,history_status:{state:'ok'}});
    if(url.startsWith('/api/workflows/runs?'))return response({status:'ok',runs:[],names:[],total:0,legacy_artifacts:[]});
    if(url.startsWith('/api/workflows/runs/')){
      const run={...result(legacy),run_id:url.split('/').pop()};if(plain)delete run.task_context;
      if(++polls===1&&!plain&&!legacy)run.status='running';return response(run);
    }
    throw Error('未提供响应 '+url);
  };
  const ctx=ensureUtilInContext(vm.createContext({window,document:doc,console,fetch,crypto:window.crypto,CSS:{escape:s=>s},AbortController,
    setTimeout:fn=>{queueMicrotask(fn);return 1;},clearTimeout(){},setInterval:()=>1,clearInterval(){}}));
  vm.runInContext(source,ctx);await doc.emit('DOMContentLoaded');await window.WorkflowClient.refresh();
  return {doc,list,window,requests};
}

test('关联配置说明当前模型和云端发送、固定文献与摘要局限；配置不调用模型',async()=>{
  const h=await harness();await h.window.WorkflowClient.prepareTask(task);
  assert.match(h.list.textContent,/批准时目标.*原摘要与备注.*L1.*Original <script>.*摘要已截短/s);
  assert.match(h.list.textContent,/不代表正文已核查.*使用云端模型时会随请求发送/s);
  assert.equal(walk(h.list).filter(n=>n.tag==='script').length,0);
  assert.equal(h.requests.filter(r=>r.options.method==='POST').length,0);
});

test('实际运行与历史都显示尝试及零调用，步骤状态不将背景尝试视为验收',async()=>{
  const h=await harness();await h.window.WorkflowClient.prepareTask(task);
  await h.doc.querySelector('.wf-run-btn').emit('click');await h.window.WorkflowClient.run('probe');
  const text=h.doc.getElementById('wf-runner-probe').textContent;
  assert.match(text,/任务背景：已尝试带背景调用模型 1 次/);
  assert.match(text,/任务背景与模型调用.*不代表模型已采纳或结论成立/s);
  assert.match(text,/本步骤没有带关联背景发起模型调用/);assert.match(text,/未声明验收/);
  const body=JSON.parse(h.requests.find(r=>r.options.method==='POST').options.body);
  assert.equal(body.task_id,TID);assert.equal(body.task_context,undefined);
  await h.window.WorkflowClient.openRun('recorded');
  const history=h.doc.getElementById('wf-history-detail').textContent;
  assert.match(history,/批准时固定文献背景/);assert.ok(history.includes(SHA)&&history.includes(LIT));
  assert.match(history,/已尝试带背景调用模型 1 次/);assert.match(history,/本步骤没有带关联背景发起模型调用/);
});

test('早期关联历史没有调用记录不能补称使用；普通记录不显示关联来源',async()=>{
  const old=await harness({legacy:true});await old.window.WorkflowClient.openRun('recorded');
  const text=old.doc.getElementById('wf-history-detail').textContent;
  assert.match(text,/没有记录任务背景的模型调用情况，无法判断是否使用/);
  assert.doesNotMatch(text,/已尝试带背景调用/);
  const plain=await harness({legacy:true,plain:true});await plain.window.WorkflowClient.openRun('recorded');
  assert.doesNotMatch(plain.doc.getElementById('wf-history-detail').textContent,/任务背景与模型调用|批准时固定/);
});

test('调用状态及指纹损坏不能显示使用，等待期零调用如实显示尚未尝试',async()=>{
  const h=await harness(),render=h.window.WorkflowClient.researchContextText;
  assert.match(render({status:'pending',research_context:background(0)}),/^尚未尝试/);
  for(const change of [{state:'used'},{state:'not_used'},{sha256:'invalid'},{model_calls_attempted:'1'},
    {model_calls_attempted:-1},{context_chars:0},{literature_sha256:'invalid'},{scope:'evidence'}]){
    assert.match(render({status:'ok',research_context:{...background(),...change}}),/无法判读/);
  }
});
