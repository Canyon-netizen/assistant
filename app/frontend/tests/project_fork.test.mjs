import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import {readFileSync} from 'node:fs';
import {Element, walk} from './helpers/workflow-dom.mjs';

import { ensureUtilInContext } from './helpers/load-util.mjs';
const workbench = readFileSync(new URL('../js/research-projects.js', import.meta.url), 'utf8');
const plans = readFileSync(new URL('../js/project-plans.js', import.meta.url), 'utf8');
const projectChat = readFileSync(new URL('../js/project-chat.js', import.meta.url), 'utf8');
const PID = 'a'.repeat(32), NEW = 'b'.repeat(32), PLAN = 'c'.repeat(32);
const API = '/api/research-projects', SOURCE = API + '/' + PID;
const project = {id:PID,title:'科研 <img onerror="danger()">',objective:'源目标',stage:'idea_review',
  status:'active',revision:3,tasks:[]};
const response = (body,status=200) => ({ok:status>=200&&status<300,status,json:async()=>structuredClone(body)});

function dom() {
  const document = new Element('document'), container = new Element();
  document.appendChild(container);
  document.getElementById = id => walk(document).find(node => node.id === id) || null;
  return {document, container, get:id=>document.getElementById(id)};
}

async function harness({archived=false, loseReply=false, activeDirectionCount=2, suggest}={}) {
  const {document,container,get}=dom(), views=[], chats=[];
  const window={Chat:{setActivity:()=>window.ProjectWorkbench.refresh(container)},ResearchShell:{open:page=>views.push(page)}};
  const source={...project,status:archived?'archived':'active'};
  const calls=[];
  let child=null,sequence=0;
  const ctx=ensureUtilInContext(vm.createContext({window,document,AbortController,setTimeout,clearTimeout,structuredClone,
    crypto:{randomUUID:()=>++sequence===1?NEW:'d'.repeat(32)},
    fetch:async (url,options)=>{
      const body=options.body?JSON.parse(options.body):null;
      calls.push({url,method:options.method,body});
      if(url===API+'?include_archived=true')return response({status:'ok',projects:child?[child,source]:[source]});
      if(url.startsWith('/api/proactive'))return response({status:'ok',tasks:[]});
      if(url===SOURCE)return response({status:'ok',project:source});
      if(url===SOURCE+'/fork-suggest'&&suggest)return suggest();
      if(url===SOURCE+'/fork'){
        const replayed=!!child;
        child={...source,id:body.request_id,title:body.title,objective:body.objective,revision:1};
        if(loseReply&&!replayed)throw Error('连接中断');
        return response({status:'ok',source_project_id:PID,project:child,copied_papers:body.copy_all_papers?12:0,
          copied_directions:body.copy_active_directions?activeDirectionCount:0,replayed},replayed?200:201);
      }
      if(child&&url===API+'/'+child.id)return response({status:'ok',project:child});
      throw Error('未知请求 '+url);
    }}));
  vm.runInContext(workbench,ctx);
  vm.runInContext(projectChat,ctx);
  window.ProjectChat.start=(...args)=>chats.push(args);
  await window.ProjectWorkbench.open(PID);
  return {get,calls,container,window,views,chats,source,click:id=>get(id).emit('click'),submit:()=>get('rp-fork-form').emit('submit')};
}

test('分拆建议只预填可编辑的字段，展示来源与解释，并等待用户确认',async()=>{
  let resolve;
  const pending=new Promise(done=>{resolve=done;});
  const h=await harness({suggest:()=>pending});
  await h.click('rp-fork-btn');
  const generating=h.click('rp-fork-ai');
  assert.equal(h.get('rp-fork-ai').disabled,true);
  assert.equal(h.get('rp-fork-submit').disabled,true);
  assert.match(h.get('rp-fork-ai').textContent,/AI 正在分析课题与文献/);
  await h.click('rp-fork-ai');
  assert.deepEqual(h.calls.filter(call=>call.method==='POST'),[{url:SOURCE+'/fork-suggest',method:'POST',body:{}}]);
  const suggestion={title:'固定预算对照',objective:'只比较固定预算下的准确率和成本。',rationale:'先验证取舍边界 <img src=x>'};
  resolve(response({status:'ok',mode:'llm',suggestion}));
  await generating;
  assert.equal(h.get('rp-fork-ai').disabled,false);
  assert.equal(h.get('rp-fork-title').value,suggestion.title);
  assert.equal(h.get('rp-fork-objective').value,suggestion.objective);
  assert.match(h.get('rp-fork-ai-note').textContent,/由 AI 生成.*先验证取舍边界.*<img src=x>/);
  assert.equal(h.get('rp-fork-ai-note').querySelector('img'),null);
  assert.equal(h.calls.filter(call=>call.url===SOURCE+'/fork').length,0);
  h.get('rp-fork-title').value='人工调整标题';
  await h.submit();
  assert.equal(h.calls.find(call=>call.url===SOURCE+'/fork').body.title,'人工调整标题');
});

