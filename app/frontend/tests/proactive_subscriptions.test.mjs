// 走生产客户端的真实 DOM 事件；网络等待、错误回执、旧响应与输入打码不由桩代办。
import {readFileSync} from 'node:fs';
import vm from 'node:vm';
import test from 'node:test';
import assert from 'node:assert/strict';
import {Element,walk} from './helpers/workflow-dom.mjs';

import { ensureUtilInContext } from './helpers/load-util.mjs';
const source=readFileSync(process.env.PAPER_SUBSCRIPTIONS_CLIENT_SOURCE || new URL('../js/proactive-client.js',import.meta.url),'utf8');
const SUBSCRIPTIONS_URL='/api/proactive/paper-subscriptions';
const empty=()=>({status:'ok',revision:'a'.repeat(64),subscriptions:[],active_count:0,notice:'保存不立即扫描；应用关闭期间不扫描。'});
const item=()=>({name:'我的研究',keywords:'dense retrieval',categories:['cs.IR'],max_results:5,enabled:true});
const response=(body,status=200)=>({ok:status>=200&&status<300,status,json:async()=>structuredClone(body),text:async()=>JSON.stringify(body)});
const settle=()=>new Promise(resolve=>setImmediate(resolve));
const deferred=()=>{let resolve;const promise=new Promise(r=>resolve=r);return {promise,resolve};};

async function harness(handler){
  const doc=new Element('document');const root=new Element();root.id='proactive-list';doc.appendChild(root);
  doc.getElementById=id=>walk(doc).find(n=>n.id===id)||null;
  const requests=[];
  const fetch=async(url,options={})=>{
    requests.push({url,options});
    if(url===SUBSCRIPTIONS_URL||String(url).startsWith(SUBSCRIPTIONS_URL+'/'))return handler(url,options);
    if(url==='/api/proactive/paper-alerts')return response({status:'never_scanned',alerts:[],subscriptions:[],reason:'还没扫描'});
    if(url==='/api/proactive/task-reminders/due')return response({status:'ok',tasks:[]});
    throw Error('测试未提供请求：'+url);
  };
  const win={setInterval:()=>1};const context={window:win,document:doc,fetch,console,setTimeout,clearTimeout,AbortController};
  vm.runInContext(source, ensureUtilInContext(context));
  await doc.emit('DOMContentLoaded');await win.ProactiveClient.switchTab('papers');await settle();
  return {doc,api:win.ProactiveClient,requests,el:id=>doc.getElementById(id),
    button:action=>doc.querySelectorAll('[data-pro-sub-action]').find(b=>b.dataset.proSubAction===action)};
}

test('实际新增事件提交严格字段和读取时版本；保存不猜测已扫描',async()=>{
  let saved;
  const h=await harness((url,options)=>{
    if(options.method==='POST'){
      saved=JSON.parse(options.body);
      return response({...empty(),revision:'b'.repeat(64),subscriptions:[item()],active_count:1});
    }
    return response(empty());
  });
  await h.button('new').emit('click');
  h.el('pro-sub-name').value='我的研究';h.el('pro-sub-keywords').value=' dense retrieval ';
  h.el('pro-sub-categories').value='cs.IR, cs.IR';h.el('pro-sub-max').value='5';
  assert.equal(h.el('pro-sub-enabled').checked,true);
  await h.el('pro-subscription-form').emit('submit');await settle();
  assert.deepEqual(saved,{...item(),revision:'a'.repeat(64)});
  assert.match(h.el('pro-paper-subscriptions').textContent,/订阅已保存；尚未触发新扫描/);
  assert.equal(h.el('pro-subscription-form'),null);
  assert.match(h.el('proactive-items').textContent,/还没跑过/);
  assert.equal(h.requests.filter(r=>['POST','PUT'].includes(r.options.method)).length,1);
});

test('待回执时不能重复提交或先报已保存',async()=>{
  const gate=deferred();const h=await harness((url,options)=>options.method==='PUT'?gate.promise:response({...empty(),subscriptions:[item()],active_count:1}));
  await h.button('toggle').emit('click');await settle();
  assert.equal(h.button('toggle').disabled,true);
  await h.button('toggle').emit('click');
  assert.equal(h.requests.filter(r=>r.options.method==='PUT').length,1);
  assert.match(h.el('pro-paper-subscriptions').textContent,/回执确认前不能判断/);
  gate.resolve(response({...empty(),revision:'b'.repeat(64),subscriptions:[{...item(),enabled:false}],active_count:0}));await settle();
  assert.match(h.el('pro-paper-subscriptions').textContent,/已暂停/);
  assert.match(h.button('toggle').textContent,/恢复扫描/);
});

