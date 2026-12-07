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
const original='🧪 e\u0301 raw <script>bad()</script>\ncontrol formula';
const pick={paper_id:PAPER,chunk_id:41,start:0,end:Array.from(original).length,source_sha256:'a'.repeat(64)};
const quotedMaterial=(pid=PID,picked=[pick])=>{const m=material(pid);m.packet.schema=2;m.packet.excerpts=picked.map((p,n)=>({...p,label:'E'+(n+1),paper_label:'L1',seq:0,section:'Method',text:original,excerpt_sha256:'b'.repeat(64),basis:'local_index_excerpt'}));return m;};
const excerpts=(pid=PID)=>({project_id:pid,project_revision:4,paper_id:PAPER,query:'',offset:0,total:1,state:'available',items:[{selection:pick,seq:0,section:'Method',text:original,source_chars:Array.from(original).length,windowed:false}]});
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
      if(url.includes('/papers/excerpts?'))return response({status:'ok',excerpts:excerpts(url.split('/')[3])});
      if(url.endsWith('/context/preview'))return response({status:'ok',material:body.excerpts?quotedMaterial(url.split('/')[3],body.excerpts):material(url.split('/')[3])});
      if(url.includes('/papers?'))return response({status:'ok',shelf:{project_id:url.split('/')[3],revision:4,project_status:'active',items:[{
        project_id:url.split('/')[3],paper_id:PAPER,title_at_add:'入架标题',title:'软件验证文献',note:'已保存用户备注',reading_status:'read',state:'active',paper_state:'changed',paper_reason:'当前标题变化'}],library_state:'ok'}});
      if(url==='/api/chat/sessions'){
        savedSession={id:body.request_id,messages:[],research_project:{id:PID,title_at_bind:project.title,...(body.literature?{literature:body.literature.excerpts?quotedMaterial():material()}: {})}};
        return response({status:'ok',session:savedSession});
      }
      if(url.endsWith('/plans')){
        if(method==='POST')savedPlans.push({id:body.request_id,project_id:PID,state:'draft',revision:1,project:{...project,...(body.literature?{literature:body.literature.excerpts?quotedMaterial():material()}: {})},project_revision:4,project_status:'active',stale:false,body:body.content||content,origin:{mode:body.mode,provider:'test',model:'test'},task_ids:[],tasks:[],reason:''});
        return response(method==='POST'?{status:'ok',plan:savedPlans.at(-1)}:{status:'ok',plans:savedPlans});
      }
      throw Error('unexpected '+url);
    }}));
  for(const source of Object.values(sources))vm.runInContext(source,ctx);
  await window.ProjectPlans.mount(plans,project,async()=>{});await window.ProjectPapers.mount(shelf,project,async()=>{});
  const click=async(action,host=shelf)=>{const node=Array.from(host.querySelectorAll(host===plans?'[data-plan-action]':'[data-pp-action]')).find(n=>(n.dataset.ppAction||n.dataset.planAction)===action);assert.ok(node,action);await node.emit('click');await settle();};
  const select=async()=>{const input=shelf.querySelector('[data-pp-select]');input.checked=true;await input.emit('change');await settle();};
  return{doc,shelf,plans,window,calls,opened,savedPlans,click,select,session:()=>savedSession,mount:async pid=>window.ProjectPapers.mount(shelf,{...project,id:pid},async()=>{})};
}


