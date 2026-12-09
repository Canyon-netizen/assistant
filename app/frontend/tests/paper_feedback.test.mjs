import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import {readFileSync} from 'node:fs';
import {Element,walk} from './helpers/workflow-dom.mjs';

import { ensureUtilInContext } from './helpers/load-util.mjs';
const source=readFileSync(new URL('../js/paper-feedback.js',import.meta.url),'utf8');
const PAPER='arxiv:cs/0501001v1',projects=[{id:'project-a',title:'实际课题 A'},{id:'project-b',title:'实际课题 B'}];
const response=(data,status=200)=>({ok:status>=200&&status<300,status,json:async()=>structuredClone(data)});
const deferred=()=>{let resolve;const promise=new Promise(r=>{resolve=r;});return {promise,resolve};};
const settle=async()=>{for(let i=0;i<8;i++)await new Promise(r=>setImmediate(r));};
function harness(override=()=>null,options={}) {
  const host=new Element(),window={},calls=[],changes=[],signals=[];let state={saved:null,read:null,meeting:null};
  // 装置补上真实浏览器的 focus，并用类 NodeList 集合阻止 Array.find 假绿。
  host.focused=null;
  const rawAll=host.querySelectorAll.bind(host);
  host.querySelectorAll=selector=>{const rows=rawAll(selector);return {length:rows.length,[Symbol.iterator]:()=>rows[Symbol.iterator]()};};
  host.querySelector=selector=>Array.from(host.querySelectorAll(selector))[0]||null;
  const rawHTML=Object.getOwnPropertyDescriptor(Element.prototype,'innerHTML');
  Object.defineProperty(host,'innerHTML',{get(){return rawHTML.get.call(this);},set(html){rawHTML.set.call(this,html);for(const n of walk(this))n.focus=()=>{host.focused=n;};}});
  const fetch=async(url,opts={})=>{
    const body=opts.body?JSON.parse(opts.body):null,call={url,method:opts.method||'GET',body};calls.push(call);signals.push(opts.signal);
    const custom=await override(call);if(custom)return custom;
    if(body){if(body.state==='project')state={...state,projects:[body.project_id]};
      else {state={...state,[body.state]:body.on?'time':null};if(body.state==='not_interested')state.not_interested_reason=body.on?body.reason:null;}
      return response({status:'ok',user_state:state});}
    return response({status:'ok',feedback:{[decodeURIComponent(url.split('ids=')[1])]:state}});
  };
  vm.runInContext(source, ensureUtilInContext({window,fetch,AbortController,setTimeout,clearTimeout}));
  const mount=extra=>window.PaperFeedback.mount(host,{paperId:PAPER,projects,onChange:s=>changes.push(structuredClone(s)),...options,...extra});
  const all=()=>walk(host).filter(n=>n.dataset.pfAction);
  const get=action=>all().find(n=>n.dataset.pfAction===action);
  const click=async(action,value)=>{
    const n=all().find(n=>n.dataset.pfAction===action&&(value===undefined||n.dataset.pfValue===String(value)));
    assert.ok(n,'button '+action);await n.emit('click');await settle();
  };
  return {host,window,calls,changes,signals,mount,get,click,all,posts:()=>calls.filter(c=>c.method==='POST')};
}

test('初始读取原样 ID 和已开启状态，按钮支持键盘和取消',async()=>{
  const h=harness(call=>call.method==='GET'?response({status:'ok',feedback:{[PAPER]:{saved:'time',read:'time',meeting:'time',hidden:'time',rating:3}}}):null);
  await h.mount();assert.equal(h.calls[0].url,'/api/paper-feedback?ids='+encodeURIComponent(PAPER));
  for(const [action,label] of [['saved','已收藏'],['meeting','已加入组会候选'],['read','已读']]){
    assert.equal(h.get(action).textContent,label);assert.equal(h.get(action)['aria-pressed'],'true');
  }
  for(const n of h.all()){assert.equal(n.tag,'button');assert.equal(n.type,'button');}
  await h.click('saved');assert.deepEqual(h.posts()[0].body,{paper_id:PAPER,state:'saved',on:false});
});

