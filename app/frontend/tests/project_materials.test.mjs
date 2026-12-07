// 三个生产模块合用：选材料、预览、会话受理与计划来源；不模拟科研结论。
import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import {readFileSync} from 'node:fs';
import {Element,walk} from './helpers/workflow-dom.mjs';
import { ensureUtilInContext } from './helpers/load-util.mjs';
const PID='a'.repeat(32),OTHER='b'.repeat(32),PAPER='fixture:paper/1';
const sources=Object.fromEntries(['project-papers','project-chat','project-plans'].map(n=>[n,readFileSync(process.env[n.toUpperCase().replaceAll('-','_')+'_SOURCE']||new URL('../js/'+n+'.js',import.meta.url),'utf8')]));
const project={id:PID,title:'软件验证课题',objective:'固定材料核对',stage:'literature',status:'active',revision:4,tasks:[]};
const response=(data,status=200)=>({ok:status<300,status,json:async()=>structuredClone(data)});
const material=(pid=PID)=>({sha256:'f'.repeat(64),packet:{schema:1,project_id:pid,project_revision:4,papers:[{
  label:'L1',paper_id:PAPER,title:'Original title',title_zh:'软件验证文献',title_at_add:'入架标题',
  abstract:'Original abstract <script>bad()</script>',abstract_truncated:false,note:'已保存用户备注',reading_status:'read',basis:'title_abstract_user_note'}]}});
const content={rationale:'先核对 L1，摘要不是正文证据',steps:[{title:'核对 L1',instructions:'核对原文',output:'材料清单',acceptance:'可定位原材料',workflow:'manual'}]};
const deferred=()=>{let resolve;const promise=new Promise(r=>resolve=r);return{resolve,promise};};
const settle=async()=>{for(let i=0;i<10;i++)await new Promise(r=>setImmediate(r));};
async function harness(override=()=>null) {
  const doc=new Element('document'),shelf=new Element(),plans=new Element(),composer=new Element(),anchor=new Element();
  shelf.id='rp-papers';plans.id='rp-plans';composer.className='composer-wrap';anchor.id='paper-scope-bar';composer.appendChild(anchor);
  doc.appendChild(shelf);doc.appendChild(plans);doc.appendChild(composer);
  doc.getElementById=id=>[doc,...walk(doc)].find(n=>n.id===id)||null;doc.createElement=tag=>new Element(tag);
  const calls=[],opened=[],savedPlans=[];let savedSession=null,counter=10;
  const window={Chat:{isStreaming:false,loadSession:async id=>{opened.push(id);window.ProjectChat.showScope(savedSession);return true;},loadSessions:async()=>{},createNewSession(){}},Papers:{}};
  const ctx=ensureUtilInContext(vm.createContext({window,document:doc,console,AbortController,structuredClone,Date,
    setTimeout,clearTimeout,crypto:{randomUUID:()=>String(counter++).padStart(32,'0')},
    fetch:async(url,options={})=>{
      const method=options.method||'GET',body=options.body?JSON.parse(options.body):null;calls.push({url,method,body});
      const custom=await override(url,method,body);if(custom)return custom;
      if(url.endsWith('/context/preview'))return response({status:'ok',material:material(url.split('/')[3])});
      if(url.includes('/papers?'))return response({status:'ok',shelf:{project_id:url.split('/')[3],revision:4,project_status:'active',items:[{
        project_id:url.split('/')[3],paper_id:PAPER,title_at_add:'入架标题',title:'软件验证文献',note:'已保存用户备注',reading_status:'read',state:'active',paper_state:'changed',paper_reason:'当前标题变化'}],library_state:'ok'}});
      if(url==='/api/chat/sessions'){
        savedSession={id:body.request_id,messages:[],research_project:{id:PID,title_at_bind:project.title,...(body.literature?{literature:material()}: {})}};
        return response({status:'ok',session:savedSession});
      }
      if(url.endsWith('/plans')){
        if(method==='POST')savedPlans.push({id:body.request_id,project_id:PID,state:'draft',revision:1,project:{...project,...(body.literature?{literature:material()}: {})},project_revision:4,project_status:'active',stale:false,body:body.content||content,origin:{mode:body.mode,provider:'test',model:'test'},task_ids:[],tasks:[],reason:''});
        return response(method==='POST'?{status:'ok',plan:savedPlans.at(-1)}:{status:'ok',plans:savedPlans});
      }
      throw Error('unexpected '+url);
    }}));
  for(const source of Object.values(sources))vm.runInContext(source,ctx);
  await window.ProjectPlans.mount(plans,project,async()=>{});await window.ProjectPapers.mount(shelf,project,async()=>{});
  const click=async(action,host=shelf)=>{const node=Array.from(host.querySelectorAll(host===plans?'[data-plan-action]':'[data-pp-action]')).find(n=>(n.dataset.ppAction||n.dataset.planAction)===action);assert.ok(node,action);await node.emit('click');await settle();};
  const select=async()=>{const input=shelf.querySelector('[data-pp-select]');input.checked=true;await input.emit('change');await settle();};
  return{doc,shelf,plans,window,calls,opened,savedPlans,click,select,session:()=>savedSession};
}

