import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import {readFileSync} from 'node:fs';
import {Element} from './helpers/workflow-dom.mjs';
const source=readFileSync(new URL('../js/generation-provenance.js',import.meta.url),'utf8');
const chat=readFileSync(new URL('../js/chat.js',import.meta.url),'utf8');
function rig(){const window={};vm.runInNewContext(source,{window,document:{createElement:tag=>new Element(tag)}});return {host:new Element(),mount:window.GenerationProvenance.mount};}
const text=node=>node.textContent+node.children.map(text).join(' ');
const trace=reports=>({version:1,attempts:[{provider:'openai',requested_model:'请求 A',reported_models:reports,status:'complete'}]});
test('请求名与响应别名分别出现，不能冒充当前配置或已验证权重',()=>{
 const {host,mount}=rig();mount(host,trace(['服务商 A']));assert.match(text(host),/请求 A/);assert.match(text(host),/服务商报告：服务商 A/);assert.match(text(host),/不验证模型权重/);
});
test('旧消息未留档和未调用分开，更新不留重复条目',()=>{
 const {host,mount}=rig();mount(host,null);assert.match(text(host),/模型身份未留档/);mount(host,{version:1,attempts:[]});assert.match(text(host),/模型尚未调用/);assert.equal(host.children.length,1);
});
test('没有响应模型不能拿请求名补成报告模型；混杂模型明确显示',()=>{
 const {host,mount}=rig();mount(host,trace([]));assert.match(text(host),/服务商报告：未获得可用值/);mount(host,trace(['A','B']));assert.match(text(host),/报告值不一致/);
});
test('外部模型名走文本，不生成可执行元素',()=>{
 const {host,mount}=rig();const t=trace(['<img src=x onerror=alert(1)>']);t.attempts[0].requested_model='<script>alert(1)</script>';mount(host,t);assert.match(text(host),/<script>/);assert.equal(host.querySelectorAll('script').length,0);assert.equal(host.querySelectorAll('img').length,0);
});
test('实际历史、SSE 身份事件和完成消息都挂载同一组件',()=>{
 const html=readFileSync(new URL('../index.html',import.meta.url),'utf8');assert.match(html,/src="\/static\/js\/generation-provenance\.js"/);
 assert.match(chat,/GenerationProvenance\.mount\(node, m\.generation_provenance\)/);
 assert.match(chat,/GenerationProvenance\.mount\(currentAiMsg, msg\.generation_provenance\)/);
 assert.match(chat,/GenerationProvenance\.mount\(currentAiMsg, streamFinalMessage\.generation_provenance\)/);
});

test('预算明确是请求值且留给正文的总上限独立，不把字符数称token测量',()=>{
 const {host,mount}=rig();const t=trace(['fixture']);t.attempts[0].provider='llama_cpp';t.requested_controls=[{attempt:0,reasoning_budget_tokens:1024,max_tokens:4096,execution_verified:false}];mount(host,t);
 assert.match(text(host),/已请求思考块预算 1024 token/);assert.match(text(host),/总输出上限 4096 token/);assert.match(text(host),/未核实服务执行/);assert.match(text(host),/不能由思考字符数推算token/);
});
test('非法预算、错调用或冒充已验证执行降为未知',()=>{
 for(const change of [c=>c.reasoning_budget_tokens=true,c=>c.max_tokens=1024,c=>c.attempt=4,c=>c.execution_verified=true]){
  const {host,mount}=rig();const t=trace(['fixture']);t.attempts[0].provider='llama_cpp';const c={attempt:0,reasoning_budget_tokens:1024,max_tokens:4096,execution_verified:false};change(c);t.requested_controls=[c];mount(host,t);assert.match(text(host),/预算留档无法判读/);assert.doesNotMatch(text(host),/已请求思考块预算/);
 }
});
