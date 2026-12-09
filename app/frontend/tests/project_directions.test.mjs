// 真执行生产 IIFE；后端、时钟与 DOM 生命周期可控，不调用真实服务。
import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import {readFileSync} from 'node:fs';
import {Element,walk} from './helpers/workflow-dom.mjs';

import { ensureUtilInContext } from './helpers/load-util.mjs';
const source=readFileSync(process.env.PROJECT_DIRECTIONS_SOURCE||new URL('../js/project-directions.js',import.meta.url),'utf8');
const workbench=readFileSync(new URL('../js/research-projects.js',import.meta.url),'utf8');
const PID='a'.repeat(32),OTHER='b'.repeat(32),BASE='/api/research-projects/'+PID+'/directions';
const project=(id=PID)=>({id,title:'科研课题',objective:'固定预算研究',stage:'literature',status:'active',revision:1,tasks:[]});
const body=(tag='reasoning',queries=['reasoning budget'])=>({directions:[{tag,description:'关注可验证推理',categories:['cs.AI'],lanes:queries.map((query_en,i)=>({lane_id:tag+'/k'+(i+1),kind:'keyword',query_en,requirement:'报告计算成本'})),exclude:['只是刷榜']}],note:'保留备注'});
const version=(fields={})=>({project_id:PID,version:1,status:'draft',source:'user',body:body(),origin:{},reason:'',created_at:1700000000,confirmed_at:null,...fields});
const response=(data,status=200)=>({ok:status>=200&&status<300,status,json:async()=>structuredClone(data)});
const deferred=()=>{let resolve;const promise=new Promise(r=>resolve=r);return {promise,resolve};};
const settle=async()=>{for(let i=0;i<3;i++)await new Promise(r=>setImmediate(r));};
const paper=(id,state='active')=>({paper_id:id,title:'论文 '+id,state});

async function harness(initial=[],{override=()=>null,archived=false,papers=[],full=false,conversation=false}={}){
  const doc=new Element('document'),container=new Element();container.id=full?'projects-list':'rp-directions';doc.appendChild(container);
  doc.getElementById=id=>[doc,...walk(doc)].find(n=>n.id===id)||null;
  const projects=new Map([[PID,project()],[OTHER,project(OTHER)]]);if(archived)projects.get(PID).status='archived';
  const versions=new Map([[PID,structuredClone(initial)],[OTHER,[]]]),calls=[],timers=new Map(),observers=[],events=new Map();let sequence=0,timerId=0;
  class MutationObserver {
    constructor(fn){this.fn=fn;this.active=false;observers.push(this);}
    observe(){this.active=true;}
    disconnect(){this.active=false;}
  }
  class CustomEvent {constructor(type,options){this.type=type;this.detail=options.detail;}}
  const window={addEventListener(type,fn){if(!events.has(type))events.set(type,new Set());events.get(type).add(fn);},removeEventListener(type,fn){events.get(type)?.delete(fn);},dispatchEvent(e){for(const fn of events.get(e.type)||[])fn(e);},Chat:{setActivity(){}}};
  const ctx=ensureUtilInContext(vm.createContext({window,document:doc,console,AbortController,MutationObserver,CustomEvent,Date,
    crypto:{randomUUID:()=>String(++sequence).padStart(32,'0')},
    setTimeout:(fn,delay)=>{const id=++timerId;timers.set(id,{fn,delay});return id;},clearTimeout:id=>timers.delete(id),
    fetch:async(url,options={})=>{
      const method=options.method||'GET',payload=options.body?JSON.parse(options.body):null;
      calls.push({url,method,body:payload,signal:options.signal});
      const custom=await override(url,method,payload,{versions,projects,calls});if(custom)return custom;
      if(url.endsWith('?include_archived=true'))return response({status:'ok',projects:[...projects.values()]});
      if(url.startsWith('/api/proactive/'))return response({status:'ok',tasks:[]});
      if(url==='/api/research-projects'&&method==='POST'){
        const p={...project(payload.request_id),...payload};projects.set(p.id,p);versions.set(p.id,[]);return response({status:'ok',project:p},201);
      }
      const pid=url.split('/')[3],p=projects.get(pid);if(!p)throw Error('未知课题 '+url);
      if(url.endsWith('/papers'))return response({status:'ok',shelf:{project_id:pid,items:papers}});
      if(!url.includes('/directions')){
        if(method==='PATCH')Object.assign(p,payload,{revision:p.revision+1});return response({status:'ok',project:p});
      }
      const list=versions.get(pid),ending=url.split('/directions')[1];
      if(!ending)return response({status:'ok',active:list.find(v=>v.status==='active')||null,draft:[...list].reverse().find(v=>v.status==='draft')||null,versions:[...list].sort((a,b)=>b.version-a.version).map(({version,status,source,created_at,confirmed_at,reason})=>({version,status,source,created_at,confirmed_at,reason})),revision:p.revision});
      if(ending==='/draft'&&method==='POST'){
        let v=list.find(v=>v.origin.request_id===payload.request_id);
        if(!v){v=version({project_id:pid,version:list.length+1,status:payload.mode==='ai'?'generating':'draft',source:payload.mode==='ai'?'ai':'user',body:payload.body||{},origin:{request_id:payload.request_id}});list.push(v);}
        return response({status:'ok',direction:{...v,revision:p.revision}},201);
      }
      const v=list.find(v=>v.version===Number(ending.split('/')[1]));assert.ok(v,'存在请求的方向版本');
      if(method==='PATCH')v.body=payload.body;
      if(ending.endsWith('/confirm')){assert.equal(payload.revision,p.revision);list.filter(x=>x.status==='active').forEach(x=>x.status='superseded');v.status='active';v.confirmed_at=1700001000;p.revision++;}
      if(ending.endsWith('/cancel'))v.status='cancelled';
      return response({status:'ok',direction:{...v,revision:p.revision}});
    }}));
  vm.runInContext(source,ctx);
  if(full){vm.runInContext(workbench,ctx);await window.ProjectWorkbench.refresh(container);}
  else await window.ProjectDirections.mount(container,projects.get(PID),{conversation});
  const host=()=>doc.getElementById('rp-directions');
  const all=selector=>Array.from(host().querySelectorAll(selector));
  const button=a=>all('[data-pd-action]').find(n=>n.dataset.pdAction===a);
  const click=async(a,where={})=>{const node=all('[data-pd-action]').find(n=>n.dataset.pdAction===a&&Object.entries(where).every(([k,v])=>n.dataset[k]===String(v)));assert.ok(node,a);await node.emit('click');await settle();};
  const field=(name,n=0,j=0)=>all('[data-pd-field]').find(x=>x.dataset.pdField===name&&Number(x.dataset.direction)===n&&(name!=='lane'||Number(x.dataset.lane)===j));
  const set=async(name,value,n=0,j=0)=>{const node=field(name,n,j);assert.ok(node,name);node.value=value;await node.emit('input');};
  const submit=async id=>{await host().querySelector('#'+id).emit('submit');await settle();};
  const tick=async()=>{const entry=[...timers].find(([,v])=>v.delay===3000);assert.ok(entry,'有三秒轮询');timers.delete(entry[0]);await entry[1].fn();await settle();};
  const mount=async(pid=PID)=>{const old=host();if(old)old.remove();const next=new Element();next.id='rp-directions';doc.appendChild(next);await window.ProjectDirections.mount(next,projects.get(pid));};
  const notify=()=>observers.filter(o=>o.active).forEach(o=>o.fn());
  return {doc,container,window,ctx,projects,versions,calls,timers,events,observers,host,all,button,click,field,set,submit,tick,mount,notify};
}

