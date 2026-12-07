import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import {readFileSync} from 'node:fs';
import {Element,walk} from './helpers/workflow-dom.mjs';
import { ensureUtilInContext } from './helpers/load-util.mjs';
const source=readFileSync(process.env.RESEARCH_SHELL_SOURCE||new URL('../js/research-shell.js',import.meta.url),'utf8');
const PID='a'.repeat(32),TID='b'.repeat(32);
const project={id:PID,title:'真实保存的课题',objective:'核对实际证据',stage:'literature',status:'active'};
const task={id:TID,title:'真实任务',task_status:'pending',status:'overdue',due_at:1700000000};
const run={run_id:'saved_run_1',name:'已保存运行',status:'partial',started_at:'2026-10-10T12:00:00+08:00',steps:[{status:'ok',output_path:'actual.txt'},{status:'failed'}]};
const response=(data,status=200)=>({ok:status<400,json:async()=>data});
const model={provider:'openai',model:'test-model',base_url:'https://example.test/v1',configured:true,reachable:null,available:false,
  runtime:{provider:'openai',model:'test-model',base_url:'https://example.test/v1',configured:true,reachable:null,status:'unknown',
    evidence:'directory',reason:'目录可达，但生成尚未验证',age_seconds:null,checked_at:null,ttl_seconds:90}};
const library={status:'ok',db_exists:true,degraded:false,papers:3,chunks:10,embedded:10,
  index_legs:{body:{state:'ok',rows:10},meta:{state:'ok',rows:3},vector:{state:'ok',rows:10,configured:'bge-m3',models:['bge-m3']}}};