test('明确选中后预览原摘要与已保存备注，预览不创建会话或计划且文本安全',async()=>{
  const h=await harness();await h.select();await h.click('preview');
  const post=h.calls.find(c=>c.url.endsWith('/context/preview'));
  assert.deepEqual(post.body,{project_revision:4,paper_ids:[PAPER]});
  assert.match(h.shelf.textContent,/Original abstract <script>bad\(\)<\/script>/);
  assert.match(h.shelf.textContent,/云端模型也会收到/);assert.equal(h.shelf.querySelector('script'),null);
  assert.equal(h.calls.some(c=>c.url==='/api/chat/sessions'||(c.url.endsWith('/plans')&&c.method==='POST')),false);
  await h.click('material-chat');assert.equal(h.opened.length,1);
  assert.deepEqual(h.calls.find(c=>c.url==='/api/chat/sessions').body.literature,{project_revision:4,paper_ids:[PAPER],sha256:'f'.repeat(64)});
  assert.match(h.doc.getElementById('project-chat-scope').textContent,/文献背景 1 篇.*确认时快照/);
});

test('把材料用于下一份计划不丢手工草稿；保存后快照展示且下一份不自动继承',async()=>{
  const h=await harness();await h.click('manual',h.plans);
  for(const node of h.plans.querySelectorAll('[data-plan-field]'))node.value=node.dataset.planField==='rationale'?content.rationale:content.steps[0][node.dataset.planField];
  await h.select();await h.click('preview');await h.click('material-plan');
  assert.equal(Array.from(h.plans.querySelectorAll('[data-plan-field]')).find(n=>n.dataset.planField==='rationale').value,content.rationale);
  assert.match(h.plans.textContent,/下一份计划使用上述固定摘要/);
  assert.equal(h.calls.filter(c=>c.url.endsWith('/plans')&&c.method==='POST').length,0);
  await h.click('create-manual',h.plans);
  const first=h.calls.find(c=>c.url.endsWith('/plans')&&c.method==='POST');assert.ok(first.body.literature);assert.equal(first.body.literature.sha256,'f'.repeat(64));
  assert.equal(h.savedPlans[0].project.literature.packet.papers[0].paper_id,PAPER);
  assert.match(h.plans.textContent,/已保存材料 · 1 篇/);
  await h.click('model',h.plans);
  assert.equal(Object.hasOwn(h.calls.filter(c=>c.url.endsWith('/plans')&&c.method==='POST').at(-1).body,'literature'),false);
});

test('改动选择后迟到预览不能提供确认；另一课题的材料回执拒绝',async()=>{
  const slow=deferred();let delay=true;
  const h=await harness(url=>url.endsWith('/context/preview')?(delay?slow.promise:response({status:'ok',material:material(OTHER)})):null);
  await h.select();const pending=h.click('preview');await settle();
  const input=h.shelf.querySelector('[data-pp-select]');input.checked=false;await input.emit('change');
  slow.resolve(response({status:'ok',material:material()}));await pending;
  // 后续正常重绘也不能把迟到包暴露出来；只看原次 finally 的 DOM 会是假绿灯。
  await h.click('edit');
  assert.equal(Array.from(h.shelf.querySelectorAll('[data-pp-action]')).some(n=>n.dataset.ppAction==='material-chat'),false);
  delay=false;await h.select();await h.click('preview');
  assert.match(h.shelf.textContent,/预览未确认/);assert.equal(Array.from(h.shelf.querySelectorAll('[data-pp-action]')).some(n=>n.dataset.ppAction==='material-chat'),false);
});

test('会话受理未知沿相同材料和请求号重试，错材料回执不能打开另一会话',async()=>{
  let mode='lost';const h=await harness((url,method,body)=>{
    if(url==='/api/chat/sessions'){
      if(mode==='lost')throw Error('response lost');
      if(mode==='wrong')return response({status:'ok',session:{id:body.request_id,research_project:{id:PID,literature:{sha256:'0'.repeat(64)}}}});
    }
  });
  await h.select();await h.click('preview');await h.click('material-chat');mode='wrong';await h.click('material-chat');
  assert.equal(h.opened.length,0);assert.match(h.shelf.textContent,/材料与原请求不一致/);
  mode='ok';await h.click('material-chat');
  const requests=h.calls.filter(c=>c.url==='/api/chat/sessions');assert.equal(requests.length,3);
  assert.deepEqual(requests[0].body,requests[1].body);assert.deepEqual(requests[1].body,requests[2].body);assert.equal(h.opened.length,1);
});

test('清除下一份计划材料与版本变化不发出过期材料，历史状态显示固定快照而非正文证据',async()=>{
  const h=await harness();await h.select();await h.click('preview');await h.click('material-plan');
  await h.click('clear-material',h.plans);await h.click('model',h.plans);
  assert.equal(Object.hasOwn(h.calls.filter(c=>c.url.endsWith('/plans')&&c.method==='POST').at(-1).body,'literature'),false);
  await h.window.ProjectPlans.mount(h.plans,{...project,revision:5},async()=>{});
  assert.throws(()=>h.window.ProjectPlans.useLiterature(PID,material()),/版本已变化/);
  const node=new Element();h.window.ProjectChat.mountStatus(node,{state:'used',title:'课题',revision:5,literature:{state:'snapshot',paper_count:1,abstract_truncated:true}});
  assert.match(node.textContent,/固定材料快照，含截断摘要/);
});