test('409 保留真实未提交编辑和原版本，不伪造保存成功',async()=>{
  let sent;const h=await harness((url,options)=>{
    if(options.method==='PUT'){sent=JSON.parse(options.body);return response({detail:'订阅已变化，本次没有保存'},409);}
    return response({...empty(),subscriptions:[item()],active_count:1});
  });
  await h.button('edit').emit('click');assert.equal(h.el('pro-sub-name').readOnly,true);
  h.el('pro-sub-keywords').value='我的未提交新方向';
  await h.el('pro-subscription-form').emit('submit');await settle();
  assert.equal(h.el('pro-sub-keywords').value,'我的未提交新方向');
  assert.equal(sent.revision,'a'.repeat(64));
  assert.match(h.el('pro-paper-subscriptions').textContent,/保存未确认.*订阅已变化/);
  assert.doesNotMatch(h.el('pro-paper-subscriptions').textContent,/订阅已保存/);
});

test('读取失败是未知；不制造空配置、默认研究兴趣或新增按钮',async()=>{
  const h=await harness(()=>response({detail:'JSON 损坏'},503));
  assert.match(h.el('pro-paper-subscriptions').textContent,/读取失败.*不能据此判断没有订阅/);
  assert.equal(h.button('new'),undefined);assert.ok(h.button('refresh'));
});

test('配置字段只显示文本，不能变成图片；列表与旧扫描结果分开',async()=>{
  const h=await harness(()=>response({...empty(),subscriptions:[{...item(),keywords:'<img src=x onerror=alert(1)>'}],active_count:1}));
  assert.equal(h.doc.querySelectorAll('img').length,0);
  assert.match(h.el('pro-paper-subscriptions').textContent,/<img src=x/);
  assert.match(h.el('pro-paper-subscriptions').textContent,/当前本机订阅/);
  assert.match(h.el('pro-paper-subscriptions').textContent,/上次扫描快照/);
});

test('较早的配置响应不能覆盖后发响应',async()=>{
  const gate=deferred();let n=0;
  const h=await harness(()=>++n===1?gate.promise:response({...empty(),subscriptions:[item()],active_count:1}));
  await h.api.loadSubscriptions();
  gate.resolve(response(empty()));await settle();
  assert.match(h.el('pro-paper-subscriptions').textContent,/我的研究/);
});

test('错误保存回执不猜测成功，编辑继续保留',async()=>{
  const h=await harness((url,options)=>options.method==='POST'?response({...empty(),revision:'b'.repeat(64)}):response(empty()));
  await h.button('new').emit('click');h.el('pro-sub-name').value='我的研究';h.el('pro-sub-keywords').value='dense retrieval';h.el('pro-sub-categories').value='cs.IR';
  await h.el('pro-subscription-form').emit('submit');await settle();
  assert.match(h.el('pro-paper-subscriptions').textContent,/回执与提交的订阅不一致/);
  assert.equal(h.el('pro-sub-name').value,'我的研究');
});

test('重读配置不能替未提交编辑换成新版本以绕过冲突',async()=>{
  let reads=0,sent;
  const h=await harness((url,options)=>{
    if(options.method==='PUT'){sent=JSON.parse(options.body);return response({detail:'订阅已变化'},409);}
    return response({...empty(),revision:(++reads===1?'a':'b').repeat(64),subscriptions:[item()],active_count:1});
  });
  await h.button('edit').emit('click');h.el('pro-sub-keywords').value='未提交内容';
  await h.el('pro-sub-keywords').emit('input');
  await h.api.loadSubscriptions();
  assert.equal(h.el('pro-sub-keywords').value,'未提交内容');
  await h.el('pro-subscription-form').emit('submit');await settle();
  assert.equal(sent.revision,'a'.repeat(64));
  assert.equal(h.el('pro-sub-keywords').value,'未提交内容');
});