const clone=value=>structuredClone(value);
const generated=(ok=true,age=2)=>({...clone(model),available:ok,reachable:ok,runtime:{...model.runtime,reachable:ok,status:ok?'ok':'error',evidence:'generation',reason:ok?'收到有效生成回复':'最近生成无法连接服务',age_seconds:age,checked_at:1700000000}});
const artifactSource=readFileSync(new URL('../js/project-artifacts.js',import.meta.url),'utf8');
const emptyArtifacts={status:'ok',project:null,scope:'registered_terminal_artifacts_current_files',notice:'仅核对当前文件可用性',items:[],next_cursor:null};
const fixtures=url=>url==='/api/home/today'?{must_read:{status:'ok',items:[]},waiting:{status:'ok',items:[]},in_progress:{status:'ok',items:[]}}:url==='/api/chat/status'?clone(model):url==='/api/papers/stats'?clone(library):url.startsWith('/api/research-artifacts')?clone(emptyArtifacts):url.startsWith('/api/research-projects')?{status:'ok',projects:[project]}:url.startsWith('/api/proactive')?{status:'ok',tasks:[task]}:{status:'ok',runs:[run]};
function harness(answer=async url=>response(fixtures(url)),artifactAnswer=async()=>response(clone(emptyArtifacts))) {
  const doc=new Element('document');doc.innerHTML='<body><div id="research-home"></div><button data-activity="home"></button><button data-activity="chat"></button><button id="shell-nav-toggle"></button><button id="sidebar-collapse-btn"></button></body>';
  doc.body=doc.querySelector('body');doc.getElementById=id=>walk(doc).find(n=>n.id===id)||null;doc.createElement=tag=>new Element(tag);
  doc.body.classList.contains = name => doc.body.className.split(/\s+/).includes(name);
  for(const n of [doc,...walk(doc)])n.removeAttribute=key=>delete n[key];
  const calls=[],actions=[],errors=[],events={},timers=new Map();
  const window={matchMedia:()=>({matches:true}),Chat:{setActivity:name=>{actions.push(['view',name]);if(name==='home')return window.ResearchShell.refresh();},toast:t=>errors.push(t)},
    ProjectWorkbench:{open:id=>actions.push(['project',id])},Papers:{openPanel:()=>actions.push(['papers'])},
    ProactiveClient:{openTab:key=>actions.push(['proactive',key])},Designer:{setMode:value=>actions.push(['design',value])},
    WorkflowClient:{switchView:key=>actions.push(['workflow',key]),openRun:id=>actions.push(['run',id])},
    openSettings:()=>actions.push(['settings']),addEventListener:(key,fn)=>events[key]=fn};
  const ctx=ensureUtilInContext(vm.createContext({window,document:doc,console,AbortController,setTimeout:(fn,delay)=>{const timer={};timers.set(timer,{fn,delay});return timer;},clearTimeout:timer=>timers.delete(timer),Date,fetch:async(url,init)=>{calls.push({url,method:init?.method||'GET'});return url.startsWith('/api/research-artifacts')?artifactAnswer(url,init):answer(url,init);}}));
  vm.runInContext(artifactSource,ctx);
  vm.runInContext(source,ctx);
  const host=doc.getElementById('research-home');host.addEventListener('click',event=>{});
  return {doc,host,window,events,calls,actions,errors,timers,async start(openToday=true){await doc.emit('DOMContentLoaded');if(openToday)window.Chat.setActivity('home');await new Promise(r=>setTimeout(r,0));},async click(action){const node=host.querySelectorAll('[data-home-action]').find(n=>n.dataset.homeAction===action);assert.ok(node,action);await node.emit('click');}};
}
test('启动进入对话，打开今天才读取看板且不触发执行',async()=>{
  const h=harness();await h.start(false);assert.deepEqual(h.actions,[['view','chat']]);assert.equal(h.calls.length,0);
  await h.window.Chat.setActivity('home');assert.equal(h.calls.length,7);assert.ok(h.calls.every(c=>c.method==='GET'));
  assert.ok(h.host.querySelectorAll('.shell-home-fold').every(panel=>!panel.open));
  assert.match(h.host.textContent,/真实保存的课题/);assert.match(h.host.textContent,/已逾期/);assert.match(h.host.textContent,/部分完成/);assert.match(h.host.textContent,/1 个产物引用/);
  await h.click('project');await h.click('tasks');await h.click('run');await h.click('design');await h.click('runs');
  assert.deepEqual(h.actions.slice(2),[['project',PID],['proactive','tasks'],['run','saved_run_1'],['design',true],['view','workflows'],['workflow','history']]);
  assert.equal(h.calls.length,7);
});
test('单项存储失败保留另两项，错误不能冒充空库或计数零',async()=>{
  const h=harness(async url=>url.startsWith('/api/research-projects')?response({detail:'项目库不可用'},503):response(fixtures(url)));await h.start();
  assert.match(h.host.textContent,/项目库不可用/);assert.match(h.host.textContent,/继续课题 —/);assert.doesNotMatch(h.host.textContent,/还没有课题/);
  assert.match(h.host.textContent,/真实任务/);assert.match(h.host.textContent,/已保存运行/);
});
test('损坏响应不能显示完成状态，用户标题按纯文本转义',async()=>{
  const h=harness(async url=>response(url.startsWith('/api/research-projects')?{status:'ok',projects:[{...project,title:'<img src=x onerror=alert(1)>'}]}:url.startsWith('/api/proactive')?{status:'ok',tasks:[{...task,task_status:'unknown'}]}:fixtures(url)));await h.start();
  assert.equal(h.host.querySelector('img'),null);assert.match(h.host.textContent,/<img src=x/);assert.match(h.host.textContent,/任务列表无法判读/);assert.doesNotMatch(h.host.textContent,/当前没有待推进/);
});
test('迟到的旧刷新不能抹掉较新的课题与失败状态',async()=>{
  let resolve,blocked=true;const waiting=new Promise(r=>resolve=r);
  const h=harness(async url=>{if(blocked&&url.startsWith('/api/research-projects'))return waiting;return response(fixtures(url));});
  const old=h.window.ResearchShell.refresh();blocked=false;
  await h.window.ResearchShell.refresh();assert.match(h.host.textContent,/真实保存的课题/);
  resolve(response({detail:'旧读取失败'},503));await old;
  assert.match(h.host.textContent,/真实保存的课题/);assert.doesNotMatch(h.host.textContent,/旧读取失败/);
});
test('空库与读取失败分别解释，归档课题和已完成任务不充当待推进',async()=>{
  const h=harness(async url=>response(url.startsWith('/api/research-projects')?{status:'ok',projects:[{...project,status:'archived'}]}:url.startsWith('/api/proactive')?{status:'ok',tasks:[{...task,task_status:'completed'}]}:{status:'ok',runs:[]}));await h.start();
  assert.match(h.host.textContent,/还没有课题/);assert.match(h.host.textContent,/没有待推进/);assert.match(h.host.textContent,/尚无保存的运行/);assert.doesNotMatch(h.host.textContent,/读取未完成/);
  await h.click('copilot-project');assert.deepEqual(h.actions.at(-1),['project',undefined]);
});
test('无顶栏标题时，内部视图切换同步导航语义并关闭移动菜单', () => {
  const h = harness();
  h.events['activity-changed']({detail: {name: 'home'}});
  h.window.ResearchShell.toggleSidebar();
  assert.equal(h.doc.getElementById('shell-nav-toggle')['aria-expanded'], 'true');
  h.events['activity-changed']({detail: {name: 'chat'}});
  assert.equal(h.doc.body.dataset.activeView, 'chat');
  const [home, chat] = h.doc.querySelectorAll('[data-activity]');
  assert.equal(chat['aria-current'], 'page');
  assert.equal(home['aria-current'], undefined);
  assert.doesNotMatch(h.doc.body.className, /\bshell-nav-open\b/);
  assert.equal(h.doc.getElementById('shell-nav-toggle')['aria-expanded'], 'false');
});

