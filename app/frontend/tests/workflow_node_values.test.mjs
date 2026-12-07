// 实际客户端进入运行/历史；节点值只作安全文本，不发额外运行请求。
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
import {Element,walk} from './helpers/workflow-dom.mjs';
import { ensureUtilInContext } from './helpers/load-util.mjs';
const source=fs.readFileSync(process.env.WORKFLOW_VALUES_CLIENT_SOURCE || new URL('../js/workflow-client.js',import.meta.url),'utf8');
const value=(v)=>({state:'recorded',value:v,redacted:false,reasons:[]});
const run={run_id:'stored',name:'probe',status:'ok',elapsed_ms:2,steps:[{id:'convert',status:'ok',accept:'passed',values:{state:'recorded',inputs:value({params:{value:25,from_unit:'cm',to_unit:'m'},paper:'0704.0001',flag:false}),output:value({value:.25,unit:'m',text:'<img src=x onerror=alert(1)>'})}}]};
function harness(saved=run){
 const doc=new Element('document'),list=new Element(),search=new Element('input');list.id='wf-list';search.id='wf-search';doc.appendChild(list);doc.appendChild(search);
 doc.getElementById=id=>walk(doc).find(n=>n.id===id)||null;doc.createElement=tag=>new Element(tag);
 const calls=[],context=ensureUtilInContext(vm.createContext({window:{},document:doc,Date,Math,console,CSS:{escape:x=>x},setTimeout:fn=>{queueMicrotask(fn);return 1;},clearTimeout(){},setInterval:()=>1,clearInterval(){},
 fetch:async(url,options={})=>{calls.push({url,options});const data=options.method==='POST'?{status:'accepted',run_id:'stored'}:url==='/api/workflows'?{templates:[{name:'probe',params:[],steps:[{id:'convert'}]}]}:url.startsWith('/api/workflows/runs?')?{status:'ok',runs:[saved],names:['probe'],total:1,legacy_artifacts:[]}:saved;return {ok:true,json:async()=>data};}}));
 vm.runInContext(source,context);for(const fn of doc.events.DOMContentLoaded||[])fn();
 return {api:context.window.WorkflowClient,doc,calls,card:()=>doc.querySelector('.wf-card'),async open(){await this.api.refresh();await this.card().querySelector('.wf-card-head').emit('click');},checkbox(){return this.card().querySelector('.wf-capture-values');}};
}
test('节点值记录默认关闭，运行请求不主动开启',async()=>{
 const h=harness();await h.open();assert.equal(h.checkbox().checked,false);await h.api.run('probe');
 assert.equal(JSON.parse(h.calls.find(c=>c.options.method==='POST').options.body).capture_values,undefined);
});
test('勾选真实传入运行请求，跨折叠刷新保留，本次收尾显示节点值',async()=>{
 const h=harness();await h.open();h.checkbox().checked=true;await h.card().querySelector('.wf-card-head').emit('click');await h.card().querySelector('.wf-card-head').emit('click');await h.api.refresh();
 assert.equal(h.checkbox().checked,true);await h.api.run('probe');const post=h.calls.find(c=>c.options.method==='POST');assert.equal(JSON.parse(post.options.body).capture_values,true);
 const box=h.doc.querySelector('.wf-node-values');assert.ok(box);assert.match(box.textContent,/0704\.0001/);assert.match(box.textContent,/0\.25/);assert.match(box.textContent,/false/);
 assert.equal(h.calls.filter(c=>c.options.method==='POST').length,1);
});
test('历史查看真实节点值，HTML 只作文本且没有重新运行',async()=>{
 const h=harness();await h.api.switchView('history');await h.api.viewRun('stored');
 const pre=h.doc.querySelector('.wf-node-values').querySelector('pre');assert.match(pre.textContent,/<img src=x onerror=alert\(1\)>/);assert.equal(pre.children.length,0);
 assert.equal(h.calls.filter(c=>c.options.method==='POST').length,0);
});
test('旧记录、未开启、未执行和未返回明确区分，不能借当前定义补值',()=>{
 const h=harness();const read=h.api.valueRecordText;
 assert.match(read({}),/旧记录/);assert.match(read({values:{state:'not_recorded'}}),/未开启/);assert.match(read({values:{state:'not_executed'}}),/未执行/);
 assert.match(read({values:{state:'recorded',inputs:value({value:1}),output:{state:'not_returned',reason:'节点没有返回结果'}}}),/没有返回/);
 assert.equal(h.calls.length,0);
});
test('部分记录、打码、容量不足均明确展示，不能当作完整数据',()=>{
 const h=harness();const txt=h.api.valueRecordText({values:{state:'recorded',inputs:{state:'partial',value:{api_key:'[已打码]'},redacted:true,reasons:['长文本截断']},output:{state:'unavailable',reason:'容量已用完'}}});
 assert.match(txt,/部分记录.*含打码/);assert.match(txt,/长文本截断/);assert.match(txt,/容量已用完/);
});