test('脚本顺序、工作台挂载和新建可选入口连接生产代码',async()=>{
  const index=readFileSync(new URL('../index.html',import.meta.url),'utf8');
  const at=index.indexOf('/static/js/project-directions.js');assert.ok(at>=0&&at<index.indexOf('/static/js/research-projects.js'));
  const h=await harness([],{full:true});assert.ok(h.doc.getElementById('rp-directions-text'));
  const select=h.container.querySelectorAll('[data-rp-action]').find(n=>n.dataset.pid===PID);await select.emit('click');await settle();
  assert.ok(h.host());assert.match(h.host().textContent,/关注方向/);assert.ok(h.calls.some(c=>c.url===BASE));
});

test('空方向与固定说明；首次读取失败不冒充空方向',async()=>{
  const h=await harness();assert.match(h.host().textContent,/还没有已确认的方向。/);assert.match(h.host().textContent,/你确认之后才生效/);assert.match(h.host().textContent,/每次修改都会留下版本/);
  const bad=await harness([],{override:url=>url===BASE?response({detail:'存储不可用'},503):null});
  assert.match(bad.host().textContent,/存储不可用/);assert.doesNotMatch(bad.host().textContent,/还没有已确认/);assert.equal(bad.button('ai').disabled,true);
});

test('生效版本完整显示来源、时间、描述、分类、检索要求和不想看',async()=>{
  const h=await harness([version({status:'active',source:'migrated',confirmed_at:1700000000})]);
  for(const text of ['当前生效版本 v1','从旧订阅迁入','确认时间','reasoning','关注可验证推理','cs.AI','reasoning budget','报告计算成本','只是刷榜','保留备注'])assert.ok(h.host().textContent.includes(text),text);
  assert.equal(h.button('confirm'),undefined);
});

test('AI 草稿展示 rationale 与不是事实的明确标注，初始只读并允许编辑确认',async()=>{
  const h=await harness([version({source:'ai',origin:{rationale:'依据用户描述；领域覆盖不确定'}})]);
  assert.match(h.host().textContent,/草稿 v1（助手起草）/);assert.match(h.host().textContent,/助手的依据和不确定的地方/);assert.match(h.host().textContent,/这是助手的说明，不是事实/);assert.match(h.host().textContent,/领域覆盖不确定/);
  assert.ok(h.button('edit'));assert.equal(h.button('confirm').disabled,false);assert.equal(h.host().querySelector('#pd-editor'),null);
});

