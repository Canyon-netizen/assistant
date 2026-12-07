import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import {readFileSync} from 'node:fs';
import {Element, walk} from './helpers/workflow-dom.mjs';
import {loadPapersDom} from './_load_papers_dom.mjs';

import { ensureUtilInContext } from './helpers/load-util.mjs';
const source = readFileSync(new URL('../js/paper-add.js', import.meta.url), 'utf8');
const response = (data, status=200) => ({ok:status>=200 && status<300, status, json:async()=>structuredClone(data)});
const deferred = () => { let resolve; const promise=new Promise(r=>{resolve=r;}); return {promise,resolve}; };
const settle = async () => { for(let i=0;i<12;i++) await new Promise(r=>setImmediate(r)); };
const PAPER = 'arxiv:cs/0501001v2';
const candidate = {title:'实际论文', authors:['甲','乙','丙','丁','戊'], arxiv_id:'cs/0501001v2', version:2,
  source:'arxiv', published:'2020-01-02T12:00:00Z', addable:true, in_library:false};
const jobs = (notes='running', classify='none', extra={}) => ({notes:{status:notes}, classify:{status:classify,...extra}});
const proposal = (extra={}) => ({status:'proposed', assignments:[
  {project_id:'p1',project_title:'课题一',direction_tag:'方向甲',reason:'实际依据一'},
  {project_id:'p2',project_title:'课题二',direction_tag:'',reason:'实际依据二'},
  {project_id:'p3',project_title:'课题三',direction_tag:'方向丙',reason:'实际依据三'}
], none_reason:'', direction_versions:{p1:2}, dropped:[], ...extra});

// 共用 DOM 装置不处理焦点和原生 click；只在本测试进程补足平台行为。
Element.prototype.focus = function() {
  for(let n=this;n;n=n.parentNode) if(n._document) { n._document.activeElement=this; return; }
};
Element.prototype.click = function() { return this.emit('click'); };
Object.defineProperty(Element.prototype, 'isConnected', {get() {
  for(let n=this;n;n=n.parentNode) if(n._document) return true;
  return false;
}, configurable:true});

function harness(override=()=>null, options={}) {
  const doc=new Element('document'), body=new Element('body'), calls=[], timers=new Map(), opened=[];
  doc.body=body; doc.appendChild(body); doc._document=doc;
  doc.createElement=tag=>new Element(tag);
  const trigger=new Element('button'); body.appendChild(trigger); trigger.focus();
  let timerId=0;
  const fetch=async(url, init={})=>{
    const raw=init.body, call={url:String(url),method:init.method||'GET',body:typeof raw==='string'?JSON.parse(raw):raw,init};
    calls.push(call);
    const custom=await override(call); if(custom) return custom;
    if(call.url.endsWith('/resolve')) return response({status:'ok',kind:'arxiv',candidates:[candidate],notes:[]});
    if(call.url.endsWith('/commit')) return response({result:'added',paper_id:PAPER});
    if(call.url.includes('/jobs/')) return response(jobs());
    if(call.url.includes('/proposals/') && call.method==='GET') return response(proposal());
    if(call.url.endsWith('/dismiss')) return response({status:'dismissed'});
    return response({status:'ok'});
  };
  const window={crypto:options.crypto || {randomUUID:()=> '01234567-89ab-4cde-8fab-0123456789ab'},
    Papers:{openPaper:id=>opened.push(id)}};
  vm.runInContext(source, ensureUtilInContext({window,document:doc,fetch,AbortController,Uint8Array,
    setTimeout:(fn,ms)=>{const id=++timerId;timers.set(id,{fn,ms});return id;},clearTimeout:id=>timers.delete(id)}));
  const nodes=()=>walk(body), get=action=>nodes().find(n=>n.dataset.paAction===action);
  const h={doc,body,window,calls,timers,opened,trigger,get,
    input:()=>doc.querySelector('#pa-input'),text:()=>body.textContent,
    open:()=>window.PaperAdd.open(),close:()=>window.PaperAdd.close(),
    async submit(input='cs/0501001v2') { h.input().value=input;await doc.querySelector('[data-pa-form]').emit('submit');await settle(); },
    async click(action) { const n=get(action);assert.ok(n,'button '+action);await n.emit('click');await settle(); },
    async upload(file={name:'论文.pdf',type:'application/pdf',size:100}) {
      const input=doc.querySelector('[data-pa-file]');input.files=[file];await input.emit('change');await settle();
    },
    async tick() { assert.equal(timers.size,1,'只允许一个轮询计时器');const [id,timer]=timers.entries().next().value;assert.equal(timer.ms,3000);timers.delete(id);await timer.fn();await settle(); },
    async choose(index,on=true) { const n=nodes().find(n=>n.dataset.paChoice===String(index));assert.ok(n);n.checked=on;await n.emit('change'); },
    posts:()=>calls.filter(c=>c.method==='POST'),
    async added() { h.open();await h.submit();await h.click('add'); }
  };
  return h;
}

