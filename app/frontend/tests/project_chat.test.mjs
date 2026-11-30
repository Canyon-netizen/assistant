// 真实课题入口、会话读取、SSE 和历史函数；模拟协议边界，不模拟课题结论。
import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import {readFileSync} from 'node:fs';
import {Element,walk} from './helpers/workflow-dom.mjs';
const source=readFileSync(process.env.PROJECT_CHAT_SOURCE||new URL('../js/project-chat.js',import.meta.url),'utf8');
const chat=readFileSync(process.env.PROJECT_CHAT_CHAT_SOURCE||new URL('../js/chat.js',import.meta.url),'utf8');
const workbench=readFileSync(process.env.PROJECT_CHAT_WORKBENCH_SOURCE||new URL('../js/research-projects.js',import.meta.url),'utf8');
const index=readFileSync(process.env.PROJECT_CHAT_INDEX_SOURCE||new URL('../index.html',import.meta.url),'utf8');
const PID='a'.repeat(32),OTHER='b'.repeat(32),SID='c'.repeat(32);
const project=(id=PID)=>({id,title:'课题 <img onerror=bad()>',objective:'已保存目标',stage:'experiment',status:'active',revision:2,tasks:[]});
const session=(id=SID,pid=PID)=>({id,messages:[],research_project:{id:pid,title_at_bind:project(pid).title}});
const response=(body,status=200)=>({ok:status<400,status,json:async()=>structuredClone(body)});
function fn(name){const start=chat.indexOf('  '+name);assert.ok(start>=0,name);const end=chat.indexOf('\n  }',start)+6;assert.ok(end>start,name);return chat.slice(start,end);}
const deferred=()=>{let resolve;const promise=new Promise(r=>resolve=r);return {resolve,promise};};
function harness(handler) {
  const doc=new Element('document'),composer=new Element(),footer=new Element(),anchor=new Element();
  composer.className='composer-wrap';footer.className='composer-footer';anchor.id='paper-scope-bar';
  footer.appendChild(anchor);composer.appendChild(footer);doc.appendChild(composer);
  const input=new Element('textarea');input.id='input';input.value='保留草稿';doc.appendChild(input);
  const messages=new Element();messages.id='messages';doc.appendChild(messages);
  doc.getElementById=id=>walk(doc).find(n=>n.id===id)||null;
  doc.createElement=tag=>new Element(tag);
  const calls=[],toasts=[],shown=[],ids=[SID,'d'.repeat(32),'e'.repeat(32)];
  const window={};
  const ctx=vm.createContext({window,document:doc,console,TextDecoder,AbortController,Event,Date,performance,setTimeout,clearTimeout,
    crypto:{randomUUID:()=>ids.shift()},el:id=>doc.getElementById(id),toast:(...a)=>toasts.push(a),
    fetch:async(url,opts={})=>{calls.push({url,body:opts.body&&JSON.parse(opts.body)});return handler(url,opts);},
    renderMessages:msgs=>shown.push(structuredClone(msgs)),setActivity(){},_resetInputHistory(){},restoreScopeFromMessages(){},
    attachmentContext:()=>'',_pushInputHistory(){},_renderAttachments(){},_webSearchTouched:()=>false,ccfOnlyEnabled:()=>false,
    getReasoningMode:()=> 'off',md:text=>text,escapeHtml:text=>text,parseResponse:text=>({text,tools:[]}),isUserAbort:()=>false,
    renderUserMessage:text=>{const n=new Element();n.textContent=text;return n;},
    renderAssistantMessage:text=>{const n=new Element();const c=new Element();c.className='message-content';c.textContent=text;n.appendChild(c);return n;},
  });
  for(const name of ['injectEditAction','scrollToBottom','scheduleContextUsage','showStopButton','showSendButton','_highlightCodeBlocks',
    'loadSessions','refreshHealth','renderPerfLine','renderCitationAudit','renderGenerationState'])ctx[name]=()=>{};
  vm.runInContext(`let currentSessionId='plain',sessionLoad=0,sessionScopeReady=true,isStreaming=false,currentAiMsg=null,abortController=null;
    let _viewMessages=[],currentView='chat',paperScope=null,_attachments=[];
    ${fn('async function loadSession(')}
    ${fn('function appendMessage(')}
    ${fn('async function sendMessage(')}
    window.Chat={loadSession,loadSessions,toast,createNewSession:()=>{window.ProjectChat.showScope({id:'plain'});},
      get currentSessionId(){return currentSessionId;},get isStreaming(){return isStreaming;}};
    this.state=()=>({currentSessionId,sessionScopeReady,isStreaming});this.streaming=x=>{isStreaming=x;};
    this.send=sendMessage;this.replay=m=>appendMessage(m,0);`,ctx);
  vm.runInContext(source,ctx);
  return {ctx,window,doc,calls,toasts,shown,input,messages,bar:()=>doc.getElementById('project-chat-scope')};
}
const normal=(url,opts)=>opts.method==='POST'?response({status:'ok',session:session(JSON.parse(opts.body).request_id)}):response({status:'ok',session:session(url.split('/').at(-1))});

