import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import {readFileSync} from 'node:fs';
import {Element,walk} from './helpers/workflow-dom.mjs';

import { ensureUtilInContext } from './helpers/load-util.mjs';
const read=name=>readFileSync(new URL('../js/'+name+'.js',import.meta.url),'utf8');
const response=(data,status=200)=>({ok:status>=200&&status<300,status,json:async()=>structuredClone(data)});
const deferred=()=>{let resolve;const promise=new Promise(r=>{resolve=r;});return {promise,resolve};};
const settle=async()=>{for(let i=0;i<12;i++)await new Promise(r=>setImmediate(r));};
const provenance={version:'quick@v2',note:'input_chars=9000;input_used=6000;truncated=0;source=chunks'};
const quick={kind:'four-part',content_json:{tldr:'速览总结',method:'速览方法'},provenance};
const deep={kind:'deep-dive',content:'## 一、研究背景\n精读正文',provenance:{...provenance,version:'deep@v3'}};

// 复用能移动节点的共用 DOM；本文件补充生产点击委托用到的属性读取。
Element.prototype.getAttribute=function(key){
  if(key.startsWith('data-'))return this.dataset[key.slice(5).replace(/-([a-z])/g,(_,c)=>c.toUpperCase())]??null;
  return this[key]??null;
};
Element.prototype.focus=function(){this.focused=true;};

function harness(override=()=>null) {
  const document=new Element('document');document.body=new Element('body');document.appendChild(document.body);
  document.documentElement=new Element('html');document.createElement=tag=>new Element(tag);
  document.getElementById=id=>walk(document).find(n=>n.id===id)||null;
  document.body.innerHTML='<div id="papers-list"></div>';
  const calls=[],mounts=[];
  const window={document,console,AbortController,setTimeout,clearTimeout,setInterval,clearInterval,
    location:{hash:'',href:'http://local/',search:''},localStorage:{getItem:()=>null,setItem(){}},
    addEventListener(){},removeEventListener(){},requestAnimationFrame:()=>0,
    fetch:async(url,init={})=>{
      const call={url:String(url),method:init.method||'GET',body:init.body?JSON.parse(init.body):null};calls.push(call);
      const custom=await override(call);if(custom)return custom;
      if(call.url==='/api/research-projects')return response({projects:[{id:'p1',title:'实际课题'}]});
      if(call.url.startsWith('/api/paper-notes/'))return response({status:'ok',notes:[quick,deep]});
      if(call.url.startsWith('/api/paper-feedback'))return response(call.body?{status:'ok',user_state:{saved:'time'}}:
        {status:'ok',feedback:{[decodeURIComponent(call.url.split('ids=')[1])]:{}}});
      if(call.url.startsWith('/api/memory/notes'))return response({status:'ok',notes:[],total:0});
      if(call.url.endsWith('/digest'))return response({status:'ok',record:{state:'ok',digest:{tldr:'原有核验内容'},evidence:{verified:1,total:1}}});
      if(call.url.startsWith('/api/papers/'))return response({id:decodeURIComponent(call.url.slice('/api/papers/'.length)),title:'论文标题',authors:['实际作者'],readable:true,abstract:'原有摘要'});
      return response({papers:[],total:0,notes:[],status:'ok'});
    }};
  window.window=window;window.self=window;window.globalThis=window;
  const context=ensureUtilInContext(vm.createContext(window));
  for(const name of ['paper-notes','paper-feedback','papers'])vm.runInContext(read(name),context,{filename:name+'.js'});
  const mount=window.PaperFeedback.mount;
  window.PaperFeedback.mount=(host,opts)=>{mounts.push({host,opts});return mount(host,opts);};
  const h={window,document,calls,mounts,Papers:window.Papers,get:id=>document.getElementById(id),
    async open(id='arxiv:cs/0501001v2'){await window.Papers.openPaper(id);await settle();},
    action(name){const target=walk(document).find(n=>n.dataset.act===name);assert.ok(target,'action '+name);window.Papers.onPanelClick({target});return settle();}
  };
  return h;
}

