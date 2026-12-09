// 两个生产模块共用真实事件流；任务配置不执行，运行与产物只从服务端读取。
import {readFileSync} from 'node:fs';
import vm from 'node:vm';
import test from 'node:test';
import assert from 'node:assert/strict';
import {Element,walk} from './helpers/workflow-dom.mjs';
import { ensureUtilInContext } from './helpers/load-util.mjs';
const wfSource=readFileSync(process.env.TASK_WORKFLOW_CLIENT_SOURCE||new URL('../js/workflow-client.js',import.meta.url),'utf8');
const taskSource=readFileSync(process.env.TASK_RUN_CLIENT_SOURCE||new URL('../js/proactive-client.js',import.meta.url),'utf8');
const TASKS='/api/proactive/task-reminders',TID='a'.repeat(32);
const SRC={kind:'paper_scan',scan_id:'b'.repeat(32),paper_id:'arxiv:1706.03762v7',title:'Attention Is All You Need',url:'https://arxiv.org/abs/1706.03762v7',scan_date:'2026-10-11',result_digest:'c'.repeat(64)};
const TASK={id:TID,title:'核对论文与记录结果',source:SRC,source_status:'ok',task_status:'pending',status:'pending',due_at:2000000000,remind_before_minutes:60,reminded:false,notification_stage:null};
const CONTEXT={id:TID,title:TASK.title,source:SRC};
const templates=['paper_deep_read','local_probe'].map(name=>({name,params:[{name:'arxiv_id',type:'string',default:'1706.03762'}, {name:'focus',type:'string',default:'方法'}],steps:[{id:'report'}]})).concat([{name:'experiment_report',params:[{name:'result_root',type:'string',required:true,default:'/input'}],steps:[{id:'report'}]}]);
const run=(id='recorded-run',status='partial')=>({run_id:id,name:'paper_deep_read',status,task_context:CONTEXT,elapsed_ms:4,
  steps:[{id:'report',status:'ok',accept:'not_declared',output_path:'/data/report.md'},{id:'analysis',status:'skipped',error:'模型不可用'}]});
const response=(data,status=200)=>({ok:status>=200&&status<300,status,json:async()=>structuredClone(data),text:async()=>JSON.stringify(data)});
const settle=async()=>{for(let i=0;i<4;i++)await new Promise(r=>setImmediate(r));};
const deferred=()=>{let resolve;const promise=new Promise(r=>resolve=r);return{promise,resolve};};

async function harness(handler=()=>{}){
  const doc=new Element('document'),tasks=new Element(),list=new Element(),search=new Element('input');
  tasks.id='proactive-list';list.id='wf-list';search.id='wf-search';doc.appendChild(tasks);doc.appendChild(list);doc.appendChild(search);
  doc.getElementById=id=>walk(doc).find(n=>n.id===id)||null;doc.createElement=tag=>new Element(tag);
  const requests=[],activities=[],toasts=[];let next=0,submitted;
  const win={crypto:{randomUUID:()=> (++next).toString(16).padStart(32,'0')},Chat:{toast:msg=>toasts.push(msg),setActivity:name=>activities.push(name)},setInterval:()=>1};
  const fetch=async(url,options={})=>{
    requests.push({url,options});const custom=await handler(url,options);if(custom)return custom;
    if(url==='/api/workflows')return response({status:'ok',templates});
    if(url===TASKS+'?include_completed=true')return response({status:'ok',tasks:[TASK]});
    if(url===TASKS+'/due')return response({status:'ok',tasks:[]});
    if(url.startsWith(TASKS+'/'+TID+'/runs'))return response({status:'ok',task_id:TID,runs:[run()],total:1,next_offset:null});
    if(url==='/api/workflows/paper_deep_read/run'&&options.method==='POST'){
      submitted=JSON.parse(options.body);return response({status:'accepted',run_id:submitted.run_id,name:'paper_deep_read',task_context:CONTEXT,history_status:{state:'ok'}});
    }
    if(url.startsWith('/api/workflows/runs?'))return response({status:'ok',runs:[],names:[],total:0,legacy_artifacts:[]});
    if(url.startsWith('/api/workflows/runs/'))return response(run(url.split('/').pop()));
    if(url.startsWith('/api/workflows/output?'))return response({status:'ok',content:'实际保存的 Markdown'});
    if(url.includes('daily-report'))return response({status:'ok',items:[]});
    throw Error('未提供测试响应 '+url);
  };
  const context=ensureUtilInContext(vm.createContext({window:win,Chat:win.Chat,document:doc,console,fetch,crypto:win.crypto,AbortController,
    CSS:{escape:s=>s},setTimeout:fn=>{queueMicrotask(fn);return 1;},clearTimeout(){},setInterval:()=>1,clearInterval(){}}));
  vm.runInContext(wfSource,context);vm.runInContext(taskSource,context);await doc.emit('DOMContentLoaded');await settle();
  await win.WorkflowClient.refresh();
  await win.ProactiveClient.switchTab('tasks');await settle();
  const card=()=>doc.querySelector('.wf-card[data-name="paper_deep_read"]');
  const field=name=>card().querySelectorAll('.wf-param-input').find(n=>n.dataset.pname===name);
  const click=async(action)=>{const button=doc.querySelectorAll('[data-task-action]').find(b=>b.dataset.taskAction===action);assert.ok(button,action);await button.emit('click');await settle();};
  return {doc,win,requests,activities,toasts,card,field,click,posts:()=>requests.filter(r=>r.options.method==='POST')};
}

