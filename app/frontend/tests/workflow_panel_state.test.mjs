// 真执行 refresh、卡片事件、run 与轮询，验证导航保留表单及同一个运行节点。
// DOM 桩模拟节点移动/替换与 innerHTML 销毁；布局另由真实浏览器验收。
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const source = fs.readFileSync(process.env.WORKFLOW_PANEL_SOURCE || new URL('../js/workflow-client.js', import.meta.url), 'utf8');
import { Element, walk } from './helpers/workflow-dom.mjs';
import { ensureUtilInContext } from './helpers/load-util.mjs';
const response = data => ({ok:true,json:async()=>data});
const defaults=[{name:'arxiv_id',type:'string',default:'1706.03762'},
  {name:'focus',type:'string',default:'全部'},{name:'flag',type:'boolean',default:true},
  {name:'paths',type:'array',default:[]}];
const templates=['probe','other'].map(name=>({name,params:defaults,steps:[{id:'review'}]}));
const finished={run_id:'saved',name:'probe',status:'partial',elapsed_ms:12,
  steps:[{id:'review',status:'ok',accept:'not_declared',output_path:'/data/report.md'}]};
const flush=()=>new Promise(resolve=>setImmediate(resolve));
function harness(status=async()=>finished,submit=async()=>response({status:'accepted',run_id:'saved'})) {
  const doc=new Element('document'),list=new Element(),search=new Element('input');
  list.id='wf-list'; search.id='wf-search'; doc.appendChild(list); doc.appendChild(search);
  doc.getElementById=id=>walk(doc).find(n=>n.id===id)||null;
  doc.createElement=tag=>new Element(tag);
  let listed=templates;
  const calls=[],context=ensureUtilInContext(vm.createContext({window:{},document:doc,console,Date,Math,
    CSS:{escape:x=>x},setTimeout:fn=>{queueMicrotask(fn);return 1;},clearTimeout(){},setInterval(){return 1;},clearInterval(){},
    fetch:async(url,options={})=>{
      calls.push({url,options});
      if(options.method==='POST')return submit();
      if(url==='/api/workflows')return response({templates:listed});
      if(url.startsWith('/api/workflows/runs?'))return response({status:'ok',runs:[],names:[],total:0,legacy_artifacts:[]});
      if(url==='/api/workflows/runs/saved')return response(await status());
      if(url.startsWith('/api/workflows/output?'))return response({status:'ok',content:'已保存的产物原文'});
      throw new Error('未提供测试响应 '+url);
    }}));
  vm.runInContext(source,context);
  for(const fn of doc.events.DOMContentLoaded||[])fn();
  const card=name=>doc.querySelector(`.wf-card[data-name="${name}"]`);
  return {api:context.window.WorkflowClient,doc,list,search,calls,card,setTemplates:values=>{listed=values;},
    field:key=>card('probe').querySelectorAll('.wf-param-input').find(n=>n.dataset.pname===key),
    posts:()=>calls.filter(c=>c.options.method==='POST'),
    async open(name='probe'){await card(name).querySelector('.wf-card-head').emit('click');},
    async filter(value){search.value=value;await search.emit('input');}};
}

