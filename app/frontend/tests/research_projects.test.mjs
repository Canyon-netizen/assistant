// 运行生产项目客户端和实际主动面板，验证创建回执、真实入口及项目/运行绑定。
import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import {readFileSync} from 'node:fs';
import {Element,walk} from './helpers/workflow-dom.mjs';
import { ensureUtilInContext } from './helpers/load-util.mjs';
const source=readFileSync(process.env.RESEARCH_PROJECT_CLIENT_SOURCE||new URL('../js/research-projects.js',import.meta.url),'utf8');
const proactive=readFileSync(new URL('../js/proactive-client.js',import.meta.url),'utf8');
const index=readFileSync(new URL('../index.html',import.meta.url),'utf8');
const PID='a'.repeat(32),OTHER='b'.repeat(32),TID='c'.repeat(32);
const project=(id=PID)=>({id,title:'可复现的推理',objective:'比较固定预算下的准确率',stage:'experiment',status:'active',revision:1,tasks:[]});
const task={id:TID,title:'核对基线',task_status:'completed',status:'completed',source:null,source_status:'none'};
const run={run_id:'actual-run',name:'report_delivery',status:'partial',task_context:{id:TID,title:task.title,source:null},steps:[{id:'report',status:'ok',output_path:'/data/workflow_runs/report.md',accept:'failed'}]};
const item={task_id:TID,title_at_link:task.title,state:'available',task,run_state:'ok',latest_run:run};
const response=(data,status=200)=>({ok:status<300,status,json:async()=>structuredClone(data)});
const deferred=()=>{let resolve;const promise=new Promise(r=>resolve=r);return{promise,resolve};};
const settle=async()=>{for(let i=0;i<10;i++)await new Promise(r=>setImmediate(r));};
async function harness(initial=[],override=()=>{},full=false,sharedSummary=false,withArtifacts=false) {
  const doc=new Element('document'),container=new Element();container.id='proactive-list';doc.appendChild(container);
  const calls=[],opened=[],prepared=[],tabs=[],history=[];const data=new Map(initial.map(p=>[p.id,structuredClone(p)]));
  const window={setInterval:()=>1,clearInterval(){},Chat:{toast(){},setActivity(){}},
    WorkflowClient:{prepareTask:async t=>prepared.push(t),openRun:async id=>opened.push(id)},
    ProactiveClient:{switchTab:async key=>tabs.push(key),taskRunsAction:async id=>history.push(id)}};
  let ids=0;
  const ctx=ensureUtilInContext(vm.createContext({window,document:doc,console,AbortController,setTimeout,clearTimeout,Date,
    crypto:{randomUUID:()=>ids++?OTHER:PID},fetch:async(url,options={})=>{
      const body=options.body?JSON.parse(options.body):null;calls.push({url,method:options.method||'GET',body});
      const custom=await override(url,options.method||'GET',body,data);if(custom)return custom;
      if(url.startsWith('/api/proactive/task-reminders'))return response({status:'ok',tasks:[task]});
      if(url.endsWith('?include_archived=true'))return response({status:'ok',projects:[...data.values()]});
      if(options.method==='POST'){const p={...project(body.request_id),...body};data.set(p.id,p);return response({status:'ok',project:p},201);}
      const id=url.split('/')[3];const p=data.get(id);
      if(!p)return response({detail:'不存在'},404);
      if(options.method==='PATCH'){Object.assign(p,body,{revision:p.revision+1});return response({status:'ok',project:p});}
      return response({status:'ok',project:p});
    }}));
  doc.getElementById=id=>[doc,...walk(doc)].find(n=>n.id===id)||null;
  if(sharedSummary){
    const workflow=readFileSync(new URL('../js/workflow-client.js',import.meta.url),'utf8');
    const start=workflow.indexOf('  function runSummaryText('),end=workflow.indexOf('\n  function ',start+1);
    assert.ok(start>=0&&end>start);vm.runInContext(workflow.slice(start,end),ctx);
    window.WorkflowClient.runSummaryText=ctx.runSummaryText;
  }
  if(withArtifacts)vm.runInContext(readFileSync(new URL('../js/project-artifacts.js',import.meta.url),'utf8'),ctx);
  vm.runInContext(source,ctx);
  if(full){vm.runInContext(proactive,ctx);await window.ProactiveClient.switchTab('projects');}
  else await window.ProjectWorkbench.refresh(container);
  const el=id=>doc.getElementById('rp-'+id);
  const select=async id=>{await container.querySelectorAll('[data-rp-action]').find(n=>n.dataset.pid===id).emit('click');};
  const action=async key=>{const node=container.querySelectorAll('[data-rp-action]').find(n=>n.dataset.rpAction===key);assert.ok(node,key);await node.emit('click');};
  return {ctx,window,doc,container,calls,opened,prepared,tabs,history,data,el,select,action};
}