test('实际任务按钮打开工作流参数配置，预填真实完整 arXiv 版本，不执行或完成任务',async()=>{
  const h=await harness();await h.click('workflow');
  assert.equal(h.posts().length,0);assert.deepEqual(h.activities,['workflows']);
  assert.equal(h.field('arxiv_id').value,'1706.03762v7');assert.equal(h.field('focus').value,TASK.title);
  assert.match(h.doc.getElementById('wf-list').textContent,/当前关联科研任务.*核对论文.*任务原始论文来源.*Attention/s);
  assert.match(h.doc.getElementById('wf-list').textContent,/由你确认任务是否完成/);
});

test('已有工作流草稿保留并明确要求核对；解除关联不改参数、不执行',async()=>{
  const h=await harness();await h.card().querySelector('.wf-run-btn').emit('click');h.field('arxiv_id').value='0704.0001v2';h.field('focus').value='自己的关注点';
  await h.click('workflow');assert.equal(h.field('arxiv_id').value,'0704.0001v2');assert.equal(h.field('focus').value,'自己的关注点');
  assert.match(h.doc.getElementById('wf-list').textContent,/沿用已有参数草稿/);
  await h.doc.querySelector('[data-wf-task-clear]').emit('click');
  assert.doesNotMatch(h.doc.getElementById('wf-list').textContent,/当前关联科研任务/);assert.equal(h.field('focus').value,'自己的关注点');assert.equal(h.posts().length,0);
});

test('显式执行带最小任务号，部分失败按真实结果展示产物，未自动完成任务',async()=>{
  const h=await harness();await h.click('workflow');await h.win.WorkflowClient.run('paper_deep_read');
  const body=JSON.parse(h.posts()[0].options.body);assert.equal(body.task_id,TID);assert.equal(body.interactive_human,true);assert.equal(body.auto_approve,undefined);
  assert.equal(body.task_context,undefined);assert.equal(body.params.arxiv_id,'1706.03762v7');
  assert.match(h.doc.getElementById('wf-runner-paper_deep_read').textContent,/部分完成/);assert.ok(h.doc.querySelector('.wf-out-btn'));
  assert.equal(h.requests.some(r=>r.url.startsWith(TASKS)&&r.options.method==='PATCH'),false);
});

test('保存回执丢失保留同一请求与原参数，重试不生成新号；在途重复点击不再次提交',async()=>{
  const gate=deferred(),bodies=[];const h=await harness((url,options)=>{
    if(url==='/api/workflows/paper_deep_read/run'&&options.method==='POST'){
      const body=JSON.parse(options.body);bodies.push(body);
      return bodies.length===1?gate.promise:response({status:'accepted',run_id:body.run_id,name:'paper_deep_read',task_context:CONTEXT,history_status:{state:'ok'},replayed:true});
    }
  });
  await h.click('workflow');const pending=h.win.WorkflowClient.run('paper_deep_read');await settle();await h.win.WorkflowClient.run('paper_deep_read');assert.equal(bodies.length,1);
  gate.resolve(response({detail:'无法确认受理'},503));await pending;assert.equal(h.field('arxiv_id').disabled,true);
  assert.match(h.card().querySelector('.wf-execute-btn').textContent,/重试同一运行请求/);
  await h.win.WorkflowClient.run('paper_deep_read');assert.deepEqual(bodies[1],bodies[0]);assert.equal(h.field('arxiv_id').disabled,false);
});

test('错误任务或运行号回执不能确认，不轮询错误运行，保留原请求',async()=>{
  for(const wrong of ['task','run']){
    const h=await harness((url,options)=>{
      if(url==='/api/workflows/paper_deep_read/run'&&options.method==='POST'){
        const body=JSON.parse(options.body);return response({status:'accepted',run_id:wrong==='run'?'other':body.run_id,name:'paper_deep_read',task_context:{...CONTEXT,id:wrong==='task'?'f'.repeat(32):TID},history_status:{state:'ok'}});
      }
    });
    await h.click('workflow');await h.win.WorkflowClient.run('paper_deep_read');
    assert.match(h.doc.getElementById('wf-log-paper_deep_read').textContent,/回执与任务请求不一致/);
    assert.equal(h.requests.some(r=>r.url.startsWith('/api/workflows/runs/')&&!r.url.includes('?')),false);
    assert.match(h.card().querySelector('.wf-execute-btn').textContent,/重试同一运行请求/);
  }
});

