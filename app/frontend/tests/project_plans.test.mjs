// 执行生产客户端：草稿、固定请求、目标冲突与实际任务入口。
import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import {readFileSync} from 'node:fs';
import {Element,walk} from './helpers/workflow-dom.mjs';
import { ensureUtilInContext } from './helpers/load-util.mjs';
const source=readFileSync(process.env.PROJECT_PLANS_CLIENT_SOURCE||new URL('../js/project-plans.js',import.meta.url),'utf8');
const PID='a'.repeat(32),RID='b'.repeat(32),TID='c'.repeat(32),OTHER='d'.repeat(32);
const project={id:PID,title:'推理基线',objective:'固定预算',revision:1,status:'active'};
const content=()=>({rationale:'先检查真实材料',steps:[{title:'核对基线',instructions:'读取原始实验',output:'材料报告',acceptance:'引用原始文件并列出缺项',workflow:'experiment_report'}]});
const plan=(fields={})=>({id:RID,project_id:PID,state:'draft',revision:1,project:{...project},project_revision:1,project_status:'active',stale:false,body:content(),origin:{mode:'manual'},task_ids:[],tasks:[],reason:'',...fields});
const response=(data,status=200)=>({ok:status<300,status,json:async()=>structuredClone(data)});
const deferred=()=>{let resolve;const promise=new Promise(r=>resolve=r);return{promise,resolve};};
async function harness(initial=[],override=()=>{}){
  const doc=new Element('document'),host=new Element();host.id='rp-plans';doc.appendChild(host);doc.getElementById=i=>[doc,...walk(doc)].find(n=>n.id===i)||null;
  let list=structuredClone(initial),requests=[],prepared=[],runs=[],timers=new Map(),counter=1,changes=0;
  const window={WorkflowClient:{prepareTask:async t=>prepared.push(t),openRun:async r=>runs.push(r),runSummaryText:()=>({summary:'部分完成 · 验收失败'})}};
  const context=ensureUtilInContext(vm.createContext({window,document:doc,console,AbortController,structuredClone,Date,crypto:{randomUUID:()=>RID},
    setTimeout:(fn,delay)=>{const n=counter++;timers.set(n,{fn,delay});return n;},clearTimeout:n=>timers.delete(n),
    fetch:async(url,options={})=>{
      const method=options.method||'GET',body=options.body?JSON.parse(options.body):null;requests.push({url,method,body});
      const custom=await override(url,method,body);if(custom)return custom;
      if(method==='GET')return response(url.endsWith('/plans')?{status:'ok',plans:list}:{status:'ok',plan:list.find(x=>url.endsWith(x.id))});
      if(method==='POST'&&url.endsWith('/plans')){const p=plan({id:body.request_id,state:body.mode==='model'?'generating':'draft',body:body.content||null});list.push(p);return response({status:'ok',plan:p},201);}
      const p=list.find(x=>url.includes(x.id));assert.ok(p);
      if(method==='PATCH'){Object.assign(p,{body:body.content,revision:p.revision+1,state:'draft'});return response({status:'ok',plan:p});}
      if(url.endsWith('/stop')){Object.assign(p,{state:'cancelled',revision:p.revision+1,reason:'已停止接收；模型可能在收尾'});return response({status:'ok',plan:p});}
      if(url.endsWith('/approve')){
        const snapshot={plan_id:p.id,step_number:1,project_title:project.title,project_revision:1,objective:project.objective,step:p.body.steps[0]};
        Object.assign(p,{state:'approved',revision:2,task_ids:[TID],tasks:[{task_id:TID,state:'available',task:{id:TID,title:'核对基线',task_status:'pending',plan_status:'available',plan_context:snapshot},run_state:'ok',latest_run:null}]});
        return response({status:'ok',plan:p});
      }
      throw new Error('未处理路由');
    }}));
  vm.runInContext(source,context);await window.ProjectPlans.mount(host,project,async()=>{changes++;});
  const button=(action,key)=>host.querySelectorAll('[data-plan-action]').find(n=>n.dataset.planAction===action&&(!key||n.dataset.plan===key));
  const click=async(a,k)=>{const b=button(a,k);assert.ok(b,a);await b.emit('click');};
  const field=(name,key=RID,n=0)=>host.querySelectorAll('[data-plan-field]').find(x=>x.dataset.plan===key&&x.dataset.planField===name&&(name==='rationale'||name==='due'||Number(x.dataset.step)===n));
  return {doc,host,window,requests,prepared,runs,timers,click,button,field,list:()=>list,setList:v=>{list=v;},changes:()=>changes};
}