test('卡片配置按钮仅展开，填写参数前不会提交默认运行',async()=>{
  const h=harness(); await h.api.refresh();
  await h.card('probe').querySelector('.wf-run-btn').emit('click'); await flush();
  assert.ok(h.field('arxiv_id')); assert.equal(h.posts().length,0);
});
test('展开折叠保留数字文本、空串、false 和无效 JSON 原文',async()=>{
  const h=harness(); await h.api.refresh(); await h.open();
  const values={arxiv_id:'0704.0001',focus:'',flag:'false',paths:'a,b.pdf'};
  for(const [key,value]of Object.entries(values))h.field(key).value=value;
  await h.open(); await h.open();
  for(const [key,value]of Object.entries(values))assert.equal(h.field(key).value,value,key);
  assert.equal(h.posts().length,0);
});
test('搜索无匹配再清空、刷新和历史往返均保留字段',async()=>{
  const h=harness(); await h.api.refresh(); await h.open();
  h.field('arxiv_id').value='000123'; h.field('focus').value='';
  h.field('paths').value='["Attention,copy.pdf"]';
  await h.filter('不存在'); await h.filter(''); await h.api.refresh();
  await h.api.switchView('history'); await h.api.switchView('templates');
  assert.equal(h.field('arxiv_id').value,'000123'); assert.equal(h.field('focus').value,'');
  assert.equal(h.field('paths').value,'["Attention,copy.pdf"]'); assert.equal(h.posts().length,0);
});
test('不同工作流同名字段的草稿不串值',async()=>{
  const h=harness(); await h.api.refresh(); await h.open(); h.field('arxiv_id').value='0704.0001';
  await h.open('other');
  assert.equal(h.card('other').querySelector('.wf-param-input').value,'1706.03762');
  await h.open(); assert.equal(h.field('arxiv_id').value,'0704.0001');
});
test('进行中的运行节点跨搜索和历史往返保留，轮询收尾写入当前面板',async()=>{
  let release; const gate=new Promise(resolve=>{release=resolve;});
  const h=harness(()=>gate); await h.api.refresh(); await h.open();
  const running=h.api.run('probe'); await flush();
  const runner=h.doc.getElementById('wf-runner-probe');
  await h.filter('other'); await h.filter('');
  await h.api.switchView('history'); await h.api.switchView('templates');
  const sameRunner=h.doc.getElementById('wf-runner-probe')===runner;
  release(finished); await running;
  assert.ok(sameRunner,'轮询不能写到被丢弃的旧节点');
  assert.ok(h.doc.querySelector('.wf-out-btn')); assert.match(runner.textContent,/review/);
  assert.equal(h.posts().length,1);
});
test('刷新后的参数声明类型改变时采用新默认值，其余字段仍保留',async()=>{
  const h=harness(); await h.api.refresh(); await h.open();
  h.field('arxiv_id').value='0704.0001'; h.field('focus').value='方法';
  h.setTemplates([{...templates[0],params:[{name:'arxiv_id',type:'integer',default:42},defaults[1]]}]);
  await h.api.refresh();
  assert.equal(h.field('arxiv_id').value,'42'); assert.equal(h.field('focus').value,'方法');
});
test('请求失败后解除提交锁，执行按钮可再次提交',async()=>{
  let attempts=0;
  const h=harness(async()=>finished,async()=>{if(!attempts++)throw new Error('断网');return response({status:'accepted',run_id:'saved'});});
  await h.api.refresh(); await h.open(); await h.api.run('probe');
  assert.equal(h.doc.querySelector('.wf-execute-btn').disabled,false);
  await h.api.run('probe'); assert.equal(h.posts().length,2); assert.ok(h.doc.querySelector('.wf-out-btn'));
});
test('请求或轮询未完成时，同一工作流重复执行不产生额外 POST',async()=>{
  let release; const gate=new Promise(resolve=>{release=resolve;});
  const h=harness(()=>gate); await h.api.refresh(); await h.open();
  const first=h.api.run('probe'); await flush(); const second=h.api.run('probe'); await flush();
  const count=h.posts().length; release(finished); await Promise.all([first,second]);
  assert.equal(count,1);
});
test('已打开的产物预览在刷新后仍可见，按钮仍操作相同节点',async()=>{
  const h=harness(); await h.api.refresh(); await h.open(); await h.api.run('probe');
  await h.doc.querySelector('.wf-out-btn').emit('click');
  const preview=h.doc.querySelector('.wf-out-body'); assert.equal(preview.textContent,'已保存的产物原文');
  await h.api.refresh();
  assert.ok(h.doc.querySelector('.wf-out-body')===preview,'预览节点及已载入正文应保留');
  await h.doc.querySelector('.wf-out-btn').emit('click');
  assert.ok(preview.className.includes('hidden'));
  assert.equal(h.calls.filter(c=>c.url.startsWith('/api/workflows/output?')).length,1);
  assert.equal(h.posts().length,1);
});
