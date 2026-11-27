// 加载整个实际模块；模拟原生 DOM 和 HTTP，不复刻核查逻辑。
import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import { readFileSync } from 'node:fs';
const source = readFileSync(new URL('../js/claim-review.js', import.meta.url), 'utf8');

class Element {
  constructor(tag) { this.tagName = tag; this.children = []; this.listeners = {}; this.style = {}; this.textContent = ''; }
  appendChild(child) { this.children.push(child); child.parent = this; return child; }
  replaceChildren() { this.children = []; }
  setAttribute(key, value) { this[key] = value; }
  addEventListener(name, callback) { this.listeners[name] = callback; }
  querySelector(selector) { return this.children.find(c => '.' + c.className === selector) || null; }
  remove() { this.parent.children = this.parent.children.filter(c => c !== this); }
  click() { return this.listeners.click?.(); }
}
function setup(handler = async () => ({ status: 'ok', report: null })) {
  const calls = [], downloads = [];
  const document = { createElement: tag => new Element(tag), body: new Element('body') };
  const originalCreate = document.createElement;
  document.createElement = tag => {
    const element = originalCreate(tag);
    if (tag === 'a') element.click = () => downloads.push(element.download);
    return element;
  };
  const context = vm.createContext({ window: {}, document, setTimeout: callback => callback(), URL: { createObjectURL: () => 'blob:test', revokeObjectURL() {} },
    fetch: async (url, options) => {
      const body = JSON.parse(options.body); calls.push({ url, body });
      const data = await handler(url, body);
      return { ok: !data.errorHTTP, status: data.errorHTTP ? 404 : 200, json: async () => data, blob: async () => ({ text: 'report' }), text: async () => '# 中文核查报告\n原文与数学 ∞ ﬁ' };
    } });
  vm.runInContext(source, context);
  const message = { role: 'assistant', content: '结论 [7]。', ts: 'now', message_id: 'original', sources: [{ n: 7, snippet: 'Actual quote text.' }] };
  const host = new Element('div');
  const panel = context.window.ClaimReview.mount(host, { sessionId: 'original-session', index: 3, message });
  return { calls, downloads, message, panel, host, context };
}
function report(extra = {}) {
  return { version: 1, report_id: 'r1', model: 'fixture', created_at: 'now', scope: '仅片段支持关系，未认证论文真实性', model_reviewed: 1,
    coverage: { included: 2, omitted_candidates: 5, omitted_characters: 8, snippets_limited: true },
    entries: [{ id: 1, text: '<img onerror=bad()> [7]', verdict: 'supported', reason: '<script>bad()</script>',
      evidence: [{ n: 7, quote: '<img src=x onerror=bad()> Actual quote text.', source: { title: '<b>Study</b>', paper_id: 'p7', chunk_id: 19 } }] }], ...extra };
}
const flush = () => new Promise(resolve => setImmediate(resolve));
function allText(node) { return node.textContent + node.children.map(allText).join('\n'); }

test('缺口和同值范围随历史报告显示，仍只读取报告而不重跑模型', async () => {
  for (const state of ['needs_review', 'values_found']) {
    const r = report();
    r.entries[0].number_check = { state, reason: state === 'needs_review' ? '未找到同值：99.9' : '同值找到，不证明语义支持',
      scope: '单位、指标、条件和关系未验证', values: [{ raw: '<img onerror=bad()>99.9' }] };
    const s = setup(async () => ({ status: 'ok', report: r }));
    s.panel.open = true; s.panel.listeners.toggle(); await flush();
    assert.match(allText(s.panel), /数值证据/);
    assert.match(allText(s.panel), /单位、指标、条件和关系未验证/);
    assert.match(allText(s.panel), /<img onerror=bad\(\)>99\.9/);
    assert.equal(s.calls.length, 1); assert.match(s.calls[0].url, /\/status$/);
    const item = s.panel.children[5].children.find(n => n.className === 'claim-review-entry');
    assert.equal(item.children.some(n => n.tagName === 'img'), false);
  }
});

