import test from 'node:test';import assert from 'node:assert/strict';import vm from 'node:vm';import {readFileSync} from 'node:fs';
const source=readFileSync(new URL('../js/settings.js',import.meta.url),'utf8'),a=source.indexOf('async function saveSettings()'),b=source.indexOf('\n}\n',a)+2;assert.ok(a>0&&b>a);
async function save(value,missing=false){
 const sent=[],toasts=[],els=new Map([['settings-effort-base',{value:'2048'}],['settings-paper-budget',{value}],['settings-llm-key',{value:''}]]);
 const context=vm.createContext({document:{querySelector(){return null},getElementById(id){if(missing&&id==='settings-paper-budget')return null;return els.get(id)||{value:'',checked:false}}},_llmProvider:'llama_cpp',_llmKeyCleared:false,LLM_CLI_PROVIDERS:['claude_code','minimax_code','codex_cli'],getContextWindowValue:()=>32768,getReasoningSegValue:()=> 'low',llmMissingFields:()=>[],syncLLMProviderUI(){},fetch:async(url,req)=>{sent.push(JSON.parse(req.body));return{ok:true,json:async()=>({applied:1,settings:{}})}},showToast:m=>toasts.push(m),alert:m=>toasts.push(m),applyTheme(){},applyAccentColor(){},applyFontSize(){},applyFontFamily(){},closeSettings(){},LLM_PROVIDER_LABEL:{llama_cpp:'服务器'},console:{warn(){},error(){},log(){}},window:{},localStorage:{setItem(){}}});
 Object.assign(context, {
  _llmKeyConfigured: false, _llmSavedProvider: '', _llmSavedBaseUrl: '',
  readTypedLLMKey: () => '', isSavedLLMKeyReusable: () => false, normalizeLLMBaseUrl: url => url,
  applyAccent() {}, applyFontSettings() {}, refreshLLMStatus() {},
 });
 vm.runInContext(source.slice(a,b),context);await context.saveSettings();return{sent,toasts};
}
test('真实保存函数把留空与0、1024分开序列化，不擅自设默认预算',async()=>{
 for(const [raw,expected] of [['',null],['0',0],['1024',1024]]){const r=await save(raw);assert.equal(r.sent.length,1);assert.equal(r.sent[0].paper_reasoning_budget_tokens,expected);}
});
test('非法数字不发送，旧组件缺输入不会清空已有预算',async()=>{
 for(const raw of ['-1','1e3','1.5','true','32768']){const r=await save(raw);assert.equal(r.sent.length,0);assert.ok(r.toasts.some(x=>x.includes('0到32767')));}
 const r=await save('',true);assert.equal(r.sent.length,1);assert.ok(!Object.hasOwn(r.sent[0],'paper_reasoning_budget_tokens'));
});
test('设置行明确独立总输出限制和请求值语义，只对CPP显示',()=>{
 const html=readFileSync(new URL('../components/settings.html',import.meta.url),'utf8');assert.match(html,/论文思考块预算/);assert.match(html,/总输出上限仍独立限制/);assert.match(html,/请求值，执行情况仍需核对/);assert.match(source,/_llmProvider === 'llama_cpp' \? '' : 'none'/);
});
