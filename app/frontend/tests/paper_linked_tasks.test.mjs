// 运行生产客户端，以实际表单事件核对来源、回执、重试和导航。
import {readFileSync} from 'node:fs';
import vm from 'node:vm';
import test from 'node:test';
import assert from 'node:assert/strict';
import {Element,walk} from './helpers/workflow-dom.mjs';
import { ensureUtilInContext } from './helpers/load-util.mjs';
const components=['paper-card','paper-feedback'].map(name=>readFileSync(new URL('../js/'+name+'.js',import.meta.url),'utf8')).join('\n');
const source=readFileSync(process.env.PAPER_TASKS_CLIENT_SOURCE || new URL('../js/proactive-client.js',import.meta.url),'utf8');
const TASKS='/api/proactive/task-reminders',SCANS='/api/proactive/paper-scans',ALERTS='/api/proactive/paper-alerts';
const SCAN='a'.repeat(32),TID='b'.repeat(32),PAPER='arxiv:1706.03762v7';
const SRC={kind:'paper_scan',scan_id:SCAN,paper_id:PAPER,title:'Attention Is All You Need',url:'https://arxiv.org/abs/1706.03762v7',scan_date:'2026-10-11',result_digest:'c'.repeat(64)};
const JOB={id:SCAN,request_id:'d'.repeat(32),state:'succeeded',phase:'finished',analyze:false,completed:1,total:1,paper_count:1,result_status:'ok',source:'manual',reason:''};
const task=(body={})=>({id:TID,title:body.title || '精读原论文',due_at:1800003600,remind_before_minutes:30,
  status:'pending',task_status:'pending',notification_stage:null,reminded:false,revision:1,
  source_status:'ok',source:SRC,request_id:body.request_id || '1'.padStart(32,'0')});
const response=(data,status=200)=>({ok:status>=200&&status<300,status,json:async()=>structuredClone(data),text:async()=>JSON.stringify(data)});
const settle=async()=>{for(let i=0;i<4;i++)await new Promise(r=>setImmediate(r));};
const deferred=()=>{let resolve;const promise=new Promise(r=>resolve=r);return {promise,resolve};};

async function harness(handler=()=>{},initialTasks=[]){
  const doc=new Element('document'),root=new Element();root.id='proactive-list';doc.appendChild(root);
  doc.getElementById=id=>walk(doc).find(n=>n.id===id)||null;
  const requests=[],toasts=[],timers=new Map();let token=0,nextTimer=0,saved=initialTasks;
  const win={setInterval:()=>1,Chat:{toast:(msg,kind)=>toasts.push({msg,kind})}};
  const fetch=async(url,options={})=>{
    requests.push({url,options});const supplied=await handler(url,options);if(supplied)return supplied;
    if(url===TASKS+'?include_completed=true')return response({status:'ok',tasks:saved});
    if(url===TASKS+'/due')return response({status:'ok',tasks:[]});
    if(url===TASKS&&options.method==='POST'){
      saved=[task(JSON.parse(options.body))];return response({status:'ok',task:saved[0]},201);
    }
    if(url===SCANS)return response({status:'ok',job:null});
    if(url.startsWith(SCANS+'/history'))return response({status:'ok',items:[JOB],next_cursor:null});
    if(url===ALERTS||url===SCANS+'/'+SCAN+'/papers')return response({status:'ok',scan_id:SCAN,date:'2026-10-11',analysis_status:'not_requested',
      subscriptions:[],reading_status:'ok',alerts:[{id:PAPER,title:SRC.title,url:SRC.url,reading:{status:'ok',is_read:false,revision:0}}]});
    if(url==='/api/proactive/paper-subscriptions')return response({status:'ok',revision:'f'.repeat(64),active_count:1,
      subscriptions:[{name:'方向',keywords:'attention',categories:[],max_results:1,enabled:true}],notice:'保存不扫描'});
    if(url===TASKS+'/'+TID+'/source')return response({status:'ok',task_id:TID,source:SRC,archive_status:'available',job:JOB,reason:''});
    throw Error('测试未提供请求：'+url);
  };
  vm.runInContext(components+source, ensureUtilInContext({window:win,Chat:win.Chat,document:doc,fetch,console,AbortController,
    crypto:{randomUUID:()=> (++token).toString(16).padStart(32,'0')},
    setTimeout:(fn,ms)=>{const id=++nextTimer;timers.set(id,{fn,ms});return id;},clearTimeout:id=>timers.delete(id)}));
  await doc.emit('DOMContentLoaded');await win.ProactiveClient.switchTab('papers');await settle();
  const el=id=>doc.getElementById(id);
  const click=async(selector)=>{const found=doc.querySelector(selector);assert.ok(found,selector);await found.emit('click');await settle();};
  const fill=()=>{el('pro-task-title').value='复现实验并记录误差';el('pro-task-due').value='2026-10-20T09:30';el('pro-task-lead').value='30';};
  return {doc,el,click,fill,api:win.ProactiveClient,requests,toasts,timers};
}