test('任务读取真实运行并打开历史与产物；运行页保留受理时任务与原论文来源',async()=>{
  const h=await harness();assert.match(h.doc.getElementById('pro-task-list').textContent,/科研运行尚未读取/);
  await h.click('runs');assert.match(h.doc.getElementById('pro-task-list').textContent,/已读取 1\/1.*部分完成.*1 个产物引用/s);
  await h.click('run');assert.match(h.doc.getElementById('wf-history-detail').textContent,/受理时关联的科研任务.*任务原始论文来源.*Attention/s);
  assert.ok(h.doc.querySelector('.wf-out-btn'));assert.equal(h.posts().length,0);
});

test('运行读取失败保留真实任务及论文来源，不改成没有运行',async()=>{
  const h=await harness(url=>url.includes('/runs?limit')?response({detail:'关联记录损坏'},503):undefined);
  await h.click('runs');const text=h.doc.getElementById('pro-task-list').textContent;
  assert.match(text,/核对论文.*Attention.*科研运行不可用.*关联记录损坏/s);assert.doesNotMatch(text,/没有已登记/);
});

test('不属于本任务的运行回执不能显示成功或开放产物',async()=>{
  const h=await harness(url=>url.includes('/runs?limit')?response({status:'ok',task_id:TID,runs:[{...run(),task_context:{...CONTEXT,id:'f'.repeat(32)}}],total:1,next_offset:null}):undefined);
  await h.click('runs');assert.match(h.doc.getElementById('pro-task-list').textContent,/回执与任务不一致/);
  assert.equal(h.doc.querySelectorAll('[data-run-id]').length,0);
});

test('任务运行请求迟到不覆盖后来选择的日报或另一视图',async()=>{
  const gate=deferred();const h=await harness(url=>url.includes('/runs?limit')?gate.promise:undefined);
  const pending=h.win.ProactiveClient.taskRunsAction(TID);await settle();await h.win.ProactiveClient.switchTab('daily');
  gate.resolve(response({status:'ok',task_id:TID,runs:[run()],total:1,next_offset:null}));await pending;
  assert.equal(h.win.ProactiveClient.activeTab,'daily');assert.equal(h.doc.getElementById('pro-task-list'),null);
});

test('科研运行按服务器起点分页，重复引用去重，下一页在途不重复提交',async()=>{
  const gate=deferred();let pages=0;
  const h=await harness(url=>{
    if(!url.includes('/runs?limit'))return;
    pages++;
    if(url.endsWith('offset=0'))return response({status:'ok',task_id:TID,runs:[run('first')],total:2,next_offset:1});
    assert.ok(url.endsWith('offset=1'));return gate.promise;
  });
  await h.click('runs');assert.match(h.doc.getElementById('pro-task-list').textContent,/已读取 1\/2/);
  const pending=h.win.ProactiveClient.taskRunsAction(TID,true);await settle();
  await h.win.ProactiveClient.taskRunsAction(TID,true);assert.equal(pages,2);
  gate.resolve(response({status:'ok',task_id:TID,runs:[run('first'),run('second','ok')],total:2,next_offset:null}));await pending;
  assert.match(h.doc.getElementById('pro-task-list').textContent,/已读取 2\/2/);
  assert.equal(h.doc.querySelectorAll('[data-run-id]').length,2);
  assert.equal(h.doc.querySelectorAll('[data-task-action="more-runs"]').length,0);
});


const reportTask=(id=TID)=>({...TASK,id,plan_context:{schema:2,project_title:'软件验证课题',project_revision:1,objective:'核对材料',step_number:1,step:{workflow:'experiment_report',instructions:'使用已有结果',output:'报告',acceptance:'来源可追溯'},literature:{sha256:'d'.repeat(64),packet:{papers:[{label:'L1',title:'软件验证论文',paper_id:'fixture:1'}],excerpts:[{label:'E1'}]}}}});
const reportCard=h=>h.doc.querySelector('.wf-card[data-name="experiment_report"]');
const reportResponse=(body,status=200)=>response(status===200?{status:'accepted',run_id:body.run_id,name:'experiment_report',task_context:{id:TID,title:TASK.title,source:SRC},history_status:{state:'ok'},...(body.report_literature?{report_literature:true}:{})}:{detail:'受理不明'},status);