test('generating 从版本历史补读，每三秒轮询，成功转草稿停止',async()=>{
  const h=await harness([version({status:'generating',source:'ai',body:{}})]);
  assert.match(h.host().textContent,/助手正在起草…/);assert.ok(h.calls.some(c=>c.url===BASE+'/1'));
  assert.equal([...h.timers.values()].filter(t=>t.delay===3000).length,1);
  Object.assign(h.versions.get(PID)[0],{status:'draft',body:body(),origin:{rationale:'模型说明'}});await h.tick();
  assert.match(h.host().textContent,/草稿 v1/);assert.match(h.host().textContent,/模型说明/);assert.equal(h.timers.size,0);
});

test('生成失败显示原因与重新起草，失败和已取消均停止轮询',async()=>{
  const h=await harness([version({status:'generating',source:'ai',body:{}})]);
  Object.assign(h.versions.get(PID)[0],{status:'failed',reason:'模型未配置'});await h.tick();
  assert.match(h.host().textContent,/模型未配置/);assert.equal(h.button('ai').textContent,'重新起草');assert.equal(h.timers.size,0);
  await h.click('ai');assert.ok(h.host().querySelector('#pd-ai-form'));
  const stopped=await harness([version({status:'generating',source:'ai',body:{}})]);
  stopped.versions.get(PID)[0].status='cancelled';await stopped.tick();assert.equal(stopped.timers.size,0);
});

test('草稿与生成中都可取消；不会确认或修改当前生效版本',async()=>{
  for(const status of ['draft','generating']){
    const h=await harness([version({version:1,status:'active',confirmed_at:1}),version({version:2,status,source:'ai',body:status==='draft'?body('new'): {}})]);
    await h.click('cancel');assert.ok(h.calls.some(c=>c.url===BASE+'/2/cancel'&&c.method==='POST'&&c.body===null));
    assert.equal(h.versions.get(PID)[0].status,'active');assert.equal(h.timers.size,0);
  }
});

test('AI 请求号合法，材料仅含 active 文献，不把移出论文混入',async()=>{
  const h=await harness([],{papers:[paper('active-a'),paper('removed-b','removed'),paper('active-c')]});await h.click('ai');
  assert.match(h.host().textContent,/论文 active-a/);assert.doesNotMatch(h.host().textContent,/removed-b/);
  const text=h.host().querySelector('#pd-text');text.value='研究推理，不想看刷榜';await text.emit('input');assert.match(h.host().querySelector('#pd-remaining').textContent,/2990/);
  const checks=h.all('[data-pd-paper]');checks[0].checked=true;await checks[0].emit('change');checks[1].checked=true;await checks[1].emit('change');
  await h.submit('pd-ai-form');const post=h.calls.find(c=>c.method==='POST');
  assert.equal(post.url,BASE+'/draft');assert.equal(post.body.mode,'ai');assert.match(post.body.request_id,/^[a-f0-9]{32}$/);assert.deepEqual(post.body.materials,['active-a','active-c']);assert.equal(post.body.text,text.value);
  assert.match(h.host().textContent,/助手正在起草/);assert.equal([...h.timers.values()].filter(t=>t.delay===3000).length,1);
});

test('知识库关注设置能沿当前草稿继续对话，并显式确认最后一版',async()=>{
  const empty=await harness([],{conversation:true});
  assert.ok(empty.host().querySelector('#pd-text'));
  assert.match(empty.host().textContent,/告诉助手你关心什么/);
  const h=await harness([version({version:1,status:'active',confirmed_at:1})],{conversation:true});
  const send=async text=>{
    const input=h.host().querySelector('#pd-text');
    input.value=text;
    await h.submit('pd-ai-form');
    return h.calls.filter(call=>call.url===BASE+'/draft').at(-1).body;
  };
  const complete=async tag=>{
    const last=h.versions.get(PID).at(-1);
    Object.assign(last,{status:'draft',body:body(tag),origin:{...last.origin,rationale:'按本轮关注内容更新'}});
    await h.tick();
  };
  assert.equal((await send('关注视觉模型评估')).basis_version,1);
  await complete('visual_eval');
  assert.match(h.host().querySelector('.kb-focus-question').textContent,/关注视觉模型评估/);
  assert.match(h.host().textContent,/助手 · 草稿 v2/);
  assert.equal(h.host().querySelector('#pd-text').value,'');
  assert.equal((await send('优先收录有开放代码的研究')).basis_version,2);
  await complete('reproducible');
  assert.equal(h.versions.get(PID)[0].status,'active');
  await h.click('confirm');
  await h.click('confirm-send');
  assert.equal(h.versions.get(PID).find(item=>item.status==='active').version,3);
});