test('全局提示采用纯文本与礼貌播报，新提示重置 3.2 秒的淡出计时',()=>{
  const h=harness(), {toast,open}=h.window.ResearchShell;
  open('chat');
  assert.deepEqual(h.actions,[['view','chat']]);
  assert.equal(h.doc.body.dataset.activeView,'chat');
  toast('已载入 <img src=x>');
  const node=h.doc.getElementById('shell-toast');
  assert.equal(node.role,'status');
  assert.equal(node['aria-live'],'polite');
  assert.equal(node.dataset.tone,'info');
  assert.equal(node.textContent,'已载入 <img src=x>');
  assert.equal(node.querySelector('img'),null);
  assert.match(node.className,/is-visible/);
  const [original]=h.timers.keys();
  toast('生成成功','success');assert.equal(node.dataset.tone,'success');
  toast('读取失败','error');assert.equal(node.dataset.tone,'error');
  assert.equal(node.textContent,'读取失败');
  assert.equal(h.timers.has(original),false);
  assert.equal(h.doc.querySelectorAll('.shell-toast').length,1);
  const [timer]=h.timers.values();
  assert.equal(h.timers.size,1);assert.equal(timer.delay,3200);
  timer.fn();
  assert.doesNotMatch(node.className,/is-visible/);
});