test('三类输入原样 resolve，唯一候选也不预选、不自动添加', async()=>{
  for(const input of ['cs/0501001v2','https://arxiv.org/abs/2601.12345v2','中文论文题目']) {
    const h=harness();h.open();await h.submit(input);
    assert.deepEqual(h.posts().map(c=>c.body),[{input}]);
    assert.equal(h.get('add').textContent,'添加');assert.equal(h.doc.querySelector('input[type="radio"]'),null);
    assert.equal(h.calls.some(c=>c.url.endsWith('/commit')),false);h.close();
  }
});

test('1–500 字边界在客户端验证，不清空输入', async()=>{
  const h=harness();h.open();
  for(const value of ['', '   ', 'x'.repeat(501)]) { await h.submit(value);assert.equal(h.calls.length,0);assert.equal(h.input().value,value);assert.match(h.text(),/1–500/); }
  await h.submit('x'.repeat(500));assert.equal(h.calls.length,1);h.close();
});

test('候选三状态、前四位作者、首次日期、来源和编号；无自动添加',async()=>{
  const h=harness(c=>c.url.endsWith('/resolve')?response({candidates:[
    {...candidate,in_library:true,paper_id:'existing'},candidate,
    {title:'仅链接',authors:[],source:'semantic_scholar',url:'https://example.test/paper',addable:false,id:'ss-1'}
  ],notes:['Semantic Scholar 不可用']}):null);
  h.open();await h.submit();const rows=h.doc.querySelectorAll('.pa-candidate');
  assert.equal(rows.length,3);assert.match(rows[0].textContent,/已在库里.*打开这一篇/);
  assert.equal(rows[0].querySelectorAll('button').length,1);
  assert.match(rows[1].textContent,/甲、乙、丙、丁.*首次公开 2020-01-02.*arXiv.*cs\/0501001v2/);
  assert.doesNotMatch(rows[1].textContent,/戊/);assert.match(rows[2].textContent,/日期未记录.*Semantic Scholar.*只有链接，请改给 arXiv 号或 PDF/);
  assert.equal(rows[2].querySelector('button'),null);assert.equal(rows[2].querySelector('a').href,'https://example.test/paper');
  assert.match(h.text(),/Semantic Scholar 不可用/);assert.equal(h.posts().length,1);
  await h.click('open-candidate');assert.deepEqual(h.opened,['existing']);assert.equal(h.doc.querySelector('.pa-overlay'),null);
});

test('query_used、空结果和 notes 原样显示；服务端文本和外链安全',async()=>{
  const payload='<script>"&\'正文</script>';
  const h=harness(c=>c.url.endsWith('/resolve')?response({query_used:payload,candidates:[],notes:['Semantic Scholar 不可用',payload]}):null);
  h.open();await h.submit('中文题目');assert.ok(h.text().includes('实际检索式：'+payload));assert.match(h.text(),/没有找到.*$/);
  assert.ok(h.text().includes(payload));assert.equal(h.doc.querySelector('script'),null);h.close();
  const x=harness(c=>c.url.endsWith('/resolve')?response({notes:[payload],candidates:[{...candidate,title:payload,authors:[payload],arxiv_id:payload,source:payload,addable:false,url:'javascript:alert(1)'}]}):null);
  x.open();await x.submit();assert.ok(x.text().includes(payload));assert.equal(x.doc.querySelector('script'),null);assert.equal(x.doc.querySelector('a'),null);x.close();
});

test('resolve 网络和 HTTP 错误保留输入，显示后端说明',async()=>{
  for(const fail of [()=>{throw Error('网络断开');},()=>response({detail:'检索暂不可用'},503),()=>response({detail:'输入不合法'},422)]) {
    const h=harness(c=>c.url.endsWith('/resolve')?fail():null);h.open();await h.submit('保留的题目');
    assert.equal(h.input().value,'保留的题目');assert.match(h.text(),/查找失败：(网络断开|检索暂不可用|输入不合法)/);h.close();
  }
});