test('旧报告明确未记录数值核对，恢复不会自动重跑', async () => {
  const s = setup(async () => ({ status: 'ok', report: report() }));
  s.panel.open = true; s.panel.listeners.toggle(); await flush();
  assert.match(allText(s.panel), /旧报告不代表已核对数值/);
  assert.equal(s.calls.length, 1); assert.match(s.calls[0].url, /\/status$/);
});

test('挂载不会调用任何模型或 HTTP，展开只读取保存报告', async () => {
  const s = setup(); assert.equal(s.calls.length, 0);
  s.panel.open = true; s.panel.listeners.toggle(); await flush();
  assert.equal(s.calls.length, 1); assert.match(s.calls[0].url, /\/status$/);
  assert.equal(s.calls[0].body.index, 3); assert.equal(s.calls[0].body.session_id, 'original-session');
  assert.doesNotMatch(allText(s.panel), /片段支持/);
});

test('历史报告展开时恢复逐句结果、原文和覆盖范围，不执行模型 HTML', async () => {
  const s = setup(async () => ({ status: 'ok', report: report() }));
  s.panel.open = true; s.panel.listeners.toggle(); await flush();
  const text = allText(s.panel);
  assert.match(text, /模型建议：片段支持/); assert.match(text, /<img onerror/); assert.match(text, /逐字定位/);
  assert.match(text, /未处理 5 段、8 个/); assert.match(text, /来源片段受长度/);
  function noHTML(node) { assert.equal(node.innerHTML, undefined); node.children.forEach(noHTML); } noHTML(s.panel);
});

test('开始核查绑定自身深拷贝快照，结果保存后方可下载', async () => {
  const s = setup(async () => ({ status: 'ok', report: report() }));
  s.message.content = '后来改过的回复'; s.message.sources[0].n = 99;
  const run = s.panel.children[2]; const download = s.panel.children[3];
  await run.click();
  assert.equal(s.calls[0].body.expected.content, '结论 [7]。'); assert.equal(s.calls[0].body.expected.sources[0].n, 7);
  assert.equal(download.hidden, false); await download.click();
  assert.match(s.calls[1].url, /\/export$/); assert.equal(s.calls[1].body.report_id, 'r1');
  assert.deepEqual(s.downloads, ['claim-review.md']);
});

test('重复点击运行期间禁用，未知模型结果保持未知并能重试', async () => {
  let release;
  const s = setup(() => new Promise(resolve => { release = resolve; }));
  const button = s.panel.children[2]; const pending = button.click();
  assert.equal(button.disabled, true); assert.match(allText(s.panel), /等待模型/);
  release({ status: 'ok', report: report({ model_reviewed: 0, reason: '模型不可用', entries: [{ id: 1, text: '结论', verdict: 'unknown', reason: '证据未知', evidence: [] }] }) });
  await pending;
  assert.equal(button.disabled, false); assert.match(allText(s.panel), /未能核查/); assert.doesNotMatch(allText(s.panel), /模型建议：片段支持/);
});

test('核查后到达的旧历史读取不能覆盖新结果', async () => {
  let finishStatus;
  const s = setup(url => url.endsWith('/status') ? new Promise(resolve => { finishStatus = resolve; })
    : Promise.resolve({ status: 'ok', report: report({ reason: '最新核查' }) }));
  s.panel.open = true; s.panel.listeners.toggle(); await flush();
  await s.panel.children[2].click();
  finishStatus({ status: 'ok', report: report({ reason: '过期核查' }) }); await flush();
  assert.match(allText(s.panel), /最新核查/); assert.doesNotMatch(allText(s.panel), /过期核查/);
});