test('标题元数据之后、原有正文之前插入反馈和两块笔记；折叠默认值正确',async()=>{
  const h=harness();await h.open();const detail=h.get('papers-detail'),reading=h.get('papers-reading');
  assert.ok(reading);assert.ok(detail.textContent.indexOf('实际作者')<detail.textContent.indexOf('速览'));
  assert.ok(detail.textContent.indexOf('精读')<detail.textContent.indexOf('原有摘要'));
  const sections=reading.querySelectorAll('details');assert.equal(sections.length,2);
  assert.equal(sections[0].open,true);assert.equal(sections[1].open,false);
  assert.equal(sections[0].querySelector('summary').textContent,'速览');assert.equal(sections[1].querySelector('summary').textContent,'精读');
  assert.doesNotMatch(detail.textContent,/生成精读/);
});

test('真实反馈模块挂载，projects 读取一次；重绘保留节点、折叠和菜单',async()=>{
  const h=harness();await h.open();assert.equal(h.mounts.length,1);
  assert.equal(h.mounts[0].opts.paperId,'arxiv:cs/0501001v2');assert.equal(typeof h.mounts[0].opts.onChange,'function');
  assert.deepEqual(JSON.parse(JSON.stringify(h.mounts[0].opts.projects)),[{id:'p1',title:'实际课题'}]);
  assert.ok(h.calls.some(c=>c.url.startsWith('/api/paper-feedback?ids=arxiv%3Acs%2F0501001v2')));
  const reading=h.get('papers-reading'),details=reading.querySelectorAll('details');details[0].open=false;details[1].open=true;
  const feedback=h.get('papers-reading-feedback');const projects=walk(feedback).find(n=>n.dataset.pfAction==='projects');await projects.emit('click');
  await h.action('digest');assert.equal(h.get('papers-reading'),reading);assert.equal(h.mounts.length,1);
  assert.equal(details[0].open,false);assert.equal(details[1].open,true);assert.ok(feedback.querySelector('.pf-menu'));
  assert.equal(h.calls.filter(c=>c.url==='/api/research-projects').length,1);
  assert.equal(h.calls.filter(c=>c.url.startsWith('/api/paper-notes/')).length,1);
});

test('projects 读取失败传 []；反馈仍可用，笔记和其余详情照常',async()=>{
  const h=harness(c=>c.url==='/api/research-projects'?response({detail:'离线'},503):null);await h.open();
  assert.equal(h.mounts.length,1);assert.equal(h.mounts[0].opts.projects.length,0);
  assert.match(h.get('papers-reading-feedback').textContent,/还没有课题/);
  assert.match(h.get('papers-reading-quick').textContent,/速览总结/);assert.match(h.get('papers-detail').textContent,/论文标题.*原有摘要/);
});

test('速览与精读成功：真用 PaperNotes 呈现 content/provenance，旧版仅计数',async()=>{
  const h=harness(c=>c.url.startsWith('/api/paper-notes/')?response({status:'ok',notes:[quick,deep,
    {...quick,content_json:{tldr:'旧速览不可混入'}},{...deep,content:'旧精读不可混入'}]}):null);await h.open();
  const q=h.get('papers-reading-quick'),d=h.get('papers-reading-deep');
  assert.match(q.textContent,/提示词版本 quick@v2.*还有 1 个更早的版本.*速览总结.*方法【作者】速览方法/);
  assert.match(q.textContent,/读了正文前 6000 字，共 9000 字/);
  assert.match(d.textContent,/提示词版本 deep@v3.*还有 1 个更早的版本.*精读正文/);
  assert.ok(d.querySelector('.pn-toc'));assert.doesNotMatch(q.textContent+d.textContent,/不可混入/);
});

test('两块笔记分别显示读取中、缺失和已有状态',async()=>{
  for(const notes of [[],[quick],[deep]]) {
    const pending=deferred();const h=harness(c=>c.url.startsWith('/api/paper-notes/')?pending.promise:null);
    await h.open();assert.equal(h.get('papers-reading-quick').textContent,'读取笔记中…');assert.equal(h.get('papers-reading-deep').textContent,'读取笔记中…');
    pending.resolve(response({status:'ok',notes}));await settle();
    assert.match(h.get('papers-reading-quick').textContent,notes.includes(quick)?/速览总结/:/这篇还没有速览/);
    assert.match(h.get('papers-reading-deep').textContent,notes.includes(deep)?/精读正文/:/这篇还没有精读/);
    assert.doesNotMatch(h.get('papers-detail').textContent,/生成精读/);
  }
});

