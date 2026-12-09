// 生产 DOM 事件与网络回执；不复制扫描客户端的状态机。
import {readFileSync} from 'node:fs';
import vm from 'node:vm';
import test from 'node:test';
import assert from 'node:assert/strict';
import {Element,walk} from './helpers/workflow-dom.mjs';

import { ensureUtilInContext } from './helpers/load-util.mjs';
const components=['paper-card','paper-feedback'].map(name=>readFileSync(new URL('../js/'+name+'.js',import.meta.url),'utf8')).join('\n');
const source=readFileSync(process.env.PAPER_SCANS_CLIENT_SOURCE || new URL('../js/proactive-client.js',import.meta.url),'utf8');
const SCAN_URL='/api/proactive/paper-scans', SUB='/api/proactive/paper-subscriptions';
const response=(body,status=200)=>({ok:status>=200&&status<300,status,json:async()=>structuredClone(body),text:async()=>JSON.stringify(body)});
const settle=()=>new Promise(resolve=>setImmediate(resolve));
const deferred=()=>{let resolve;const promise=new Promise(r=>resolve=r);return {promise,resolve};};
const job=(fields={})=>({id:'b'.repeat(32),request_id:'1'.padStart(32,'0'),state:'queued',phase:'queued',
  analyze:false,force:true,reason:'尚未查询',completed:0,total:0,paper_count:0,source:'manual',
  current_subscription:'',result_status:null,analysis_status:'not_requested',...fields});
const subscriptions=(revision='a'.repeat(64))=>({status:'ok',revision,active_count:1,subscriptions:[{
  name:'我的方向',keywords:'dense retrieval',categories:['cs.IR'],max_results:5,enabled:true}],notice:'保存不触发扫描'});

async function harness(handler){
  const doc=new Element('document'),root=new Element();root.id='proactive-list';doc.appendChild(root);
  doc.getElementById=id=>walk(doc).find(n=>n.id===id)||null;
  const requests=[],timers=new Map();let token=0,nextTimer=0;
  const fetch=async(url,options={})=>{
    requests.push({url,options});
    const supplied=await handler(url,options);
    if(supplied)return supplied;
    if(url===SCAN_URL)return response({status:'ok',job:null});
    if(url===SUB)return response(subscriptions());
    if(url==='/api/proactive/paper-alerts')return response({status:'never_scanned',alerts:[],subscriptions:[]});
    if(url==='/api/proactive/task-reminders/due')return response({status:'ok',tasks:[]});
    throw Error('测试未提供请求：'+url);
  };
  const win={setInterval:()=>1};
  const context={window:win,document:doc,fetch,console,AbortController,crypto:{randomUUID:()=> (++token).toString(16).padStart(32,'0')},
    setTimeout:(fn,ms)=>{const id=++nextTimer;timers.set(id,{fn,ms});return id;},clearTimeout:id=>timers.delete(id)};
  vm.runInContext(components+source, ensureUtilInContext(context));await doc.emit('DOMContentLoaded');
  await win.ProactiveClient.switchTab('papers');await settle();
  return {doc,api:win.ProactiveClient,requests,timers,el:id=>doc.getElementById(id),
    button:action=>doc.querySelectorAll('[data-pro-scan-action]').find(b=>b.dataset.proScanAction===action),
    text:()=>doc.getElementById('pro-paper-scan').textContent};
}

test('实际点击默认仅检索，传当前版本；回执前禁重复操作并保留真实排队状态',async()=>{
  const gate=deferred();let sent;
  const h=await harness((url,opts)=>{if(url===SCAN_URL&&opts.method==='POST'){sent=JSON.parse(opts.body);return gate.promise;}});
  assert.equal(h.el('pro-scan-analyze').checked,false);
  await h.button('start').emit('click');await settle();
  assert.deepEqual(sent,{request_id:'1'.padStart(32,'0'),force:true,analyze:false,subscription_revision:'a'.repeat(64)});
  assert.equal(h.button('start').disabled,true);assert.equal(h.el('pro-scan-analyze').disabled,true);
  await h.button('start').emit('click');
  assert.equal(h.requests.filter(r=>r.options.method==='POST').length,1);
  assert.match(h.text(),/回执前不能判断/);assert.doesNotMatch(h.text(),/扫描完成|已停止/);
  gate.resolve(response({status:'ok',job:job({request_id:sent.request_id})},202));await settle();
  assert.match(h.text(),/已受理，尚未查询/);assert.equal(h.button('start').disabled,true);
});