test('AI 非空、三千字与十篇上限在前端生效；材料失败仍能无材料起草',async()=>{
  const h=await harness([],{papers:Array.from({length:11},(_,i)=>paper('p'+i))});await h.click('ai');
  await h.submit('pd-ai-form');assert.match(h.host().textContent,/1 至 3000/);assert.equal(h.calls.filter(c=>c.method==='POST').length,0);
  h.host().querySelector('#pd-text').value='字'.repeat(3001);await h.submit('pd-ai-form');assert.equal(h.calls.filter(c=>c.method==='POST').length,0);
  const checks=h.all('[data-pd-paper]');for(const node of checks){node.checked=true;await node.emit('change');}assert.equal(checks[10].checked,false);assert.match(h.host().textContent,/最多选择 10/);
  h.host().querySelector('#pd-text').value='字'.repeat(3000);await h.submit('pd-ai-form');assert.equal(h.calls.find(c=>c.method==='POST').body.materials.length,10);
  const bad=await harness([],{override:url=>url.endsWith('/papers')?response({detail:'论文库未连接'},503):null});await bad.click('ai');assert.match(bad.host().textContent,/论文库未连接/);
  bad.host().querySelector('#pd-text').value='直接起草';await bad.submit('pd-ai-form');assert.deepEqual(bad.calls.find(c=>c.method==='POST').body.materials,[]);
});

test('手动新增 POST，去重分类、清理空白，按行解析检索式和 requirement',async()=>{
  const h=await harness();await h.click('manual');
  await h.set('tag',' manual ');await h.set('description',' 真实研究问题 ');await h.set('categories',' cs.AI, ,cs.AI，cs.LG ');await h.set('exclude',' 刷榜, ，广告 ');await h.set('lane','reasoning | 有实验\nagent planning');
  await h.submit('pd-editor');const post=h.calls.find(c=>c.method==='POST');assert.equal(post.url,BASE+'/draft');assert.equal(post.body.mode,'manual');assert.match(post.body.request_id,/^[a-f0-9]{32}$/);
  const d=post.body.body.directions[0];assert.equal(d.tag,'manual');assert.equal(d.description,'真实研究问题');assert.deepEqual(d.categories,['cs.AI','cs.LG']);assert.deepEqual(d.exclude,['刷榜','广告']);
  assert.deepEqual(d.lanes,[{lane_id:'manual/k1',kind:'keyword',query_en:'reasoning',requirement:'有实验'},{lane_id:'manual/k2',kind:'keyword',query_en:'agent planning',requirement:''}]);
  assert.equal(h.host().querySelector('#pd-editor'),null);assert.match(h.host().textContent,/草稿 v1（手动）/);
});

test('编辑已有草稿 PATCH 携带课题 revision；未保存修改时确认禁用',async()=>{
  const h=await harness([version()]);h.projects.get(PID).revision=7;await h.click('refresh');await h.click('edit');
  await h.set('description','修改后的研究范围');assert.equal(h.button('confirm').disabled,true);assert.match(h.host().textContent,/有未保存修改/);
  await h.click('confirm');assert.equal(h.calls.filter(c=>c.url.endsWith('/confirm')).length,0);
  await h.submit('pd-editor');const patch=h.calls.find(c=>c.method==='PATCH');assert.equal(patch.url,BASE+'/1');assert.equal(patch.body.revision,7);assert.equal(patch.body.body.note,'保留备注');assert.equal(patch.body.body.directions[0].description,'修改后的研究范围');assert.equal(h.button('confirm').disabled,false);
});

test('校验 tag、描述、分类、检索式与不想看；错误就地显示且不请求后端',async()=>{
  const cases=[['tag','',/tag/],['tag','a/b',/tag/],['tag','a'.repeat(41),/tag/],['description','',/描述/],['description','字'.repeat(301),/描述/],['categories','bad category',/分类/],['categories',Array.from({length:11},(_,i)=>'cs.A'+i).join(','),/分类/],['lane','',/检索式/],['lane','a'.repeat(301),/检索式/],['lane',Array(7).fill('query').join('\n'),/1 至 6/],['exclude','字'.repeat(61),/不想看/],['exclude',Array.from({length:21},(_,i)=>'词'+i).join(','),/不想看/],['note','字'.repeat(501),/备注/]];
  for(const [key,value,pattern] of cases){const h=await harness([version()]);await h.click('edit');await h.set(key,value);await h.submit('pd-editor');assert.match(h.host().querySelector('#pd-edit-error').textContent,pattern,key);assert.equal(h.calls.filter(c=>c.method!=='GET').length,0,key);assert.equal(h.button('confirm').disabled,true);}
});