test('收藏、组会、已读均确认后变更，再点发送取消；回调只在成功写入后调用',async()=>{
  const h=harness();await h.mount();assert.equal(h.changes.length,0);
  for(const state of ['saved','meeting','read']){
    await h.click(state);assert.deepEqual(h.posts().at(-1).body,{paper_id:PAPER,state,on:true});assert.equal(h.get(state)['aria-pressed'],'true');
    await h.click(state);assert.deepEqual(h.posts().at(-1).body,{paper_id:PAPER,state,on:false});assert.equal(h.get(state)['aria-pressed'],'false');
  }
  assert.equal(h.changes.length,6);
});

test('读取失败保留可用按钮与原因，仍可保存',async()=>{
  const h=harness(call=>{if(call.method==='GET')throw Error('离线');});await h.mount();
  assert.match(h.host.textContent,/状态未读取：离线/);assert.equal(h.get('saved').disabled,false);
  await h.click('saved');assert.equal(h.get('saved').textContent,'已收藏');assert.equal(h.changes.length,1);
});

test('加入课题必须选择才写入，空课题按钮禁用',async()=>{
  const h=harness();await h.mount();await h.click('projects');assert.equal(h.posts().length,0);
  assert.equal(h.host.querySelector('.pf-menu').role,'menu');
  await h.click('project',1);assert.deepEqual(h.posts()[0].body,{paper_id:PAPER,state:'project',on:true,project_id:'project-b'});
  assert.match(h.host.textContent,/已加入课题：实际课题 B/);
  const empty=harness(()=>null,{projects:[]});await empty.mount();
  const button=walk(empty.host).find(n=>n.textContent==='还没有课题');assert.equal(button.disabled,true);assert.equal(empty.get('projects'),undefined);
});

test('五种不感兴趣原因逐一提交，更改及取消都等后端确认',async()=>{
  const h=harness();await h.mount();
  for(const [reason,label] of Object.entries({off_topic:'和我的方向无关',too_theoretical:'太偏理论',benchmark_only:'只是刷榜',seen_similar:'看过类似的',other:'其他'})){
    await h.click('reasons');assert.equal(h.posts().length,h.changes.length);
    assert.equal(h.all().find(n=>n.dataset.pfValue===reason).textContent,label);
    await h.click('reason',reason);assert.deepEqual(h.posts().at(-1).body,{paper_id:PAPER,state:'not_interested',on:true,reason});
    assert.equal(h.get('reasons').textContent,'更改不感兴趣原因');assert.match(h.host.textContent,new RegExp('已记下：'+label));
  }
  await h.click('cancel');assert.deepEqual(h.posts().at(-1).body,{paper_id:PAPER,state:'not_interested',on:false});
  assert.equal(h.get('reasons').textContent,'不感兴趣');assert.equal(h.get('cancel'),undefined);
});

test('菜单按钮、菜单项与 Esc 可用，关闭后焦点回到触发按钮',async()=>{
  const h=harness();await h.mount();await h.click('reasons');
  assert.equal(h.get('reasons')['aria-expanded'],'true');assert.equal(h.get('reason').role,'menuitem');
  assert.equal(h.host.focused,h.get('reason'));
  await h.host.focused.emit('keydown',{key:'Escape'});
  assert.equal(h.host.querySelector('.pf-menu'),null);assert.equal(h.host.focused,h.get('reasons'));assert.equal(h.posts().length,0);
});

test('POST 409 显示中文说明；HTTP/网络/坏响应失败均不乐观更新',async()=>{
  for(const failure of [()=>response({detail:'反馈表还是旧结构，请先迁移'},409),()=>response({detail:'磁盘不可写'},503),()=>{throw Error('网络断开');},()=>response({status:'ok'})]){
    const h=harness(call=>call.method==='POST'?failure():null);await h.mount();await h.click('saved');
    assert.equal(h.get('saved').textContent,'收藏');assert.equal(h.get('saved')['aria-pressed'],'false');assert.equal(h.changes.length,0);
    assert.match(h.host.textContent,/反馈表还是旧结构，请先迁移|没保存：/);assert.equal(h.get('saved').disabled,false);
  }
});

