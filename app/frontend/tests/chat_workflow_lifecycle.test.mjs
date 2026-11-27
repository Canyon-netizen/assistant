// 执行真实聊天函数与按钮回调；显式切换当前回复，防止结果被投到下一轮。
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
const source = fs.readFileSync(new URL('../js/chat.js', import.meta.url), 'utf8');
const start = source.indexOf('  const WF_PARAM_SOURCE =');
const end = source.indexOf('  // ── 推理档位', start);
assert.ok(start > 0 && end > start);
const section = source.slice(start, end);
const walk = n => [n, ...n.children.flatMap(walk)];
const match = (n, selector) => {
  const cls = selector.match(/^\.([\w-]+)/)?.[1];
  if (!cls || !n.className.split(' ').includes(cls)) return false;
  const attr = selector.match(/\[([^=]+)="([^"]*)"\]/);
  return !attr || n.getAttribute(attr[1]) === attr[2];
};
class Element {
  constructor(tag='div') { this.tag=tag; this.children=[]; this.events={}; this.attrs={}; this.className=''; this.textContent=''; this._html=''; this.isConnected=true; }
  set innerHTML(html) {
    this._html=html; this.children=[];
    // 装置只解析被测函数会查询的原生节点，行为本身仍取自产品函数。
    for (const m of html.matchAll(/<input class="wf-param-input"([^>]+)>/g)) {
      const n=new Element('input'); n.className='wf-param-input';
      for(const a of m[1].matchAll(/([\w-]+)="([^"]*)"/g)) n.setAttribute(a[1],a[2]);
      n.value=n.getAttribute('value'); this.appendChild(n);
    }
    const button=html.match(/<button class="wf-confirm-btn"[^>]*>([^<]+)<\/button>/);
    if(button) {const n=new Element('button'); n.className='wf-confirm-btn'; n.textContent=button[1]; this.appendChild(n);}
    for(const m of html.matchAll(/<li class="wf-step ([^"]*)">([\s\S]*?)<\/li>/g)) {
      const row=new Element('li'); row.className='wf-step '+m[1]; row._html=m[2]; this.appendChild(row);
      if(m[2].includes('wf-step-out')) {const out=new Element(); out.className='wf-step-out'; row.appendChild(out);}
    }
  }
  get innerHTML(){return this._html;}
  get firstChild(){return this.children[0]||null;}
  setAttribute(k,v){this.attrs[k]=String(v);}
  getAttribute(k){return this.attrs[k]??null;}
  appendChild(n){n.parentNode=this; this.children.push(n); return n;}
  insertBefore(n, before){n.parentNode=this; const i=this.children.indexOf(before); if(i<0)this.children.push(n);else this.children.splice(i,0,n);}
  removeChild(n){this.children=this.children.filter(c=>c!==n);n.parentNode=null;}
  remove(){this.parentNode?.removeChild(this);}
  querySelector(sel){return walk(this).find(n=>match(n,sel))||null;}
  querySelectorAll(sel){return walk(this).filter(n=>match(n,sel));}
  addEventListener(type,fn){(this.events[type]||=[]).push(fn);}
  async click(){for(const fn of this.events.click||[])await fn({target:this});}
}
const response=(data,ok=true)=>({ok,json:async()=>data});
const result={name:'probe',run_id:'bound',status:'partial',history_status:{state:'ok'},
  acceptance:{declared:1,passed:0,failed:1,skipped_or_failed:0},
  steps:[{id:'draft',status:'ok',accept:'failed',accept_detail:'字节数 10 < 200',output_path:'/data/result.md'}]};