test('实际首页脚本与主动面板 tab 挂载项目，目标从真实 GET 读取',async()=>{
  assert.ok(index.includes('/static/js/research-projects.js'));
  assert.ok(index.indexOf('/static/js/research-projects.js')<index.indexOf('/static/js/proactive-client.js'));
  const h=await harness([project()],()=>{},true);
  assert.equal(h.window.ProactiveClient.activeTab,'projects');assert.ok(h.doc.getElementById('research-project-workbench'));
  await h.select(PID);assert.equal(h.el('objective').value,project().objective);
  assert.ok(h.calls.some(c=>c.url==='/api/research-projects/'+PID));
});

test('课题内容分页保持未保存目标与已挂载计划，切页不重新请求模型或后端',async()=>{
  const h=await harness([project()]);await h.select(PID);
  h.el('objective').value='暂未保存的研究约束';
  const before=h.calls.length;
  const tabs=h.container.querySelectorAll('[data-rp-section-link]');
  await tabs.find(n=>n.dataset.rpSectionLink==='plans').emit('click');
  assert.ok(h.el('section-overview').className.includes('hidden'));assert.ok(!h.el('section-plans').className.includes('hidden'));
  await tabs.find(n=>n.dataset.rpSectionLink==='overview').emit('click');
  assert.equal(h.el('objective').value,'暂未保存的研究约束');assert.equal(h.calls.length,before);
});

test('首页直达课题与原主动入口复用唯一挂载，并保留先前目标草稿',async()=>{
  const h=await harness([project(),project(OTHER)]);await h.select(PID);
  h.el('objective').value='保留这一轮未保存约束';
  const primary=new Element();primary.id='projects-list';h.doc.appendChild(primary);
  h.window.Chat.setActivity=name=>{h.tabs.push(name);return h.window.ProjectWorkbench.refresh(primary);};
  await h.window.ProjectWorkbench.open(OTHER);assert.equal(h.el('title').value,project(OTHER).title);
  assert.equal(h.doc.querySelectorAll('#research-project-workbench').length,1);assert.equal(h.container.children.length,0);
  await h.window.ProjectWorkbench.open(PID);assert.equal(h.el('objective').value,'保留这一轮未保存约束');
  await assert.rejects(()=>h.window.ProjectWorkbench.open('invalid'),/编号/);
});

test('任务导航明确选择任务页，再通过唯一 Chat 分发器打开',async()=>{
  const h=await harness([project()],()=>{},true);
  h.window.Chat.setActivity=name=>h.tabs.push(name);
  h.window.ProactiveClient.openTab('tasks');
  assert.equal(h.window.ProactiveClient.activeTab,'tasks');assert.deepEqual(h.tabs,['proactive']);
});

test('首次读取失败不冒充没有项目，也不提供空目标编辑',async()=>{
  const h=await harness([],url=>url.startsWith('/api/research-projects')?response({detail:'库不可用'},503):null);
  assert.match(h.container.textContent,/读取失败/);assert.match(h.container.textContent,/尚未确认/);
  assert.equal(h.container.textContent.includes('尚未创建科研项目'),false);
});

test('未确认创建保留草稿和同一请求号，重试不换原始提交内容',async()=>{
  let failures=1;
  const h=await harness([], (url,method)=>{if(method==='POST'&&failures-- >0)throw Error('响应中断');});
  h.el('title').value='跨语言复现';h.el('objective').value='保存我的目标';
  await h.el('form').emit('submit');
  assert.equal(h.el('title').value,'跨语言复现');assert.equal(h.el('objective').value,'保存我的目标');
  assert.equal(h.el('save').disabled,false);assert.equal(h.el('title').disabled,true);
  assert.ok(h.el('message').textContent.includes('未确认'));
  await h.el('form').emit('submit');
  const posts=h.calls.filter(c=>c.method==='POST');assert.equal(posts.length,2);assert.deepEqual(posts[0].body,posts[1].body);
  assert.equal(h.data.size,1);assert.equal(h.el('objective').value,'保存我的目标');
});