const cap=(h,key)=>h.host.querySelectorAll('.shell-capability').find(n=>n.textContent.includes(key));
function altered(modelOverride,libraryOverride) {
  return harness(async url=>response(url==='/api/chat/status'?modelOverride||fixtures(url):url==='/api/papers/stats'?libraryOverride||fixtures(url):fixtures(url)));
}
test('目录可达与匹配向量不等于生成或实际语义检索已通过',async()=>{
  const h=harness();await h.start();
  assert.match(cap(h,'回答生成').textContent,/尚未验证生成/);assert.doesNotMatch(cap(h,'回答生成').textContent,/最近生成成功/);
  assert.match(cap(h,'关键词检索').textContent,/索引数量一致/);assert.match(cap(h,'关键词检索').textContent,/本次没有执行查询/);
  assert.match(cap(h,'语义检索').textContent,/实际检索尚待验证/);assert.match(cap(h,'语义检索').textContent,/10 条向量/);
  assert.doesNotMatch(cap(h,'语义检索').textContent,/已就绪|检索成功|可用/);
  await h.click('model-settings');assert.deepEqual(h.actions.at(-1),['settings']);
  await h.click('papers');assert.deepEqual(h.actions.at(-1),['papers']);assert.equal(h.calls.length,7);
});
test('同一目标真实成功与失败显示最近观测，而非论文理解成绩',async()=>{
  for(const ok of [true,false]) {
    const h=altered(generated(ok));await h.start();
    assert.match(cap(h,'回答生成').textContent,ok?/最近生成成功/:/最近生成失败/);
    assert.match(cap(h,'回答生成').textContent,/不代表论文理解已通过/);
    assert.equal(cap(h,'回答生成').querySelector('[data-state]').dataset.state,ok?'observed':'warning');
  }
});
test('服务器已过期和页面打开后过期都撤回成功状态，过期不重发请求',async()=>{
  const expired=altered(generated(true,91));await expired.start();
  assert.match(cap(expired,'回答生成').textContent,/观测已过期/);assert.doesNotMatch(cap(expired,'回答生成').textContent,/最近生成成功/);
  const h=altered(generated(true,2));await h.start();
  assert.match(cap(h,'回答生成').textContent,/最近生成成功/);
  const timer=[...h.timers.values()].find(t=>t.delay===88000);assert.ok(timer);timer.fn();
  assert.match(cap(h,'回答生成').textContent,/尚未验证生成/);assert.doesNotMatch(cap(h,'回答生成').textContent,/最近生成成功/);
  assert.equal(h.calls.length,7);assert.match(h.host.textContent,/真实保存的课题/);
});
test('刷新清掉上一轮观测的计时器，旧回调不能污染新状态',async()=>{
  let status=generated(true);const h=harness(async url=>response(url==='/api/chat/status'?status:fixtures(url)));await h.start();
  const old=[...h.timers.values()][0];status=generated(false);await h.window.ResearchShell.refresh();
  assert.equal(h.timers.size,1);old.fn();assert.match(cap(h,'回答生成').textContent,/最近生成失败/);
});
test('未配置和主动停止不被当成通道故障或成功',async()=>{
  const unconfigured={...clone(model),configured:false,reachable:false,runtime:{...model.runtime,configured:false,reachable:false,status:'unconfigured',evidence:'none',reason:'未选择模型'}};
  const cancelled={...clone(model),runtime:{...model.runtime,evidence:'generation_cancelled',reason:'最近生成已停止'}};
  for(const [value,word] of [[unconfigured,'尚未配置'],[cancelled,'尚未验证生成']]) {
    const h=altered(value);await h.start();assert.match(cap(h,'回答生成').textContent,new RegExp(word));
    assert.doesNotMatch(cap(h,'回答生成').textContent,/最近生成成功|最近生成失败/);
  }
});
test('目录借作生成证据、异模型和矛盾三态不能画成成功',async()=>{
  const values=[{...generated(),runtime:{...generated().runtime,evidence:'directory'}},
    {...generated(),runtime:{...generated().runtime,model:'another-model'}},
    {...generated(),runtime:{...generated().runtime,provider:'ollama'}},
    {...generated(),runtime:{...generated().runtime,base_url:'https://another.test/v1'}},
    {...generated(),available:false}, {...generated(),runtime:{...generated().runtime,reachable:null}},
    {...generated(),runtime:{...generated().runtime,status:'unknown',reachable:null}},
    {...generated(),runtime:{...generated().runtime,ttl_seconds:0}},
    {...generated(),runtime:{...generated().runtime,age_seconds:-1}},
    {...generated(),runtime:{...generated().runtime,checked_at:null}}];
  for(const value of values){const h=altered(value);await h.start();assert.match(cap(h,'回答生成').textContent,/状态未读到/);assert.doesNotMatch(cap(h,'回答生成').textContent,/最近生成成功/);}
});
test('坏响应和503保持对象列表可用，不把读取失败当成空库',async()=>{
  for(const status of [200,503]) {
    const h=harness(async url=>url==='/api/chat/status'||url==='/api/papers/stats'?response({detail:'观测读取失败'},status):response(fixtures(url)));await h.start();
    assert.match(cap(h,'回答生成').textContent,/状态未读到/);assert.match(cap(h,'关键词检索').textContent,/状态未读到/);
    assert.doesNotMatch(cap(h,'关键词检索').textContent,/尚无论文/);assert.match(h.host.textContent,/真实保存的课题/);
  }
});
test('超时能结束状态读取，并保留真实课题',async()=>{
  const h=harness((url,init)=>url==='/api/chat/status'?new Promise((_,reject)=>init.signal.addEventListener('abort',()=>reject(Object.assign(new Error('timed out'),{name:'AbortError'})))):Promise.resolve(response(fixtures(url))));
  // 执行生产代码的超时回调和真实 AbortController，不需要等8秒。
  const refresh=h.window.ResearchShell.refresh();
  await new Promise(r=>setTimeout(r,0));
  const timer=[...h.timers.values()].find(t=>t.delay===8000);assert.ok(timer);timer.fn();await refresh;
  assert.match(cap(h,'回答生成').textContent,/等待超过 8 秒/);assert.match(h.host.textContent,/真实保存的课题/);
});
test('空库与坏库分别解释，不把降级的零计数画成空库',async()=>{
  const empty={...clone(library),db_exists:false,papers:0,chunks:0,embedded:0,index_legs:{body:{state:'missing',rows:0},meta:{state:'missing',rows:0},vector:{state:'missing',rows:0,models:[],configured:'bge-m3'}}};
  const good=altered(null,empty);await good.start();assert.match(cap(good,'关键词检索').textContent,/尚无论文/);
  const bad=altered(null,{...empty,db_exists:true,degraded:true,degraded_reason:'数据库损坏'});await bad.start();
  assert.match(cap(bad,'关键词检索').textContent,/论文库未读到/);assert.match(cap(bad,'关键词检索').textContent,/数据库损坏/);
  assert.doesNotMatch(cap(bad,'关键词检索').textContent,/尚无论文/);assert.match(cap(bad,'语义检索').textContent,/状态未知/);
});
test('关键词索引缺失、不一致和未知不显示索引一致',async()=>{
  for(const state of ['missing','stale','unknown']) {
    const d=clone(library);d.index_legs.meta.state=state;
    const h=altered(null,d);await h.start();assert.match(cap(h,'关键词检索').textContent,/索引需检查/);assert.doesNotMatch(cap(h,'关键词检索').textContent,/索引数量一致/);
  }
  const d=clone(library);d.index_legs.meta.rows=2;const h=altered(null,d);await h.start();assert.match(cap(h,'关键词检索').textContent,/状态未读到/);
});
test('库内有异模型向量仍显示不匹配，缺向量与读不到分别解释',async()=>{
  for(const [state,label] of [['mismatch','嵌入模型不匹配'],['none','尚无匹配向量'],['missing','尚无匹配向量'],['unknown','状态未知']]) {
    const d=clone(library);d.index_legs.vector={...d.index_legs.vector,state,rows:0,models:state==='mismatch'?['other-model']:[]};
    const h=altered(null,d);await h.start();assert.match(cap(h,'语义检索').textContent,new RegExp(label));assert.doesNotMatch(cap(h,'语义检索').textContent,/实际检索尚待验证|10 条向量/);
  }
});
test('库存伪成功和损坏结构不能冒充真实统计',async()=>{
  for(const mutate of [d=>d.index_legs.vector.rows=0,d=>d.index_legs.vector.models=['other-model'],d=>d.papers=-1,d=>d.db_exists=false,d=>d.embedded=2,d=>d.index_legs.body=null]) {
    const d=clone(library);mutate(d);const h=altered(null,d);await h.start();assert.match(cap(h,'关键词检索').textContent,/状态未读到/);assert.doesNotMatch(cap(h,'语义检索').textContent,/实际检索尚待验证/);
  }
});
test('模型名、观测原因和嵌入模型按纯文本显示',async()=>{
  const m=generated();m.model=m.runtime.model='<img src=x onerror=alert(1)>';m.runtime.reason='<script>alert(1)</script>';
  const d=clone(library);d.index_legs.vector.configured='<b>model</b>';d.index_legs.vector.models=['<b>model</b>'];
  const h=altered(m,d);await h.start();assert.equal(h.host.querySelector('img'),null);assert.equal(h.host.querySelector('script'),null);
  assert.match(cap(h,'回答生成').textContent,/<script>/);assert.match(cap(h,'语义检索').textContent,/<b>model<\/b>/);
});
test('模型读取迟到不能覆盖更新的失败状态',async()=>{
  let resolve,blocked=true;const waiting=new Promise(r=>resolve=r);
  const h=harness(async url=>url==='/api/chat/status'?blocked?waiting:response(generated(false)):response(fixtures(url)));
  const old=h.window.ResearchShell.refresh();blocked=false;await h.window.ResearchShell.refresh();resolve(response(generated(true)));await old;
  assert.match(cap(h,'回答生成').textContent,/最近生成失败/);assert.doesNotMatch(cap(h,'回答生成').textContent,/最近生成成功/);
});