const text=n=>walk(n).map(x=>x.textContent+x.innerHTML).join('\n');
const flush=()=>new Promise(resolve=>setImmediate(resolve));
function harness(handler){
  const calls=[],toasts=[],opened=[],host=new Element();
  const context=vm.createContext({window:{WorkflowClient:{openRun:id=>opened.push(id)}},console,
    document:{createElement:tag=>new Element(tag)},
    setTimeout:fn=>{queueMicrotask(fn);return 1;},clearTimeout(){},
    fetch:async(url,opts={})=>{calls.push({url,opts});return handler(url,opts);},
    toast:(m,k)=>toasts.push({m,k}),
    escapeHtml:x=>String(x).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;')});
  vm.runInContext('let currentAiMsg;\n'+section+'\nthis.api={renderWorkflowRouting,renderWorkflowResult,watchWorkflowRun,restoreChatWorkflows,setCurrent:h=>currentAiMsg=h};',context);
  context.api.setCurrent(host);
  return {api:context.api,host,calls,toasts,opened};
}
const plan={name:'probe',run_id:'bound',plan_id:'plan',awaiting_confirm:true,use_workflow:true,
  items:[{key:'topic',label:'主题',value:'原主题',source:'model'}]};

test('回复结束后确认：原卡片收到异步运行句柄与完整结果，另一条回复不受影响',async()=>{
  let polls=0;
  const h=harness((url,opts)=>url==='/api/workflows/confirm'?response({status:'accepted',run_id:'bound',name:'probe'})
    :response(++polls===1?{...result,status:'running'}:result));
  h.api.renderWorkflowRouting(plan);
  const input=h.host.querySelector('.wf-param-input'); input.value='新主题';
  const btn=h.host.querySelector('.wf-confirm-btn');
  h.api.setCurrent(null); const next=new Element(); h.api.setCurrent(next);
  await btn.click(); await flush();
  const body=JSON.parse(h.calls[0].opts.body);
  assert.equal(body.async,true);assert.equal(body.run_id,'bound');assert.equal(body.overrides.topic,'新主题');
  assert.equal(h.calls[0].opts.method,'POST');
  assert.match(text(h.host),/部分完成/);assert.match(text(h.host),/验收未通过：字节数 10 &lt; 200/);
  assert.equal(next.children.length,0); assert.equal(h.calls.filter(c=>c.opts.method==='POST').length,1);
});

test('兼容同步确认的 result.steps，回复结束后仍渲染原宿主',async()=>{
  const h=harness(()=>response({status:'partial',run_id:'bound',result}));
  h.api.renderWorkflowRouting(plan);const btn=h.host.querySelector('.wf-confirm-btn'); h.api.setCurrent(null);
  await btn.click();assert.match(text(h.host),/部分完成/);assert.ok(h.host.querySelector('.wf-chat-download'));
});

test('产物预览作为安全文本、下载链接与原路径一致、运行记录打开同一 ID',async()=>{
  const h=harness(()=>response({status:'ok',content:'<script>正文</script>\n未转述原文'}));
  h.api.renderWorkflowResult(result,h.host);
  const download=h.host.querySelector('.wf-chat-download');
  assert.equal(download.href,'/api/workflows/output/download?path='+encodeURIComponent('/data/result.md'));
  assert.equal(download.getAttribute('download'),'');
  await h.host.querySelector('.wf-chat-preview').click();
  const pre=walk(h.host).find(n=>n.tag==='pre'); assert.equal(pre.textContent,'<script>正文</script>\n未转述原文'); assert.equal(pre.innerHTML,'');assert.equal(pre.hidden,false);
  await walk(h.host).find(n=>n.textContent==='查看运行记录').click();assert.deepEqual(h.opened,['bound']);
});

test('停止请求 POST 仅显示等待，读取真实终态才显示停止',async()=>{
  const h=harness(()=>response({status:'stop_requested'}));
  h.api.renderWorkflowResult({...result,status:'running'},h.host);
  await h.host.querySelector('.wf-chat-stop').click();
  assert.equal(h.calls[0].opts.method,'POST');assert.match(text(h.host),/等待当前步骤返回/);
  assert.doesNotMatch(text(h.host),/已按请求停止后续步骤/);
  h.api.renderWorkflowResult({...result,status:'interrupted',stop_reason:'user'},h.host);
  assert.match(text(h.host),/已按请求停止后续步骤/);assert.equal(h.host.querySelector('.wf-chat-stop'),null);
});

test('停止请求失败能重试，历史不可用与验收失败保持可见',async()=>{
  const h=harness(()=>response({detail:'停止控制器不可用'},false));
  h.api.renderWorkflowResult({...result,status:'running',history_status:{state:'unavailable',reason:'磁盘不可写'}},h.host);
  const btn=h.host.querySelector('.wf-chat-stop');await btn.click();
  assert.equal(btn.disabled,false);assert.match(btn.textContent,/重试/);assert.match(text(h.host),/磁盘不可写/);
  assert.ok(h.toasts.some(t=>t.m.includes('停止控制器不可用')));
});

test('迟到的 running 快照不能把终态退回进行中',()=>{
  const h=harness(()=>response(result));h.api.renderWorkflowResult(result,h.host);
  const before=text(h.host);h.api.renderWorkflowResult({...result,status:'running'},h.host);assert.equal(text(h.host),before);
});

test('重开会话读取既有终态，没有 POST 或自动重跑',async()=>{
  const h=harness(()=>response(result));h.api.setCurrent(null);
  await h.api.restoreChatWorkflows([{run_id:'bound',name:'probe',plan}],h.host);
  assert.match(text(h.host),/部分完成/);assert.equal(h.host.querySelector('.wf-confirm-btn'),null);
  assert.ok(h.calls.every(c=>!c.opts.method));
});

test('未知运行保留待确认计划，不把从未执行当完成',async()=>{
  const h=harness(()=>response({status:'unknown',run_id:'bound'}));h.api.setCurrent(null);
  await h.api.restoreChatWorkflows([{run_id:'bound',plan}],h.host);
  assert.ok(h.host.querySelector('.wf-confirm-btn'));assert.doesNotMatch(text(h.host),/执行完成/);
  assert.ok(h.calls.every(c=>!c.opts.method));
});

test('读取失败或错误 ID 不假报完成，轮询失败给出只读重试',async()=>{
  const h=harness(()=>response({...result,run_id:'another'}));
  h.api.renderWorkflowResult({...result,status:'running',steps:[]},h.host);
  await h.api.watchWorkflowRun('bound',h.host);
  assert.match(text(h.host),/进度读取失败/);assert.match(text(h.host),/重新读取进度/);
  assert.doesNotMatch(text(h.host),/部分完成/);assert.ok(h.calls.every(c=>!c.opts.method));
});

test('确认失败显示原因，不开始轮询也不假报已执行',async()=>{
  const h=harness(()=>response({detail:'计划已过期'},false));h.api.renderWorkflowRouting(plan);
  await h.host.querySelector('.wf-confirm-btn').click();
  assert.match(text(h.host),/计划已过期/);assert.equal(h.calls.length,1);
});

test('未知历史运行没有停止按钮，不把无法读取画成执行中',async()=>{
  const h=harness(()=>response({status:'unknown',run_id:'bound',reason:'没有这条记录'}));
  await h.api.restoreChatWorkflows([{run_id:'bound',name:'probe'}],h.host);
  assert.equal(h.host.querySelector('.wf-chat-stop'),null);assert.match(text(h.host),/没有这条记录/);
  assert.doesNotMatch(text(h.host),/执行中|执行完成/);assert.ok(h.calls.every(c=>!c.opts.method));
});

test('进度刷新保留已展开的原文，请求跨刷新返回也投到当前产物节点',async()=>{
  let release;
  const h=harness(()=>new Promise(resolve=>{release=()=>resolve(response({status:'ok',content:'完整原文'}));}));
  h.api.renderWorkflowResult({...result,status:'running'},h.host);
  const pending=h.host.querySelector('.wf-chat-preview').click();
  h.api.renderWorkflowResult({...result,status:'running',elapsed_ms:1000},h.host);
  release();await pending;
  let pre=walk(h.host).find(n=>n.tag==='pre');assert.equal(pre.textContent,'完整原文');assert.equal(pre.hidden,false);
  h.api.renderWorkflowResult(result,h.host);
  pre=walk(h.host).find(n=>n.tag==='pre');assert.equal(pre.textContent,'完整原文');assert.equal(pre.hidden,false);
});
