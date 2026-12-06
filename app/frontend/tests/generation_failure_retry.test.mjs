// 加载实际失败组件和 sendMessage；验证重试范围、恢复历史和 SSE 完成语义。
import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import {readFileSync} from 'node:fs';
const component = readFileSync(new URL('../js/generation-failure.js', import.meta.url), 'utf8');
const chat = readFileSync(new URL('../js/chat.js', import.meta.url), 'utf8');
class Element {
  constructor(tag) { this.tagName=tag; this.children=[]; this.listeners={}; this.textContent=''; this.classList={remove(){}}; this.style={}; }
  appendChild(child) { return this.insertBefore(child, null); }
  insertBefore(child, before) {
    child.remove();
    this.children.splice(before ? this.children.indexOf(before) : this.children.length, 0, child);
    child.parentNode = this;
    return child;
  }
  remove() {
    if (!this.parentNode) return;
    const siblings = this.parentNode.children;
    siblings.splice(siblings.indexOf(this), 1);
    this.parentNode = null;
  }
  matches(selector) {
    const classes = (this.className || '').split(' ');
    return selector.split(',').some(part => classes.includes(part.trim().slice(1)));
  }
  addEventListener(name,fn) { this.listeners[name]=fn; }
  querySelector(selector) { return this.children.find(c=>'.'+c.className===selector) || null; }
  click() { return this.listeners.click?.(); }
}
const text = node=>node.textContent+node.children.map(text).join('\n');
function setup(onRetry=async()=>true, latest=true) {
  const document={createElement:tag=>new Element(tag)};
  const window={Chat:{currentSessionId:'s',isStreaming:false}};
  const ctx=vm.createContext({window,document,fetch(){throw Error('恢复不应发请求');}});
  vm.runInContext(component,ctx);
  const message={role:'assistant',content:'未生成回答',ts:'now',message_id:'stable',sources:[{chunk_id:18}],generation_status:'failed',
    generation_error:{message:'额度不足（429）'},generation_request:{message:'原问题',user_fingerprint:'user',paper_id:'p',section:'Results',thinking:'deep',web_search:false,ccf_only:true}};
  const host=new Element('div');
  const target={sessionId:'s',index:1,message,isLatest:latest,onRetry};
  const panel=window.GenerationFailure.mount(host,target);
  const button=panel.children.find(c=>c.tagName==='button');
  return {ctx,window,message,host,target,panel,button};
}
test('恢复失败记录只显示范围和说明，重复挂载不增加按钮',()=>{
  const s=setup(); assert.match(text(s.panel),/429/); assert.match(text(s.panel),/新增一轮/);
  assert.match(text(s.panel),/p · Results/);
  s.window.GenerationFailure.mount(s.host,s.target);
  assert.equal(s.host.children.length,1);
});
test('失败提示取代占位正文，检索和模型状态留在收起的详情中', () => {
  const {window, target, message} = setup();
  const host = new Element('div');
  const content = host.appendChild(new Element('span'));
  content.className = 'message-content';
  const status = host.appendChild(new Element('div'));
  status.className = 'web-search-skip local-status-broken';
  const provenance = host.appendChild(new Element('details'));
  provenance.className = 'generation-provenance';
  message.content = '本次未生成回答。问题和检索资料已保存，请检查当前模型后手动重试。';
  const panel = window.GenerationFailure.mount(host, target);
  assert.deepEqual(host.children, [panel]);
  const details = panel.children.find(child => child.tagName === 'details');
  assert.equal(details.open, undefined);
  assert.deepEqual(details.children.slice(1), [status, provenance]);
  assert.match(text(panel), /未生成回复/);
});