test('方向和检索式可增删，八个方向与六条检索式的上限不可越过，tag 唯一',async()=>{
  const h=await harness([version()]);await h.click('edit');await h.set('description','暂存修改');
  for(let i=0;i<7;i++)await h.click('add-direction');assert.equal(h.button('add-direction').disabled,true);assert.equal(h.host().querySelectorAll('fieldset').length,8);assert.equal(h.field('description').value,'暂存修改');
  for(let i=0;i<6;i++)await h.click('remove-direction',{direction:1});assert.equal(h.host().querySelectorAll('fieldset').length,2);
  await h.set('tag','reasoning',1);await h.set('description','重复方向',1);await h.set('lane','query',1);await h.submit('pd-editor');assert.match(h.host().querySelector('#pd-edit-error').textContent,/唯一/);
  await h.click('remove-direction',{direction:1});for(let i=0;i<5;i++)await h.click('add-lane',{direction:0});
  const add=h.all('[data-pd-action]').find(n=>n.dataset.pdAction==='add-lane');assert.equal(add.disabled,true);
  await h.click('remove-lane',{direction:0,lane:1});assert.equal(h.all('[data-pd-field]').filter(n=>n.dataset.pdField==='lane').length,5);assert.equal(h.field('lane').value,'reasoning budget | 报告计算成本');
});

test('后端 422 detail 原样显示，保留编辑输入',async()=>{
  const h=await harness([version()],{override:(_u,m)=>m==='PATCH'?response({detail:'这个分类未获支持：请重新核对'},422):null});await h.click('edit');await h.set('description','未保存的描述');await h.submit('pd-editor');
  assert.equal(h.host().querySelector('#pd-edit-error').textContent,'这个分类未获支持：请重新核对');assert.equal(h.field('description').value,'未保存的描述');
});

test('确认对话展示新增、删除、检索条数变化；返回和 Escape 不写入',async()=>{
  const h=await harness([version({status:'active',body:body('old',['a','b'])}),version({version:2,body:body('new',['c'])})]);await h.click('confirm');
  const dialog=h.host().querySelector('.pd-confirm');assert.equal(dialog.role,'dialog');assert.equal(dialog['aria-modal'],'true');
  for(const text of ['确认后，每日扫描、推荐和入库会按这一版方向进行；旧版本保留。','新增方向：new','删除方向：old','检索式总数：2 → 1','new：检索式 0 → 1'])assert.ok(dialog.textContent.includes(text),text);
  await h.click('confirm-close');assert.equal(h.host().querySelector('.pd-confirm'),null);await h.click('confirm');await h.host().emit('keydown',{key:'Escape'});assert.equal(h.host().querySelector('.pd-confirm'),null);assert.equal(h.calls.filter(c=>c.method!=='GET').length,0);
});

test('确认提交当前 revision，成功刷新生效版本与历史，不再留草稿确认按钮',async()=>{
  const h=await harness([version({status:'active'}),version({version:2,body:body('new')})]);await h.click('confirm');await h.click('confirm-send');
  const post=h.calls.find(c=>c.url.endsWith('/confirm'));assert.deepEqual(post.body,{revision:1});assert.equal(h.projects.get(PID).revision,2);
  assert.match(h.host().textContent,/当前生效版本 v2/);assert.match(h.host().textContent,/已确认生效/);assert.equal(h.button('confirm'),undefined);assert.equal(h.versions.get(PID)[0].status,'superseded');assert.equal(h.timers.size,0);
});

test('确认冲突 409 给固定提示并重读，下一次使用新 revision',async()=>{
  let conflict=true;
  const h=await harness([version()],{override:(u,m,_b,{projects})=>{if(u.endsWith('/confirm')&&m==='POST'&&conflict){conflict=false;projects.get(PID).revision=4;return response({detail:'课题并发修改'},409);}}});
  const before=h.calls.filter(c=>c.url===BASE).length;await h.click('confirm');await h.click('confirm-send');assert.match(h.host().textContent,/课题已被修改，请刷新后再确认/);assert.ok(h.calls.filter(c=>c.url===BASE).length>before);assert.equal(h.host().querySelector('.pd-confirm'),null);
  await h.click('confirm');await h.click('confirm-send');assert.deepEqual(h.calls.filter(c=>c.url.endsWith('/confirm')).map(c=>c.body.revision),[1,4]);assert.match(h.host().textContent,/已确认生效/);
});

test('版本历史按点击补读只读正文，失败提示与跨版本乱序防护',async()=>{
  const slow=deferred();let delay=false;
  const h=await harness([version({status:'superseded',body:body('old')}),version({version:2})],{override:async u=>{if(u===BASE+'/1'&&delay){await slow.promise;return response({status:'ok',direction:version({status:'superseded',body:body('late-old')})});}}});
  delay=true;const first=h.click('history',{version:1});await settle();await h.click('history',{version:2});slow.resolve();await first;
  assert.match(h.host().textContent,/版本 v2（只读）/);assert.doesNotMatch(h.host().textContent,/late-old/);assert.equal(h.host().querySelector('#pd-history').open,true);
  await h.click('history',{version:1});assert.ok(h.calls.some(c=>c.url===BASE+'/1'));assert.match(h.host().textContent,/版本 v1（只读）/);
});