const choose=async h=>{const node=h.shelf.querySelector('[data-pp-excerpt]');assert.ok(node,'原文选择控件');node.checked=true;await node.emit('change');await settle();};
test('原文浏览不调用模型；明确选中才进入预览与会话且保留 Unicode 字符和安全文本',async()=>{
  const h=await harness();await h.click('excerpt-browse');
  assert.match(h.shelf.textContent,/索引文本/);assert.match(h.shelf.textContent,/🧪 é raw <script>bad\(\)<\/script>/);
  assert.equal(h.shelf.querySelector('script'),null);assert.equal(h.calls.some(c=>c.method==='POST'),false);
  await choose(h);await h.click('preview');
  assert.deepEqual(h.calls.find(c=>c.url.endsWith('/context/preview')).body.excerpts,[pick]);
  assert.match(h.shelf.textContent,/E1 · L1 · 本机索引文本选段/);assert.match(h.shelf.textContent,/未作 PDF 保真或事实核查/);
  await h.click('material-chat');
  assert.deepEqual(h.calls.find(c=>c.url==='/api/chat/sessions').body.literature.excerpts,[pick]);
  assert.match(h.doc.getElementById('project-chat-scope').textContent,/原文选段 1 个/);
});
test('原文随下一份手工计划保存，取消文献同时取消其选段并使预览失效',async()=>{
  const h=await harness();await h.click('excerpt-browse');await choose(h);await h.click('preview');await h.click('material-plan');
  await h.click('manual',h.plans);
  for(const node of h.plans.querySelectorAll('[data-plan-field]'))node.value=node.dataset.planField==='rationale'?content.rationale:content.steps[0][node.dataset.planField];
  await h.click('create-manual',h.plans);
  assert.deepEqual(h.calls.find(c=>c.url.endsWith('/plans')&&c.method==='POST').body.literature.excerpts,[pick]);
  assert.equal(h.savedPlans[0].project.literature.packet.excerpts[0].text,original);
  const node=h.shelf.querySelector('[data-pp-select]');node.checked=false;await node.emit('change');
  assert.equal(h.shelf.textContent.includes('已选 1 个原文选段'),false);
  assert.equal(Array.from(h.shelf.querySelectorAll('[data-pp-action]')).some(x=>x.dataset.ppAction==='material-chat'),false);
});
test('跨课题迟到原文与错误论文身份不提供选择；恢复重绘也不泄漏旧选段',async()=>{
  const slow=deferred();let late=true;
  const h=await harness(url=>url.includes('/papers/excerpts?')?(late?slow.promise:response({status:'ok',excerpts:{...excerpts(OTHER),paper_id:'wrong'}})):null);
  const pending=h.click('excerpt-browse');await settle();await h.mount(OTHER);
  slow.resolve(response({status:'ok',excerpts:excerpts()}));await pending;await h.click('edit');
  assert.equal(h.shelf.textContent.includes('control formula'),false);assert.equal(h.shelf.querySelector('[data-pp-excerpt]'),null);
  late=false;await h.click('excerpt-browse');assert.match(h.shelf.textContent,/原文读取未确认/);
  assert.equal(h.shelf.querySelector('[data-pp-excerpt]'),null);
});
test('移除选段使迟到预览失效；没有后台替换，也不会自动重选',async()=>{
  const slow=deferred();const h=await harness(url=>url.endsWith('/context/preview')?slow.promise:null);
  await h.click('excerpt-browse');await choose(h);const pending=h.click('preview');await settle();await h.click('excerpt-remove');
  slow.resolve(response({status:'ok',material:quotedMaterial()}));await pending;await h.click('edit');
  assert.equal(h.shelf.textContent.includes('已选 1 个原文选段'),false);
  assert.equal(Array.from(h.shelf.querySelectorAll('[data-pp-action]')).some(x=>x.dataset.ppAction==='material-chat'),false);
});
test('无原文与读取失败有区别；原文关键词表单沿原论文请求，不触发论文标题检索',async()=>{
  let mode='none';const h=await harness(url=>{
    if(!url.includes('/papers/excerpts?'))return null;
    if(mode==='none')return response({status:'ok',excerpts:{...excerpts(),state:'no_chunks',items:[],total:0}});
    throw Error('offline index');
  });
  await h.click('excerpt-browse');assert.match(h.shelf.textContent,/没有可用索引文本块/);
  mode='failed';h.shelf.querySelector('#pp-excerpt-query').value='Control A&B';
  await h.shelf.querySelector('[data-pp-excerpt-form]').emit('submit');await settle();
  assert.match(h.shelf.textContent,/原文读取未确认：offline index/);
  assert.ok(h.calls.at(-1).url.includes('q=Control%20A%26B'));
  assert.equal(h.calls.some(c=>c.url.includes('/papers/search?')),false);
});
test('坏边界、错误标签和逐字文本不符的材料快照不能交给会话/计划',async()=>{
  const h=await harness();for(const damage of ['text','label','scope','count']){
    const m=quotedMaterial();if(damage==='text')m.packet.excerpts[0].end++;
    if(damage==='label')m.packet.excerpts[0].paper_label='L2';
    if(damage==='scope')m.packet.excerpts[0].paper_id='unselected';
    if(damage==='count')m.packet.excerpts=[];
    assert.throws(()=>h.window.ProjectPapers.proof(m,PID),/原文选段快照/);
  }
});

test('长原文连续窗口沿原块翻页，保留已选首段并能明确选入下一段',async()=>{
  const raw='x'.repeat(2400)+'tail 🧪';
  const h=await harness((url,method,body)=>{
    if(url.includes('/papers/excerpts?')){
      const start=Number(new URL(url,'http://test').searchParams.get('start')||0),chars=Array.from(raw),end=Math.min(chars.length,start+2400),text=chars.slice(start,end).join('');
      return response({status:'ok',excerpts:{...excerpts(),items:[{selection:{...pick,start,end:start+Array.from(text).length},seq:0,section:'Method',text,source_chars:Array.from(raw).length,windowed:true}]}});
    }
  });
  await h.click('excerpt-browse');await choose(h);await h.click('excerpt-window');
  assert.match(h.shelf.textContent,/tail 🧪/);assert.match(h.shelf.textContent,/已选 1 个原文选段/);
  assert.ok(h.calls.at(-1).url.endsWith('&chunk_id=41&start=2400'));await choose(h);
  assert.match(h.shelf.textContent,/已选 2 个原文选段/);
});
test('重挂载同一课题容器只绑定一次操作，取消选段后预览确实使用摘要背景',async()=>{
  const h=await harness();await h.mount(PID);await h.click('excerpt-browse');
  assert.equal(h.calls.filter(c=>c.url.includes('/papers/excerpts?')).length,1);
  await choose(h);await h.click('excerpt-remove');await h.click('preview');
  const body=h.calls.find(c=>c.url.endsWith('/context/preview')).body;
  assert.equal(Object.hasOwn(body,'excerpts'),false);assert.match(h.shelf.textContent,/预览已读取/);
});

test('下载材料文件包含完全相同的选段和指纹，不依赖当前论文库或模型',async()=>{
  const h=await harness();await h.click('excerpt-browse');await choose(h);await h.click('preview');
  const link=h.shelf.querySelector('.pp-snapshot-download');assert.ok(link);
  assert.equal(link.download,'project-material-ffffffffffff.json');
  const downloaded=JSON.parse(decodeURIComponent(link.href.split(',').slice(1).join(',')));
  assert.deepEqual(downloaded,quotedMaterial());assert.equal(downloaded.packet.excerpts[0].text,original);
  assert.equal(h.calls.some(c=>c.url==='/api/chat/sessions'),false);
});

test('勾选选段与预览保留用户展开的阅读位置',async()=>{
  const h=await harness();await h.click('excerpt-browse');
  h.shelf.querySelector('[data-pp-window]').open=true;await choose(h);
  assert.equal(h.shelf.querySelector('[data-pp-window]').open,true);
  await h.click('preview');assert.equal(h.shelf.querySelector('[data-pp-window]').open,true);
});