test('点击绑定挂载时的原问题、来源和范围，不借后续对象修改',async()=>{
  const calls=[];const s=setup(async body=>{calls.push(JSON.parse(JSON.stringify(body)));return true;});
  s.message.sources[0].chunk_id=99;s.message.generation_request.paper_id='changed';
  await s.button.click();await s.button.click();
  assert.equal(calls.length,1);assert.equal(calls[0].retry.expected.sources[0].chunk_id,18);
  assert.equal(calls[0].retry.expected_request.paper_id,'p');assert.equal(calls[0].message,'原问题');
  assert.equal(s.button.disabled,true);assert.match(s.button.textContent,/已重新发送/);
});
test('另一会话或生成中不发送，后端拒绝后按钮可恢复',async()=>{
  let calls=0;const s=setup(async()=>{calls++;return false;});
  s.window.Chat.currentSessionId='other';await s.button.click();
  s.window.Chat.currentSessionId='s';s.window.Chat.isStreaming=true;await s.button.click();
  assert.equal(calls,0);s.window.Chat.isStreaming=false;await s.button.click();
  assert.equal(calls,1);assert.equal(s.button.disabled,false);
});
test('老失败记录或已有后续消息显示局限，不提供重发',()=>{
  const s=setup(undefined,false);assert.equal(s.button,undefined);
  delete s.message.generation_request;s.target.isLatest=true;
  const host=new Element('div');const panel=s.window.GenerationFailure.mount(host,s.target);
  assert.equal(panel.children.some(n=>n.tagName==='button'),false);
});
test('未完成状态及服务说明使用文本节点，不执行 HTML',()=>{
  const s=setup();s.message.generation_status='interrupted';s.message.generation_error.message='<img onerror=bad()>';
  const host=new Element('div');
  const content=host.appendChild(new Element('span'));content.className='message-content';
  const panel=s.window.GenerationFailure.mount(host,s.target);
  assert.equal(host.querySelector('.message-content'),content);
  assert.match(text(panel),/内容未完成/);assert.match(text(panel),/<img onerror/);
  assert.equal(panel.children.some(n=>n.tagName==='img'),false);
});

// 直接运行生产 sendMessage，模拟 HTTP 返回的实际 SSE 字节。
function sending(frames, httpStatus=200) {
  const calls=[],toasts=[],mounts=[],input={value:'保留我的新草稿',style:{height:'40px'}};
  const messages=new Element('div');const content=new Element('div');content.className='message-content';
  const ai=new Element('div');ai.appendChild(content);
  const elements={input,messages};let consumed=false;
  const ctx=vm.createContext({window:{GenerationFailure:{mount(host,target){mounts.push(target);}}},
    TextDecoder,AbortController,performance,Date,console,
    el:id=>elements[id],toast:(...args)=>toasts.push(args),
    fetch:async(url,options)=>{calls.push(JSON.parse(options.body));return {ok:httpStatus===200,status:httpStatus,
      json:async()=>({detail:'绑定已改变'}),body:{getReader:()=>({read:async()=>{if(consumed)return {done:true};consumed=true;
        return {done:false,value:new TextEncoder().encode(frames.map(f=>'data: '+JSON.stringify(f)+'\n\n').join(''))};}})}};},
    _pushInputHistory(){},attachmentContext(){throw Error('重发不应借新附件');},ccfOnlyEnabled:()=>false,
    _webSearchTouched:()=>false,getReasoningMode:()=> 'ultra',renderAssistantMessage:()=>ai,
    renderUserMessage:content=>{const n=new Element('user');n.textContent=content;return n;},
    parseResponse:text=>({text,tools:[]}),md:text=>text,escapeHtml:text=>text,
    isUserAbort:()=>false,
  });
  for(const name of ['scrollToBottom','showStopButton','showSendButton','_highlightCodeBlocks',
    'renderCitationAudit','renderGenerationState','loadSessions','scheduleContextUsage','refreshHealth','renderPerfLine'])ctx[name]=()=>{};
  const start=chat.indexOf('  async function sendMessage('),end=chat.indexOf('\n  function parseResponse(',start);
  vm.runInContext(`let currentSessionId='s',sessionScopeReady=true,_viewMessages=[{},{}],currentView='chat',isStreaming=false,currentAiMsg=null,abortController=null;
    let paperScope={id:'different',section:'wrong'},_attachments=[{name:'new-file'}];
    ${chat.slice(start,end)}\nthis.sendMessage=sendMessage;this.state=()=>({isStreaming,_viewMessages,_attachments});`,ctx);
  return {ctx,calls,toasts,mounts,input,messages,content};
}
const retry=()=>({session_id:'s',message:'原问题',retry:{index:1,expected:{content:'未回答'},expected_request:{paper_id:'original',section:'Results'}}});
test('实际发送沿用绑定，草稿和附件保留，done 的失败正文即时可见',async()=>{
  const failed={role:'assistant',content:'本次未生成回答',generation_status:'failed'};
  const s=sending([{type:'start',session_id:'s'},{type:'done',reply:failed.content,error:'429',session:{id:'s',messages:[{},{},{},failed]}}]);
  assert.equal(await s.ctx.sendMessage(retry()),true);
  assert.deepEqual(s.calls,[retry()]);assert.equal(s.input.value,'保留我的新草稿');assert.equal(s.ctx.state()._attachments.length,1);
  assert.equal(s.messages.children[0].textContent,'原问题');assert.equal(s.content.innerHTML,failed.content);
  assert.equal(s.mounts[0].message.generation_status,'failed');assert.equal(s.ctx.state()._viewMessages.length,4);
  assert.equal(s.toasts.some(t=>t[1]==='success'),false);
  assert.equal(await s.ctx.sendMessage(retry()),false);assert.equal(s.calls.length,1);
});
test('绑定被拒绝时不增加虚假的用户问题，按钮得知未接受',async()=>{
  const s=sending([],409);assert.equal(await s.ctx.sendMessage(retry()),false);
  assert.equal(s.messages.children.some(c=>c.tagName==='user'),false);assert.equal(s.input.value,'保留我的新草稿');
});
test('SSE 缺 done 保留已收正文、提示确认历史，不宣布成功或自行重发',async()=>{
  const s=sending([{type:'start',session_id:'s'},{type:'delta',text:'已经收到的正文'}]);
  assert.equal(await s.ctx.sendMessage(retry()),true);assert.equal(s.calls.length,1);
  assert.match(s.content.innerHTML,/已经收到的正文/);assert.match(s.content.innerHTML,/确认保存状态/);
  assert.equal(s.toasts.some(t=>t[1]==='success'),false);assert.equal(s.ctx.state().isStreaming,false);
});

