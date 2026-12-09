// 真首页聚合与共用组件；只替代网络和浏览器，不复刻渲染逻辑。
import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import {readFileSync} from 'node:fs';
import {Element,walk} from './helpers/workflow-dom.mjs';
import { ensureUtilInContext } from './helpers/load-util.mjs';
const scripts=['paper-card','paper-feedback','project-artifacts','project-chat','research-shell'].map(name=>readFileSync(new URL('../js/'+name+'.js',import.meta.url),'utf8'));
const PID='a'.repeat(32);
const project={id:PID,title:'课题甲',objective:'研究目标',stage:'literature',status:'active'};
const paper={id:'arxiv:1706.03762v1',title:'真实必读',url:'https://arxiv.org/abs/1706.03762v1',score:0.987654,published:'2026-11-20',reading_depth:'body',why:'与课题相关'};
const blog={url:'https://example.test/posts/world-model?a=1&b=2',source_name:'Hazy Research <Stanford>',title:'World Models <img src=x>',
  published:'2026-11-25',summary:'研究'.repeat(100),in_library:false,paper_id:null,matched_project_id:PID,match_reason:'命中课题「课题甲」· world model'};
const section=items=>({status:'ok',reason:'',items});
const payload=()=>({must_read:{...section([paper]),data_date:'2026-11-21',reason:'未按反馈过滤'},waiting:section([{title:'确认方案',from:'路由器',ask:'决定继续吗',since:'2026-11-19T12:34:56Z'}]),in_progress:section([{title:'正在检索',where:'研究流程',state:'运行中',executor:'不应显示',cost:'不应显示'}])});
const blogIngestUrl='/api/proactive/blog-ingest';
const homeAction=(node,action)=>node.querySelectorAll('[data-home-action]').find(n=>n.dataset.homeAction===action);
const response=(data,status=200)=>({ok:status<400,status,json:async()=>structuredClone(data)});
const settle=()=>new Promise(r=>setImmediate(r));
function harness(handler=()=>null) {
  const doc=new Element('document');doc.innerHTML='<body><div id="research-home"></div><span id="shell-page-title"></span></body>';
  doc.createElement=tag=>new Element(tag);
  doc.body=doc.querySelector('body');doc.getElementById=id=>walk(doc).find(n=>n.id===id)||null;
  const calls=[],mounts=[],actions=[],toasts=[],timers=new Map();
  const window={addEventListener(){},Chat:{setActivity:name=>{actions.push(['view',name]);if(name==='home')return window.ResearchShell.refresh();},toast:text=>toasts.push(text)},
    ProjectWorkbench:{open:id=>actions.push(['project',id])},Papers:{openPaper:async id=>{actions.push(['paper',id]);return {id};}},ProactiveClient:{openTab:tab=>actions.push(['tab',tab])}};
  const fetch=async(url,options={})=>{
    calls.push({url,options});const custom=await handler(url,options);if(custom)return custom;
    if(url==='/api/home/today')return response(payload());
    if(url==='/api/research-projects')return response({status:'ok',projects:[project]});
    if(url.startsWith('/api/paper-feedback?'))return response({status:'ok',feedback:{[decodeURIComponent(url.split('ids=')[1])]:{}}});
    if(url.includes('task-reminders'))return response({status:'ok',tasks:[]});
    if(url.includes('workflows/runs'))return response({status:'ok',runs:[]});
    if(url.includes('research-artifacts'))return response({status:'ok',items:[],next_cursor:null,project:null,scope:'registered_terminal_artifacts_current_files',notice:''});
    return response({detail:'本测试不提供能力观测'},503);
  };
  const ctx=ensureUtilInContext(vm.createContext({window,document:doc,fetch,AbortController,URL,console,setTimeout:(fn,ms)=>{const id={};timers.set(id,{fn,ms});return id;},clearTimeout:id=>timers.delete(id)}));
  scripts.forEach(src=>vm.runInContext(src,ctx));
  window.ProjectChat.start=(subject,material,prompt)=>actions.push(['copilot-chat',subject.id,material,prompt]);
  const mount=window.PaperFeedback.mount;
  window.PaperFeedback.mount=(node,options)=>{mounts.push({node,options});return mount(node,options);};
  const host=doc.getElementById('research-home');
  return {doc,host,window,calls,mounts,actions,toasts,timers,
    async start(){await doc.emit('DOMContentLoaded');await window.Chat.setActivity('home');await settle();},
    async click(action){const node=host.querySelectorAll('[data-home-action]').find(n=>n.dataset.homeAction===action);assert.ok(node,action);await node.emit('click');await settle();},
    column(key){return host.querySelectorAll('[data-today-section]').find(n=>n.dataset.todaySection===key);}};
}