test('接口只返回最新笔记时，使用 older_versions 传递历史版本数',async()=>{
  const h=harness(c=>c.url.startsWith('/api/paper-notes/')?response({status:'ok',notes:[{...quick,older_versions:3},{...deep,older_versions:2}]}):null);
  await h.open();assert.match(h.get('papers-reading-quick').textContent,/还有 3 个更早的版本/);
  assert.match(h.get('papers-reading-deep').textContent,/还有 2 个更早的版本/);
});

test('unavailable、HTTP/网络错误和坏载荷仅使笔记降级，原因转义',async()=>{
  for(const fail of [()=>response({status:'unavailable',reason:'<script>数据库忙</script>',notes:[]}),
    ()=>response({detail:'权限不足'},503),()=>{throw Error('网络断开');},()=>response({status:'ok',notes:null})]) {
    const h=harness(c=>c.url.startsWith('/api/paper-notes/')?fail():null);await h.open();
    assert.match(h.get('papers-reading-quick').textContent,/笔记库不可用：/);assert.match(h.get('papers-reading-deep').textContent,/笔记库不可用：/);
    assert.match(h.get('papers-detail').textContent,/论文标题.*原有摘要/);assert.equal(h.document.querySelector('script'),null);
  }
});

test('切篇时 A 的晚到笔记与课题响应不挂到 B；重复打开同一篇也隔离',async()=>{
  for(const sameId of [false,true]) {
    const oldNotes=deferred(),oldProjects=deferred();let notesCalls=0,projectsCalls=0;
    const h=harness(c=>c.url.startsWith('/api/paper-notes/')?(++notesCalls===1?oldNotes.promise:response({status:'ok',notes:[{...quick,content_json:{tldr:'当前笔记'}}]})):
      c.url==='/api/research-projects'?(++projectsCalls===1?oldProjects.promise:response({projects:[]})):null);
    await h.open('A');await h.open(sameId?'A':'B');const current=h.get('papers-reading');
    oldNotes.resolve(response({status:'ok',notes:[{...quick,content_json:{tldr:'旧响应不能出现'}}]}));oldProjects.resolve(response({projects:[{id:'old',title:'旧课题'}]}));await settle();
    assert.equal(h.get('papers-reading'),current);assert.match(h.get('papers-reading-quick').textContent,/当前笔记/);
    assert.doesNotMatch(h.get('papers-detail').textContent,/旧响应不能出现|旧课题/);assert.equal(h.mounts.length,1);
  }
});

test('返回列表后晚到的笔记不恢复详情',async()=>{
  const pending=deferred();const h=harness(c=>c.url.startsWith('/api/paper-notes/')?pending.promise:null);await h.open();
  h.Papers.closeDetail();pending.resolve(response({status:'ok',notes:[quick,deep]}));await settle();
  assert.equal(h.Papers.lib.detailId,'');assert.equal(h.get('papers-detail').style.display,'none');
  assert.equal(h.get('papers-reading'),null);
});

test('核验解读文案及提示；点击行为、接口和原有核验渲染保持不变',async()=>{
  const h=harness();await h.open();const n=walk(h.document).find(n=>n.dataset.act==='digest');assert.equal(n.textContent,'核验解读');
  assert.match(h.get('papers-detail').textContent,/逐字引句核验，字段与速览不同/);await h.action('digest');
  const request=h.calls.find(c=>c.url.endsWith('/digest'));assert.equal(request.method,'POST');assert.deepEqual(request.body,{});
  assert.match(h.get('papers-detail').textContent,/原有核验内容/);assert.doesNotMatch(h.get('papers-detail').textContent,/生成精读/);
});

test('论文库添加入口点击调用 PaperAdd.open，切篇调用 close',async()=>{
  const h=harness();let opens=0,closes=0;h.window.PaperAdd={open:()=>opens++,close:()=>closes++};
  await h.open();assert.equal(closes,1);const button=walk(h.document).find(n=>n.dataset.act==='paper-add');
  assert.equal(button.textContent,'＋ 添加论文');await h.action('paper-add');assert.equal(opens,1);
});
