import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import {readFileSync} from 'node:fs';
import {Element,walk} from './helpers/workflow-dom.mjs';
import { ensureUtilInContext } from './helpers/load-util.mjs';
const SUB='/api/proactive/paper-subscriptions',PROJECTS='/api/research-projects';
const paper={id:'arxiv:1706.03762v1',title:'每日论文',url:'https://arxiv.org/abs/1706.03762v1',score:0.987654,published:'2026-11-20',version:1,reading_depth:'abstract_only'};
const result=()=>({status:'ok',alerts:[paper],date:'2026-11-21',analysis_status:'ok',reason:'',subscriptions:[]});
const subscription=(fields={})=>({status:'ok',revision:'a'.repeat(64),active_count:1,notice:'保存不扫描',subscriptions:[{name:'检索方向',keywords:'dense retrieval',categories:['cs.IR'],enabled:true,max_results:5}],...fields});
const response=(data,status=200)=>({ok:status<400,status,json:async()=>structuredClone(data),text:async()=>JSON.stringify(data)});
const settle=()=>new Promise(r=>setImmediate(r));
async function harness(handler=()=>null) {
  const doc=new Element('document');doc.innerHTML='<div id="proactive-list"></div>';
  doc.getElementById=id=>walk(doc).find(n=>n.id===id)||null;
  const calls=[],mounts=[],cards=[],actions=[],window={setInterval:()=>1,ProjectWorkbench:{open:id=>actions.push(id)}};
  const fetch=async(url,options={})=>{
    calls.push({url,options});const custom=await handler(url,options);if(custom)return custom;
    if(url===SUB)return response(subscription());
    if(url===PROJECTS)return response({status:'ok',projects:[{id:'p1',title:'我的课题',unused:'不传给反馈条'}]});
    if(url==='/api/proactive/paper-alerts')return response(result());
    if(url==='/api/proactive/paper-scans')return response({status:'ok',job:null});
    if(url.includes('/paper-scans/history'))return response({status:'ok',items:[],next_cursor:null});
    if(url.includes('/paper-feedback?'))return response({status:'ok',feedback:{[paper.id]:{}}});
    if(url.endsWith('/due'))return response({status:'ok',tasks:[]});
    throw Error('未提供响应 '+url);
  };
  const ctx=ensureUtilInContext(vm.createContext({window,document:doc,fetch,AbortController,console,setTimeout,clearTimeout}));
  for(const name of ['paper-card','paper-feedback'])vm.runInContext(readFileSync(new URL('../js/'+name+'.js',import.meta.url),'utf8'),ctx);
  const card=window.PaperCard.html,mount=window.PaperFeedback.mount;
  window.PaperCard.html=(p,options)=>{cards.push({p,options});return card(p,options);};
  window.PaperFeedback.mount=(node,options)=>{mounts.push({node,options});return mount(node,options);};
  vm.runInContext(readFileSync(new URL('../js/proactive-client.js',import.meta.url),'utf8'),ctx);
  await doc.emit('DOMContentLoaded');await window.ProactiveClient.switchTab('papers');await settle();
  return {doc,calls,mounts,cards,actions,api:window.ProactiveClient,el:id=>doc.getElementById(id),items:()=>doc.getElementById('proactive-items'),
    button:action=>doc.querySelectorAll('[data-pro-sub-action]').find(n=>n.dataset.proSubAction===action)};
}
test('每日发现使用真共用卡片与反馈条，不显示分数和旧已读按钮，课题只读取一次',async()=>{
  const h=await harness();assert.match(h.el('proactive-list').textContent,/🔭 每日发现/);
  assert.equal(h.cards.length,1);assert.deepEqual(JSON.parse(JSON.stringify(h.cards[0])),{p:paper,options:{feedback:true}});
  assert.ok(h.items().querySelector('.pc-card'));assert.match(h.items().textContent,/首次公开 2026-11-20.*只读了摘要/s);
  assert.doesNotMatch(h.items().textContent,/score|0\.987654|标记为已读/);assert.equal(h.items().querySelector('[data-pro-paper-read]'),null);
  assert.equal(h.mounts.length,1);assert.equal(h.mounts[0].node,h.items().querySelector('.pf-host'));
  assert.equal(h.mounts[0].options.paperId,paper.id);assert.deepEqual(JSON.parse(JSON.stringify(h.mounts[0].options.projects)),[{id:'p1',title:'我的课题'}]);
  assert.match(h.items().querySelector('.pf-host').textContent,/收藏.*加入课题.*标已读/s);
  await h.api.switchTab('papers');assert.equal(h.calls.filter(c=>c.url===PROJECTS).length,1);
  assert.equal(h.calls.some(c=>c.url.includes('/paper-reading')),false);
});
test('核实范围显示时间窗口、流水线来源和缺口，并位于卡片组末尾',async()=>{
  for(const pipeline of [undefined,'recommend']){
    const h=await harness(url=>url.endsWith('/paper-alerts')?response({...result(),pipeline,reason:'未按反馈过滤 <img src=x>'}):null);
    const scope=h.items().querySelector('.pro-paper-scope');assert.match(scope.textContent,/核实范围：时间窗口 2026-11-21/);
    assert.match(scope.textContent,pipeline?/来源：arXiv，每日推荐/:/来源：arXiv ·/);
    assert.match(scope.textContent,/缺口：未按反馈过滤 <img src=x>/);assert.equal(h.doc.querySelector('img'),null);
    assert.equal(h.items().children.at(-1),scope);
  }
  const h=await harness();assert.match(h.items().querySelector('.pro-paper-scope').textContent,/缺口：无/);
});
test('旧扫描缺日期与深度仍渲染；阅读记录故障保留提示，课题故障传空数组',async()=>{
  const h=await harness(url=>url===PROJECTS?response({detail:'离线'},503):url.endsWith('/paper-alerts')?response({...result(),date:null,
    alerts:[{id:paper.id,title:'旧论文',score:99}],reading_status:'unavailable',reading_reason:'阅读数据库不可用'}):null);
  assert.match(h.items().textContent,/旧论文.*日期未记录.*阅读深度未记录/s);assert.match(h.items().textContent,/阅读数据库不可用.*当前阅读状态未确认/s);
  assert.doesNotMatch(h.items().textContent,/99|score/);assert.deepEqual(JSON.parse(JSON.stringify(h.mounts[0].options.projects)),[]);
});
test('managed_by=projects 只读列出方向课题和生效订阅，去课题里改；不再显示任何订阅编辑入口',async()=>{
  const data=subscription({managed_by:'projects',direction_projects:[{project_id:'p1',title:'课题 <img src=x>',version:3},{project_id:'p2',title:'第二课题',version:7}],
    subscriptions:[...subscription().subscriptions,{...subscription().subscriptions[0],name:'停用方向',enabled:false}]});
  const h=await harness(url=>url===SUB?response(data):null);const host=h.el('pro-paper-subscriptions');
  assert.match(host.textContent,/关注方向现在由课题管理.*版本 3.*课题 <img src=x>.*版本 7.*第二课题/s);
  assert.match(host.textContent,/当前生效的订阅.*检索方向.*dense retrieval.*cs.IR/s);assert.doesNotMatch(host.textContent,/停用方向|编辑订阅|新增订阅|保存订阅|暂停扫描|恢复扫描/);
  assert.equal(h.el('pro-subscription-form'),null);assert.equal(h.doc.querySelector('img'),null);
  const links=host.querySelectorAll('[data-pro-direction-project]');assert.equal(links.length,2);await links[1].emit('click');await settle();assert.deepEqual(h.actions,['p2']);
  for(const action of ['new','edit','toggle'])h.api.subscriptionAction(action,'检索方向');await h.api.saveSubscription();
  assert.equal(h.calls.filter(c=>['POST','PUT'].includes(c.options.method)).length,0);assert.equal(h.el('pro-subscription-form'),null);
});
test('未带 managed_by 时保留原订阅新建、编辑、暂停、保存表单',async()=>{
  const h=await harness();assert.equal(h.el('pro-paper-subscriptions').querySelector('[data-pro-direction-project]'),null);
  assert.ok(h.button('new'));assert.ok(h.button('edit'));assert.ok(h.button('toggle'));
  await h.button('edit').emit('click');assert.ok(h.el('pro-subscription-form'));assert.equal(h.el('pro-sub-name').readOnly,true);
  assert.equal(h.el('pro-sub-keywords').value,'dense retrieval');assert.match(h.el('pro-subscription-form').textContent,/保存订阅/);
  await h.button('cancel').emit('click');await h.button('new').emit('click');assert.equal(h.el('pro-sub-name').readOnly,false);
});
test('从编辑状态重读为课题托管会清掉草稿，不能通过旧保存入口写回',async()=>{
  let managed=false;const h=await harness(url=>url===SUB?response(subscription(managed?{managed_by:'projects',direction_projects:[]}:{})):null);
  await h.button('edit').emit('click');assert.ok(h.el('pro-subscription-form'));
  managed=true;await h.api.loadSubscriptions();await h.api.saveSubscription();assert.equal(h.el('pro-subscription-form'),null);
  assert.equal(h.calls.filter(c=>['POST','PUT'].includes(c.options.method)).length,0);
});