test('commit 请求包含合法 request_id 和固定 arxiv 来源，缺少 crypto 时也可添加',async()=>{
  for(const crypto of [undefined,{}, {randomUUID:()=>{throw Error('不可用');},getRandomValues:bytes=>bytes.fill(7)}]) {
    const h=harness(()=>null,{crypto});await h.added();const c=h.calls.find(c=>c.url.endsWith('/commit'));
    assert.match(c.body.request_id,/^[a-f0-9]{32}$/i);assert.deepEqual(Object.keys(c.body).sort(),['arxiv_id','request_id','source']);
    assert.equal(c.body.source,'arxiv');assert.equal(c.body.arxiv_id,candidate.arxiv_id);h.close();assert.equal(h.timers.size,0);
  }
});

test('duplicate 各版本提示及打开；不调用 start、不进入轮询',async()=>{
  for(const [libraryVersion,expected] of [[1,/库里是 v1，arXiv 上是 v2，本次没有更新/],['v2',/已经在库里/],[undefined,/已经在库里/]]) {
    const h=harness(c=>c.url.endsWith('/commit')?response({result:'duplicate',paper_id:'existing',library_version:libraryVersion,via:'arxiv'}):null);
    h.open();await h.submit();await h.click('add');assert.match(h.text(),expected);
    if(libraryVersion!==1)assert.doesNotMatch(h.text(),/本次没有更新/);
    assert.equal(h.timers.size,0);assert.equal(h.calls.some(c=>/\/(start|jobs)\b/.test(c.url)),false);
    await h.click('open');assert.deepEqual(h.opened,['existing']);
  }
});

test('commit 502/422/503 展示 detail；失败后重试复用 request_id',async()=>{
  for(const status of [502,422,503]) {
    const h=harness(c=>c.url.endsWith('/commit')?response({detail:'后端原因 '+status},status):null);
    h.open();await h.submit();await h.click('add');assert.match(h.text(),new RegExp('后端原因 '+status));
    await h.click('add');const calls=h.calls.filter(c=>c.url.endsWith('/commit'));
    assert.equal(calls[0].body.request_id,calls[1].body.request_id);assert.equal(h.timers.size,0);h.close();
  }
});

test('PDF 真复用 papers.js 上传端点、原始字节和现有请求参数，再 start',async()=>{
  const h=harness(c=>c.url.startsWith('/api/papers/import?')?response({status:'ok',paper_id:PAPER}):null);
  const p=loadPapersDom([]);p.win.fetch=async(url,init)=>{
    h.calls.push({url,method:init.method,body:init.body,init});return response({status:'ok',paper_id:PAPER});
  };
  h.window.Papers.uploadOne=p.Papers.uploadOne;
  const file={name:'论文 #1.pdf',type:'application/pdf',size:12};h.open();await h.upload(file);
  const upload=h.calls.find(c=>c.url.startsWith('/api/papers/import?'));
  assert.equal(upload.url,'/api/papers/import?filename='+encodeURIComponent(file.name)+'&embed=1');
  assert.equal(upload.body,file);assert.equal(upload.init.headers['Content-Type'],'application/pdf');
  const start=h.calls.find(c=>c.url.endsWith('/start'));assert.deepEqual(start.body,{paper_id:PAPER});
  assert.ok(h.calls.indexOf(upload)<h.calls.indexOf(start));assert.ok(h.calls.indexOf(start)<h.calls.findIndex(c=>c.url.includes('/jobs/')));h.close();
});

test('PDF duplicate 不启动作业；扫描件错误原样显示',async()=>{
  for(const data of [{status:'duplicate',duplicate:{paper_id:'pdf-existing'}},{status:'error',error:'扫描件无文字层'}]) {
    const h=harness();h.window.Papers.uploadOne=async()=>data;h.open();await h.upload();
    assert.equal(h.calls.length,0);assert.equal(h.timers.size,0);
    if(data.status==='duplicate') {assert.match(h.text(),/已经在库里/);await h.click('open');assert.deepEqual(h.opened,['pdf-existing']);}
    else {assert.match(h.text(),/扫描件无文字层/);h.close();}
  }
});

