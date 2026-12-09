// 点击生产 DOM、核对真实请求与保存回执；不把点击卡片当作阅读。
import {readFileSync} from 'node:fs';
import vm from 'node:vm';
import test from 'node:test';
import assert from 'node:assert/strict';
import {Element,walk} from './helpers/workflow-dom.mjs';
import { ensureUtilInContext } from './helpers/load-util.mjs';
const source=readFileSync(process.env.PAPER_HISTORY_CLIENT_SOURCE || new URL('../js/proactive-client.js',import.meta.url),'utf8');
const BASE='/api/proactive/paper-scans', READ='/api/paper-feedback', LEGACY_READ='/api/proactive/paper-reading', ALERTS='/api/proactive/paper-alerts';
const FIRST='a'.repeat(32), SECOND='b'.repeat(32), THIRD='c'.repeat(32), PAPER='arxiv:1706.03762v1';
const response=(data,status=200)=>({ok:status<300&&status>=200,status,json:async()=>structuredClone(data),text:async()=>JSON.stringify(data)});
const settle=()=>new Promise(r=>setImmediate(r));
const deferred=()=>{let resolve;const promise=new Promise(r=>resolve=r);return {promise,resolve};};
const reading=(is_read=false,revision=0)=>({status:'ok',is_read,revision,marked_at:revision?123:null});
const job=(id=SECOND,fields={})=>({id,request_id:id,state:'succeeded',phase:'finished',analyze:false,source:'manual',
  reason:'实际完成',completed:1,total:1,paper_count:1,result_status:'ok',started_at:123,...fields});
const payload=(id=FIRST,fields={})=>({status:'ok',scan_id:id,date:'2026-10-11',analysis_status:'not_requested',
  alerts:[{id:PAPER,title:id===FIRST?'第一篇快照':'第二篇快照',status:'read',reading:reading()}],subscriptions:[],reading_status:'ok',...fields});

async function harness(handler=()=>{}){
  const doc=new Element('document'),root=new Element();root.id='proactive-list';doc.appendChild(root);
  doc.getElementById=id=>walk(doc).find(n=>n.id===id)||null;
  const requests=[],timers=new Map();let nextTimer=0;
  let userState={};
  const fetch=async(url,options={})=>{
    requests.push({url,options});const supplied=await handler(url,options);if(supplied)return supplied;
    if(url.startsWith(READ+'?'))return response({status:'ok',feedback:{[PAPER]:userState}});
    if(url===READ){userState={read:JSON.parse(options.body).on?'saved':null};return response({status:'ok',user_state:userState});}
    if(url==='/api/research-projects')return response({status:'ok',projects:[]});
    if(url===BASE)return response({status:'ok',job:null});
    if(url.startsWith(BASE+'/history'))return response({status:'ok',items:[job(SECOND),job(FIRST)],next_cursor:null});
    if(url===ALERTS)return response(payload());
    if(url===BASE+'/'+FIRST+'/papers')return response(payload(FIRST));
    if(url===BASE+'/'+SECOND+'/papers')return response(payload(SECOND));
    if(url==='/api/proactive/paper-subscriptions')return response({status:'ok',revision:'1'.repeat(64),active_count:1,
      subscriptions:[{name:'我的方向',keywords:'retrieval',categories:[],max_results:5,enabled:true}],notice:'保存不扫描'});
    if(url==='/api/proactive/task-reminders/due')return response({status:'ok',tasks:[]});
    throw Error('未提供请求：'+url);
  };
  const win={setInterval:()=>1};
  const context=ensureUtilInContext(vm.createContext({window:win,document:doc,fetch,AbortController,console,crypto:{randomUUID:()=>THIRD},
    setTimeout:(fn,ms)=>{const id=++nextTimer;timers.set(id,{fn,ms});return id;},clearTimeout:id=>timers.delete(id)}));
  for(const name of ['paper-card','paper-feedback'])vm.runInContext(readFileSync(new URL('../js/'+name+'.js',import.meta.url),'utf8'),context);
  const mount=win.PaperFeedback.mount,rawHTML=Object.getOwnPropertyDescriptor(Element.prototype,'innerHTML');
  // 反馈条保存后会恢复键盘焦点，给装置补上浏览器的 focus。
  win.PaperFeedback.mount=(host,options)=>{
    Object.defineProperty(host,'innerHTML',{get(){return rawHTML.get.call(this);},set(html){rawHTML.set.call(this,html);for(const n of walk(this))n.focus=()=>{};}});
    return mount(host,options);
  };
  vm.runInContext(source,context);
  await doc.emit('DOMContentLoaded');await win.ProactiveClient.switchTab('papers');await settle();
  const el=id=>doc.getElementById(id),items=()=>el('proactive-items').textContent;
  const click=async(selector)=>{await doc.querySelector(selector).emit('click');await settle();};
  const select=async(id)=>{const dropdown=el('pro-scan-history');dropdown.value=id;await dropdown.emit('change');await settle();};
  const readButton=()=>doc.querySelectorAll('[data-pf-action]').find(n=>n.dataset.pfAction==='read');
  // 浏览器派发事件不等待异步监听器；否则“回执前”的断言会等在闸门上。
  const read=async()=>{readButton().emit('click');await settle();};
  return {doc,el,items,click,select,read,readButton,requests,api:win.ProactiveClient,timers};
}

