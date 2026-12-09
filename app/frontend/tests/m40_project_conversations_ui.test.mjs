// 运行生产项目客户端和实际主动面板，验证创建回执、真实入口及项目/运行绑定。
import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import {readFileSync} from 'node:fs';
import {Element,walk} from './helpers/workflow-dom.mjs';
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
async function workbenchHarness(initial=[],override=()=>{},full=false,sharedSummary=false,withArtifacts=false) {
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


import {harness as treeHarness} from './project_tree_navigation.test.mjs';
import {harness as overviewHarness} from './m40_three_pane_workspace_ui.test.mjs';
import { ensureUtilInContext } from './helpers/load-util.mjs';
const A='a'.repeat(32), Z='c'.repeat(32);
test('项目树对话转义、时间、打开与项目新建入口',async()=>{
 const h=treeHarness();await h.ready();
 h.api.setSessions([{id:'s1',project_id:h.api.getActiveId(),title:'<script>坏</script>',updated_at:Date.now()/1000}], 's1');
 const row=h.tree.querySelector('.shell-project-conv');assert.ok(row);assert.equal(row.querySelector('script'),null);assert.equal(row.querySelector('time').textContent,'刚刚');
 const calls=[];h.context.setActivity=v=>calls.push(v);h.context.Chat.loadSession=id=>calls.push(id);
 await row.querySelectorAll('[data-pc-action]').find(x=>x.dataset.pcAction==='open-session').emit('click');assert.deepEqual(calls,['chat','s1']);
 h.context.ProjectChat={start:p=>calls.push(p.id)};
 await h.action('new-chat').emit('click');assert.equal(calls.at(-1),'chat');
});
test('项目对话不重复出现在独立对话区，归档对话移出侧栏，无独立对话时不渲染空占位文案',async()=>{
 const h=overviewHarness({activeProjects:[{id:A,title:'项目A'}],sessionRows:[{id:'bound',project_id:A,title:'项目内'},{id:'free',title:'独立'},{id:'arch1',project_id:A,title:'旧记录',archived:true}]});await settle();
 const text=h.el('sidebar-conversations-list').textContent;
 assert.ok(!text.includes('项目内'),'活跃项目对话不应重复出现在下方独立对话区');
 assert.ok(!text.includes('旧记录'),'已归档对话不应再占用左侧栏');
 assert.ok(!text.includes('已归档对话'),'左侧栏不应出现已归档折叠块');
 assert.match(text,/独立/);
 await h.api.archiveSession('bound',true);
 const archReq=h.requests.find(r=>r.url==='/api/chat/sessions/bound/archive');
 assert.ok(archReq && archReq.method==='PATCH' && JSON.parse(archReq.body).archived===true);

 const hEmpty=overviewHarness({activeProjects:[{id:A,title:'项目A'}],sessionRows:[{id:'bound',project_id:A,title:'项目内'}]});await settle();
 const emptyText=hEmpty.el('sidebar-conversations-list').textContent;
 assert.ok(!emptyText.includes('暂无独立对话'),'无独立对话时不应出现空占位噪音');
 assert.ok(!emptyText.includes('查看全部历史'),'侧栏不应常驻查看全部历史按钮');
});
test('归档删除取消不请求、确认带版本 DELETE，恢复使用 PATCH',async()=>{
 const h=treeHarness({projects:[{id:Z,title:'归档项目',stage:'writing',status:'archived'}]});await h.ready();const p=h.api.getArchivedProjects()[0];h.response.projects=h.response.projects.map(x=>({...x,revision:3}));await h.api.refresh();
 h.context.confirm=()=>false;let n=h.requests.length;await h.api.deleteArchivedProject(p.id);assert.equal(h.requests.length,n);
 h.context.confirm=()=>true;await h.api.deleteArchivedProject(p.id);assert.ok(h.requests.some(r=>r.method==='DELETE'&&r.url.endsWith(p.id+'?revision=3')));
 await h.api.restoreArchivedProject(p.id);assert.ok(h.requests.some(r=>r.method==='PATCH'&&JSON.parse(r.body).status==='active'));
});
test('手动归类与移出提交 PATCH',async()=>{
 const h=overviewHarness();await settle();await h.api.assignSessionToProject('s/1',A);await h.api.assignSessionToProject('s/1','');
 const writes=h.requests.filter(x=>x.method);assert.equal(writes.length,2);assert.equal(writes[0].url,'/api/chat/sessions/s%2F1/project');assert.equal(writes[0].method,'PATCH');assert.equal(JSON.parse(writes[1].body).project_id,'');
 assert.doesNotThrow(()=>h.api.openAssignPicker('s1'));
});
for(const [count,confirm,expected] of [[2,true,2],[2,false,1],[0,true,1]])test(`自动归类预览确认 count=${count} confirm=${confirm}`,async()=>{
 const h=overviewHarness({confirm,writeResult:{classified_count:count,assignments:[{session_title:'讨论',project_title:'项目'}]}});await settle();await h.api.autoClassifyConversations();
 const writes=h.requests.filter(x=>x.method);assert.equal(writes.length,expected);assert.equal(JSON.parse(writes[0].body).dry_run,true);if(expected===2)assert.equal(JSON.parse(writes[1].body).dry_run,false);
});
test('工作台仅归档项目显示永久删除，删除后清空选择并刷新',async()=>{
 const h=await workbenchHarness([{...project(),status:'archived'},project(OTHER)],(url,method,body,data)=>{
  if(method==='DELETE'){data.delete(PID);return response({status:'ok',deleted:true});}
 });h.window.confirm=()=>true;await h.select(OTHER);assert.equal(h.el('delete'),null);await h.select(PID);assert.ok(h.el('delete'));await h.el('delete').emit('click');
 assert.ok(h.calls.some(c=>c.method==='DELETE'&&c.url==='/api/research-projects/'+PID+'?revision=1'));assert.equal(h.data.has(PID),false);assert.match(h.container.textContent,/已永久删除/);
});