test('PDF start 失败可只重试 start，不重复上传',async()=>{
  let attempts=0,uploads=0;
  const h=harness(c=>c.url.endsWith('/start')&&++attempts===1?response({detail:'队列不可用'},503):null);
  h.window.Papers.uploadOne=async()=>{uploads++;return {status:'ok',paper_id:PAPER};};h.open();await h.upload();
  assert.match(h.text(),/队列不可用/);await h.click('start');assert.equal(uploads,1);assert.equal(attempts,2);assert.equal(h.timers.size,1);h.close();
});

test('步骤顺序、摘要降级、3 秒轮询和两步终态停止；逐段编码保留 /',async()=>{
  let polls=0;
  const h=harness(c=>c.url.endsWith('/commit')?response({result:'added',paper_id:PAPER,fulltext:'unavailable'}):
    c.url.includes('/jobs/')?response(++polls===1?jobs():jobs('ok','skipped',{reason:'还没有已确认的课题方向'})):null);
  await h.added();assert.match(h.text(),/没下到全文，只有摘要/);
  const stages=h.doc.querySelector('.pa-steps').children;assert.deepEqual(stages.map(n=>n.querySelector('strong').textContent),['已入库','速览','归类建议']);
  assert.equal(h.calls.find(c=>c.url.includes('/jobs/')).url,'/api/paper-add/jobs/arxiv%3Acs/0501001v2');
  await h.tick();assert.equal(h.timers.size,0);assert.match(h.text(),/还没有已确认的课题方向/);
  await h.click('open');assert.deepEqual(h.opened,[PAPER]);assert.equal(h.timers.size,0);
});

test('failed 步骤可单独 retry，重读进度，failed/skipped 也算终态',async()=>{
  for(const stage of ['notes','classify']) {
    let retried=false;
    const h=harness(c=>c.url.endsWith('/retry')?(retried=true,response({status:'ok'})):
      c.url.includes('/jobs/')?response(retried?jobs('ok','skipped'):{notes:{status:stage==='notes'?'failed':'ok',reason:'失败原因'},classify:{status:stage==='classify'?'failed':'skipped',reason:'归类原因'}}):null);
    await h.added();assert.equal(h.timers.size,0);assert.match(h.text(),/失败原因/);await h.click('retry');
    assert.deepEqual(h.calls.find(c=>c.url.endsWith('/retry')).body,{paper_id:PAPER,stage});assert.equal(h.timers.size,0);h.close();
  }
});

test('关闭、重开和切换论文都停止旧轮询；晚到的作业响应不创建计时器',async()=>{
  const pending=deferred();let polls=0;
  const h=harness(c=>c.url.includes('/jobs/')?(++polls===1?response(jobs()):pending.promise):null);
  await h.added();const oldTimer=[...h.timers.values()][0];h.timers.clear();oldTimer.fn();await settle();
  h.close();pending.resolve(response(jobs()));await settle();assert.equal(h.timers.size,0);
  h.open();assert.equal(h.input().value,'');assert.equal(h.doc.querySelectorAll('.pa-overlay').length,1);h.close();
  const x=harness();await x.added();x.open();assert.equal(x.timers.size,0);assert.equal(x.input().value,'');x.close();
  // 真执行 Papers.openPaper 验证外部切篇也关闭对话框。
  const y=harness();await y.added();const p=loadPapersDom([]);p.win.PaperAdd=y.window.PaperAdd;
  await p.Papers.openPaper('another');assert.equal(y.timers.size,0);assert.equal(y.doc.querySelector('.pa-overlay'),null);
});

test('轮询连续失败 5 次停止，按钮恢复；成功会清零连续失败计数',async()=>{
  let polls=0;
  const h=harness(c=>c.url.includes('/jobs/')?(++polls<=5?response({detail:'读取失败'},503):response(jobs('ok','skipped'))):null);
  await h.added();for(let i=1;i<5;i++) {assert.match(h.text(),/没读到进度：读取失败/);await h.tick();}
  assert.equal(polls,5);assert.equal(h.timers.size,0);await h.click('poll');assert.equal(polls,6);assert.equal(h.timers.size,0);h.close();
  let count=0;const x=harness(c=>c.url.includes('/jobs/')?(++count===3?response(jobs()):response({detail:'暂时离线'},502)):null);
  await x.added();for(let i=0;i<5;i++) await x.tick();assert.equal(count,6);assert.equal(x.timers.size,1);x.close();
});