test('已开启反馈取消失败时保持开启，成功响应是状态的唯一依据',async()=>{
  let reject=false;
  const h=harness(call=>call.method==='POST'&&reject?response({detail:'取消未保存'},503):null);await h.mount();
  await h.click('saved');reject=true;await h.click('saved');
  assert.equal(h.get('saved').textContent,'已收藏');assert.equal(h.get('saved')['aria-pressed'],'true');
  assert.match(h.host.textContent,/没保存：取消未保存/);assert.equal(h.changes.length,1);
});

test('不同 host 独立挂载，重挂载一个不会解绑另一个',async()=>{
  const h=harness();await h.mount();
  const other=new Element();other.classList.add('pf-host');
  // 此挂载只读取状态，不点击，因此无需为第二个装置补 focus。
  await h.window.PaperFeedback.mount(other,{paperId:'other',projects:[]});
  await h.mount();assert.equal(other.events.click.length,1);
  await h.click('read');assert.equal(h.get('read').textContent,'已读');
  assert.match(other.textContent,/标已读/);
});

test('在途按钮置忙、禁止重复写入，响应成功后才换状态',async()=>{
  const slow=deferred(),h=harness(call=>call.method==='POST'?slow.promise:null);await h.mount();
  const writing=h.click('saved');await settle();assert.equal(h.get('saved').disabled,true);assert.equal(h.get('saved').textContent,'收藏');
  await h.click('read');assert.equal(h.posts().length,1);
  slow.resolve(response({status:'ok',user_state:{saved:'confirmed'}}));await writing;
  assert.equal(h.get('saved').textContent,'已收藏');assert.equal(h.get('saved').disabled,false);
});

test('重复 mount 清理监听和请求，旧 GET 晚到不覆盖新状态',async()=>{
  const slow=deferred();let count=0;
  const h=harness(call=>call.method==='GET'&&++count===1?slow.promise:null);
  const old=h.mount();await settle();const oldSignal=h.signals[0];await h.mount({paperId:'new/id'});
  assert.equal(oldSignal.aborted,true);assert.equal(h.host.events.click.length,1);assert.equal(h.host.events.keydown.length,1);
  slow.resolve(response({status:'ok',feedback:{[PAPER]:{saved:'stale'}}}));await old;
  assert.equal(h.get('saved').textContent,'收藏');await h.click('saved');assert.equal(h.posts().length,1);assert.equal(h.posts()[0].body.paper_id,'new/id');
});

test('旧 POST 重挂载后晚到不覆盖，不触发旧回调；同挂载 GET 不覆盖更新',async()=>{
  const slow=deferred();let delay=true;
  const h=harness(call=>call.method==='POST'&&delay?slow.promise:null);await h.mount();
  const writing=h.click('saved');await settle();await h.mount();delay=false;
  slow.resolve(response({status:'ok',user_state:{saved:'stale'}}));await writing;
  assert.equal(h.get('saved').textContent,'收藏');assert.equal(h.changes.length,0);
  const initial=deferred(),other=harness(call=>call.method==='GET'?initial.promise:null);
  const loading=other.mount();await settle();await other.click('read');
  initial.resolve(response({status:'ok',feedback:{[PAPER]:{read:null}}}));await loading;
  assert.equal(other.get('read').textContent,'已读');assert.equal(other.changes.length,1);
});

test('服务字段和课题标题转义，错误文本不能注入元素',async()=>{
  const payload='<img src=x onerror="attack">';
  const h=harness(call=>call.method==='POST'?response({detail:payload},409):null,{projects:[{id:'p',title:payload}]});
  await h.mount();await h.click('projects');assert.equal(h.get('project').textContent,payload);
  await h.click('project',0);assert.match(h.host.textContent,/<img src=x/);assert.equal(walk(h.host).some(n=>n.tag==='img'),false);
});