test('建议提问进入实际聊天输入框，派发输入事件并聚焦，创建请求与普通课题会话相同',async()=>{
  const h=harness(normal), events=[];
  h.input.value=' \n ';
  const prompt=h.window.ProjectChat.promptForStage('experiment');
  assert.match(prompt,/消融实验与防作弊验证/);
  assert.match(index,/<textarea\s+id="input"/);
  h.input.dispatchEvent=event=>{
    assert.equal(event.type,'input');
    assert.equal(event.bubbles,true);
    assert.equal(h.input.value,prompt);
    events.push('input');
  };
  h.input.focus=()=>events.push('focus');
  h.window.ResearchShell={open:page=>events.push(page),toast:(...args)=>events.push(args)};
  await h.window.ProjectChat.start(project(),null,prompt);
  assert.deepEqual(events,['chat','input','focus',['已打开课题会话并预填提问，可修改后回车发送','success']]);
  assert.deepEqual(h.calls[0].body,{project_id:PID,request_id:SID});
  assert.equal(h.calls.length,2);
  assert.equal(h.ctx.state().currentSessionId,SID);
});

test('读取会话期间输入的未发送草稿保持原样并收到轻量提示',async()=>{
  const reading=deferred(), reply=deferred(), events=[];
  const h=harness((url,opts)=>{
    if(opts.method==='POST')return normal(url,opts);
    reading.resolve();return reply.promise;
  });
  h.input.value='';
  h.input.dispatchEvent=()=>events.push('input');
  h.input.focus=()=>events.push('focus');
  h.window.ResearchShell={open:page=>events.push(page),toast:(...args)=>events.push(args)};
  const opening=h.window.ProjectChat.start(project(),null,'请梳理下一步');
  await reading.promise;
  h.input.value=' 等待期间输入的草稿 ';
  reply.resolve(response({status:'ok',session:session()}));
  await opening;
  assert.equal(h.input.value,' 等待期间输入的草稿 ');
  assert.deepEqual(events,['chat',['输入框已有未发送草稿，已保留原内容']]);
  assert.equal(h.ctx.state().currentSessionId,SID);
});

test('读取会话期间开始流式生成时跳过预填',async()=>{
  const reading=deferred(), reply=deferred(), events=[];
  const h=harness((url,opts)=>{
    if(opts.method==='POST')return normal(url,opts);
    reading.resolve();return reply.promise;
  });
  h.input.value='';
  h.input.dispatchEvent=()=>events.push('input');
  h.input.focus=()=>events.push('focus');
  h.window.ResearchShell={toast:(...args)=>events.push(args)};
  const opening=h.window.ProjectChat.start(project(),null,'请梳理下一步');
  await reading.promise;
  h.ctx.streaming(true);
  reply.resolve(response({status:'ok',session:session()}));
  await opening;
  assert.equal(h.input.value,'');
  assert.deepEqual(events,[]);
});