test('报告附件默认关闭，只有关联含材料的任务才显示勾选项',async()=>{
  const h=await harness();await reportCard(h).querySelector('.wf-run-btn').emit('click');
  assert.equal(reportCard(h).querySelector('.wf-report-literature'),null);
  await h.win.WorkflowClient.prepareTask(reportTask());
  const box=reportCard(h).querySelector('.wf-report-literature');assert.ok(box);assert.equal(box.checked,false);
  assert.match(h.doc.getElementById('wf-list').textContent,/1 个索引文本选段/);assert.equal(h.posts().length,0);
});

test('明确勾选经折叠刷新保留，执行只传任务号与选择，不传伪造材料',async()=>{
  const bodies=[];const h=await harness((url,opts)=>{
    if(url==='/api/workflows/experiment_report/run'&&opts.method==='POST'){const b=JSON.parse(opts.body);bodies.push(b);return reportResponse(b);}
  });
  await h.win.WorkflowClient.prepareTask(reportTask());reportCard(h).querySelector('.wf-report-literature').checked=true;
  await reportCard(h).querySelector('.wf-card-head').emit('click');await reportCard(h).querySelector('.wf-card-head').emit('click');
  await h.win.WorkflowClient.refresh();assert.equal(reportCard(h).querySelector('.wf-report-literature').checked,true);
  await h.win.WorkflowClient.run('experiment_report');
  assert.equal(bodies.length,1);assert.equal(bodies[0].report_literature,true);assert.equal(bodies[0].task_id,TID);
  assert.equal(bodies[0].literature,undefined);assert.equal(bodies[0].task_context,undefined);
});

test('报告未勾选不发送附件选项',async()=>{
  const bodies=[];const h=await harness((url,opts)=>{
    if(url==='/api/workflows/experiment_report/run'&&opts.method==='POST'){const b=JSON.parse(opts.body);bodies.push(b);return reportResponse(b);}
  });
  await h.win.WorkflowClient.prepareTask(reportTask());await h.win.WorkflowClient.run('experiment_report');
  assert.equal(bodies[0].report_literature,undefined);
});

test('附件选项的未知请求冻结原体，重试不受后续控件变化影响',async()=>{
  const bodies=[];const h=await harness((url,opts)=>{
    if(url==='/api/workflows/experiment_report/run'&&opts.method==='POST'){const b=JSON.parse(opts.body);bodies.push(b);return reportResponse(b,bodies.length===1?503:200);}
  });
  await h.win.WorkflowClient.prepareTask(reportTask());reportCard(h).querySelector('.wf-report-literature').checked=true;
  await h.win.WorkflowClient.run('experiment_report');const box=reportCard(h).querySelector('.wf-report-literature');assert.equal(box.disabled,true);
  box.checked=false;await h.win.WorkflowClient.run('experiment_report');assert.deepEqual(bodies[1],bodies[0]);assert.equal(bodies[1].report_literature,true);
});

test('解除或切换任务清除上一份附件选择',async()=>{
  const h=await harness();await h.win.WorkflowClient.prepareTask(reportTask());reportCard(h).querySelector('.wf-report-literature').checked=true;
  await h.doc.querySelector('[data-wf-task-clear]').emit('click');assert.equal(reportCard(h).querySelector('.wf-report-literature'),null);
  await h.win.WorkflowClient.prepareTask(reportTask('e'.repeat(32)));assert.equal(reportCard(h).querySelector('.wf-report-literature').checked,false);
});


test('附件回执缺少勾选确认不能当作已受理',async()=>{
  const h=await harness((url,opts)=>{
    if(url==='/api/workflows/experiment_report/run'&&opts.method==='POST'){
      const b=JSON.parse(opts.body);const payload={status:'accepted',run_id:b.run_id,name:'experiment_report',task_context:CONTEXT,history_status:{state:'ok'}};
      return response(payload);
    }
  });
  await h.win.WorkflowClient.prepareTask(reportTask());reportCard(h).querySelector('.wf-report-literature').checked=true;
  await h.win.WorkflowClient.run('experiment_report');assert.match(h.doc.getElementById('wf-log-experiment_report').textContent,/回执与任务请求不一致/);
  assert.equal(reportCard(h).querySelector('.wf-report-literature').disabled,true);
});

test('报告附件只在实际包已保存时显示成功，否则保留未确认提示',async()=>{
  const h=await harness();const receipt={state:'saved',papers:1,excerpts:2};
  assert.match(h.win.WorkflowClient.stepLineBlock({id:'report',status:'ok',task_literature:receipt,bundle_path:'/data/report.zip'}).text,/已入包：1 篇、2 个索引文本选段/);
  assert.match(h.win.WorkflowClient.stepLineBlock({id:'report',status:'ok',task_literature:receipt}).text,/保存未确认/);
});