test('查询固定创建回执恢复保存结果，明确拒绝后允许修正输入',async()=>{
  let reject=true;
  const h=await harness([], (url,method,body,data)=>{
    if(method==='POST'&&reject){reject=false;return response({detail:'输入不合格'},422);}
    if(method==='POST'){data.set(body.request_id,{...project(body.request_id),...body});throw Error('响应丢失');}
  });
  h.el('title').value='待保存';h.el('objective').value='研究目标';await h.el('form').emit('submit');
  assert.equal(h.el('title').disabled,false);
  await h.el('form').emit('submit');assert.ok(h.el('confirm'));
  await h.el('confirm').emit('click');assert.equal(h.el('confirm'),null);assert.equal(h.el('title').value,'待保存');
});

test('旧版本保存失败保留编辑内容，取消修改载入最新版本',async()=>{
  const h=await harness([project()], (url,method)=>method==='PATCH'?response({detail:'版本已变化'},409):null);
  await h.select(PID);h.el('objective').value='未保存的具体目标';await h.el('form').emit('submit');
  assert.equal(h.el('objective').value,'未保存的具体目标');assert.ok(h.el('message').textContent.includes('版本已变化'));
  h.data.get(PID).objective='其他窗口已保存的目标';h.data.get(PID).revision=2;
  await h.el('refresh').emit('click');assert.equal(h.el('objective').value,'未保存的具体目标');
  await h.el('cancel').emit('click');assert.equal(h.el('objective').value,'其他窗口已保存的目标');
});

test('保存回执属于另一项目时，不清空本次草稿或宣布保存',async()=>{
  const h=await harness([project()],(url,method)=>method==='PATCH'?response({status:'ok',project:project(OTHER)}):null);
  await h.select(PID);h.el('objective').value='只属于当前项目的草稿';await h.el('form').emit('submit');
  assert.equal(h.el('objective').value,'只属于当前项目的草稿');assert.match(h.el('message').textContent,/未确认/);
  assert.equal(h.data.get(PID).objective,project().objective);
});

test('实际任务、最新部分运行、配置和全部历史沿原 ID 打开',async()=>{
  const p=project();p.tasks=[item];const h=await harness([p]);await h.select(PID);
  assert.match(h.container.textContent,/用户标记完成/);assert.match(h.container.textContent,/部分完成/);
  await h.action('prepare');await h.action('run');await h.action('runs');
  assert.equal(h.prepared[0].id,TID);assert.deepEqual(h.opened,['actual-run']);assert.deepEqual(h.tabs,['tasks']);assert.deepEqual(h.history,[TID]);
  h.data.get(PID).tasks[0].latest_run.task_context.id=OTHER;await h.el('refresh').emit('click');
  assert.match(h.container.textContent,/回执与任务不一致/);
  assert.equal(h.container.querySelectorAll('[data-rp-action]').some(n=>n.dataset.rpAction==='run'),false);
});

test('关联和移出按当前版本写入，不删除任务，已知关联修改不制造编辑冲突',async()=>{
  const h=await harness([project()],(url,method,body,data)=>{
    if(url.endsWith('/tasks')){const p=data.get(PID);p.revision++;p.tasks=method==='PUT'?[structuredClone(item)]:[];return response({status:'ok',project:p});}
  });
  await h.select(PID);h.el('objective').value='我尚未提交的目标';h.el('task').value=TID;await h.el('link').emit('click');
  assert.equal(h.el('objective').value,'我尚未提交的目标');await h.el('form').emit('submit');
  assert.equal(h.calls.find(c=>c.method==='PATCH').body.revision,2);
  await h.action('unlink');assert.ok(h.calls.some(c=>c.method==='DELETE'&&c.url.endsWith('/tasks')));
  assert.equal(h.data.get(PID).tasks.length,0);
});

