// 执行生产对话框事件，验证固定回执、草稿与跨任务迟到回复。
import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import {readFileSync} from 'node:fs';
import {Element,walk} from './helpers/workflow-dom.mjs';
import { ensureUtilInContext } from './helpers/load-util.mjs';
const code=readFileSync(process.env.TASK_REVIEWS_CLIENT_SOURCE||new URL('../js/task-reviews.js',import.meta.url),'utf8');
const TID='a'.repeat(32),OTHER='b'.repeat(32),RID='c'.repeat(32),HASH='d'.repeat(64);
const task=t=>({id:t,title:t===TID?'原始实验核对':'另一个课题',source_status:'none',plan_status:'none',plan_context:null});
const run=t=>({run_id:'run-'+t[0],name:'experiment_report',status:'partial',task_context:{id:t},steps:[]});
const prepared=t=>({task_id:t,task_version:HASH,review_revision:0,criteria:'原始材料齐全',context_digest:HASH,run:run(t),machine_scope:'仅核对文件身份',warnings:['setup 缺失，机器验收未声明'],evidence:[{key:'report:output',state:'ready',path:'/root/workflow_runs/report.md',sha256:HASH,reason:''}]});
const resp=(v,status=200)=>({ok:status<300,status,json:async()=>structuredClone(v)});
const deferred=()=>{let resolve;const promise=new Promise(r=>resolve=r);return{resolve,promise};};
async function harness(override=()=>{}){
  const doc=new Element('document');doc.body=new Element('body');doc.appendChild(doc.body);doc.getElementById=id=>[doc,...walk(doc)].find(x=>x.id===id)||null;doc.createElement=tag=>new Element(tag);
  // 实际 NodeList 无 filter；只提供迭代能力，防止测试数组掩盖生产选证据失败。
  const query=Element.prototype.querySelectorAll;
  const realQuery=function(selector){const exact=selector.match(/^\[data-([\w-]+)="([^"]+)"\]$/);const values=exact?query.call(this,'[data-'+exact[1]+']').filter(n=>n.dataset[exact[1].replace(/-([a-z])/g,(_,c)=>c.toUpperCase())]===exact[2]):query.call(this,selector);return Object.assign({length:values.length,[Symbol.iterator]:()=>values[Symbol.iterator]()},values);};
  const requests=[],records=new Map(),timers=new Map();let counter=0;
  const events=[];const window={dispatchEvent:e=>events.push(e)};
  const ctx=ensureUtilInContext(vm.createContext({window,document:doc,console,AbortController,structuredClone,Date,CustomEvent:class{constructor(type,options){this.type=type;this.detail=options.detail;}},crypto:{randomUUID:()=>RID},
    setTimeout:(fn,ms)=>{const i=++counter;timers.set(i,{fn,ms});return i;},clearTimeout:i=>timers.delete(i),
    fetch:async(path,options={})=>{const method=options.method||'GET',body=options.body?JSON.parse(options.body):null;requests.push({path,method,body});const custom=await override(path,method,body);if(custom)return custom;
      const t=path.includes(OTHER)?OTHER:TID;
      if(path.endsWith('/prepare'))return resp({status:'ok',prepared:prepared(t)});
      if(path.includes('/requests/'))return records.has(t)?resp({status:'ok',review:records.get(t)}):resp({detail:'还没有回执'},404);
      if(path.includes('/runs?'))return resp({status:'ok',task_id:t,runs:[run(t)],next_offset:null});
      if(path.endsWith('/reviews')&&method==='GET')return resp({status:'ok',task_id:t,reviews:records.has(t)?[records.get(t)]:[],current:null});
      if(path.endsWith('/reviews')&&method==='POST'){const r={task_id:t,request_id:body.request_id,run:run(t),author:'human',decision:body.decision,notes:body.notes,criteria:body.criteria,created_at:10,evidence:[prepared(t).evidence[0]],complete_task:body.complete_task};records.set(t,r);return resp({status:'ok',review:r});}
      return resp({status:'ok',task:task(t)});
    }}));
  vm.runInContext(code,ctx);
  const host=()=>doc.getElementById('task-review-dialog');
  const nodes=selector=>query.call(host(),selector);
  const field=k=>nodes('[data-review-field]').find(x=>x.dataset.reviewField===k);
  const button=a=>nodes('[data-review-action]').find(x=>x.dataset.reviewAction===a);
  const click=async a=>{const b=button(a);assert.ok(b,a);await b.emit('click');};
  const open=async(t=TID,r)=>{await window.TaskReviews.open(t,r);host().querySelectorAll=realQuery;};
  const fill=async()=>{field('criteria').value='原始材料齐全';await click('prepare');field('notes').value='已阅读原始材料，环境记录缺项；阶段核对通过。';field('decision').value='accepted';field('ack').checked=true;nodes('[data-review-evidence]')[0].checked=true;};
  return {doc,window,host,field,button,click,open,fill,nodes,requests,records,events};
}

test('真实入口共享验收；生产 NodeList 选证据，默认只记录不完成',async()=>{
  const h=await harness();await h.open();await h.fill();await h.click('submit');
  const b=h.requests.find(x=>x.method==='POST'&&x.path.endsWith('/reviews')).body;
  assert.equal(h.events.length,1);assert.equal(h.events[0].type,'task-review-saved');assert.equal(h.events[0].detail.taskId,TID);assert.deepEqual(b.evidence_keys,['report:output']);assert.equal(b.complete_task,false);assert.equal(b.acknowledge_limits,true);
  assert.match(h.host().textContent,/人工决定已保存/);assert.match(h.host().textContent,/作者：用户.*仅记录决定/s);
  for(const file of ['proactive-client','project-plans','research-projects','workflow-client'])assert.match(readFileSync(new URL('../js/'+file+'.js',import.meta.url),'utf8'),/data-task-review/);
  const index=readFileSync(new URL('../index.html',import.meta.url),'utf8');assert.match(index,/static\/js\/task-reviews.js/);assert.match(index,/static\/css\/task-reviews.css/);
});

test('通过须原证据及限制确认，非通过不能完成任务',async()=>{
  const h=await harness();await h.open();await h.fill();h.nodes('[data-review-evidence]')[0].checked=false;await h.click('submit');assert.match(h.host().textContent,/通过须选择/);
  h.nodes('[data-review-evidence]')[0].checked=true;h.field('ack').checked=false;await h.click('submit');assert.match(h.host().textContent,/确认运行局限/);
  h.field('decision').value='needs_work';h.field('complete').checked=true;await h.click('submit');assert.match(h.host().textContent,/只有人工通过/);
  assert.equal(h.requests.filter(x=>x.method==='POST'&&x.path.endsWith('/reviews')).length,0);
});

test('未知提交响应保留原号与正文；重试不会采用未确认修改',async()=>{
  let fail=true;const h=await harness((path,method)=>{if(fail&&method==='POST'&&path.endsWith('/reviews')){fail=false;throw new Error('response lost');}});
  await h.open();await h.fill();await h.click('submit');assert.match(h.host().textContent,/提交结果尚未确认/);assert.equal(h.field('notes').disabled,true);
  h.field('notes').value='不得写入重试';await h.click('retry');const posts=h.requests.filter(x=>x.method==='POST'&&x.path.endsWith('/reviews'));
  assert.equal(posts.length,2);assert.deepEqual(posts[0].body,posts[1].body);assert.equal(posts[1].body.notes,'已阅读原始材料，环境记录缺项；阶段核对通过。');
});

test('丢响应但已保存时读取同任务回执；未确认 404 仍保留请求',async()=>{
  const h=await harness((path,method)=>{if(method==='POST'&&path.endsWith('/reviews'))return resp({detail:'失去响应'},503);});
  await h.open();await h.fill();await h.click('submit');await h.click('receipt');assert.match(h.host().textContent,/提交尚未确认/);
  const submitted=h.requests.find(x=>x.method==='POST'&&x.path.endsWith('/reviews')).body;
  h.records.set(TID,{task_id:TID,request_id:submitted.request_id,run:run(TID),author:'human',decision:'accepted',notes:submitted.notes,criteria:submitted.criteria,created_at:10,evidence:[],complete_task:false});
  await h.click('receipt');assert.equal(h.button('retry'),undefined);assert.match(h.host().textContent,/人工决定已保存/);
});

test('409 清理旧准备但保留判断草稿，重新准备才能提交',async()=>{
  const h=await harness((path,method)=>method==='POST'&&path.endsWith('/reviews')?resp({detail:'证据已变化'},409):null);
  await h.open();await h.fill();await h.click('submit');assert.match(h.host().textContent,/证据已变化.*草稿保留/s);assert.equal(h.button('submit').disabled,true);
  assert.equal(h.field('notes').value,'已阅读原始材料，环境记录缺项；阶段核对通过。');assert.equal(h.button('retry'),undefined);
});

test('关闭和换任务保留草稿，晚到原任务准备回执不污染另一课题',async()=>{
  const wait=deferred();const h=await harness((path)=>path.includes(TID)&&path.endsWith('/prepare')?wait.promise:null);
  await h.open();h.field('criteria').value='草稿标准';h.field('notes').value='原任务草稿';const pending=h.click('prepare');
  await h.click('close');await h.open(OTHER);h.field('notes').value='另一课题的判断';await h.field('notes').emit('input');
  wait.resolve(resp({status:'ok',prepared:prepared(TID)}));await pending;
  assert.match(h.host().textContent,/另一个课题/);assert.equal(h.field('notes').value,'另一课题的判断');assert.equal(h.host().textContent.includes('report:output'),false);
  await h.click('close');await h.open(TID);assert.equal(h.field('notes').value,'原任务草稿');assert.equal(h.field('criteria').value,'草稿标准');
});

test('关闭并重开同任务的活跃读取不会一直留在禁用状态',async()=>{
  const wait=deferred();let once=true;const h=await harness((path,method)=>{if(once&&path===('/api/proactive/task-reminders/'+TID)){once=false;return wait.promise;}});
  const opening=h.open();await Promise.resolve();await h.click('close');await h.open();assert.equal(h.button('submit'),undefined);
  wait.resolve(resp({status:'ok',task:task(TID)}));await opening;assert.ok(h.button('prepare'),'重开后应显示真实准备入口');assert.equal(h.button('prepare').disabled,false);
});

test('准备回执跨任务身份拒绝，不能渲染文件为实际证据',async()=>{
  const h=await harness(path=>path.endsWith('/prepare')?resp({status:'ok',prepared:prepared(OTHER)}):null);
  await h.open();h.field('criteria').value='原始材料齐全';await h.click('prepare');assert.match(h.host().textContent,/身份不一致/);assert.equal(h.button('submit').disabled,true);
});

test('计划标准只读；当前文件变化与原验收通过分别展示',async()=>{
  const source={project_revision:1,objective:'原预算',step:{instructions:'读真实材料',output:'报告',acceptance:'按原预算检查'}};
  const h=await harness((path,method)=>{
    if(path===('/api/proactive/task-reminders/'+TID))return resp({status:'ok',task:{...task(TID),plan_context:source,plan_status:'available'}});
    if(path.endsWith('/reviews')&&method==='GET')return resp({status:'ok',task_id:TID,reviews:[{task_id:TID,request_id:RID,run:run(TID),author:'human',decision:'accepted',notes:'当时核对',criteria:'按原预算检查',created_at:10,evidence:[],complete_task:false}],current:{task_state:'unchanged',run_state:'unchanged',newer_run:true,run_reason:'',evidence:[{key:'report:output',state:'changed',reason:'内容已变化'}]}});
  });
  await h.open();assert.equal(h.field('criteria').readOnly,true);assert.equal(h.field('criteria').value,'按原预算检查');
  assert.match(h.host().textContent,/内容已变化/);assert.match(h.host().textContent,/历史决定/);assert.match(h.host().textContent,/有其他运行/);
});