test('归档课题展示原因，所有草稿、AI、编辑、确认、取消写入口均隐藏',async()=>{
  for(const status of ['draft','generating','failed']){
    const h=await harness([version({status,source:'ai',reason:status==='failed'?'模型失败':''})],{archived:true});
    assert.match(h.host().textContent,/课题已归档，关注方向只读/);for(const a of ['ai','manual','edit','confirm','cancel'])assert.equal(h.button(a),undefined,a);
    await h.click('history',{version:1});assert.match(h.host().textContent,/只读/);assert.equal(h.calls.filter(c=>c.method!=='GET').length,0);h.window.ProjectDirections.unmount();assert.equal(h.timers.size,0);
  }
});

test('正文、reason、rationale、材料标题、表单与历史文字全部转义',async()=>{
  const attack='<img src=x onerror=bad()><script>bad()</script>&"\'';
  const b=body(attack);b.directions[0].description=attack;b.directions[0].categories=[attack];b.directions[0].lanes[0].query_en=attack;b.directions[0].lanes[0].requirement=attack;b.directions[0].exclude=[attack];b.note=attack;
  const h=await harness([version({source:'ai',body:b,origin:{rationale:attack},reason:attack})],{papers:[{...paper('p'),title:attack}]});
  assert.equal(walk(h.doc).some(n=>['img','script'].includes(n.tag)),false);assert.ok(h.host().textContent.includes(attack));await h.click('edit');assert.equal(h.field('tag').value,attack);await h.click('close-editor');await h.click('ai');await h.click('history',{version:1});assert.equal(walk(h.doc).some(n=>['img','script'].includes(n.tag)),false);
});

test('卸载、外层移除、pagehide、重新挂载和切换课题清除全部计时器',async()=>{
  for(const kind of ['unmount','detach','pagehide','activity','remount','switch']){
    const h=await harness([version({status:'generating',source:'ai',body:{}})]);assert.equal(h.timers.size,1);
    if(kind==='unmount')h.window.ProjectDirections.unmount();
    if(kind==='detach'){h.host().remove();h.notify();}
    if(kind==='pagehide')h.window.dispatchEvent({type:'pagehide'});
    if(kind==='activity')h.window.dispatchEvent({type:'activity-changed',detail:{name:'chat'}});
    if(kind==='remount'){await h.mount();assert.equal(h.timers.size,1);h.window.ProjectDirections.unmount();}
    if(kind==='switch')await h.mount(OTHER);
    assert.equal(h.timers.size,0,kind);assert.equal(h.events.get('pagehide')?.size||0,kind==='switch'?1:0,kind);
  }
});

test('轮询读取失败保留生成状态并继续三秒重试；脱离 DOM 时不再发请求',async()=>{
  let fail=false;
  const h=await harness([version({status:'generating',source:'ai',body:{}})],{override:u=>u===BASE&&fail?response({detail:'暂时断开'},503):null});
  fail=true;await h.tick();assert.match(h.host().textContent,/暂时断开/);assert.equal(h.timers.size,1);const before=h.calls.length;h.host().remove();await h.tick();assert.equal(h.calls.length,before);assert.equal(h.timers.size,0);
});

test('卸载中断在途请求，清理超时；迟到列表与 mutation 不污染新挂载',async()=>{
  for(const operation of ['list','mutation']){
    const slow=deferred();let wait=false;
    const h=await harness([version()],{override:async(u,m)=>{if(wait&&((operation==='list'&&u===BASE&&m==='GET')||(operation==='mutation'&&m==='PATCH'))){wait=false;await slow.promise;return operation==='list'?response({status:'ok',active:version({status:'active',body:body('late')}),draft:null,versions:[],revision:99}):response({status:'ok',direction:version({body:body('late')})});}}});
    if(operation==='mutation'){await h.click('edit');await h.set('description','旧课题输入');}
    wait=true;const pending=operation==='list'?h.click('refresh'):h.submit('pd-editor');await settle();const old=h.calls.at(-1);assert.equal(h.timers.size,1);
    await h.mount(OTHER);assert.equal(old.signal.aborted,true);assert.equal(h.timers.size,0);slow.resolve();await pending;
    assert.doesNotMatch(h.host().textContent,/late|旧课题输入/);assert.equal(h.timers.size,0);
  }
});

test('新建成功后才起草，可选文字不进入原创建请求，创建与起草各自请求号固定',async()=>{
  const h=await harness([],{full:true});const el=id=>h.doc.getElementById('rp-'+id);
  el('title').value='新课题';el('objective').value='原创建目标';el('directions-text').value='关注 agent 的失败恢复';await el('form').emit('submit');await settle();
  const create=h.calls.find(c=>c.url==='/api/research-projects'&&c.method==='POST'),ai=h.calls.find(c=>c.url.endsWith('/directions/draft'));
  assert.deepEqual(Object.keys(create.body).sort(),['objective','request_id','stage','title']);assert.equal(ai.body.mode,'ai');assert.equal(ai.body.text,'关注 agent 的失败恢复');assert.deepEqual(ai.body.materials,[]);assert.notEqual(ai.body.request_id,create.body.request_id);assert.ok(ai.url.includes(create.body.request_id));
  assert.match(h.host().textContent,/助手正在起草/);h.window.ProjectDirections.unmount();assert.equal(h.timers.size,0);
});

