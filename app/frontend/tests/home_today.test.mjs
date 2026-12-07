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
test('今日重点优先显示任务，阅读推荐收起且保留真实卡片与反馈',async()=>{
  const data=payload();data.must_read.items=Array.from({length:7},(_,i)=>({...paper,id:paper.id+i}));
  const h=harness(url=>url==='/api/home/today'?response(data):null);await h.start();
  assert.deepEqual(h.doc.getElementById('shell-today-sections').querySelectorAll('[data-today-section]').map(n=>n.dataset.todaySection),['waiting','in_progress']);
  const reading=h.doc.getElementById('shell-today-reading');
  assert.equal(reading.querySelector('[data-today-section]'),h.column('must_read'));
  assert.equal(reading.parentNode.open,false);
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
test('研究建议按需展开，AI 参谋读取现有阶段和计数并提供三个动作',async()=>{
  const h=harness(url=>url==='/api/research-projects'?response({status:'ok',projects:[
    {...project,id:'b'.repeat(32),title:'已归档课题',status:'archived'},
    {...project,title:'实验课题 <img src=x>',stage:'experiment'}, {...project,id:'c'.repeat(32),title:'次要课题'}
  ]}):null);
  await h.start();
  const card=h.column('ai_copilot');
  const copilot=h.doc.getElementById('shell-today-copilot');
  assert.equal(copilot.querySelector('[data-today-section]'),card);
  assert.equal(copilot.parentNode.open,false);
  assert.match(card.textContent,/AI 今日科研参谋.*实验课题 <img src=x>.*实验与复现.*1 项在等决定、1 项进行中.*消融实验/s);
  assert.equal(card.querySelector('img'),null);
  assert.equal(card.querySelectorAll('button').length,3);
  const reads=h.calls.length;
  await h.click('copilot-chat');await h.click('copilot-ideation');await h.click('copilot-project');
  assert.deepEqual(h.actions.slice(-3),[
    ['copilot-chat',PID,null,h.window.ProjectChat.promptForStage('experiment')],['view','ideas'],['project',PID]
  ]);
  assert.match(h.actions.at(-3).at(-1),/防作弊验证清单/);
  assert.equal(h.calls.length,reads);
});

test('没有活跃课题时可创建课题，进行中栏读取失败时可使用已读任务',async()=>{
  const noProjects=harness(url=>url==='/api/research-projects'?response({status:'ok',projects:[]}):null);
  await noProjects.start();
  const card=noProjects.column('ai_copilot');
  assert.match(card.textContent,/创建首个研究课题/);
  assert.equal(homeAction(card,'copilot-chat').disabled,true);
  await noProjects.click('copilot-project');
  assert.deepEqual(noProjects.actions.at(-1),['project',undefined]);
  const data=payload();data.in_progress={status:'unavailable',items:[]};
  const h=harness(url=>url==='/api/home/today'?response(data):url.includes('task-reminders')?
    response({status:'ok',tasks:[{id:'d'.repeat(32),title:'任务',task_status:'in_progress',due_at:1700000000}]}):null);
  await h.start();
  assert.match(h.column('ai_copilot').textContent,/1 项在等决定、已读任务中 1 项进行中/);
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
test('必读空态把数据日期、筛选说明和空提示集中在同一行容器',async()=>{
  const data=payload();data.must_read.items=[];
  const h=harness(url=>url==='/api/home/today'?response(data):null);await h.start();
  const compact=h.column('must_read').querySelector('.shell-today-compact');
  assert.deepEqual(compact.children.map(node=>node.textContent),[
    '未按反馈过滤','数据日期 2026-11-21','今天没有要先看的论文'
  ]);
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

test('精选博客排在必读后，最多四张，显示出处和匹配依据并拒绝不安全外链',async()=>{
  const data={...payload(),blog_picks:section([
    blog,{...blog,url:'http://example.test/saved',title:'已收藏博客',in_library:true,paper_id:'blog:saved'},
    {...blog,url:'javascript:alert(1)',title:'脚本地址'}, {...blog,url:'data:text/html,test',title:'数据地址'},
    {...blog,url:'https://example.test/fifth',title:'第五篇博客'}
  ])};
  const h=harness(url=>url==='/api/home/today'?response(data):null);await h.start();
  assert.deepEqual(h.doc.getElementById('shell-today-reading').querySelectorAll('[data-today-section]').map(n=>n.dataset.todaySection),['must_read','blog_picks']);
  const column=h.column('blog_picks');
  assert.equal(column.querySelector('h2').textContent,'今日精选博客 5');
  const browse=homeAction(column,'discovery');assert.equal(browse.textContent,'全部博客 →');
  await browse.emit('click');assert.deepEqual(h.actions.at(-1),['tab','papers']);
  const cards=column.querySelectorAll('.shell-blog-card');assert.equal(cards.length,4);
  const [fresh,saved,...unsafe]=cards;
  const link=fresh.querySelector('a');
  assert.equal(link.href,blog.url);assert.equal(link.target,'_blank');assert.equal(link.rel,'noopener noreferrer');
  assert.equal(link.textContent,blog.title);assert.equal(column.querySelector('img'),null);
  assert.equal(fresh.querySelector('.shell-blog-source').textContent,blog.source_name);
  assert.equal(fresh.querySelector('time').textContent,blog.published);
  assert.equal(fresh.querySelector('.shell-blog-match').textContent,blog.match_reason);
  assert.equal(fresh.querySelector('.shell-blog-summary').textContent,'研究'.repeat(80)+'…');
  assert.equal(homeAction(fresh,'blog-ingest').textContent,'＋ 抓取全文并建向量');
  assert.match(saved.textContent,/✅ 已在论文库/);assert.equal(homeAction(saved,'blog-ingest'),undefined);
  assert.equal(homeAction(saved,'paper').dataset.paperId,'blog:saved');
  for(const card of unsafe){assert.equal(card.querySelector('a'),null);assert.equal(homeAction(card,'blog-ingest'),undefined);}
  assert.ok(cards.every(card=>card.querySelector('.shell-blog-status').role==='status' && card.querySelector('.shell-blog-status').textContent===''));
});

test('一键入库发送匹配课题，刷新期间保留等待状态，完成后可从论文库打开',async()=>{
  let resolve;const pending=new Promise(r=>resolve=r);
  const h=harness(url=>url===blogIngestUrl?pending:url==='/api/home/today'?response({...payload(),blog_picks:section([blog])}):null);
  await h.start();
  const control=homeAction(h.column('blog_picks'),'blog-ingest');
  const click=control.emit('click');await settle();
  assert.ok(control.disabled);assert.equal(control.textContent,'正在抓取并建向量…');
  const post=h.calls.find(c=>c.url===blogIngestUrl);
  assert.equal(post.options.method,'POST');assert.equal(post.options.headers['Content-Type'],'application/json');
  assert.deepEqual(JSON.parse(post.options.body),{url:blog.url,source_name:blog.source_name,embed:true,project_id:PID});
  assert.ok([...h.timers.values()].some(t=>t.ms===90000));
  await h.window.ResearchShell.refresh();
  const column=h.column('blog_picks'), paperFeedback=h.column('must_read').querySelector('.pf-host');
  const reloadedControl=homeAction(column,'blog-ingest');assert.ok(reloadedControl.disabled);
  await reloadedControl.emit('click');
  assert.equal(h.calls.filter(c=>c.url===blogIngestUrl).length,1);
  resolve(response({status:'ok',result:'added',paper_id:'blog:new',total_chunks:5,embedded_chunks:3,shelf:{status:'ok',project_id:PID,changed:true}}));
  await click;
  assert.match(column.textContent,/✅ 已在论文库/);assert.equal(homeAction(column,'blog-ingest'),undefined);
  assert.match(column.querySelector('.shell-blog-status').textContent,/5 块正文 \/ 3 条向量.*已加入课题文献架/);
  assert.equal(h.column('must_read').querySelector('.pf-host'),paperFeedback);
  assert.ok(![...h.timers.values()].some(t=>t.ms===90000));
  const open=homeAction(column,'paper');assert.equal(open.textContent,'在库里打开');await open.emit('click');
  assert.deepEqual(h.actions.slice(-2),[['view','papers'],['paper','blog:new']]);
  await h.window.ResearchShell.refresh();
  assert.equal(homeAction(h.column('blog_picks'),'paper').dataset.paperId,'blog:new');
});

test('博客入库失败显示纯文本错误并恢复按钮，可重试已在库的文章',async()=>{
  let attempt=0;
  const h=harness(url=>{
    if(url==='/api/home/today')return response({...payload(),blog_picks:section([{...blog,matched_project_id:null,source_name:''}])});
    if(url===blogIngestUrl)return ++attempt===1?response({detail:'抓取失败 <img src=x>'},503):response({status:'ok',result:'duplicate',paper_id:'blog:duplicate'});
  });
  await h.start();
  const column=h.column('blog_picks'), control=homeAction(column,'blog-ingest');
  await control.emit('click');
  assert.equal(control.disabled,false);assert.equal(control.textContent,'＋ 抓取全文并建向量');
  assert.equal(column.querySelector('.shell-blog-status').textContent,'入库失败：抓取失败 <img src=x>');
  assert.equal(column.querySelector('img'),null);assert.equal(h.toasts.length,0);
  assert.deepEqual(JSON.parse(h.calls.find(c=>c.url===blogIngestUrl).options.body),{url:blog.url,embed:true});
  await control.emit('click');
  assert.match(column.textContent,/✅ 已在论文库/);assert.equal(homeAction(column,'paper').dataset.paperId,'blog:duplicate');
});

test('博客入库等待 90 秒后可重试',async()=>{
  const h=harness((url,options)=>url==='/api/home/today'?response({...payload(),blog_picks:section([blog])})
    :url===blogIngestUrl?new Promise((_,reject)=>options.signal.addEventListener('abort',()=>reject(Error('aborted')))):null);
  await h.start();
  const column=h.column('blog_picks'), control=homeAction(column,'blog-ingest');
  const click=control.emit('click');await settle();
  [...h.timers.values()].find(t=>t.ms===90000).fn();await click;
  assert.equal(control.disabled,false);
  assert.equal(column.querySelector('.shell-blog-status').textContent,'入库失败：等待超过 90 秒');
});

test('精选博客不可读时独立降级，其他三栏保留',async()=>{
  for(const [blogPicks,reason] of [
    [{status:'unavailable',reason:'博客源未就绪',items:[]},'博客源未就绪'],
    [section([null]),'这一栏的数据无法判读'],
    [{status:'unexpected',items:[blog]},'这一栏的数据无法判读'],
    [{status:'ok',items:null},'这一栏的数据无法判读']
  ]) {
    const h=harness(url=>url==='/api/home/today'?response({...payload(),blog_picks:blogPicks}):null);await h.start();
    assert.match(h.column('blog_picks').textContent,new RegExp(`没读到：${reason}.*重试`,'s'));
    for(const [key,title] of [['must_read','真实必读'],['waiting','确认方案'],['in_progress','正在检索']])assert.match(h.column(key).textContent,new RegExp(title));
  }
});

test('旧接口省略精选博客时，加载期间和完成后阅读推荐保留必读',async()=>{
  let resolve;const pending=new Promise(r=>resolve=r);
  const h=harness(url=>url==='/api/home/today'?pending:null);
  const start=h.start();await settle();
  assert.equal(h.column('blog_picks'),undefined);
  resolve(response(payload()));await start;
  const today=h.doc.getElementById('shell-today');
  assert.deepEqual(h.doc.getElementById('shell-today-reading').querySelectorAll('[data-today-section]').map(n=>n.dataset.todaySection),['must_read']);
  assert.doesNotMatch(today.textContent,/今日精选博客|没读到|无法判读/);
});