test('首页与真实工作台挂载，手工逐步编辑存储；移除不覆盖保留步骤',async()=>{
  const index=readFileSync(new URL('../index.html',import.meta.url),'utf8'),workbench=readFileSync(new URL('../js/research-projects.js',import.meta.url),'utf8');
  assert.ok(index.indexOf('/static/js/project-plans.js')<index.indexOf('/static/js/research-projects.js'));
  assert.match(workbench,/ProjectPlans\.mount\(el\('plans'\),detail,read\)/);
  const h=await harness();await h.click('manual');
  for(const [key,value] of Object.entries(content().steps[0]))h.field(key,'new').value=value;
  h.field('rationale','new').value='离线检查';await h.click('add','new');
  h.field('title','new',1).value='第二项材料';await h.click('remove','new');
  assert.equal(h.field('title','new',0).value,'第二项材料');
  for(const [key,value] of Object.entries(content().steps[0]))h.field(key,'new').value=value;
  await h.click('create-manual');const post=h.requests.find(x=>x.method==='POST');
  assert.equal(post.body.mode,'manual');assert.equal(post.body.content.rationale,'离线检查');assert.equal(post.body.content.steps.length,1);
  assert.match(h.host.textContent,/待核对草稿/);assert.equal(h.requests.some(x=>x.url.includes('/run')),false);
});

test('科研方案工作流可明确选择、保存与载入，编辑计划不发起模型运行',async()=>{
  const body=content();body.steps[0].workflow='research_proposal';
  const h=await harness([plan({body})]);
  assert.ok(h.field('workflow').innerHTML.includes('科研方案与意见'));
  assert.equal(h.field('workflow').value,'research_proposal');
  await h.click('save',RID);
  assert.equal(h.requests.at(-1).body.content.steps[0].workflow,'research_proposal');
  assert.equal(h.requests.some(x=>x.url.includes('/run')),false);
});

test('未保存修改及缺少截止时间阻止确认；确认仅建真实任务再走工作流',async()=>{
  const h=await harness([plan()]);h.field('instructions').value='自己的修改';await h.click('approve',RID);
  assert.equal(h.requests.filter(x=>x.method==='POST').length,0);assert.match(h.host.textContent,/先保存/);
  await h.click('save',RID);assert.equal(h.requests.at(-1).body.content.steps[0].instructions,'自己的修改');
  await h.click('approve',RID);assert.match(h.host.textContent,/截止时间/);
  h.field('due').value='2030-01-01T12:00';await h.click('approve',RID);
  assert.equal(h.changes(),1);assert.match(h.host.textContent,/已确认创建任务.*待办.*尚未关联实际运行/s);
  await h.click('prepare');assert.ok(h.prepared[0]?.plan_context,'实际任务来源必须进入工作流');assert.equal(h.prepared[0].plan_context.step.acceptance,content().steps[0].acceptance);
  assert.equal(h.requests.some(x=>x.url.includes('/run')),false);
});

test('未知创建回执保留相同请求号和正文；重试不用修改后的草稿',async()=>{
  let posts=0;const bodies=[];
  const h=await harness([],(_url,method,body)=>{if(method==='POST'){bodies.push(body);if(posts++===0)throw new Error('响应丢失');}});
  await h.click('manual');for(const[k,v]of Object.entries(content().steps[0]))h.field(k,'new').value=v;h.field('rationale','new').value='原内容';await h.click('create-manual');
  assert.match(h.host.textContent,/创建请求尚未确认/);h.field('title','new').value='迟到修改';await h.click('retry-create');
  assert.deepEqual(bodies[1],bodies[0]);assert.equal(bodies[1].content.steps[0].title,'核对基线');
});

test('未知确认响应保留同一截止时间与版本；重试不改批准内容',async()=>{
  const bodies=[];const h=await harness([plan()],(url,method,body)=>{if(url.endsWith('/approve')){bodies.push(body);if(bodies.length===1)throw new Error('unknown');}});
  h.field('due').value='2030-02-01T12:00';await h.click('approve',RID);assert.ok(h.field('due').disabled);
  h.field('due').value='2031-03-01T12:00';await h.click('approve',RID);
  assert.deepEqual(bodies[1],bodies[0]);assert.match(h.host.textContent,/已确认创建任务/);
});

test('目标过期禁止确认，可重读核对新版目标保存；归档入口不可建项',async()=>{
  const h=await harness([plan({stale:true,project_revision:2})]);assert.ok(h.button('approve',RID).disabled);assert.match(h.host.textContent,/课题已变化/);
  h.field('acceptance').value='自己的验收';await h.window.ProjectPlans.mount(h.host,{...project,revision:2},async()=>{});
  assert.equal(h.field('acceptance').value,'自己的验收');await h.click('save',RID);
  assert.equal(h.requests.at(-1).body.project_revision,2);
  await h.window.ProjectPlans.mount(h.host,{...project,status:'archived'},async()=>{});
  assert.ok(h.button('model').disabled&&h.button('manual').disabled&&h.button('approve',RID).disabled);
});