test('读取会话失败时保留输入，也不打开参谋入口或提示预填成功',async()=>{
  const h=harness((url,opts)=>opts.method==='POST'?normal(url,opts):response({status:'error'},503));
  const events=[];
  h.window.ResearchShell={open:()=>events.push('open'),toast:()=>events.push('toast')};
  await assert.rejects(h.window.ProjectChat.start(project(),null,'请梳理下一步'),/读取未确认/);
  assert.equal(h.input.value,'保留草稿');
  assert.deepEqual(events,[]);
});

test('点击实际项目工作台入口，只绑定已保存课题并打开真实新会话',async()=>{
  assert.ok(index.includes('/static/js/project-chat.js'),'实际首页须加载课题会话组件');
  assert.ok(index.indexOf('/static/js/project-chat.js')<index.indexOf('/static/js/research-projects.js'));
  const h=harness((url,opts)=>{
    if(url.startsWith('/api/proactive/'))return response({status:'ok',tasks:[]});
    if(url.endsWith('?include_archived=true'))return response({status:'ok',projects:[project()]});
    if(url==='/api/research-projects/'+PID)return response({status:'ok',project:project()});
    return normal(url,opts);
  });
  const container=new Element();h.doc.appendChild(container);vm.runInContext(workbench,h.ctx);
  await h.window.ProjectWorkbench.refresh(container);
  await container.querySelector('[data-rp-action]').emit('click');
  assert.match(container.textContent,/云端模型也会收到/);
  h.doc.getElementById('rp-objective').value='尚未保存的草稿';
  await h.doc.getElementById('rp-chat').emit('click');
  const creation=h.calls.find(c=>c.url==='/api/chat/sessions');
  assert.deepEqual(creation.body,{project_id:PID,request_id:SID});
  assert.equal(h.ctx.state().currentSessionId,SID);assert.equal(h.bar().hidden,false);
  assert.equal(h.bar().parentNode.className,'composer-wrap','课题范围须占独立一行，不能挤在发送按钮之间');
  assert.match(h.bar().textContent,/每轮读取最新目标/);assert.equal(h.bar().querySelector('img'),null);
});

test('未知创建结果与读取未确认沿同请求号重试，不另建会话',async()=>{
  let count=0,failRead=false;const h=harness((url,opts)=>{
    if(opts.method==='POST'&&count++===0)throw Error('响应丢失');
    if(opts.method!=='POST'&&failRead)return response({status:'error'},503);
    return normal(url,opts);
  });
  await assert.rejects(h.window.ProjectChat.start(project()),/响应丢失/);
  failRead=true;await assert.rejects(h.window.ProjectChat.start(project()),/读取未确认/);
  failRead=false;await h.window.ProjectChat.start(project());
  const posts=h.calls.filter(c=>c.body);assert.equal(posts.length,3);
  assert.equal(new Set(posts.map(c=>c.body.request_id)).size,1);
});

test('错误回执保持未知请求，明确拒绝后允许新请求',async()=>{
  let mode='mismatch';const h=harness((url,opts)=>{
    if(opts.method==='POST'&&mode==='mismatch')return response({status:'ok',session:session('wrong')});
    if(opts.method==='POST'&&mode==='reject')return response({detail:'冲突'},409);
    return normal(url,opts);
  });
  await assert.rejects(h.window.ProjectChat.start(project()),/不一致/);
  mode='reject';await assert.rejects(h.window.ProjectChat.start(project()),/冲突/);
  mode='ok';await h.window.ProjectChat.start(project());
  const ids=h.calls.filter(c=>c.body).map(c=>c.body.request_id);
  assert.equal(ids[0],ids[1]);assert.notEqual(ids[1],ids[2]);
});