const task={id:'d'.repeat(32),title:'已有任务 <img src=x>',task_status:'pending',due_time_local:'18:00',due_at:1999999999};
const rec={id:'rec_1',title:'推荐事项',reason:'理由 <img src=x>',status:'pending'};
const initial=()=>({status:'ok',items:[task],recommendations:[rec,{...rec,id:'rec_2'}],settings:{default_due_time:'18:00',ask_feishu_calendar:true},latest_briefing:{date:'2026-12-04',markdown:'# 简报 <img src=x>'}});
function setup(writer,section=initial()) {
  return harness((url,options)=>url==='/api/home/today'?response({...payload(),...(section?{daily_todos:section}:{})}):options.method && options.method!=='GET'?writer(url,options):null);
}
const form=(h,type)=>h.host.querySelectorAll('[data-todo-form]').find(n=>n.dataset.todoForm===type);
const input=(f,name)=>f.querySelectorAll('input,select').find(n=>n.name===name);
const snapshot=(items=[],recs=[],extra={})=>({date:'2026-12-04',today_todos:items,pending_recommendations:recs,settings:initial().settings,latest_briefing:initial().latest_briefing,...extra});
const writes=h=>h.calls.filter(c=>c.options.method && c.options.method!=='GET');
test('可选待办先于待决定和进行中，动态文本安全转义，refresh 保持七次 GET',async()=>{
  const h=setup();await h.start();assert.equal(h.calls.filter(c=>!c.url.startsWith('/api/paper-feedback')).length,7);
  const cols=h.doc.getElementById('shell-today-sections').querySelectorAll('[data-today-section]');
  assert.equal(cols[0].dataset.todaySection,'daily_todos');
  assert.match(cols[0].textContent,/已有任务 <img src=x>.*推荐事项/s);assert.equal(h.host.querySelector('img'),null);
  const old=setup(null,null);await old.start();assert.equal(old.calls.filter(c=>!c.url.startsWith('/api/paper-feedback')).length,7);
  assert.deepEqual(old.doc.getElementById('shell-today-sections').querySelectorAll('[data-today-section]').map(n=>n.dataset.todaySection),['waiting','in_progress']);
});
test('手动添加传递标题与时间，即时更新任务与下方卡片，不重挂反馈',async()=>{
  const h=setup((url,o)=>{assert.equal(url,'/api/daily-todos');assert.deepEqual(JSON.parse(o.body),{title:'新增任务',due_time:'17:00'});return response({status:'ok',state:snapshot([{...task,title:'新增任务'}])});});
  await h.start();const mounts=h.mounts.length,f=form(h,'add');input(f,'title').value='新增任务';input(f,'due_time').value='17:00';await f.emit('submit');
  assert.match(h.column('daily_todos').textContent,/新增任务/);assert.match(h.doc.getElementById('shell-home-saved').textContent,/新增任务/);assert.equal(h.mounts.length,mounts);assert.equal(writes(h)[0].options.method,'POST');
});
test('采纳与忽略使用推荐接口并刷新',async()=>{
  const h=setup((url)=>response({status:'ok',state:url.endsWith('/accept')?snapshot([{...task,title:'推荐事项'}],[{...rec,id:'rec_2',title:'另一条建议'}]):snapshot([{...task,title:'推荐事项'}])}));await h.start();
  await h.click('todo-accept-rec');assert.equal(writes(h)[0].url,'/api/daily-todos/recommendations/rec_1/accept');assert.equal(h.column('daily_todos').querySelectorAll('.shell-todo-item').length,1);
  await h.click('todo-dismiss-rec');assert.equal(writes(h)[1].url,'/api/daily-todos/recommendations/rec_2/dismiss');assert.equal(h.column('daily_todos').querySelectorAll('.shell-todo-rec-item').length,0);
});
test('完成、重开和删除同步真实任务',async()=>{
  const h=setup((url,o)=>response({status:'ok',...(o.method==='PATCH'?{task:{...task,task_status:JSON.parse(o.body).status}}:{deleted:true})}));await h.start();
  await h.click('todo-toggle');assert.equal(writes(h)[0].options.method,'PATCH');assert.equal(JSON.parse(writes(h)[0].options.body).status,'completed');assert.ok(h.host.querySelector('.is-done'));
  await h.click('todo-toggle');assert.equal(JSON.parse(writes(h)[1].options.body).status,'pending');
  await h.click('todo-delete');assert.equal(writes(h)[2].options.method,'DELETE');assert.equal(writes(h)[2].url,'/api/proactive/task-reminders/'+task.id);assert.equal(h.host.querySelectorAll('.shell-todo-item').length,0);
});
test('展开设置并保存全部用户偏好',async()=>{
  const h=setup((url,o)=>response({status:'ok',settings:JSON.parse(o.body)}));await h.start();await h.click('todo-toggle-settings');assert.equal(h.host.querySelector('.shell-todo-settings').hidden,false);
  const f=form(h,'settings');input(f,'default_due_time').value='16:30';input(f,'default_remind_before_minutes').value='30';input(f,'max_recommended_tasks').value='5';input(f,'custom_focus').value='<img src=x>';input(f,'ask_feishu_calendar').checked=false;
  await f.emit('submit');assert.equal(writes(h)[0].url,'/api/daily-todos/settings');assert.equal(writes(h)[0].options.method,'PATCH');assert.deepEqual(JSON.parse(writes(h)[0].options.body),{default_due_time:'16:30',default_remind_before_minutes:30,max_recommended_tasks:5,custom_focus:'<img src=x>',ask_feishu_calendar:false});assert.equal(h.host.querySelector('img'),null);
});
test('生成更新固定格式简报与推荐，不推送 IM',async()=>{
  const h=setup(()=>response({status:'ok',state:snapshot([], [{...rec,title:'新推荐'}],{latest_briefing:{date:'2026-12-05',markdown:'新简报 <img src=x>'}})}));await h.start();await h.click('todo-generate-briefing');
  assert.equal(writes(h)[0].url,'/api/daily-todos/briefing/generate');assert.deepEqual(JSON.parse(writes(h)[0].options.body),{push_im:false});assert.match(h.column('daily_todos').textContent,/新推荐.*新简报 <img src=x>/s);assert.equal(h.host.querySelector('img'),null);
});
test('503 写失败保留列表，纯文本错误且不伪造成功',async()=>{
  const h=setup(()=>response({detail:'失败 <img src=x>'},503));await h.start();await h.click('todo-delete');assert.equal(h.host.querySelectorAll('.shell-todo-item').length,1);assert.match(h.host.querySelector('.shell-todo-status').textContent,/失败 <img src=x>/);assert.doesNotMatch(h.host.querySelector('.shell-todo-status').textContent,/操作成功/);assert.equal(h.host.querySelector('img'),null);
});
test('独立降级与缺省字段容错',async()=>{
  const h=setup(null,{status:'unavailable',items:[],reason:'离线 <img src=x>'});await h.start();assert.match(h.column('daily_todos').textContent,/离线.*重试/s);assert.equal(h.host.querySelector('img'),null);
  const empty=setup(null,{status:'ok',items:[]});await empty.start();assert.match(empty.column('daily_todos').textContent,/今天还没有待办事项/);
});
test('请求进行中重复提交只写一次',async()=>{
  let finish;
  const pending=new Promise(resolve=>{finish=resolve;});
  const h=setup(()=>pending);await h.start();
  const f=form(h,'add');input(f,'title').value='只加一次';
  const first=f.emit('submit');await settle();await f.emit('submit');
  assert.equal(writes(h).length,1);
  finish(response({status:'ok',state:snapshot([{...task,title:'只加一次'}])}));await first;
  assert.match(h.column('daily_todos').textContent,/只加一次/);
});