test('规则草案保留等待期间的手工编辑，取消后的迟到建议不能改写新表单',async()=>{
  let resolve;
  const h=await harness({suggest:()=>new Promise(done=>{resolve=done;})});
  const reply=()=>resolve(response({status:'ok',mode:'heuristic',
    suggestion:{title:'验证证据缺口',objective:'按规则拟定的小样本验证',rationale:'先记录基线'}}));
  await h.click('rp-fork-btn');
  const first=h.click('rp-fork-ai');
  h.get('rp-fork-title').value='等待时编辑的标题';
  reply();await first;
  assert.equal(h.get('rp-fork-title').value,'等待时编辑的标题');
  assert.equal(h.get('rp-fork-objective').value,'按规则拟定的小样本验证');
  assert.match(h.get('rp-fork-ai-note').textContent,/规则草案.*先记录基线.*已保留/);

  const old=h.click('rp-fork-ai');
  await h.click('rp-fork-cancel');
  await h.click('rp-fork-btn');
  reply();await old;
  assert.equal(h.get('rp-fork-objective').value,'');
  assert.equal(h.get('rp-fork-ai-note').hidden,true);
});

test('源课题版本在等待期间更新时丢弃旧建议并恢复分拆按钮',async()=>{
  let resolve;
  const h=await harness({suggest:()=>new Promise(done=>{resolve=done;})});
  await h.click('rp-fork-btn');
  const title=h.get('rp-fork-title').value;
  const generating=h.click('rp-fork-ai');
  h.source.revision++;
  h.source.objective='已更新的源课题目标';
  await h.window.ProjectWorkbench.refreshList();
  await h.click('rp-cancel');

  resolve(response({status:'ok',mode:'llm',suggestion:{
    title:'旧建议标题',objective:'基于旧目标的建议',rationale:'旧版本的依据'}}));
  await generating;
  assert.equal(h.get('rp-objective').value,h.source.objective);
  assert.equal(h.get('rp-fork-title').value,title);
  assert.equal(h.get('rp-fork-objective').value,'');
  assert.equal(h.get('rp-fork-ai-note').hidden,true);
  assert.equal(h.get('rp-fork-ai').disabled,false);
  assert.equal(h.get('rp-fork-submit').disabled,false);
});

test('离开源课题后返回，迟到建议未写入原课题的分拆草稿',async()=>{
  let resolve;
  const h=await harness({suggest:()=>new Promise(done=>{resolve=done;})});
  await h.click('rp-fork-btn');
  const title=h.get('rp-fork-title').value;
  const generating=h.click('rp-fork-ai');
  await h.click('rp-new');

  resolve(response({status:'ok',mode:'llm',suggestion:{
    title:'迟到标题',objective:'迟到目标',rationale:'分拆依据'}}));
  await generating;
  await h.window.ProjectWorkbench.open(PID);
  assert.equal(h.get('rp-fork-title').value,title);
  assert.equal(h.get('rp-fork-objective').value,'');
  assert.equal(h.get('rp-fork-ai-note').hidden,true);
  assert.equal(h.get('rp-fork-ai').disabled,false);
});

test('课题参谋按阶段预填，红队和计划入口切页，外部可直接打开课题子页',async()=>{
  const h=await harness();
  assert.match(h.container.querySelector('.rp-ai-copilot-bar').textContent,/AI 课题参谋/);
  await h.click('rp-copilot-chat');
  const [[subject,material,prompt]]=h.chats;
  assert.equal(subject.id,PID);assert.equal(material,null);assert.match(prompt,/红队质疑.*2 天 Kill-Test/);
  await h.click('rp-copilot-ideation');
  assert.deepEqual(h.views,['ideation']);
  await h.click('rp-copilot-plans');
  assert.equal(h.get('rp-tab-plans')['aria-selected'],'true');
  for(const section of ['papers','submission','overview']){
    await h.window.ProjectWorkbench.openSection(PID,section);
    assert.equal(h.get('rp-tab-'+section)['aria-selected'],'true');
  }
  await assert.rejects(h.window.ProjectWorkbench.openSection(PID,'toString'),/课题子页无法判读/);
  const archived=await harness({archived:true});
  assert.equal(archived.container.querySelector('.rp-ai-copilot-bar'),null);
});

test('从活跃课题分拆，直接请求复制两类材料，刷新并切换到新课题',async()=>{
  const h=await harness();
  assert.ok(h.get('rp-save')&&h.get('rp-archive'));
  await h.click('rp-fork-btn');
  assert.equal(h.get('rp-fork-btn')['aria-expanded'],'true');
  assert.equal(h.get('rp-fork-title').value,project.title+' · 分拆课题');
  assert.equal(h.container.querySelector('img'),null);
  assert.equal(h.get('rp-fork-papers').checked,true);
  assert.equal(h.get('rp-fork-directions').checked,true);
  await h.submit();
  assert.match(h.get('rp-message').textContent,/请填写新课题标题和研究目标/);
  assert.equal(h.calls.some(call=>call.method==='POST'),false);
  h.get('rp-fork-title').value='Paper 2';
  h.get('rp-fork-objective').value='只评估记忆模块';
  await h.submit();
  assert.deepEqual(h.calls.find(call=>call.url===SOURCE+'/fork').body,
    {request_id:NEW,title:'Paper 2',objective:'只评估记忆模块',copy_all_papers:true,copy_active_directions:true});
  assert.equal(h.calls.some(call=>call.url===SOURCE+'/directions'),false);
  assert.equal(h.calls.filter(call=>call.url===API+'?include_archived=true').length,2);
  assert.ok(h.calls.some(call=>call.url===API+'/'+NEW));
  assert.equal(h.get('rp-title').value,'Paper 2');
  assert.equal(h.get('rp-objective').value,'只评估记忆模块');
  assert.equal(h.get('rp-fork-form'),null);
  assert.match(h.get('rp-message').textContent,/已分拆新课题，复制 12 篇文献与 2 条方向/);
});