test('不填可选文字、创建失败均不发起方向；响应丢失重试保留同一创建与原文字',async()=>{
  const empty=await harness([],{full:true});const e=id=>empty.doc.getElementById('rp-'+id);e('title').value='无方向';e('objective').value='研究目标';await e('form').emit('submit');await settle();assert.equal(empty.calls.filter(c=>c.url.endsWith('/directions/draft')).length,0);
  let first=true;
  const h=await harness([],{full:true,override:(u,m)=>{if(u==='/api/research-projects'&&m==='POST'&&first){first=false;throw Error('响应丢失');}}});const el=id=>h.doc.getElementById('rp-'+id);
  el('title').value='请求重试';el('objective').value='研究目标';el('directions-text').value='原始方向';await el('form').emit('submit');await settle();assert.equal(h.calls.filter(c=>c.url.endsWith('/directions/draft')).length,0);assert.equal(el('directions-text').disabled,true);
  el('directions-text').value='不会提交这个新值';await el('form').emit('submit');await settle();const posts=h.calls.filter(c=>c.url==='/api/research-projects'&&c.method==='POST');assert.deepEqual(posts[0].body,posts[1].body);assert.equal(h.calls.find(c=>c.url.endsWith('/directions/draft')).body.text,'原始方向');h.window.ProjectDirections.unmount();
});

test('新建后 AI 失败不会重报创建失败，失败原因留在方向表单可重新起草',async()=>{
  const h=await harness([],{full:true,override:(u,m)=>u.endsWith('/directions/draft')&&m==='POST'?response({detail:'模型不可用'},503):null});const el=id=>h.doc.getElementById('rp-'+id);
  el('title').value='保留已创建课题';el('objective').value='目标';el('directions-text').value='待起草方向';await el('form').emit('submit');await settle();assert.match(h.host().textContent,/课题已创建，方向起草失败：模型不可用/);assert.equal(h.host().querySelector('#pd-text').value,'待起草方向');assert.equal(el('title').value,'保留已创建课题');
});

test('确认方向的已知 revision 增量同步目标草稿；子表单不会冒泡保存项目',async()=>{
  const h=await harness([version()],{full:true});const select=h.container.querySelectorAll('[data-rp-action]').find(n=>n.dataset.pid===PID);await select.emit('click');await settle();
  const objective=h.doc.getElementById('rp-objective');objective.value='尚未保存的目标';await objective.emit('input');await h.click('edit');await h.set('description','方向编辑');await h.submit('pd-editor');assert.equal(h.calls.filter(c=>c.method==='PATCH'&&!c.url.includes('/directions')).length,0);
  await h.click('confirm');await h.click('confirm-send');await h.doc.getElementById('rp-form').emit('submit');await settle();const patch=h.calls.find(c=>c.method==='PATCH'&&c.url==='/api/research-projects/'+PID);assert.equal(patch.body.revision,2);assert.equal(patch.body.objective,'尚未保存的目标');
});

test('确认弹窗 Tab 和 Shift+Tab 循环，Escape 关闭且不发送确认',async()=>{
  const h=await harness([version()]);await h.click('confirm');const dialog=h.host().querySelector('.pd-confirm');
  const buttons=Array.from(dialog.querySelectorAll('button')),focused=[];buttons.forEach((node,i)=>node.focus=()=>focused.push(i));
  await dialog.emit('keydown',{key:'Tab'});await buttons[1].emit('keydown',{key:'Tab'});await buttons[0].emit('keydown',{key:'Tab',shiftKey:true});assert.deepEqual(focused,[0,0,1]);
  await buttons[1].emit('keydown',{key:'Escape'});assert.equal(h.host().querySelector('.pd-confirm'),null);assert.equal(h.calls.filter(c=>c.method!=='GET').length,0);
});

test('AI 可接受顶层 generating 回执，读取生成中状态；无未清理请求超时',async()=>{
  const h=await harness([],{override:(u,m,b,{versions})=>{
    if(u===BASE+'/draft'&&m==='POST'){const v=version({status:'generating',source:'ai',body:{},origin:{request_id:b.request_id}});versions.get(PID).push(v);return response({status:'generating',direction:{...v,revision:1}},201);}
  }});
  await h.click('ai');h.host().querySelector('#pd-text').value='生成方向';await h.submit('pd-ai-form');assert.match(h.host().textContent,/助手正在起草/);assert.deepEqual([...h.timers.values()].map(t=>t.delay),[3000]);h.window.ProjectDirections.unmount();assert.equal(h.timers.size,0);
});