test('实际论文点击只起草，填写后保存最小来源引用，不改阅读；成功后表单可继续使用',async()=>{
  const h=await harness();await h.click('[data-pro-paper-task]');
  assert.equal(h.api.activeTab,'tasks');assert.equal(h.el('pro-task-due').value,'');
  assert.match(h.el('pro-task-title').value,/Attention/);assert.match(h.el('pro-task-editor').textContent,/待保存来源/);
  assert.equal(h.requests.filter(r=>r.options.method==='POST').length,0);
  h.fill();await h.el('pro-task-form').emit('submit');await settle();
  const body=JSON.parse(h.requests.find(r=>r.options.method==='POST').options.body);
  assert.deepEqual(body.source,{kind:'paper_scan',scan_id:SCAN,paper_id:PAPER});
  assert.equal(body.title,'复现实验并记录误差');assert.match(body.request_id,/^[a-f0-9]{32}$/);
  assert.equal(body.due_at,new Date('2026-10-20T09:30').toISOString());
  assert.equal(h.requests.some(r=>r.url.includes('paper-reading')),false);
  assert.match(h.el('pro-task-list').textContent,/已保存论文来源.*Attention/s);
  assert.equal(h.el('pro-task-title').value,'');assert.equal(h.el('pro-task-title').disabled,false);assert.equal(h.el('pro-task-save').disabled,false);
});

test('已有任务草稿跨 tab 保留，点击其他论文不替换内容或悄悄附加来源',async()=>{
  const h=await harness();await h.api.switchTab('tasks');h.fill();
  await h.api.switchTab('papers');await settle();await h.click('[data-pro-paper-task]');
  assert.equal(h.el('pro-task-title').value,'复现实验并记录误差');assert.equal(h.el('pro-task-due').value,'2026-10-20T09:30');
  assert.doesNotMatch(h.el('pro-task-editor').textContent,/待保存来源/);assert.equal(h.requests.filter(r=>r.options.method==='POST').length,0);
});

test('丢失保存回执后保留原内容与同号；重复点击在途不再投递',async()=>{
  const gate=deferred(),bodies=[];
  const h=await harness((url,opts)=>{
    if(url===TASKS&&opts.method==='POST'){
      const body=JSON.parse(opts.body);bodies.push(body);
      return bodies.length===1?gate.promise:response({status:'ok',task:task(body)},201);
    }
  });
  await h.click('[data-pro-paper-task]');h.fill();const pending=h.api.saveTask();await settle();
  await h.api.saveTask();assert.equal(bodies.length,1);assert.equal(h.el('pro-task-title').disabled,true);
  gate.resolve(response({detail:'回执丢失'},503));await pending;
  assert.match(h.el('pro-task-editor').textContent,/保存未确认.*回执丢失/s);assert.equal(h.el('pro-task-title').value,'复现实验并记录误差');
  assert.equal(h.el('pro-task-title').disabled,true);
  assert.match(h.el('pro-task-save').textContent,/重试同一任务请求/);
  await h.el('pro-task-form').emit('submit');await settle();
  assert.deepEqual(bodies[1],bodies[0]);assert.equal(h.el('pro-task-title').disabled,false);
});

test('超时后重读实际创建记录确认，不额外 POST 或猜测成功',async()=>{
  let body;const h=await harness((url,opts)=>{
    if(url===TASKS&&opts.method==='POST'){body=JSON.parse(opts.body);return new Promise((_,reject)=>opts.signal.addEventListener('abort',()=>reject(Error('超时'))));}
    if(url.startsWith(TASKS+'/requests/'))return response({status:'ok',task:task(body)});
  });
  await h.click('[data-pro-paper-task]');h.fill();h.api.saveTask();await settle();
  const timer=[...h.timers.values()].find(t=>t.ms===15000);assert.ok(timer);timer.fn();await settle();
  assert.match(h.el('pro-task-editor').textContent,/保存未确认/);assert.ok(!h.toasts.some(t=>/任务已保存/.test(t.msg)));
  await h.click('[data-task-action]'); // confirm 是未确认表单里的第一个 action。
  assert.equal(h.requests.filter(r=>r.options.method==='POST').length,1);
  assert.ok(h.toasts.some(t=>/实际创建记录确认/.test(t.msg)));assert.equal(h.el('pro-task-title').disabled,false);
});

test('明确 409 拒绝后允许修改草稿，以新请求号再次保存',async()=>{
  const bodies=[];const h=await harness((url,opts)=>{
    if(url===TASKS&&opts.method==='POST'){
      const body=JSON.parse(opts.body);bodies.push(body);
      return bodies.length===1?response({detail:'该请求关联任务已删除'},409):response({status:'ok',task:task(body)},201);
    }
  });
  await h.click('[data-pro-paper-task]');h.fill();await h.api.saveTask();
  assert.equal(h.el('pro-task-title').disabled,false);h.el('pro-task-title').value='新的明确安排';await h.api.saveTask();
  assert.notEqual(bodies[0].request_id,bodies[1].request_id);assert.equal(bodies[1].title,'新的明确安排');
});