test('迟到的项目详情不替换当前项目，损坏响应不开放动作',async()=>{
  const slow=deferred();let wait=true;
  const first={...project(),tasks:[{...item,title_at_link:'先前课题的任务',task:{...task,title:'先前课题的任务'}}]};
  const h=await harness([first,{...project(OTHER),title:'另一个课题',objective:'另一个目标'}],async(url,method)=>{
    if(url==='/api/research-projects/'+PID&&wait){wait=false;await slow.promise;}
  });
  const old=h.select(PID);await settle();await h.select(OTHER);slow.resolve();await old;
  assert.ok(h.el('objective'));assert.equal(h.el('objective').value,'另一个目标');
  await h.el('cancel').emit('click');
  assert.equal(h.el('objective').value,'另一个目标');assert.equal(h.container.textContent.includes('先前课题的任务'),false);
});

test('用户文字转义，缺失与不可用分别显示，归档保留关联且恢复不代表完成',async()=>{
  const p=project();p.title='<img onerror=bad()>课题';p.objective='<script>bad()</script>';
  p.tasks=[{task_id:TID,title_at_link:'旧标题',state:'missing',run_state:'not_checked',reason:'已不存在'},
    {task_id:OTHER,title_at_link:'暂不可读',state:'unavailable',run_state:'not_checked',reason:'读取失败'}];
  const h=await harness([p]);await h.select(PID);
  assert.equal(h.el('objective').value,'<script>bad()</script>');
  assert.equal(walk(h.doc).some(n=>['img','script'].includes(n.tag)),false);
  assert.match(h.container.textContent,/原任务已不存在/);assert.match(h.container.textContent,/任务读取不可用/);
  await h.el('archive').emit('click');assert.equal(h.data.get(PID).status,'archived');assert.equal(h.data.get(PID).tasks.length,2);
  assert.equal(h.el('link').disabled,true);await h.el('archive').emit('click');assert.equal(h.data.get(PID).status,'active');
  assert.equal(h.data.get(PID).stage,'experiment');
});

test('先前项目的任务读取迟到失败，不抹去当前课题的任务选项',async()=>{
  const slow=deferred();let wait=false;
  const h=await harness([project(),project(OTHER)],async(url)=>{
    if(url.startsWith('/api/proactive/task-reminders')&&wait){wait=false;await slow.promise;return response({detail:'先前请求失败'},503);}
  });
  wait=true;const old=h.select(PID);await settle();await h.select(OTHER);
  slow.resolve();await old;await h.el('cancel').emit('click');
  assert.match(h.el('task').textContent,/核对基线/);
  assert.equal(h.el('message').textContent.includes('先前请求失败'),false);
});

test('项目卡片复用真实工作流汇总，执行完成仍展示未声明或未通过验收',async()=>{
  const p=project();p.tasks=[{...item,latest_run:{...run,status:'ok',steps:[{id:'report',status:'ok',accept:'not_declared',output_path:'/data/report.md'}]}}];
  const h=await harness([p],()=>{},false,true);await h.select(PID);
  assert.match(h.container.textContent,/未声明验收/);
  h.data.get(PID).tasks[0].latest_run.steps[0].accept='failed';
  await h.el('refresh').emit('click');assert.match(h.container.textContent,/未通过验收/);
});

test('课题成果独立页接线真实目录模块，切页仍保留目标草稿',async()=>{
  const h=await harness([project()],async url=>url.startsWith('/api/research-artifacts')?response({status:'ok',project:{id:PID,revision:1},scope:'registered_terminal_artifacts_current_files',notice:'当前文件可用性',items:[],next_cursor:null}):null,false,false,true);
  await h.select(PID);await settle();h.el('objective').value='尚未保存的研究目标';
  const tab=h.container.querySelectorAll('[data-rp-section-link]').find(n=>n.dataset.rpSectionLink==='artifacts');assert.ok(tab);await tab.emit('click');
  assert.match(h.container.querySelector('#rp-artifacts').textContent,/尚无已登记/);assert.equal(h.el('objective').value,'尚未保存的研究目标');
  assert.ok(h.calls.some(c=>c.url.includes('/api/research-artifacts?project_id='+PID)));assert.equal(h.calls.filter(c=>c.method!=='GET').length,0);
});