test('取消、归档和取消勾选分别沿实际工作台入口处理',async()=>{
  const archived=await harness({archived:true});
  assert.equal(archived.get('rp-fork-btn'),null);
  const h=await harness();
  await h.click('rp-fork-btn');
  await h.click('rp-fork-cancel');
  assert.equal(h.get('rp-fork-form'),null);
  assert.equal(h.get('rp-fork-btn')['aria-expanded'],'false');
  assert.equal(h.calls.some(call=>call.method==='POST'),false);
  await h.click('rp-fork-btn');
  h.get('rp-fork-papers').checked=false;
  h.get('rp-fork-directions').checked=false;
  h.get('rp-fork-objective').value='另起验证';
  await h.submit();
  assert.equal(h.calls.some(call=>call.url===SOURCE+'/directions'),false);
  const sent=h.calls.find(call=>call.url===SOURCE+'/fork').body;
  assert.equal(sent.copy_all_papers,false);
  assert.equal(sent.copy_active_directions,false);
  assert.match(h.get('rp-message').textContent,/复制 0 篇文献与 0 条方向/);
});

test('分拆响应丢失后沿相同请求号和正文重试，提交与重试均不读取方向',async()=>{
  const h=await harness({loseReply:true});
  await h.click('rp-fork-btn');
  h.get('rp-fork-objective').value='先复现实验';
  await h.submit();
  assert.match(h.get('rp-message').textContent,/分拆未确认.*连接中断/);
  assert.equal(h.get('rp-fork-objective').disabled,true);
  assert.match(h.get('rp-fork-submit').textContent,/重试同一分拆请求/);
  await h.click('rp-fork-cancel');
  await h.click('rp-fork-btn');
  await h.submit();
  const [first,retry]=h.calls.filter(call=>call.url===SOURCE+'/fork');
  assert.deepEqual(retry.body,first.body);
  assert.equal(h.calls.some(call=>call.url===SOURCE+'/directions'),false);
  assert.match(h.get('rp-message').textContent,/已分拆新课题/);
});

test('未设置生效方向时照常分拆，显示后端返回的复制数量',async()=>{
  const h=await harness({activeDirectionCount:0});
  await h.click('rp-fork-btn');
  h.get('rp-fork-objective').value='先复现';
  await h.submit();
  assert.equal(h.calls.find(call=>call.url===SOURCE+'/fork').body.copy_active_directions,true);
  assert.equal(h.calls.some(call=>call.url===SOURCE+'/directions'),false);
  assert.match(h.get('rp-message').textContent,/复制 12 篇文献与 0 条方向/);
});

test('计划来源副标题显示两类证据徽章，转义标题并兼容旧计划',async()=>{
  const {document,container}=dom(),window={};
  container.id='rp-plans';
  const origin={mode:'model',provider:'本机',model:'example',edited:false};
  const plan={id:PLAN,project_id:PID,state:'draft',revision:2,project,project_revision:3,stale:false,
    project_status:'active',task_ids:[],tasks:[],
    body:{rationale:'先检查证据',steps:[{title:'复现',instructions:'同预算',output:'测量',acceptance:'检验成本',workflow:'manual'}]}};
  const evidence=[
    {kind:'compare_matrix',id:'matrix-1',title:'竞品矩阵 <img onerror="bad()">',points:2},
    {kind:'idea_validation',id:'validation-1',title:'审计报告',points:3}
  ];
  const ctx=ensureUtilInContext(vm.createContext({window,document,AbortController,setTimeout,clearTimeout,structuredClone,
    fetch:async()=>response({status:'ok',plans:[{...plan,origin:{...origin,intelligence_sources:evidence}},
      {...plan,id:'e'.repeat(32),origin}]})}));
  vm.runInContext(plans,ctx);
  await window.ProjectPlans.mount(container,project);
  const labels=container.querySelectorAll('small');
  assert.equal(labels.length,2);
  assert.equal(labels[0].textContent,'已参考：对比矩阵「竞品矩阵 <img onerror="bad()">」');
  assert.equal(labels[0].title,'matrix-1');
  assert.equal(labels[1].textContent,'已参考：红队验证「审计报告」');
  assert.equal(container.querySelector('img'),null);
});