test('AI 提交成功但列表暂时不可读时保留生成回执，继续轮询直至草稿',async()=>{
  let fail=false;
  const h=await harness([],{override:(u,m)=>{if(u===BASE+'/draft'&&m==='POST')fail=true;if(u===BASE&&fail)return response({detail:'列表暂不可读'},503);}});
  await h.click('ai');h.host().querySelector('#pd-text').value='生成方向';await h.submit('pd-ai-form');assert.match(h.host().textContent,/列表暂不可读/);assert.match(h.host().textContent,/助手正在起草/);assert.equal(h.timers.size,1);
  fail=false;Object.assign(h.versions.get(PID)[0],{status:'draft',body:body()});await h.tick();assert.match(h.host().textContent,/草稿 v1/);assert.equal(h.timers.size,0);
});

test('AI 与手动新增在响应丢失时重用原请求号，不重复创建版本',async()=>{
  for(const mode of ['ai','manual']){
    let first=true;
    const h=await harness([],{override:(u,m,b,{versions})=>{if(u===BASE+'/draft'&&m==='POST'&&first){first=false;versions.get(PID).push(version({status:mode==='ai'?'generating':'draft',source:mode==='ai'?'ai':'user',body:b.body||{},origin:{request_id:b.request_id}}));throw Error('回执丢失');}}});
    await h.click(mode);if(mode==='ai')h.host().querySelector('#pd-text').value='同一份输入';else {await h.set('tag','manual');await h.set('description','研究问题');await h.set('lane','query');}
    await h.submit(mode==='ai'?'pd-ai-form':'pd-editor');assert.match(h.host().textContent,/回执丢失/);
    await h.submit(mode==='ai'?'pd-ai-form':'pd-editor');const posts=h.calls.filter(c=>c.method==='POST');assert.equal(posts.length,2);assert.deepEqual(posts[0].body,posts[1].body);assert.equal(h.versions.get(PID).length,1);h.window.ProjectDirections.unmount();
  }
});

test('错课题响应与错误 mutation 回执不能开放或清空当前草稿；历史 404 显示 detail',async()=>{
  const bad=await harness([version()],{override:u=>u===BASE?response({status:'ok',active:null,draft:version({project_id:OTHER}),versions:[],revision:1}):null});assert.match(bad.host().textContent,/身份或版本不一致/);assert.equal(bad.button('manual').disabled,true);
  const h=await harness([version()],{override:(u,m)=>m==='PATCH'?response({status:'ok',direction:version({project_id:OTHER,revision:1})}):u===BASE+'/1'&&m==='GET'?response({detail:'指定历史已不存在'},404):null});
  await h.click('edit');await h.set('description','当前课题输入');await h.submit('pd-editor');assert.equal(h.field('description').value,'当前课题输入');assert.equal(h.button('confirm').disabled,true);assert.match(h.host().textContent,/身份/);
  await h.click('history',{version:1});assert.match(h.host().textContent,/指定历史已不存在/);
});

test('同一课题重新挂载时，旧列表迟到不能覆盖新版本内容或添加轮询',async()=>{
  const slow=deferred();let wait=false;
  const h=await harness([version()],{override:async(u,m)=>{if(u===BASE&&m==='GET'&&wait){wait=false;await slow.promise;return response({status:'ok',active:null,draft:version({status:'generating',body:{}}),versions:[],revision:1});}}});
  wait=true;const old=h.click('refresh');await settle();h.versions.get(PID)[0].body=body('current');await h.mount();slow.resolve();await old;
  assert.match(h.host().textContent,/current/);assert.doesNotMatch(h.host().textContent,/助手正在起草/);assert.equal(h.timers.size,0);
});

test('面板只隐藏而未移除时，观察器也销毁轮询和活动事件监听',async()=>{
  const h=await harness([version({status:'generating',body:{}})]),panel=new Element('section');panel.dataset.viewPanel='projects';h.doc.appendChild(panel);panel.appendChild(h.host());
  await h.window.ProjectDirections.mount(h.host(),h.projects.get(PID));assert.equal(h.timers.size,1);panel.className='hidden';h.notify();assert.equal(h.timers.size,0);assert.equal(h.events.get('activity-changed').size,0);
});

test('查询创建回执后自动起草，原创建响应丢失时不提前调用方向接口',async()=>{
  const h=await harness([],{full:true,override:(u,m,b,{projects,versions})=>{if(u==='/api/research-projects'&&m==='POST'){projects.set(b.request_id,{...project(b.request_id),...b});versions.set(b.request_id,[]);throw Error('创建响应丢失');}}});
  const el=id=>h.doc.getElementById('rp-'+id);el('title').value='回执恢复';el('objective').value='研究目标';el('directions-text').value='研究 agent';await el('form').emit('submit');await settle();assert.equal(h.calls.filter(c=>c.url.endsWith('/directions/draft')).length,0);
  await el('confirm').emit('click');await settle();const ai=h.calls.find(c=>c.url.endsWith('/directions/draft'));assert.equal(ai.body.text,'研究 agent');assert.equal(h.calls.filter(c=>c.url==='/api/research-projects'&&c.method==='POST').length,1);assert.match(h.host().textContent,/助手正在起草/);h.window.ProjectDirections.unmount();
});