test('初始未标记不采用旧 status=read；点击卡片不会改状态或写入',async()=>{
  const h=await harness();assert.equal(h.readButton().textContent,'标已读');assert.equal(h.readButton()['aria-pressed'],'false');
  await h.click('.pro-paper-item');
  assert.equal(h.requests.filter(r=>r.url===READ||r.url===LEGACY_READ).length,0);
  assert.equal(h.doc.querySelector('.pro-paper-item').className.includes(' read'),false);
  assert.equal(h.readButton()['aria-pressed'],'false');
});

test('选择真实旧快照并下载，当前扫描状态保持独立；订阅草稿保留',async()=>{
  let terminal=false;
  const h=await harness(url=>url===BASE?response({status:'ok',job:job(SECOND,{state:terminal?'succeeded':'running',phase:terminal?'finished':'scanning'})}):undefined);
  const edit=h.doc.querySelectorAll('[data-pro-sub-action]').find(b=>b.dataset.proSubAction==='edit');await edit.emit('click');
  h.el('pro-sub-keywords').value='我的未提交方向';
  await h.select(FIRST);assert.match(h.items(),/历史扫描快照.*第一篇快照/s);
  assert.match(h.el('pro-paper-scan').textContent,/正在扫描/);
  const download=h.el('pro-paper-history').querySelector('a');assert.equal(download.href,BASE+'/'+FIRST+'/result');
  terminal=true;await h.api.loadPaperScan();await settle();
  assert.match(h.el('pro-paper-scan').textContent,/扫描完成/);
  assert.equal(h.el('pro-scan-history').value,FIRST);assert.match(h.items(),/第一篇快照/);
  assert.equal(h.el('pro-sub-keywords').value,'我的未提交方向');
  await h.select('');assert.match(h.items(),/最近保存的扫描结果/);
});

test('晚到的旧快照不能覆盖之后选中的快照',async()=>{
  const gate=deferred();
  const h=await harness(url=>url===BASE+'/'+FIRST+'/papers'?gate.promise:undefined);
  await h.select(FIRST);await h.select(SECOND);assert.match(h.items(),/第二篇快照/);
  gate.resolve(response(payload(FIRST)));await settle();
  assert.equal(h.el('pro-scan-history').value,SECOND);assert.match(h.items(),/第二篇快照/);assert.doesNotMatch(h.items(),/第一篇快照/);
});

test('错误快照身份和读取失败不能显示为零篇或复用旧论文',async()=>{
  const h=await harness(url=>url===BASE+'/'+SECOND+'/papers'?response(payload(FIRST)):undefined);
  await h.select(SECOND);assert.match(h.items(),/加载失败.*快照不一致/);
  assert.doesNotMatch(h.items(),/没有新论文|第一篇快照|保存了 0/);
});

test('明确操作到反馈回执之间禁止重复，不提前标已读；核对论文和状态请求',async()=>{
  const gate=deferred();let body;
  const h=await harness((url,opts)=>{if(url===READ){body=JSON.parse(opts.body);return gate.promise;}});
  await h.read();assert.deepEqual(body,{paper_id:PAPER,state:'read',on:true});
  assert.equal(h.readButton()['aria-pressed'],'false');assert.equal(h.readButton().disabled,true);
  await h.read();assert.equal(h.requests.filter(r=>r.url===READ).length,1);
  gate.resolve(response({status:'ok',user_state:{read:'saved'}}));await settle();
  assert.equal(h.readButton().textContent,'已读');assert.equal(h.readButton()['aria-pressed'],'true');
  assert.equal(h.requests.some(r=>r.url===LEGACY_READ),false);
});

test('旧页面的保存回执不会重绘刚选中的另一次扫描',async()=>{
  let saved=false;const gate=deferred();const h=await harness(url=>{
    if(url===READ)return gate.promise;
    if(url.startsWith(READ+'?'))return response({status:'ok',feedback:{[PAPER]:saved?{read:'saved'}:{}}});
  });
  await h.read();await h.select(SECOND);
  saved=true;gate.resolve(response({status:'ok',user_state:{read:'saved'}}));await settle();
  assert.match(h.items(),/第二篇快照/);assert.doesNotMatch(h.items(),/第一篇快照/);
  assert.equal(h.el('pro-scan-history').value,SECOND);
  assert.equal(h.readButton()['aria-pressed'],'false');assert.equal(h.readButton().disabled,false);
  await h.click('[data-pro-reading-refresh]');assert.equal(h.readButton()['aria-pressed'],'true');
});