test('错误论文或请求号回执不报告成功、不清空来源草稿',async()=>{
  for(const wrong of ['paper','request']){
    const h=await harness((url,opts)=>{
      if(url===TASKS&&opts.method==='POST'){
        const saved=task(JSON.parse(opts.body));
        if(wrong==='paper')saved.source={...SRC,paper_id:'arxiv:wrong'};else saved.request_id='f'.repeat(32);
        return response({status:'ok',task:saved},201);
      }
    });
    await h.click('[data-pro-paper-task]');h.fill();await h.api.saveTask();
    assert.match(h.el('pro-task-error').textContent,/回执.*不一致/);assert.equal(h.el('pro-task-title').value,'复现实验并记录误差');
    assert.ok(!h.toasts.some(t=>/任务已保存/.test(t.msg)));
  }
});

test('返回来源可打开不在已载历史页的快照，任务表单草稿继续保留',async()=>{
  const h=await harness(url=>url.startsWith(SCANS+'/history')?response({status:'ok',items:[],next_cursor:null}):undefined,[task()]);
  await h.api.switchTab('tasks');h.fill();
  const button=h.doc.querySelectorAll('[data-task-action]').find(b=>b.dataset.taskAction==='source');await button.emit('click');await settle();
  assert.equal(h.api.activeTab,'papers');assert.equal(h.el('pro-scan-history').value,SCAN);
  assert.match(h.el('proactive-items').textContent,/历史扫描快照.*Attention/s);
  assert.ok(h.requests.some(r=>r.url===SCANS+'/'+SCAN+'/papers'));
  await h.api.switchTab('tasks');assert.equal(h.el('pro-task-title').value,'复现实验并记录误差');
});

for(const state of ['unavailable','snapshot_only'])test('来源 '+state+' 保留任务与来源信息，不冒充当前扫描',async()=>{
  const h=await harness(url=>url===TASKS+'/'+TID+'/source'?response({status:'ok',task_id:TID,source:SRC,archive_status:state,job:null,reason:'归档不可读 <img src=x>'}):undefined,[task()]);
  await h.api.switchTab('tasks');await h.api.taskSourceAction(TID);
  assert.equal(h.api.activeTab,'tasks');assert.match(h.el('pro-task-list').textContent,/Attention.*来源快照无法打开.*归档不可读/s);
  assert.equal(h.doc.querySelectorAll('img').length,0);
});

test('保存回执迟到不把任务 shell 写进论文页，论文操作恢复可用',async()=>{
  const gate=deferred();let body;
  const h=await harness((url,opts)=>{if(url===TASKS&&opts.method==='POST'){body=JSON.parse(opts.body);return gate.promise;}});
  await h.click('[data-pro-paper-task]');h.fill();const pending=h.api.saveTask();await settle();
  await h.api.switchTab('papers');await settle();gate.resolve(response({status:'ok',task:task(body)},201));await pending;
  assert.equal(h.api.activeTab,'papers');assert.equal(h.el('pro-task-list'),null);assert.match(h.el('proactive-items').textContent,/Attention/);
  assert.equal(h.doc.querySelector('[data-pro-paper-task]').disabled,false);
});

test('来源请求迟到不能把用户之后的选择重新跳回别的快照',async()=>{
  const gate=deferred();const h=await harness(url=>url===TASKS+'/'+TID+'/source'?gate.promise:undefined,[task()]);
  await h.api.switchTab('tasks');const pending=h.api.taskSourceAction(TID);await settle();
  await h.api.switchTab('papers');await settle();
  gate.resolve(response({status:'ok',task_id:TID,source:SRC,archive_status:'available',job:JOB}));await pending;
  assert.equal(h.el('pro-scan-history').value,'');assert.equal(h.api.activeTab,'papers');
});

test('来源恢复后清除上次失败提示，返回任务卡片不再报告旧故障',async()=>{
  let calls=0;
  const h=await harness(url=>{
    if(url===TASKS+'/'+TID+'/source')return response({status:'ok',task_id:TID,source:SRC,
      archive_status:++calls===1?'unavailable':'available',job:calls===1?null:JOB,reason:calls===1?'归档被修改':''});
  },[task()]);
  await h.api.switchTab('tasks');await h.api.taskSourceAction(TID);
  assert.match(h.el('pro-task-list').textContent,/来源快照无法打开.*归档被修改/s);
  await h.api.taskSourceAction(TID);assert.equal(h.api.activeTab,'papers');
  await h.api.switchTab('tasks');assert.match(h.el('pro-task-list').textContent,/已保存论文来源.*Attention/s);
  assert.doesNotMatch(h.el('pro-task-list').textContent,/来源快照无法打开|归档被修改/);
});