test('归类建议默认不勾选，仅提交勾选项和可选方向，结果逐项显示',async()=>{
  const h=harness(c=>c.url.includes('/jobs/')?response(jobs('ok','ok',{proposal_id:'prop/one'})):
    c.url.endsWith('/confirm')?response({results:[{project_id:'p1',status:'added'},{project_id:'p2',status:'exists'},{project_id:'p3',status:'failed',reason:'方向已改动'}]}):null);
  await h.added();assert.match(h.text(),/这是建议，勾选并确认后才会加入课题文献架/);
  assert.match(h.text(),/课题一／方向甲.*实际依据一.*课题二／不指定方向/);
  const boxes=h.doc.querySelectorAll('[data-pa-choice]');assert.equal(boxes.length,3);boxes.forEach(n=>assert.equal(n.checked,false));
  assert.equal(h.get('confirm').disabled,true);await h.click('confirm');assert.equal(h.calls.some(c=>c.url.endsWith('/confirm')),false);
  await h.choose(0);await h.choose(1);await h.choose(2);await h.choose(2,false);
  await h.click('confirm');const call=h.calls.find(c=>c.url.endsWith('/confirm'));
  assert.equal(call.url,'/api/paper-add/proposals/prop/one/confirm');assert.deepEqual(call.body.accept,[{project_id:'p1',direction_tag:'方向甲'},{project_id:'p2'}]);
  assert.match(call.body.request_id,/^[a-f0-9]{32}$/i);assert.match(h.text(),/p1：已加入.*p2：已存在.*p3：失败；方向已改动/);
  assert.equal(h.get('confirm'),undefined);assert.equal(h.timers.size,0);h.close();
});

test('归类先完成时，后续轮询保留勾选、焦点和同一份建议',async()=>{
  let polls=0;
  const h=harness(c=>c.url.includes('/jobs/')?response(jobs(++polls<3?'running':'ok','ok',{proposal_id:'prop'})):null);
  await h.added();await h.choose(1);const box=h.doc.querySelectorAll('[data-pa-choice]')[1];box.focus();
  await h.tick();assert.equal(h.doc.querySelectorAll('[data-pa-choice]')[1],box);assert.equal(box.checked,true);assert.equal(h.doc.activeElement,box);
  assert.equal(h.calls.filter(c=>c.method==='GET'&&c.url.includes('/proposals/')).length,1);
  await h.tick();assert.equal(h.timers.size,0);h.close();
});

test('retry HTTP 错误显示后端说明，并保留恢复进度的按钮',async()=>{
  const h=harness(c=>c.url.includes('/jobs/')?response(jobs('failed','skipped')):
    c.url.endsWith('/retry')?response({detail:'模型队列未启动'},503):null);
  await h.added();await h.click('retry');assert.match(h.text(),/操作失败：模型队列未启动/);
  assert.equal(h.timers.size,0);assert.ok(h.get('poll'));await h.click('poll');assert.equal(h.timers.size,0);h.close();
});

test('重试速览不丢弃在途建议；重试归类丢弃旧建议响应，即使 id 相同',async()=>{
  const pending=deferred();let retried=false;
  const h=harness(c=>c.url.includes('/jobs/')?response(jobs(retried?'running':'failed','ok',{proposal_id:'prop'})):
    c.url.endsWith('/retry')?(retried=true,response({status:'ok'})):
      c.method==='GET'&&c.url.includes('/proposals/')?pending.promise:null);
  await h.added();await h.click('retry');pending.resolve(response(proposal()));await settle();assert.ok(h.get('confirm'));h.close();assert.equal(h.timers.size,0);
  const old=deferred();let polls=0,reads=0;
  const x=harness(c=>c.url.includes('/jobs/')?response(++polls===2?jobs('running','failed'):jobs(polls>=3?'ok':'running','ok',{proposal_id:'same'})):
    c.method==='GET'&&c.url.includes('/proposals/')?(++reads===1?old.promise:response(proposal({assignments:[{project_id:'new',project_title:'新建议',reason:'新依据'}]}))):null);
  await x.added();await x.tick();await x.click('retry');old.resolve(response(proposal({none_reason:'旧响应不可出现'})));await settle();
  assert.match(x.text(),/新建议.*新依据/);assert.doesNotMatch(x.text(),/旧响应不可出现/);assert.equal(x.timers.size,0);x.close();
});