test('超时或丢失阅读回执不自动重发；重读确认实际已保存记录',async()=>{
  let saved=false;const h=await harness((url,opts)=>{
    if(url===READ){saved=true;return new Promise((_,reject)=>opts.signal.addEventListener('abort',()=>reject(Error('请求超时'))));}
    if(url.startsWith(READ+'?'))return response({status:'ok',feedback:{[PAPER]:saved?{read:'saved'}:{}}});
  });
  await h.read();const timer=[...h.timers.values()].find(t=>t.ms===8000);assert.ok(timer);
  timer.fn();await settle();assert.match(h.items(),/没保存：请求超时/);assert.equal(h.readButton()['aria-pressed'],'false');
  assert.equal(h.requests.filter(r=>r.url===READ).length,1);
  await h.click('[data-pro-reading-refresh]');assert.equal(h.readButton()['aria-pressed'],'true');
});

test('从未扫描不冒充已保存的旧版结果',async()=>{
  const h=await harness(url=>url===ALERTS?response({status:'never_scanned',alerts:[],subscriptions:[]}):undefined);
  assert.match(h.items(),/还没跑过每日论文扫描/);assert.doesNotMatch(h.items(),/保存的扫描结果|旧版结果/);
});

for(const failure of ['missing-state','malformed-state','409','503'])test('反馈保存 '+failure+' 未确认，重读后才采用数据库状态',async()=>{
  let saved=false;
  const h=await harness((url)=>{
    if(url===READ){saved=true;
      if(failure==='409'||failure==='503')return response({detail:'保存失败 <img src=x>'},Number(failure));
      return response({status:'ok',...(failure==='malformed-state'?{user_state:[]}:{} )});
    }
    if(url.startsWith(READ+'?'))return response({status:'ok',feedback:{[PAPER]:saved?{read:'saved'}:{}}});
  });
  await h.read();assert.match(h.items(),/没保存|保存失败/);
  assert.equal(h.readButton()['aria-pressed'],'false');assert.equal(h.readButton().disabled,false);
  assert.equal(h.requests.filter(r=>r.url===READ).length,1);assert.equal(h.doc.querySelectorAll('img').length,0);
  await h.click('[data-pro-reading-refresh]');assert.equal(h.readButton()['aria-pressed'],'true');assert.doesNotMatch(h.items(),/没保存|保存失败/);
});

test('阅读数据库不可用时仍展示真实论文，不假称未读或已读',async()=>{
  const h=await harness(url=>url===ALERTS?response(payload(FIRST,{reading_status:'unavailable',reading_reason:'DB <img src=x>',
    alerts:[{id:PAPER,title:'真实论文',reading:null,status:'read'}]})):undefined);
  assert.match(h.items(),/真实论文/);assert.equal(h.doc.querySelector('[data-pro-paper-read]'),null);
  assert.match(h.items(),/当前阅读状态未确认/);assert.doesNotMatch(h.items(),/已标记已读|未标记/);
  assert.equal(h.readButton()['aria-pressed'],'false');assert.equal(h.doc.querySelectorAll('img').length,0);
});

test('历史分页使用后端游标，追加历史不改变所选快照；故障不制造空历史',async()=>{
  let fail=false;
  const h=await harness(url=>{
    if(url.includes('/history'))return fail?response({detail:'disk error'},503):response({status:'ok',
      items:url.includes('before=21')?[job(THIRD)]:[job(SECOND),job(FIRST)],next_cursor:url.includes('before=21')?null:21});
  });
  await h.select(FIRST);await h.click('[data-pro-history-action]'); // refresh
  const more=h.doc.querySelectorAll('[data-pro-history-action]').find(b=>b.dataset.proHistoryAction==='more');await more.emit('click');await settle();
  assert.ok(h.requests.some(r=>r.url===BASE+'/history?limit=20&before=21'));
  assert.ok(h.el('pro-scan-history').children.some(o=>o.value===THIRD));assert.equal(h.el('pro-scan-history').value,FIRST);
  fail=true;await h.api.loadPaperHistory();assert.match(h.el('pro-paper-history').textContent,/历史读取失败/);
  assert.doesNotMatch(h.el('pro-paper-history').textContent,/尚无扫描任务记录/);assert.match(h.items(),/第一篇快照/);
});