test('503 或丢失回执重试沿用同一请求和分析选项，不启动另一次扫描',async()=>{
  const bodies=[];const h=await harness((url,opts)=>{
    if(url===SCAN_URL&&opts.method==='POST'){
      const body=JSON.parse(opts.body);bodies.push(body);
      return bodies.length===1?response({detail:'写回执断线'},503):response({status:'ok',job:job({request_id:body.request_id,analyze:body.analyze})},202);
    }
  });
  h.el('pro-scan-analyze').checked=true;await h.el('pro-scan-analyze').emit('change');
  await h.button('start').emit('click');await settle();
  assert.match(h.text(),/请求未确认.*503/);assert.match(h.button('start').textContent,/重试同一请求/);
  assert.equal(h.el('pro-scan-analyze').disabled,true);
  await h.button('start').emit('click');await settle();
  assert.deepEqual(bodies[0],bodies[1]);assert.equal(bodies[0].analyze,true);
});

test('请求超时保留请求号；重读实际任务可确认已受理',async()=>{
  let body,accepted=false;
  const h=await harness((url,opts)=>{
    if(url===SCAN_URL&&opts.method==='POST'){
      body=JSON.parse(opts.body);accepted=true;
      return new Promise((_,reject)=>opts.signal.addEventListener('abort',()=>reject(Error('请求超时'))));
    }
    if(url===SCAN_URL&&accepted)return response({status:'ok',job:job({request_id:body.request_id,state:'running',phase:'scanning',total:1})});
  });
  await h.button('start').emit('click');await settle();
  const deadline=[...h.timers.values()].find(t=>t.ms===15000);assert.ok(deadline);deadline.fn();await settle();
  assert.match(h.text(),/请求未确认.*超时/);
  await h.button('refresh').emit('click');await settle();
  assert.match(h.text(),/实际任务记录确认受理/);assert.match(h.text(),/正在扫描/);
  assert.equal(h.requests.filter(r=>r.options.method==='POST').length,1);
});

test('409 明确未受理，重读新配置后使用新版本与新请求号',async()=>{
  let revision='a'.repeat(64);const bodies=[];
  const h=await harness((url,opts)=>{
    if(url===SUB)return response(subscriptions(revision));
    if(url===SCAN_URL&&opts.method==='POST'){
      const body=JSON.parse(opts.body);bodies.push(body);
      if(bodies.length===1){revision='c'.repeat(64);return response({detail:'订阅已变化，本次没有启动'},409);}
      return response({status:'ok',job:job({request_id:body.request_id})},202);
    }
  });
  await h.button('start').emit('click');await settle();assert.match(h.text(),/请求被拒绝.*没有启动/);
  await h.api.loadSubscriptions();await h.button('refresh').emit('click');await settle();
  await h.button('start').emit('click');await settle();
  assert.equal(bodies[1].subscription_revision,revision);assert.notEqual(bodies[0].request_id,bodies[1].request_id);
});

test('停止回执为 stopping，不能提前显示已停止，保留在途请求说明',async()=>{
  const gate=deferred();const h=await harness((url,opts)=>{
    if(url.endsWith('/stop'))return gate.promise;
    if(url===SCAN_URL)return response({status:'ok',job:job({state:'running',phase:'scanning',total:2})});
  });
  await h.button('stop').emit('click');await settle();
  assert.match(h.text(),/正在扫描/);assert.doesNotMatch(h.text(),/已停止/);assert.equal(h.button('stop').disabled,true);
  gate.resolve(response({status:'ok',job:job({state:'stopping',phase:'scanning',total:2,reason:'等待当前请求结束'})}));await settle();
  assert.match(h.text(),/已请求停止，等待在途请求结束/);assert.doesNotMatch(h.text(),/已停止/);
});