for (const status of ['storage_error', 'changed', 'busy']) {
  test('未保存或已改变不能下载 ' + status, async () => {
    const s = setup(async () => ({ status, error: '报告未保存', ...(status === 'storage_error' ? { report: report() } : {}) }));
    await s.panel.children[2].click();
    assert.equal(s.panel.children[3].hidden, true); assert.match(allText(s.panel), /未保存/);
    await s.panel.children[3].click(); assert.equal(s.calls.length, 1);
  });
}
test('绑定冲突的 HTTP 错误明确显示，并且不显示旧支持结果', async () => {
  const s = setup(async () => ({ errorHTTP: true, detail: '回复已改变' }));
  await s.panel.children[2].click();
  assert.match(allText(s.panel), /回复已改变/); assert.equal(s.panel.children[3].hidden, true);
});
test('挂载重复或非助手消息不追加另一面板', () => {
  const s = setup();
  s.context.window.ClaimReview.mount(s.host, { sessionId: 'x', index: 3, message: s.message });
  assert.equal(s.host.children.length, 1);
  const host = new Element('div');
  s.context.window.ClaimReview.mount(host, { sessionId: 'x', index: 0, message: { role: 'user' } });
  assert.equal(host.children.length, 0);
});
test('历史与真实 SSE 结束均挂载对应整数组消息编号，并使用已保存消息', () => {
  const chat = readFileSync(new URL('../js/chat.js', import.meta.url), 'utf8');
  assert.match(chat, /ClaimReview\.mount\(node, \{ sessionId: currentSessionId, index, message: m \}\)/);
  assert.match(chat, /streamFinalMessage = finalMessage/);
  assert.match(chat, /streamFinalIndex = finalMessages\.length - 1/);
  assert.match(chat, /streamFinalSessionId = msg\.session\.id/);
  assert.match(chat, /ClaimReview\.mount\(currentAiMsg, \{ sessionId: streamFinalSessionId,[\s\S]*?index: streamFinalIndex, message: streamFinalMessage/);
});


test('空白候选区别模型引句与原窗原字，不伪称模型逐字复制', async()=>{
 const r=report();r.entries[0].evidence=[{n:7,quote:'Accuracy was\n12%.',quote_match:'whitespace_candidate',model_quote:'Accuracy was 12%. <img onerror=bad()>',source:{paper_id:'p',chunk_id:19}}];
 const s=setup(async()=>({status:'ok',report:r}));await s.panel.children[2].click();
 const text=allText(s.panel);assert.match(text,/仅折叠ASCII空白定位，保留原字/);assert.match(text,/模型返回引句（未逐字复制）/);assert.match(text,/Accuracy was\n12%/);assert.doesNotMatch(text,/已在提供片段中逐字定位/);
 function walk(n){assert.equal(n.innerHTML,undefined);for(const child of n.children)walk(child);}walk(s.panel);
});


test('复合句逐项不足展开且引句索引清楚，旧报告不伪称已逐项核对', async()=>{
 const r=report();r.entries[0].verdict='insufficient';r.entries[0].parts=[
  {text:'采用采样估计，',verdict:'supported',reason:'片段描述估计',evidence:[1]},
  {text:'因此不可采样。 <img onerror=bad()>',verdict:'insufficient',reason:'没有否定依据',evidence:[]}];
 const s=setup(async()=>({status:'ok',report:r}));s.panel.open=true;s.panel.listeners.toggle();await flush();
 const text=allText(s.panel);assert.match(text,/逐项模型建议/);assert.match(text,/没有否定依据/);assert.match(text,/对应下方原文引句：1/);assert.match(text,/引句 1/);
 const item=s.panel.children[5].children.find(n=>n.className==='claim-review-entry');assert.equal(item.open,true);
 function walk(n){assert.equal(n.innerHTML,undefined);n.children.forEach(walk);}walk(s.panel);
 const old=setup(async()=>({status:'ok',report:report()}));await old.panel.children[2].click();assert.match(allText(old.panel),/未记录有效逐项结果/);
});


test('单句按钮只发送选择编号，保留原消息绑定并显示原文目录身份', async () => {
  const r=report();r.entries[0].citations=[7];r.entries[0].prompt_id='claim_review.single';r.entries[0].prompt_version='v1';
  r.entries[0].evidence[0].quote_origin='catalog_selection';r.entries[0].evidence[0].evidence_id='e2';
  const s=setup(async(url,body)=>({status:'ok',report: url.endsWith('/run') ? {...r,coverage:{...r.coverage,selection:{claim_id:body.claim_id,model_reviewed:1}}} : r}));
  s.panel.open=true;s.panel.listeners.toggle();await flush();
  const entry=s.panel.children[5].children.find(n=>n.className==='claim-review-entry');const button=entry.children.find(n=>n.tagName==='button');
  assert.ok(button);assert.equal(button.textContent,'单独核查这句');await button.click();
  assert.equal(s.calls.length,2);assert.match(s.calls[1].url,/run$/);assert.equal(s.calls[1].body.claim_id,1);
  assert.equal(s.calls[1].body.expected.content,'结论 [7]。');assert.match(allText(s.panel),/本次只更新候选句 1/);
  assert.match(allText(s.panel),/模型选择的片段 e2/);assert.match(allText(s.panel),/选择不证明支持关系/);
  assert.match(allText(s.panel),/claim_review.single/);assert.doesNotMatch(allText(s.panel),/已在提供片段中逐字定位/);
});


test('首次打开仅原字候选预览就能选择单句，未调用模型也不提供下载', async () => {
  const preview=report();preview.entries[0].citations=[7];preview.entries[0].verdict='unknown';preview.entries[0].evidence=[];preview.reason='尚未调用模型';preview.model_reviewed=0;
  const s=setup(async()=>({status:'ok',report:null,preview}));s.panel.open=true;s.panel.listeners.toggle();await flush();
  const entry=s.panel.children[5].children.find(n=>n.className==='claim-review-entry');assert.ok(entry);
  assert.ok(entry.children.find(n=>n.tagName==='button' && n.textContent==='单独核查这句'));
  assert.equal(s.panel.children[3].hidden,true);assert.equal(s.panel.children[2].textContent,'核查整条回复');
  assert.equal(s.calls.length,1);assert.match(s.calls[0].url,/status$/);assert.match(allText(s.panel),/尚未调用模型/);
});


function revisionFixture(verdict='supported') {
  return { revision_id:'draft1', original_text:'原错误句 [7]', proposed_text:'<img onerror=bad()>修订候选 [7]',
    scope:'原答保留，其它段落未重新核查', review:{verdict,reason:'仅提供片段',
      evidence:[{n:7,evidence_id:'e1',quote:'原字 ﬁ ∞',source:{paper_id:'p7',chunk_id:19}}]} };
}
function revisionReport() {
  const r=report();r.entries[0].verdict='insufficient';r.entries[0].citations=[7];return r;
}
function findText(node,text) { if(node.textContent===text)return node; for(const c of node.children){const n=findText(c,text);if(n)return n;} }

test('手动修订绑定报告和原句，原答保留，草稿再核查后可单独下载', async () => {
  const draft=revisionFixture();
  const s=setup(async url => url.endsWith('/status')?{report:revisionReport()}:url.endsWith('/revise')?{status:'ok',revision:draft}:{});
  s.message.scoped=true;s.message.sources[0].paper_id='p7';
  s.panel.open=true;s.panel.listeners.toggle();await flush();
  const revise=findText(s.panel,'按证据修订这句');assert.ok(revise);await revise.click();
  assert.equal(s.calls.length,2);assert.match(s.calls[1].url,/\/revise$/);
  assert.equal(s.calls[1].body.report_id,'r1');assert.equal(s.calls[1].body.claim_id,1);
  assert.equal(s.message.content,'结论 [7]。');assert.match(allText(s.panel),/修订草稿（保留原答）/);
  assert.match(allText(s.panel),/修订句复核：模型建议：片段支持/);assert.match(allText(s.panel),/其它段落未重新核查/);
  assert.match(allText(s.panel),/<img onerror=bad\(\)>修订候选/);
  assert.equal(findText(s.panel,'下载修订草稿').tagName,'button');await findText(s.panel,'下载修订草稿').click();
  assert.match(s.calls[2].url,/\/revision-export$/);assert.equal(s.calls[2].body.revision_id,'draft1');assert.deepEqual(s.downloads,['claim-revision.md']);
  function noHTML(n){assert.equal(n.innerHTML,undefined);n.children.forEach(noHTML);}noHTML(s.panel);
});

test('恢复未知复核草稿不自动生成，保存失败草稿不可下载', async () => {
  const draft=revisionFixture('unknown');
  const s=setup(async url=>url.endsWith('/status')?{report:revisionReport(),revision:draft}:{status:'storage_error',revision:draft,error:'保存失败'});
  s.message.scoped=true;s.message.sources[0].paper_id='p7';s.panel.open=true;s.panel.listeners.toggle();await flush();
  assert.equal(s.calls.length,1);assert.match(allText(s.panel),/修订句复核：未能核查/);
  await findText(s.panel,'按证据修订这句').click();assert.equal(s.calls.length,2);
  assert.match(allText(s.panel),/草稿未保存/);assert.equal(findText(s.panel,'下载修订草稿'),undefined);
});

test('修订期间全局禁用，重复点击不追加调用，重新核查隐藏旧草稿', async () => {
  let release;const s=setup(async url=>url.endsWith('/status')?{report:revisionReport(),revision:revisionFixture()}:url.endsWith('/revise')?new Promise(resolve=>release=resolve):{status:'ok',report:revisionReport()});
  s.message.scoped=true;s.message.sources[0].paper_id='p7';s.panel.open=true;s.panel.listeners.toggle();await flush();
  const revise=findText(s.panel,'按证据修订这句'),pending=revise.click();await flush();await revise.click();
  assert.equal(s.calls.length,2);assert.equal(s.panel.children[2].disabled,true);
  release({status:'ok',revision:revisionFixture()});await pending;
  await s.panel.children[2].click();assert.doesNotMatch(allText(s.panel),/修订草稿（保留原答）/);
});

test('无单篇阅读范围或未保存报告不展示修订入口',async()=>{
  const s=setup(async()=>({report:revisionReport()}));s.panel.open=true;s.panel.listeners.toggle();await flush();
  assert.equal(findText(s.panel,'按证据修订这句'),undefined);
});

test('限定提示直达单句保持快照，挂载和历史展开不触发核查',async()=>{
 const s=setup(async()=>({status:'ok',report:report()}));assert.equal(s.calls.length,0);
 s.message.content='后来被替换';await s.host._reviewQualifierSpan([1,4]);
 assert.equal(s.calls.length,1);assert.match(s.calls[0].url,/\/qualifier-run$/);
 assert.deepEqual(s.calls[0].body.qualifier_span,[1,4]);assert.equal(s.calls[0].body.claim_id,undefined);
 assert.equal(s.calls[0].body.expected.content,'结论 [7]。');assert.equal(s.panel.open,true);
});
test('运行中的第二个限定提示不重复模型请求',async()=>{
 let release;const s=setup(()=>new Promise(r=>{release=r;}));
 const first=s.host._reviewQualifierSpan([1,4]);await flush();await s.host._reviewQualifierSpan([2,5]);
 assert.equal(s.calls.length,1);release({status:'ok',report:report()});await first;
});


test('旧后端没有限定专用接口时保持错误，不回退整答核查',async()=>{
 const s=setup(async()=>({errorHTTP:true,detail:'Not Found'}));await s.host._reviewQualifierSpan([1,4]);
 assert.equal(s.calls.length,1);assert.match(s.calls[0].url,/qualifier-run$/);assert.match(allText(s.panel),/当前版本不支持限定单句核查/);
});

test('保留限定草稿先只读取报告，用户点击才申请草稿，不运行核查来伪造不足',async()=>{
 const s=setup(async url=>url.endsWith('/status')?{status:'ok',report:report()}:{status:'unavailable',error:'受控无模型'});
 assert.equal(s.calls.length,0);await s.host._reviseQualifierSpan([1,4]);
 assert.equal(s.calls.length,2);assert.match(s.calls[0].url,/status$/);assert.match(s.calls[1].url,/qualifier-revise$/);
 assert.equal(s.calls[1].body.report_id,'r1');assert.deepEqual(s.calls[1].body.qualifier_span,[1,4]);assert.equal(s.calls[1].body.claim_id,undefined);
});
test('没有保存报告时限定草稿只提示先核查，不调用生成',async()=>{
 const s=setup(async()=>({status:'ok',report:null,preview:{entries:[]}}));await s.host._reviseQualifierSpan([1,4]);
 assert.equal(s.calls.length,1);assert.match(allText(s.panel),/请先单独核查这句/);
});


test('限定待核与原始支持建议分列，重开不调用推理也不判断语义错误', async () => {
  const r = report();
  Object.assign(r.entries[0], { verdict: 'unknown', model_verdict: 'supported',
    scope_review: { version: 1, state: 'pending', meaning_verified: false },
    parts: [{ text: '<img onerror=bad()>', verdict: 'supported', reason: '原始建议', evidence: ['e1'] }] });
  const s = setup(async () => ({ status: 'ok', report: r }));
  s.panel.open = true; s.panel.listeners.toggle(); await flush();
  assert.match(allText(s.panel), /限定范围：待核实/);
  assert.match(allText(s.panel), /原模型建议：片段支持；尚未作为句级支持结论采用/);
  assert.match(allText(s.panel), /字面差异本身不证明语义错误/);
  assert.equal(s.calls.length, 1); assert.match(s.calls[0].url, /\/status$/);
  const item = s.panel.children[5].children.find(n => n.className === 'claim-review-entry');
  assert.equal(item.open, true);
  assert.equal(item.children.some(n => n.tagName === 'img'), false);
});

test('旧报告不补造限定核查状态', async () => {
  const s = setup(async () => ({ status: 'ok', report: report() }));
  s.panel.open = true; s.panel.listeners.toggle(); await flush();
  assert.doesNotMatch(allText(s.panel), /限定范围：待核实/);
  assert.equal(s.calls.length, 1);
});


test('桌面报告导出保存Unicode正文并回执路径，不创建会导航的下载链接', async () => {
  const s=setup(async()=>({report:report()})),writes=[];
  s.context.window.pywebview={api:{save_text_file:async(...args)=>{writes.push(args);return {ok:true,path:'/isolated/exports/report.md'};}}};
  s.panel.open=true;s.panel.listeners.toggle();await flush();await s.panel.children[3].click();
  assert.deepEqual(writes,[['claim-review-r1.md','# 中文核查报告\n原文与数学 ∞ ﬁ']]);
  assert.deepEqual(s.downloads,[]);assert.match(allText(s.panel),/已保存到：\/isolated\/exports\/report.md/);
  assert.equal(s.calls.length,2);assert.match(s.calls[1].url,/export$/);assert.equal(s.panel.children[3].disabled,false);
});

test('桌面报告保存失败或接口未就绪时明确失败，不回退到blob导航', async () => {
  for (const api of [{},{save_text_file:async()=>({ok:false,reason:'磁盘不可写'})},{save_text_file:async()=>({ok:true})},{save_text_file:async()=>{throw new Error('桥接断开');}}]) {
    const s=setup(async()=>({report:report()}));s.context.window.pywebview={api};
    s.panel.open=true;s.panel.listeners.toggle();await flush();await s.panel.children[3].click();
    assert.deepEqual(s.downloads,[]);assert.doesNotMatch(allText(s.panel),/已保存到/);
    assert.match(allText(s.panel),/不可写|未就绪|没有返回保存路径|桥接断开/);assert.equal(s.panel.children[3].disabled,false);
  }
});

test('桌面修订草稿导出复用保存接口，绑定独立草稿编号', async () => {
  const s=setup(async()=>({report:revisionReport(),revision:revisionFixture()})),writes=[];
  s.context.window.pywebview={api:{save_text_file:async(...args)=>{writes.push(args);return {ok:true,path:'/isolated/draft.md'};}}};
  s.message.scoped=true;s.panel.open=true;s.panel.listeners.toggle();await flush();
  await findText(s.panel,'下载修订草稿').click();
  assert.deepEqual(writes,[['claim-revision-draft1.md','# 中文核查报告\n原文与数学 ∞ ﬁ']]);
  assert.deepEqual(s.downloads,[]);assert.match(s.calls[1].url,/revision-export$/);assert.equal(s.calls[1].body.revision_id,'draft1');
  assert.match(allText(s.panel),/已保存到：\/isolated\/draft.md/);
});
