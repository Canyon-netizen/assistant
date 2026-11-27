// 真首页聚合与共用组件；只替代网络和浏览器，不复刻渲染逻辑。
import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import {readFileSync} from 'node:fs';
import {Element,walk} from './helpers/workflow-dom.mjs';
const scripts=['paper-card','paper-feedback','project-artifacts','research-shell'].map(name=>readFileSync(new URL('../js/'+name+'.js',import.meta.url),'utf8'));
const PID='a'.repeat(32);
const project={id:PID,title:'课题甲',objective:'研究目标',stage:'literature',status:'active'};
const paper={id:'arxiv:1706.03762v1',title:'真实必读',url:'https://arxiv.org/abs/1706.03762v1',score:0.987654,published:'2026-11-20',reading_depth:'body',why:'与课题相关'};
const section=items=>({status:'ok',reason:'',items});
const payload=()=>({must_read:{...section([paper]),data_date:'2026-11-21',reason:'未按反馈过滤'},waiting:section([{title:'确认方案',from:'路由器',ask:'决定继续吗',since:'2026-11-19T12:34:56Z'}]),in_progress:section([{title:'正在检索',where:'研究流程',state:'运行中',executor:'不应显示',cost:'不应显示'}])});
const response=(data,status=200)=>({ok:status<400,status,json:async()=>structuredClone(data)});
const settle=()=>new Promise(r=>setImmediate(r));
function harness(handler=()=>null) {
  const doc=new Element('document');doc.innerHTML='<body><div id="research-home"></div><span id="shell-page-title"></span></body>';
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
  const ctx=vm.createContext({window,document:doc,fetch,AbortController,console,setTimeout:(fn,ms)=>{const id={};timers.set(id,{fn,ms});return id;},clearTimeout:id=>timers.delete(id)});
  scripts.forEach(src=>vm.runInContext(src,ctx));
  const mount=window.PaperFeedback.mount;
  window.PaperFeedback.mount=(node,options)=>{mounts.push({node,options});return mount(node,options);};
  const host=doc.getElementById('research-home');
  return {doc,host,window,calls,mounts,actions,toasts,timers,
    async start(){await doc.emit('DOMContentLoaded');await settle();},
    async click(action){const node=host.querySelectorAll('[data-home-action]').find(n=>n.dataset.homeAction===action);assert.ok(node,action);await node.emit('click');await settle();},
    column(key){return host.querySelectorAll('[data-today-section]').find(n=>n.dataset.todaySection===key);}};
}
test('三栏置顶，最多五篇真卡片与反馈；数据日期不冒充今天，原首页内容保留',async()=>{
  const data=payload();data.must_read.items=Array.from({length:7},(_,i)=>({...paper,id:paper.id+i}));
  const h=harness(url=>url==='/api/home/today'?response(data):null);await h.start();
  assert.deepEqual(h.host.querySelectorAll('[data-today-section]').map(n=>n.dataset.todaySection),['must_read','waiting','in_progress']);
  assert.equal(h.host.querySelectorAll('.pc-card').length,5);
  assert.equal(h.host.querySelectorAll('.pc-compact').length,5);
  const picks=h.column('must_read');assert.match(picks.textContent,/数据日期 2026-11-21/);assert.match(picks.textContent,/未按反馈过滤/);assert.match(picks.textContent,/依据：与课题相关/);
  assert.equal(picks.querySelector('a').href,paper.url);
  assert.doesNotMatch(picks.textContent,/score|0\.987654|今天共推荐/);
  assert.match(h.column('waiting').textContent,/在等你决定 1.*来自：路由器.*要你做什么：决定继续吗.*从 2026-11-19 起/s);
  assert.match(h.column('in_progress').textContent,/进行中 1.*在哪：研究流程.*状态：运行中/s);
  assert.doesNotMatch(h.host.textContent,/执行者|花费|不应显示/);
  for(const text of ['整理文献','形成方案','运行与复核','继续课题','待推进任务','最近研究产物','最近执行记录'])assert.match(h.host.textContent,new RegExp(text));
  assert.ok(h.host.textContent.indexOf('进行中')<h.host.textContent.indexOf('运行与复核'));
  const hosts=h.host.querySelectorAll('.pf-host');assert.ok(hosts.every(node=>h.mounts.some(m=>m.node===node)));
  assert.ok(hosts.every(node=>JSON.stringify(h.mounts.findLast(m=>m.node===node).options.projects)===JSON.stringify([{id:PID,title:'课题甲'}])));
  assert.ok(h.calls.every(c=>!c.options.method || c.options.method==='GET'));
});
for(const key of ['must_read','waiting','in_progress'])for(const status of ['unavailable','not_configured'])test(key+' '+status+' 不影响另两栏',async()=>{
  const data=payload();data[key]={status,reason:'来源未就绪 <img src=x>',items:[]};
  const h=harness(url=>url==='/api/home/today'?response(data):null);await h.start();
  const column=h.column(key);
  assert.match(column.textContent,key==='waiting'&&status==='not_configured'?/还没有配置路由器，这里暂时只显示任务提醒/:/来源未就绪/);
  if(status==='unavailable')assert.match(column.textContent,/没读到：.*重试/s);
  for(const [other,title] of [['must_read','真实必读'],['waiting','确认方案'],['in_progress','正在检索']])if(other!==key)assert.match(h.column(other).textContent,new RegExp(title));
  assert.equal(h.host.querySelector('img'),null);
});
test('未配置路由器仍展示任务提醒；空日期不显示，空必读使用真实空态',async()=>{
  const data=payload();data.waiting.status='not_configured';data.waiting.items[0].since=null;data.must_read=section([]);
  const h=harness(url=>url==='/api/home/today'?response(data):null);await h.start();
  assert.match(h.column('waiting').textContent,/暂时只显示任务提醒.*确认方案/s);assert.doesNotMatch(h.column('waiting').textContent,/从 .* 起/);
  assert.match(h.column('must_read').textContent,/今天没有要先看的论文/);assert.doesNotMatch(h.column('must_read').textContent,/数据日期/);
});
test('单栏结构损坏只降级这一栏，原因与标题等动态文本均转义',async()=>{
  const data=payload();data.waiting.items=null;data.must_read.items[0]={...paper,title:'<img src=x>',why:'<script>坏文本</script>'};
  const h=harness(url=>url==='/api/home/today'?response(data):null);await h.start();
  assert.match(h.column('waiting').textContent,/这一栏的数据无法判读.*重试/s);
  assert.match(h.column('in_progress').textContent,/正在检索/);assert.match(h.column('must_read').textContent,/<img src=x>/);
  assert.equal(h.host.querySelector('img'),null);assert.equal(h.host.querySelector('script'),null);
});
test('整个接口失败时每栏独立重试，其余首页照常；点击重试恢复',async()=>{
  let failed=true;const h=harness(url=>url==='/api/home/today'&&failed?response({detail:'聚合服务不可用'},503):null);await h.start();
  for(const key of ['must_read','waiting','in_progress'])assert.match(h.column(key).textContent,/没读到：聚合服务不可用.*重试/s);
  assert.equal(h.doc.getElementById('shell-today').querySelectorAll('[data-home-action]').filter(n=>n.textContent==='重试').length,3);
  assert.match(h.host.textContent,/课题甲/);assert.match(h.host.textContent,/最近执行记录/);
  failed=false;const retry=h.column('waiting').querySelector('button');await retry.emit('click');await settle();
  assert.match(h.column('must_read').textContent,/真实必读/);
});
test('必读外链之外可在库里打开，去前缀；空回执和抛错都提示未入库',async()=>{
  const h=harness();await h.start();await h.click('paper');assert.deepEqual(h.actions.slice(-2),[['view','papers'],['paper','1706.03762v1']]);
  for(const fn of [async()=>null,async()=>{throw Error('404');}]){h.window.Papers.openPaper=fn;await h.click('paper');assert.match(h.toasts.at(-1),/这篇还没入库/);}
  await h.click('discovery');assert.deepEqual(h.actions.at(-1),['tab','papers']);
  await h.click('tasks');assert.deepEqual(h.actions.at(-1),['tab','tasks']);
});
test('旧的今天响应不能覆盖新刷新；接口超时沿用现有八秒控制',async()=>{
  let resolve,first=true;const pending=new Promise(r=>resolve=r);
  const h=harness(url=>url==='/api/home/today'&&first?pending:null);
  const old=h.window.ResearchShell.refresh();first=false;await h.window.ResearchShell.refresh();resolve(response({detail:'旧失败'},503));await old;
  assert.match(h.column('must_read').textContent,/真实必读/);assert.doesNotMatch(h.host.textContent,/旧失败/);
  const timeout=harness((url,options)=>url==='/api/home/today'?new Promise((_,reject)=>options.signal.addEventListener('abort',()=>reject(Object.assign(Error('timeout'),{name:'AbortError'})))):null);
  const reading=timeout.window.ResearchShell.refresh();await settle();[...timeout.timers.values()].find(t=>t.ms===8000).fn();await reading;
  for(const key of ['must_read','waiting','in_progress'])assert.match(timeout.column(key).textContent,/没读到：等待超过 8 秒.*重试/s);
});