test('模型起草实查状态与停止，失败可以离线写，绝不把失败渲染完成',async()=>{
  const h=await harness();await h.click('model');assert.match(h.host.textContent,/模型正在起草/);
  assert.ok([...h.timers.values()].some(t=>t.delay===1000));await h.click('stop',RID);assert.match(h.host.textContent,/已停止接收/);
  assert.equal(h.field('title').value,'');assert.equal([...h.timers.values()].filter(t=>t.delay===1000).length,0);
  h.setList([plan({state:'failed',body:null,reason:'连不上模型'})]);await h.click('refresh');
  assert.match(h.host.textContent,/起草失败.*连不上模型/s);assert.doesNotMatch(h.host.textContent,/已确认创建任务/);
  assert.doesNotMatch(h.host.textContent,/undefined/);assert.match(h.host.textContent,/先保存计划/);
  assert.ok(h.button('save',RID));
});

test('跨课题或错误计划回执拒绝；草稿与固定请求保留',async()=>{
  const h=await harness([],(_u,m,b)=>m==='POST'?response({status:'ok',plan:plan({id:b.request_id,project_id:OTHER})}):undefined);
  await h.click('model');assert.match(h.host.textContent,/操作未确认/);assert.ok(h.button('retry-create'));
  assert.doesNotMatch(h.host.textContent,/模型正在起草/);
});

test('迟到其他课题读取不能渲染或污染当前课题',async()=>{
  const gate=deferred();let block=false;
  const h=await harness([],url=>block&&url.includes(PID)&&url.endsWith('/plans')?gate.promise:undefined);
  block=true;const stale=h.click('refresh');
  await h.window.ProjectPlans.mount(h.host,{...project,id:OTHER,title:'当前课题',objective:'另一目标'},async()=>{});
  gate.resolve(response({status:'ok',plans:[plan()]}));await stale;
  assert.doesNotMatch(h.host.textContent,/固定预算|待核对草稿/);
});

test('读取故障保留已知列表与编辑草稿，不伪装空计划',async()=>{
  let fail=false;const h=await harness([plan()],()=>{if(fail)throw new Error('损坏');});
  h.field('acceptance').value='用户的证据要求';fail=true;await h.click('refresh');
  assert.ok(h.field('acceptance'),'读取失败不能丢失编辑器');assert.equal(h.field('acceptance').value,'用户的证据要求');assert.match(h.host.textContent,/读取失败/);assert.doesNotMatch(h.host.textContent,/尚未保存行动计划/);
});

test('实际产物与验收失败从运行读取；删除任务不出现配置或虚构完成',async()=>{
  const t={id:TID,title:'核对基线',task_status:'completed',plan_status:'available',plan_context:{plan_id:RID,step:content().steps[0]}};
  const run={run_id:'actual-report',status:'partial',task_context:{id:TID},steps:[{status:'ok',accept:'failed',output_path:'/real/report.md'}]};
  const h=await harness([plan({state:'approved',task_ids:[TID],tasks:[{task_id:TID,state:'available',task:t,run_state:'ok',latest_run:run}]})]);
  assert.match(h.host.textContent,/用户标记完成.*验收失败/s);await h.click('run');assert.deepEqual(h.runs,['actual-report']);
  h.setList([plan({state:'approved',task_ids:[TID],tasks:[{task_id:TID,state:'missing',task:null,latest_run:null}]})]);await h.click('refresh');
  assert.match(h.host.textContent,/原任务已删除/);assert.equal(h.button('prepare'),undefined);
});

test('执行面板和历史显示批准时目标、说明、产物和验收，并转义文本',()=>{
  const wf=readFileSync(new URL('../js/workflow-client.js',import.meta.url),'utf8');
  const start=wf.indexOf('  function _taskContextHtml('),end=wf.indexOf('\n  async function ',start);assert.ok(start>=0&&end>start);
  const ctx=ensureUtilInContext(vm.createContext({escapeHtml:s=>String(s).replace(/</g,'&lt;'),_taskDraftNotice:''}));vm.runInContext(wf.slice(start,end),ctx);
  const output=ctx._taskContextHtml({title:'任务',plan:{project_title:'课题',project_revision:4,step_number:1,objective:'<目标>',step:content().steps[0]}},true);
  assert.match(output,/目标版本 4/);assert.match(output,/&lt;目标>/);assert.match(output,/执行说明.*读取原始实验.*预期产物.*材料报告.*验收要求.*引用原始文件/s);
});