test('当前模型截断观测显示边界，不被当作服务故障或完整生成成功',async()=>{
  const value={...clone(model),runtime:{...model.runtime,evidence:'generation_limited',reason:'最近回答达到输出上限，内容未完成；未验证完整生成',age_seconds:1,checked_at:1700000000}};
  const h=altered(value);await h.start();const panel=cap(h,'回答生成');
  assert.match(panel.textContent,/输出上限.*内容未完成/);
  assert.doesNotMatch(panel.textContent,/状态未读到|最近生成成功|最近生成失败/);
  assert.equal(h.calls.length,7);assert.ok(h.calls.every(c=>c.method==='GET'));
});

const actualArtifact={run_id:'older_success',workflow:'experiment_report',run_status:'partial',started_ts:1700000000,step_id:'report',step_status:'ok',accept:null,accept_declared:false,path:'/data/workflow_runs/old/report.md',filename:'旧报告.md',kind:'output_path',task_id:TID,task_title:'旧任务的报告',file:{state:'available',reason:'',size_bytes:11},review:{state:'none',summary:null,reason:''}};
test('首页近期产物实际读取目录并打开旧运行，最新失败不替代旧报告',async()=>{
  const h=harness(undefined,async()=>response({...emptyArtifacts,items:[actualArtifact]}));await h.start();
  assert.match(h.host.textContent,/最近研究产物/);assert.match(h.host.textContent,/旧报告.md/);assert.match(h.host.textContent,/尚无人工科研验收/);
  await h.host.querySelector('[data-artifact-run]').emit('click');assert.deepEqual(h.actions.at(-1),['run','older_success']);
  assert.ok(h.calls.some(c=>c.url==='/api/research-artifacts?limit=4'));assert.ok(h.calls.every(c=>c.method==='GET'));
});
test('首页产物读取失败不能显示暂无成果，课题和待办继续显示',async()=>{
  const h=harness(undefined,async()=>response({detail:'产物账本损坏'},503));await h.start();
  assert.match(h.host.textContent,/产物账本损坏/);assert.doesNotMatch(h.host.textContent,/尚无已登记的终态产物/);assert.match(h.host.textContent,/真实保存的课题/);assert.match(h.host.textContent,/真实任务/);
});