test('完成进度、勾选语义与具体回执同步更新',async()=>{
  const h=setup((url,o)=>response({status:'ok',task:{...task,task_status:JSON.parse(o.body).status}}));await h.start();
  assert.equal(h.host.querySelector('.shell-todo-progress').textContent,'已完成 0/1');
  assert.equal(homeAction(h.host,'todo-toggle')['aria-pressed'],'false');
  await h.click('todo-toggle');
  assert.equal(h.host.querySelector('.shell-todo-progress').textContent,'已完成 1/1');
  assert.ok(h.host.querySelector('.is-all-done'));
  assert.equal(homeAction(h.host,'todo-toggle')['aria-pressed'],'true');
  assert.ok(homeAction(h.host,'todo-toggle').querySelector('svg'));
  assert.equal(h.host.querySelector('.shell-todo-status').textContent,'已标记为完成');
});
test('跨日时间优先展示后端文字，旧字段回退月日，逾期替换跨日标签',async()=>{
  for(const due_display_local of ['12/21 09:22',undefined]){
    const h=setup(null,{...initial(),items:[{...task,is_today:false,due_display_local}]});await h.start();
    const row=h.host.querySelector('.shell-todo-item');
    assert.match(row.querySelector('.shell-todo-time').textContent,due_display_local?/12\/21 09:22/:/\d+\/\d+.*\d{2}:\d{2}/);
    assert.equal(row.querySelector('.shell-todo-tag').textContent,'跨日进行中');
  }
  const h=setup(null,{...initial(),items:[{...task,is_today:false,status:'overdue'}]});await h.start();
  assert.ok(h.host.querySelector('.shell-todo-overdue'));assert.equal(h.host.querySelector('.shell-todo-tag'),null);
});
test('建议按去空白小写过滤未完成同名事项，完成事项允许再推荐',async()=>{
  const h=setup(null,{...initial(),items:[{...task,title:'Read Paper'},{...task,id:'done',title:'完成事项',task_status:'completed'}],
    recommendations:[{...rec,title:' rEAd  PaPer '},{...rec,id:'other',title:'完成事项'}]});await h.start();
  const rows=h.host.querySelectorAll('.shell-todo-rec-item');assert.equal(rows.length,1);assert.match(rows[0].textContent,/完成事项/);
});
test('生成简报呈现后端回执与来源，fallback 原因安全展示',async()=>{
  for(const mode of ['fallback','llm']){
    const summary=mode==='fallback'?'本地汇总：模型离线':'模型总结已更新';
    const h=setup(()=>response({status:'ok',summary,state:snapshot([],[],{latest_briefing:{date:'2026-12-04',markdown:'汇总正文',mode,fallback_reason:'离线 <img src=x>'}})}));await h.start();
    await h.click('todo-generate-briefing');
    assert.equal(h.host.querySelector('.shell-todo-status').textContent,summary);
    assert.equal(h.host.querySelector('.shell-todo-mode').textContent,mode==='fallback'?'本地汇总':'AI 总结');
    assert.doesNotMatch(h.column('daily_todos').textContent,/操作成功|固定格式简报/);
    if(mode==='fallback')assert.match(h.host.querySelector('.shell-todo-fallback').textContent,/离线 <img src=x>/);
    assert.equal(h.host.querySelector('img'),null);
  }
});
test('生成等待时显示生成中，失败后恢复按钮',async()=>{
  let finish;
  const pending=new Promise(resolve=>{finish=resolve;});
  const h=setup(()=>pending);await h.start();
  const first=h.click('todo-generate-briefing');await settle();
  const button=homeAction(h.host,'todo-generate-briefing');
  assert.equal(button.textContent,'生成中…');assert.equal(button.disabled,true);
  finish(response({detail:'模型暂不可用'},503));await first;
  assert.equal(button.textContent,'✨ 生成简报');assert.equal(button.disabled,false);
  assert.match(h.host.querySelector('.shell-todo-status').textContent,/模型暂不可用/);
});
test('重复采纳给出已有待办回执，不伪称新增',async()=>{
  const h=setup(()=>response({status:'ok',accept_status:'already_in_todos',state:snapshot([task])}));await h.start();
  await h.click('todo-accept-rec');
  assert.equal(h.host.querySelector('.shell-todo-status').textContent,'该事项已在今日待办中');
});
test('简报由接力模型生成时展示接力徽章与来源说明',async()=>{
  const h=setup(()=>response({status:'ok'}),{
    ...initial(),
    latest_briefing:{
      date:'2026-12-04',mode:'llm',markdown:'简报正文',
      relayed:true,provider:'codex_cli',provider_label:'Codex CLI',
      primary_provider:'minimax_code',primary_provider_label:'MiniMax Code',model:'gpt-6.2-sol',
    },
  });
  await h.start();
  assert.equal(h.host.querySelector('.shell-todo-mode').textContent,'AI 总结 · Codex CLI 接力');
  const note=h.host.querySelector('.shell-todo-relay-note');
  assert.ok(note);
  assert.match(note.textContent,/MiniMax Code.*Codex CLI.*gpt-6\.2-sol/);
});