test('none_reason、dropped、都不归和已决定建议只读',async()=>{
  const h=harness(c=>c.url.includes('/jobs/')?response(jobs('ok','ok',{proposal_id:'prop'})):
    c.method==='GET'&&c.url.includes('/proposals/')?response(proposal({none_reason:'主题不符',dropped:[{reason:'课题已删除'}]})):null);
  await h.added();assert.match(h.text(),/模型认为不属于任何课题：主题不符/);assert.match(h.text(),/课题已删除/);
  await h.click('dismiss');assert.equal(h.calls.find(c=>c.url.endsWith('/dismiss')).method,'POST');assert.equal(h.get('confirm'),undefined);assert.equal(h.doc.querySelectorAll('[data-pa-choice]').length,0);h.close();
  for(const status of ['confirmed','dismissed','expired']) {
    const x=harness(c=>c.url.includes('/jobs/')?response(jobs('ok','ok',{proposal_id:'prop'})):
      c.method==='GET'&&c.url.includes('/proposals/')?response(proposal({status,results:[{project_id:'p1',status:'exists'}]})):null);
    await x.added();assert.equal(x.get('confirm'),undefined);assert.equal(x.get('dismiss'),undefined);assert.equal(x.doc.querySelectorAll('[data-pa-choice]').length,0);assert.match(x.text(),/p1：已存在/);x.close();
  }
});

test('建议读取错误可重试；确认和 dismiss 错误显示 detail 且仍可操作',async()=>{
  let reads=0;
  const h=harness(c=>c.url.includes('/jobs/')?response(jobs('ok','ok',{proposal_id:'prop'})):
    c.method==='GET'&&c.url.includes('/proposals/')&&++reads===1?response({detail:'建议库不可读'},503):
      /\/(confirm|dismiss)$/.test(c.url)?response({detail:'建议版本冲突'},422):null);
  await h.added();assert.match(h.text(),/没读到归类建议：建议库不可读/);await h.click('proposal');await h.choose(0);await h.click('confirm');
  assert.match(h.text(),/建议版本冲突/);assert.equal(h.get('confirm').disabled,false);
  await h.click('dismiss');assert.match(h.text(),/建议版本冲突/);assert.ok(h.get('dismiss'));h.close();
});

test('Esc、遮罩、Tab 焦点环与关闭后的焦点恢复',async()=>{
  const h=harness();h.open();assert.equal(h.doc.activeElement,h.input());
  const close=h.get('close'),pdf=h.get('pdf');pdf.focus();let prevented=false;
  await pdf.emit('keydown',{key:'Tab',preventDefault(){prevented=true;}});assert.equal(prevented,true);assert.equal(h.doc.activeElement,close);
  await close.emit('keydown',{key:'Tab',shiftKey:true});assert.equal(h.doc.activeElement,pdf);
  await pdf.emit('keydown',{key:'Escape'});assert.equal(h.doc.querySelector('.pa-overlay'),null);assert.equal(h.doc.activeElement,h.trigger);
  h.open();await h.doc.querySelector('.pa-overlay').emit('click');assert.equal(h.doc.activeElement,h.trigger);assert.equal(h.timers.size,0);
});

test('关闭后晚到的 resolve/commit 不覆盖新输入页或启动轮询',async()=>{
  for(const endpoint of ['resolve','commit']) {
    const d=deferred();const h=harness(c=>c.url.endsWith('/'+endpoint)?d.promise:null);
    h.open();if(endpoint==='commit')await h.submit();
    const pending=endpoint==='resolve'?h.submit():h.click('add');await settle();h.open();
    d.resolve(response(endpoint==='resolve'?{candidates:[candidate],notes:[]}:{result:'added',paper_id:PAPER}));await pending;
    assert.equal(h.input().value,'');assert.equal(h.get('add'),undefined);assert.equal(h.timers.size,0);h.close();
  }
});

test('index 在 papers.js 前且只加载一次 paper-add.js',()=>{
  const index=readFileSync(new URL('../index.html',import.meta.url),'utf8');
  const tag='<script src="/static/js/paper-add.js" defer></script>';
  assert.equal(index.split(tag).length-1,1);assert.ok(index.indexOf(tag)<index.indexOf('<script src="/static/js/papers.js" defer></script>'));
});
