import {test} from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';
const script=readFileSync(new URL('../js/profile.js',import.meta.url),'utf8');
function ctx(fetch){const c=vm.createContext({window:{},document:{readyState:"loading",addEventListener(){}},fetch,escapeHtml:s=>String(s).replaceAll('<','&lt;').replaceAll('>','&gt;')});vm.runInContext(script,c);return c;}
const normalize=(c,x)=>c.profileNormalizeCurrent(x);
test('只有当前设置证据可显示为当前模型，旧接口保存模型不冒充当前',()=>{
 const c=ctx();let i=normalize(c,{name:'default',model:'new-27B',provider:'openai',model_basis:'current_settings',profile_model:'saved-8B'});
 assert.equal(i.model,'new-27B');assert.equal(i.provider,'openai');assert.equal(i.modelBasis,'current_settings');assert.equal(i.profileModel,'saved-8B');
 i=normalize(c,{name:'old',model:'saved-8B'});assert.equal(i.model,'');assert.equal(i.profileModel,'saved-8B');assert.equal(i.modelBasis,'profile_snapshot');
 i=normalize(c,{name:'default',model:'',model_basis:'unavailable',profile_model:'saved-8B'});assert.equal(i.model,'');assert.equal(i.modelBasis,'unavailable');
});
test('旧档案按 provider 选择保存的模型',()=>{
 const c=ctx();assert.equal(normalize(c,{profile:{name:'cloud',llm:{provider:'openai',llm_model:'remote',ollama_model:'stale'}}}).profileModel,'remote');
});
test('HTTP错误中的姓名或模型不能作为读取成功的证据',async()=>{
 let calls=0;const c=ctx(async()=>({ok:++calls>1,json:async()=>calls===1?{name:'error',model:'lie',model_basis:'current_settings'}:{name:'real',model:'saved'}}));
 const i=await c.fetchCurrentProfileInfo();assert.equal(i.name,'real');assert.equal(i.model,'');assert.equal(i.profileModel,'saved');
});
test('标题明确区分配置模型与保存模型，动态模型文本仍转义',()=>{
 const c=ctx();const el={hasAttribute:()=>true,setAttribute(){},classList:{toggle(){}}};
 c.profilePaintCurrent(el,normalize(c,{name:'default',model:'<27B>',provider:'openai',model_basis:'current_settings',profile_model:'8B'}));
 assert.match(el.title,/当前配置模型：openai/);assert.match(el.title,/档案保存模型：8B/);assert.match(el.innerHTML,/&lt;27B&gt;/);
 c.profilePaintCurrent(el,normalize(c,{name:'default',model:'8B'}));assert.match(el.title,/当前配置模型尚未读取/);assert.match(el.title,/档案保存模型：8B/);assert.doesNotMatch(el.innerHTML,/profile-current-model/);
});

const settings=readFileSync(new URL('../js/settings.js',import.meta.url),'utf8');
const start=settings.indexOf('async function saveSettings('),end=settings.indexOf('\n}\n',start);
const saveSource=settings.slice(start,end+2);
for(const item of [{ok:true,applied:1,expect:1},{ok:false,applied:1,expect:0},{ok:true,applied:0,expect:0}]){
 test('保存身份刷新必须在实际保存成功之后 '+JSON.stringify(item),async()=>{
  let rendered=0,closed=0,alerts=0;
  const feedback={textContent:'',hidden:true,dataset:{}};
  const c=vm.createContext({document:{querySelector:()=>null,getElementById:id=>id==='settings-inline-feedback'?feedback:null},
   window:{ProfileCurrent:{render:()=>{rendered++;return Promise.reject(new Error('读取失败'));}}},
   getContextWindowValue:()=>32768,getReasoningSegValue:()=>"auto",_llmProvider:'ollama',llmMissingFields:()=>[],_llmKeyCleared:false,
   _llmKeyConfigured:false,_llmSavedProvider:'',_llmSavedBaseUrl:'',
   readTypedLLMKey:()=>'',isSavedLLMKeyReusable:()=>false,normalizeLLMBaseUrl:url=>url,
   fetch:async()=>({ok:item.ok,status:500,json:async()=>({applied:item.applied})}),
   applyTheme(){},applyAccent(){},applyFontSettings(){},closeSettings(){closed++;},refreshLLMStatus(){},
   alert(){alerts++;},showToast(){},LLM_CLI_PROVIDERS:['claude_code','minimax_code','codex_cli'],LLM_PROVIDER_LABEL:{ollama:'Ollama'}});
  vm.runInContext(saveSource,c);await c.saveSettings();
  assert.equal(rendered,item.expect);assert.equal(closed,item.expect);assert.equal(alerts,0);
  assert.equal(feedback.hidden,!!item.expect);
  if(!item.expect)assert.match(feedback.textContent,/保存失败/);
 });
}