test('生成期间和归档项目不创建；等待创建时开启生成也不切走',async()=>{
  const gate=deferred();const h=harness(()=>gate.promise);
  h.ctx.streaming(true);await assert.rejects(h.window.ProjectChat.start(project()),/停止生成/);assert.equal(h.calls.length,0);
  h.ctx.streaming(false);await assert.rejects(h.window.ProjectChat.start({...project(),status:'archived'}));assert.equal(h.calls.length,0);
  const opening=h.window.ProjectChat.start(project());h.ctx.streaming(true);
  gate.resolve(response({status:'ok',session:session()}));await assert.rejects(opening,/当前生成结束/);
  assert.equal(h.calls.length,1);assert.equal(h.ctx.state().currentSessionId,'plain');
});

test('迟到的课题 A 读取不能替换已确认的会话 B',async()=>{
  const first=deferred();const h=harness(url=>url.endsWith('/A')?first.promise:response({status:'ok',session:session('B',OTHER)}));
  const pending=h.window.Chat.loadSession('A');assert.match(h.bar().textContent,/正在确认/);
  assert.equal(await h.window.Chat.loadSession('B'),true);
  first.resolve(response({status:'ok',session:session('A')}));assert.equal(await pending,false);
  assert.equal(h.ctx.state().currentSessionId,'B');assert.equal(h.shown.length,1);
  assert.equal(h.bar().hidden,false);assert.equal(h.ctx.state().sessionScopeReady,true);
});

test('范围未确认或 HTTP 错误时保留草稿并阻止实际发送',async()=>{
  const h=harness(()=>response({status:'error'},503));
  assert.equal(await h.window.Chat.loadSession(SID),false);
  assert.equal(await h.ctx.send(),false);assert.equal(h.calls.length,1);
  assert.equal(h.input.value,'保留草稿');assert.match(h.bar().textContent,/暂不能发送/);
});

test('普通会话明确清除课题范围，损坏绑定不被伪装成普通会话',async()=>{
  const h=harness(url=>response({status:'ok',session:{id:url.split('/').at(-1),messages:[]}}));
  h.window.ProjectChat.showScope(session());assert.equal(h.bar().hidden,false);
  await h.window.Chat.loadSession('plain');assert.equal(h.bar().hidden,true);
  h.window.ProjectChat.showScope({id:'bad',research_project:null});assert.equal(h.bar().hidden,false);
  assert.match(h.bar().textContent,/无法判读/);
});

test('真实 SSE 消费课题状态，并沿实际历史渲染显示保存的版本',async()=>{
  const status={state:'used',project_id:PID,title:'版本 <img onerror=bad()>',revision:7};let consumed=false;
  const frames=[{type:'start',session_id:'plain'},{type:'research_project',...status},{type:'delta',text:'回答'},
    {type:'done',reply:'回答',session:{id:'plain',messages:[{role:'assistant',content:'回答',research_project:status}]}}];
  const h=harness(()=>({ok:true,body:{getReader:()=>({read:async()=>{
    if(consumed)return {done:true};consumed=true;return {done:false,value:new TextEncoder().encode(frames.map(f=>'data: '+JSON.stringify(f)+'\n\n').join(''))};
  }})}}));
  await h.ctx.send();const used=h.messages.querySelector('.project-chat-status');
  assert.ok(used);assert.match(used.textContent,/目标版本 7/);assert.equal(used.querySelector('img'),null);
  h.messages.textContent='';h.ctx.replay(frames.at(-1).session.messages[0]);
  assert.match(h.messages.querySelector('.project-chat-status').textContent,/目标版本 7/);
});

test('历史故障状态按文本显示并去重，归档和缺失没有目标版本假象',()=>{
  const h=harness(normal),host=new Element();
  for(const state of ['archived','missing','unavailable']){
    h.window.ProjectChat.mountStatus(host,{state,title:'旧目标',revision:1});
    assert.match(host.textContent,/未带入目标/);assert.doesNotMatch(host.textContent,/目标版本/);assert.equal(host.children.length,1);
  }
});