test('旧 GET 不能覆盖后发 POST 已受理的任务',async()=>{
  const gate=deferred();let reads=0;
  const h=await harness((url,opts)=>{
    if(url===SCAN_URL&&opts.method==='POST')return response({status:'ok',job:job({request_id:JSON.parse(opts.body).request_id,state:'running',phase:'scanning',total:2})},202);
    if(url===SCAN_URL&&++reads===2)return gate.promise;
  });
  const old=h.api.loadPaperScan();await settle();
  await h.button('start').emit('click');await settle();
  gate.resolve(response({status:'ok',job:null}));await old;
  assert.match(h.text(),/正在扫描/);assert.equal(h.button('start').disabled,true);
});

test('状态读取失败撤下缓存完成数量，不能冒充当前完成状态',async()=>{
  let fail=false;const h=await harness(url=>url===SCAN_URL?(fail?response({detail:'磁盘不可读'},503):response({status:'ok',job:job({state:'succeeded',phase:'finished',paper_count:7,result_status:'ok'})})):undefined);
  assert.match(h.text(),/扫描完成.*抓到 7 篇/);
  fail=true;await h.button('refresh').emit('click');await settle();
  assert.match(h.text(),/状态尚未确认.*读取失败/);assert.doesNotMatch(h.text(),/扫描完成|抓到 7 篇/);
  assert.equal(h.button('start').disabled,true);
});

test('真实重启中断没有完成回执时不把初始计数当作抓到零篇',async()=>{
  const h=await harness(url=>url===SCAN_URL?response({status:'ok',job:job({state:'interrupted',phase:'finished',reason:'没有完成回执'})}):undefined);
  assert.match(h.text(),/已中断.*结果未确认/);assert.doesNotMatch(h.text(),/抓到 0 篇|扫描完成/);
});

test('错误请求号回执不猜成功；任务终结刷新结果不丢订阅草稿',async()=>{
  let terminal=false;
  const h=await harness((url,opts)=>{
    if(url===SCAN_URL&&opts.method==='POST')return response({status:'ok',job:job({request_id:'f'.repeat(32)})},202);
    if(url===SCAN_URL&&terminal)return response({status:'ok',job:job({state:'partial',phase:'finished',result_status:'ok',reason:'模型不可用',paper_count:1,analyze:true})});
    if(url==='/api/proactive/paper-alerts'&&terminal)return response({status:'ok',alerts:[{id:'arxiv:fixture',title:'边界论文',analysis:null}],analysis_status:'degraded',reason:'模型不可用'});
  });
  await h.button('start').emit('click');await settle();assert.match(h.text(),/回执与当前请求不一致/);
  const edit=h.doc.querySelectorAll('[data-pro-sub-action]').find(b=>b.dataset.proSubAction==='edit');await edit.emit('click');
  h.el('pro-sub-keywords').value='我的未提交方向';terminal=true;
  await h.button('refresh').emit('click');await settle();
  assert.equal(h.el('pro-sub-keywords').value,'我的未提交方向');assert.match(h.text(),/部分完成.*抓到 1 篇/);
  assert.match(h.el('proactive-items').textContent,/边界论文.*本篇未做模型分析/s);
  const link=h.doc.querySelectorAll('a').find(a=>a.textContent==='下载本次扫描结果');assert.equal(link.href,SCAN_URL+'/'+job().id+'/result');
});

test('未知结果与后端错误只能显示故障；原因作为文本显示',async()=>{
  let status=200;const h=await harness(url=>url==='/api/proactive/paper-alerts'?response({status:'unknown',alerts:[],reason:'<img src=x onerror=alert(1)>'},status):undefined);
  assert.match(h.el('proactive-items').textContent,/状态无法判读/);assert.doesNotMatch(h.el('proactive-items').textContent,/已扫过，没有新论文/);
  status=503;await h.api.refresh();assert.match(h.el('proactive-items').textContent,/加载失败.*503/);
  assert.equal(h.doc.querySelectorAll('img').length,0);
});