test('首轮结束后，点击真实回绑的发送按钮仍能发送普通问题',async()=>{
  const s=sending([{type:'start',session_id:'s'},
    {type:'done',reply:'完成',session:{id:'s',messages:[{},{role:'assistant',content:'完成'}]}}]);
  const button={};const previousEl=s.ctx.el;
  s.ctx.el=id=>id==='btn-send'?button:previousEl(id);
  s.ctx.attachmentContext=()=>'';
  s.ctx.appendMessage=()=>{};
  s.ctx._renderAttachments=()=>{};
  const start=chat.indexOf('  function showSendButton()'),end=chat.indexOf('\n  /**',start);
  assert.ok(start>=0&&end>start);
  vm.runInContext(chat.slice(start,end),s.ctx);
  assert.equal(await s.ctx.sendMessage(retry()),true);
  assert.equal(typeof button.onclick,'function');
  s.input.value='第二个普通问题';
  await button.onclick({type:'click',target:button});
  assert.equal(s.calls.length,2);
  assert.equal(s.calls[1].message,'第二个普通问题');
  assert.equal(s.calls[1].retry,undefined);
  assert.equal(s.toasts.some(t=>String(t[0]).includes('会话已改变')),false);
});


test('历史截断正文保持，明确达到输出上限，只有点击才按原范围重试',async()=>{
  const calls=[],s=setup(async body=>{calls.push(body);return true;});
  s.message.generation_status='truncated';s.message.content='实际已生成的一半';s.message.generation_error.message='回答达到输出上限';
  const host=new Element('div');host.textContent='实际已生成的一半';
  const panel=s.window.GenerationFailure.mount(host,s.target);
  assert.equal(calls.length,0);assert.match(text(panel),/达到输出上限.*内容未完成/);
  assert.equal(host.textContent,'实际已生成的一半');
  await panel.children.find(n=>n.tagName==='button').click();
  assert.equal(calls.length,1);assert.equal(calls[0].retry.expected.content,'实际已生成的一半');
  assert.equal(calls[0].retry.expected_request.paper_id,'p');
});
test('真实 SSE done 的截断正文和状态即时恢复，没有成功通知或自动重发',async()=>{
  const message={role:'assistant',content:'已生成部分',generation_status:'truncated'};
  const s=sending([{type:'start',session_id:'s'},{type:'delta',text:'已生成部分'},
    {type:'done',reply:'已生成部分',error:'回答达到输出上限',session:{id:'s',messages:[{},{},{},message]}}]);
  assert.equal(await s.ctx.sendMessage(retry()),true);assert.equal(s.calls.length,1);
  assert.equal(s.content.innerHTML,'已生成部分');assert.equal(s.mounts[0].message.generation_status,'truncated');
  assert.equal(s.toasts.some(t=>t[1]==='success'),false);
});
