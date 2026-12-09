#!/usr/bin/env node
// app/frontend/tests/local_search_status.test.mjs
//
// 被测对象：app/frontend/js/chat.js 的 renderLocalSearchStatus
//
// 为什么钉：2026-10-01 修「本地库静默失败」时后端加了
// local_search_status 事件。前端必须**分情况**显示：
// 「库里没有这篇」是正常结果，「库根本不存在」是故障 ——
// 混成一句话等于没告诉用户任何事。
//
// 特别要盯的：库故障（no_db/no_index/error）必须和「没命中」视觉上区分开，
// 否则用户看到「已检索，没有命中」会以为库里就是没有这篇，
// 而真相是他从来没导入过库。
//
// 运行：node app/frontend/tests/local_search_status.test.mjs

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const HERE = dirname(fileURLToPath(import.meta.url));
const CHAT_JS = join(HERE, '..', 'js', 'chat.js');
const INDEX_HTML = join(HERE, '..', 'index.html');
const CHAT_BLOCKS_CSS = join(HERE, '..', 'css', 'chat-blocks.css');
const SRC = readFileSync(CHAT_JS, 'utf8');
const HTML = readFileSync(INDEX_HTML, 'utf8');
const BLOCK_CSS = readFileSync(CHAT_BLOCKS_CSS, 'utf8');

function cutFn(sig) {
  const start = SRC.indexOf(sig);
  assert.ok(start > 0, '找不到 ' + sig);
  let i = SRC.indexOf('{', start);
  let depth = 0, end = i;
  for (; i < SRC.length; i++) {
    if (SRC[i] === '{') depth++;
    else if (SRC[i] === '}') { depth--; if (depth === 0) { end = i + 1; break; } }
  }
  assert.ok(end > start, sig + ' 括号不配平');
  return SRC.slice(start, end);
}

const FN = cutFn('function renderLocalSearchStatus');

test('子问题检索完成不宣称理解正确', () => {
  const out = render({ state: 'ok', question_coverage: {state:'complete',questions:3,searched:3} });
  assert.match(out.html, /3 个子问题/);
  assert.match(out.html, /候选原文|核对/);
  assert.doesNotMatch(out.html, /正确率|100%|理解正确/);
});

test('子问题只完成部分时说明保留已有原文', () => {
  const out = render({ state: 'ok', question_coverage: {state:'partial',questions:3,searched:1} });
  assert.match(out.html, /1\/3/);
  assert.match(out.html, /保留现有原文/);
});

function render(payload) {
  const make = new Function('escapeHtml', 'document', 'currentAiMsg',
    'return ' + FN);
  const escaped = s => String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
  const host = { appended: [], appendChild(c) { this.appended.push(c); } };
  const doc = { createElement: () => ({ innerHTML: '', className: '' }) };
  make(escaped, doc, host)(payload);
  return { html: host.appended[0] ? host.appended[0].innerHTML : '',
           cls: host.appended[0] ? host.appended[0].className : '',
           count: host.appended.length, all: host.appended.map(n=>n.innerHTML||'').join('\n') };
}

const BROKEN = ['no_db', 'no_index', 'error'];

test('库不存在要说清是什么状态', () => {
  const { html } = render({ state: 'no_db', reason: '本地论文库不存在（x.db）' });
  assert.ok(/本地论文库不存在/.test(html));
  assert.ok(/x\.db/.test(html), '原因要显示，用户得知道缺的是哪个文件');
});

test('没命中_是正常结果_不能和故障一个样', () => {
  const { cls, html } = render({ state: 'empty', reason: '已检索，没有命中' });
  assert.ok(/没有命中/.test(html));
  assert.ok(!/local-status-broken/.test(cls),
    '「没命中」是正常结果，不该用故障样式');
});

test('三种故障都要挂故障样式', () => {
  for (const st of BROKEN) {
    const { cls } = render({ state: st, reason: 'x' });
    assert.ok(/local-status-broken/.test(cls),
      `${st} 是故障，必须和「没命中」视觉区分`);
  }
});

test('库故障必须带可执行的下一步', () => {
  const { html } = render({
    state: 'no_db', reason: '库不存在',
    hint: 'python3 scripts/papers/ingest_dpr.py --db "x.db"' });
  assert.ok(/ingest_dpr\.py/.test(html),
    '只说「库不存在」用户不知道怎么修，得给命令');
});

test('ok_与_skipped_不画', () => {
  assert.equal(render({ state: 'ok' }).count, 0, '检索成功还提示「没查到」是噪声');
  assert.equal(render({ state: 'skipped' }).count, 0, '没检索就不该提示');
});

test('检索成功时仍显示语义降级且转义文本', () => {
  const { html, count, cls } = render({ state: 'ok',
    semantic_degraded: '本地语义检索不可用，已使用关键词 <backend>' });
  assert.equal(count, 1);
  assert.match(html, /语义检索不可用/);
  assert.match(html, /&lt;backend&gt;/);
  assert.doesNotMatch(html, /<backend>|local-status-broken/);
  assert.doesNotMatch(cls, /local-status-broken/);
});

test('未知状态也不能崩', () => {
  const { html } = render({ state: '将来新增的状态' });
  assert.ok(/本地论文库检索未成功/.test(html), '未知状态要有兜底文案');
});

test('后端返回的文本必须转义', () => {
  const { html } = render({
    state: 'no_db', reason: '<img src=x onerror=alert(1)>' });
  assert.ok(!html.includes('<img'), 'reason 来自路径/异常，不能裸进 innerHTML');
});

test('没有 currentAiMsg 时安静返回', () => {
  const make = new Function('escapeHtml', 'document', 'currentAiMsg',
    'return ' + FN);
  const boom = { createElement() { throw new Error('不该走到'); } };
  make(s => String(s == null ? '' : s), boom, null)({ state: 'no_db' });
});

test('SSE 分发里单独处理', () => {
  assert.ok(/msg\.type === 'local_search_status'/.test(SRC));
  const m = SRC.match(/msg\.type === 'local_search_status'\)\s*\{[^}]*\}/);
  assert.ok(m && /renderLocalSearchStatus/.test(m[0]));
});

test('故障样式在 CSS 里存在', () => {
  assert.ok(HTML.includes('/static/css/chat-blocks.css'), 'index.html 未挂载 chat-blocks.css');
  assert.ok(BLOCK_CSS.includes('.web-search-skip.local-status-broken'),
    '故障样式没定义 = 和正常态长得一样，用户分不出');
  const rule = (BLOCK_CSS.match(/\.local-status-broken[^{]*\{[^}]*\}/) || [])[0] || '';
  assert.ok(/var\(--/.test(rule), '颜色应走主题变量');
});

// ── 作用域 0 命中（2026-10-04 新增）─────────────────────────────
//
// 后端把「库里没有这一篇」与「这篇读不出正文」拆成
// scope_missing / scope_no_text 两种状态（见
// tests/app/backend/test_scope_honesty.py 的缺陷背景）。
//
// 这里钉的是**前端这一半**：状态与文案必须成对。
// 后端加了状态而前端只留一个 `|| '本地论文库检索未成功'` 兜底时，
// 那句话不算谎报但**没用** —— 用户既分不清是「那篇不在库里」
// 还是「那篇没有文字层」，也不知道下一步该做什么。
// 这正是本项目最常见的一类失效：载荷对了、投递那一层没跟上。

const SCOPED = [
  ['scope_missing', '你问的这一篇不在库里', '库里没有这一篇'],
  ['scope_no_text', '这一篇读不出正文', '一个正文块都没有'],
];

for (const [st, label, reasonBit] of SCOPED) {
  test(`${st}_必须有专属文案而不是通用兜底`, () => {
    const { html } = render({ state: st, reason: reasonBit });
    assert.ok(html.includes(label),
      `${st} 落到了通用兜底文案上 —— 用户看不出到底哪出了问题：${html}`);
    assert.ok(!/本地论文库检索未成功/.test(html),
      `${st} 用了兜底文案，等于没告诉用户任何事`);
  });

  test(`${st}_不得染成库故障色`, () => {
    // ⚠ 库本身是好的，错的是「问的那一篇」。
    //   染成告警色会引导用户去查自己的论文库 —— 而他的库完全正常。
    const { cls } = render({ state: st, reason: reasonBit });
    assert.ok(!/local-status-broken/.test(cls),
      `${st} 不是库故障，染告警色会把用户引到错的方向去查`);
  });

  test(`${st}_后端给了 hint 就必须显示`, () => {
    const { html } = render({ state: st, reason: reasonBit,
      hint: '先 OCR 或换带文字层的版本' });
    assert.ok(/先 OCR 或换带文字层的版本/.test(html),
      '只说「不行」不给下一步，用户干瞪眼');
  });
}

test('相近id必须出现在用户看得到的那句话里', () => {
  // 后端把库里的真实 id 放进 reason（「库里有相近的：2305.16291v1」）。
  // 前端把它吞掉的话，后端那句提示就白写了。
  const { html } = render({ state: 'scope_missing',
    reason: '库里没有这一篇（id：2305.16291）。库里有相近的：2305.16291v1' });
  assert.ok(html.includes('2305.16291v1'),
    '相近 id 是「你少打了版本号后缀」的唯一线索，不能被前端吞掉');
});

test('empty_的label与reason逐字相同时不许显示两遍', () => {
  // 回归：`empty` 的 label 与后端 reason 是同一句话，
  // 原来两句都渲染 ⇒ 界面上是
  //   「📚 本地论文库已检索，没有命中（本地论文库已检索，没有命中）」
  const { html } = render({ state: 'empty', reason: '本地论文库已检索，没有命中' });
  const n = html.split('本地论文库已检索，没有命中').length - 1;
  assert.equal(n, 1, `同一句话出现了 ${n} 次：${html}`);
});

test('label与reason不同时两句都要在', () => {
  // ⚠ 去重只许在「逐字相同」时发生，否则会把原因吞掉。
  const { html } = render({ state: 'no_db', reason: 'x.db 不存在' });
  assert.ok(html.includes('本地论文库不存在') && html.includes('x.db 不存在'),
    `label 与 reason 不同时都要显示：${html}`);
});


test('离线符号查找单独显示候选和缺失参数', () => {
  const out = render({state:'ok',question_coverage:{questions:1,searched:0,
    parameter_lookup:{state:'complete',matched_keys:['N'],missing_keys:['K']}}});
  assert.match(out.html, /N 有候选片段/);
  assert.match(out.html, /K 尚缺依据/);
  assert.match(out.html, /适用条件仍需核对/);
  assert.doesNotMatch(out.html, /已检索 1 个子问题|正确率/);
});

test('扫描上限或不可用会说明不足并转义符号', () => {
  for (const state of ['partial','unavailable']) {
    const out = render({state:'ok',question_coverage:{questions:1,searched:0,
      parameter_lookup:{state,matched_keys:[],missing_keys:['<img src=x>']}}});
    assert.match(out.html, /查找未完成/);
    assert.match(out.html, /保留现有片段/);
    assert.match(out.html, /&lt;img/);
    assert.doesNotMatch(out.html, /<img/);
  }
});


test('名称参数与阶段不足随历史 payload 显示并转义', () => {
  const out = render({ state:'ok', question_coverage:{
    parameter_lookup:{state:'complete',matched_keys:['batch_size'],missing_keys:['batch_size'],
      missing_conditions:[{key:'<img src=x>',stage:'fine_tuning'}, {key:'learning_rate',stage:'unspecified_comparison'}]}} });
  assert.match(out.html, /参数名称\/符号/);
  assert.match(out.html, /尚缺阶段/);
  assert.match(out.html, /微调|未明确的比较阶段/);
  assert.match(out.html, /&lt;img/);
  assert.doesNotMatch(out.html, /<img/);
});


test('公式候选缺少与查找受限在历史状态中都可见，不冒充完整公式',()=>{
  const payload={state:'ok',question_coverage:{formula_lookup:{state:'partial',candidate_questions:[1],missing_questions:[2]}}};
  const out=render(JSON.parse(JSON.stringify(payload)));
  assert.match(out.html,/子问题 1 有数学表达式候选/);
  assert.match(out.html,/子问题 2 尚缺公式候选/);
  assert.match(out.html,/查找受限|未命中不表示论文没有公式/);
  assert.doesNotMatch(out.html,/完整公式已验证|理解正确|100%/);
});
test('公式查找空候选不说论文没有公式，坏序号不进入 HTML',()=>{
  const out=render({state:'ok',question_coverage:{formula_lookup:{state:'complete',candidate_questions:['<img>',-1],missing_questions:[1]}}});
  assert.match(out.html,/本轮未找到可展示/);
  assert.doesNotMatch(out.html,/<img>/);
  assert.match(out.html,/未命中不表示论文没有公式/);
});


test('模拟参数状态显示科研名称，未知符号保留并转义',()=>{
  const out=render({state:'ok',question_coverage:{parameter_lookup:{state:'complete',
    matched_keys:['agent_count','task_steps','arena_dimensions','maximum_speed','tracking_probability'],
    missing_keys:['N','__proto__','<img src=x>']}}});
  assert.match(out.html,/智能体数量、任务步数、场地尺寸、最大速度、追踪概率 有候选片段/);
  assert.match(out.html,/N、__proto__、&lt;img/);
  assert.doesNotMatch(out.html,/agent_count|tracking_probability|<img|正确率/);
  assert.match(out.html,/适用条件仍需核对/);
});


test('公式号候选与缺失在实际历史状态渲染中可见，不认证含义',()=>{
  const out=render(JSON.parse(JSON.stringify({state:'ok',question_coverage:{formula_lookup:{
    state:'partial',candidate_questions:[1],missing_questions:[],equation_lookup:{
      candidate:[{question:1,numbers:[5]}],missing:[{question:1,numbers:[6]}],meaning_verified:false
    }}}})));
  assert.match(out.html,/字面公式号候选：5/);
  assert.match(out.html,/尚缺公式号：6/);
  assert.match(out.html,/原式|核对/);
  assert.doesNotMatch(out.html,/含义已验证|理解正确|100%/);
});
test('公式号坏载荷不插入 HTML，已有候选提示仍可见',()=>{
  for(const bad of [null,'<img>',{},[{}, {numbers:['<img>',-1,0,1000,true,5]}]]) {
    const out=render({state:'ok',question_coverage:{formula_lookup:{state:'partial',candidate_questions:[1],
      equation_lookup:{candidate:bad,missing:bad}}}});
    assert.doesNotMatch(out.html,/<img>|1000/);
    assert.match(out.html,/数学表达式候选/);
  }
});


test('方法过程缺口随历史状态显示，线索不认证顺序或固定条件',()=>{
 const out=render(JSON.parse(JSON.stringify({state:'ok',method_lookup:{state:'used',candidate_roles:['procedure'],missing_roles:[],process_lookup:{basis:'bounded_literal_stems_and_flow_cues',missing_topics:['action_validation','actor_update_context']}}})));
 assert.match(out.html,/尚缺过程线索：无效动作、本次更新条件/);
 assert.match(out.html,/不证明环节顺序、固定条件或完整方法已核实/);
 assert.doesNotMatch(out.html,/理解正确|100%/);
});
test('过程缺口坏载荷不插入 HTML',()=>{
 for(const value of [null,'<img>',{},['<img>','__proto__','multipliers']]){
  const out=render({state:'ok',method_lookup:{state:'used',candidate_roles:['procedure'],process_lookup:{basis:'bounded_literal_stems_and_flow_cues',missing_topics:value}}});
  assert.doesNotMatch(out.html,/<img>|__proto__/);
  assert.match(out.html,/方法步骤|过程字词/);
 }
});


test('方法后续更新缺口独立于本次固定条件显示',()=>{
 const out=render({state:'ok',method_lookup:{state:'used',candidate_roles:['procedure'],process_lookup:{basis:'bounded_literal_stems_and_flow_cues',missing_topics:['update_sequence']}}});
 assert.match(out.html,/尚缺过程线索：后续更新步骤/);
 assert.match(out.html,/不证明环节顺序/);
});


test('观测到行动的缺口在方法状态中可见',()=>{
 const out=render({state:'ok',method_lookup:{state:'used',candidate_roles:['procedure'],process_lookup:{basis:'bounded_literal_stems_and_flow_cues',missing_topics:['observation_action'],meaning_verified:false}}});
 assert.match(out.html,/尚缺过程线索：观测到行动/);
 assert.match(out.html,/过程字词不证明环节顺序/);
});


test('新增输入方向不挤掉既有乘子缺口',()=>{
 const missing=['observation_action','state_flow','action_validation','forecast_commit','credit_assignment','target_density','forward_fit','candidate_sampling','fixed_items','actor_update_context','update_sequence','critic_derivatives','multipliers'];
 const out=render({state:'ok',method_lookup:{state:'used',process_lookup:{basis:'bounded_literal_stems_and_flow_cues',missing_topics:missing}}});
 assert.match(out.html,/观测到行动/);
 assert.match(out.html,/乘子/);
});


test('验证范围补证不把计划或占位说成已完成',()=>{
 const out=render({state:'ok',validation_scope_lookup:{state:'used',missing_cues:['validation_object'],meaning_verified:false}});
 assert.match(out.html,/已补充验证范围原文候选/);
 assert.match(out.html,/尚缺线索：验证对象/);
 assert.match(out.html,/计划或TBD不当作已完成结果/);
});
test('验证范围缺口坏载荷不会插入HTML或假称完成',()=>{
 const out=render({state:'ok',validation_scope_lookup:{state:'unavailable',missing_cues:['<img>','__proto__','completion_status']}});
 assert.doesNotMatch(out.html,/<img>|__proto__|已补充/);
 assert.match(out.html,/未补到验证范围原文/);
 assert.match(out.html,/完成\/占位状态/);
});


function requestFixture() {
 const texts=['😀输入如何处理？','限制是什么？','请说明 <img onerror=bad()> 条件。'];
 const request_text=texts.join(' ');let cursor=0;
 const request_parts=texts.map((text,i)=>{const span=[cursor,cursor+Array.from(text).length];cursor=span[1]+1;return{id:i+1,text,span,kind:i===2?'trailing_request':'question'}});
 return{state:'partial',questions:3,searched:2,candidate_questions:[1,2],request_parts_version:1,request_text,request_parts,request_parts_omitted:0,answer_coverage_verified:false};
}
test('末尾明确请求与未关联候选原字显示，不作为回答遗漏或已答认证',()=>{
 const x=requestFixture(),out=render({state:'ok',question_coverage:x});
 assert.match(out.all,/本轮检索所用请求（3项）/);assert.match(out.all,/请说明 &lt;img onerror=bad\(\)&gt; 条件/);
 assert.match(out.all,/未记录逐项候选关联，需核对原文；不代表论文没有/);assert.match(out.all,/可能含追问上下文/);
 assert.match(out.all,/不是回答覆盖率或正确性结论/);assert.doesNotMatch(out.all,/<img|已回答|理解正确|核查通过/);
});
test('请求跨度、原字、版本或顺序漂移显示未知，不展示错误尾项',()=>{
 for(const change of [x=>x.request_parts[2].text='伪造尾项',x=>x.request_parts[2].span[0]++,x=>x.request_parts_version=2,x=>x.request_parts.reverse(),x=>x.request_text='替换的请求',x=>x.answer_coverage_verified=true,x=>x.request_parts_omitted=1]){
  const x=requestFixture();change(x);const out=render({state:'ok',question_coverage:x});
  assert.match(out.all,/拆分记录.*状态未知/);assert.doesNotMatch(out.all,/本轮检索所用请求|伪造尾项/);
 }
});
test('语义腿不可用仍显示保存请求并保留现有原文，不声称论文没有',()=>{
 const x=requestFixture();x.searched=0;x.candidate_questions=[];x.stop='semantic_unavailable';
 const out=render({state:'ok',question_coverage:x});assert.match(out.all,/0\/3/);assert.match(out.all,/保留现有原文/);assert.match(out.all,/请说明/);
});
test('前16项记录之外的请求有明确未展开数，不冒称全部展示',()=>{
 const x=requestFixture();x.questions=5;x.request_parts_omitted=2;
 const out=render({state:'ok',question_coverage:x});assert.match(out.all,/另有2项未在此展开/);assert.doesNotMatch(out.all,/全部核查|已覆盖/);
});
test('旧检索说明不因缺少新请求记录而被重新计算或报错',()=>{
 const out=render({state:'ok',question_coverage:{state:'complete',questions:2,searched:2}});
 assert.doesNotMatch(out.all,/请求拆分记录|本轮检索所用请求/);assert.match(out.all,/2 个子问题/);
});


test('当前请求与历史主题分列且列表不冒称历史就是本轮事项',()=>{
 const c=requestFixture(),focus={version:1,state:'current',request_text:c.request_text,context_used:true,meaning_verified:false};
 const out=render({state:'ok',request_focus:focus,question_coverage:c});assert.match(out.all,/当前请求优先/);assert.match(out.all,/列表按当前请求拆分/);assert.doesNotMatch(out.all,/检索输入可能含追问上下文/);
});
test('当前请求无法绑定或不可用时保留未知，不显示优先成功',()=>{
 for(const focus of [{version:1,state:'unavailable',request_text:null,meaning_verified:false},{version:2,state:'current',request_text:'x',context_used:true,meaning_verified:false},{version:1,state:'current',request_text:'替换的当前请求',context_used:true,meaning_verified:false}]){
  const out=render({state:'ok',request_focus:focus,question_coverage:requestFixture()});assert.match(out.all,/当前请求选段状态未知/);assert.doesNotMatch(out.all,/当前请求优先/);
 }
});

// ── D27：向量腿剔了几个不可读的候选，界面必须说得出（2026-10-22）─────────
//
// ⚠⚠ **为什么这条要有**：`app/backend/chat.py` 早就有 `semantic_status`
// 里的 `dropped_unreadable`（剔了几条标题碎片/空块），但
// ① 后端只送了 `state` + `candidate_chunks` ⇒ 字段**在路上丢了**
// ② 就算送到，前端也没渲染 ⇒ **界面一个字都看不到**
// ⇒ ⇒ 「向量腿 ok」只说了**一半** ⇒ 用户以为拿到的全是筛过的正文。
// ⚠ 这是本仓第 6 次「**载荷算对了但从没被投递**」。

test('剔了几个不可读的候选要说得出', () => {
  const out = render({ state: 'ok', semantic: { state: 'used', candidate_chunks: 7, dropped_unreadable: 3 } });
  assert.match(out.all, /剔掉了 3 个不可读的候选/);
  assert.match(out.all, /小节标题碎片|空块/);
});

test('剔空后放行了要说清给的是短块', () => {
  const out = render({ state: 'ok', semantic: { state: 'used', candidate_chunks: 4, dropped_unreadable: 4, gate_relaxed: true } });
  assert.match(out.all, /全是不可读的短块/);
  assert.match(out.all, /已放行/);
  assert.doesNotMatch(out.all, /检索失败|没有命中/,
    '放行是**成功返回**，不许说成失败');
});

test('没剔过的时候不许显示剔了多少', () => {
  const out = render({ state: 'ok', semantic: { state: 'used', candidate_chunks: 7, dropped_unreadable: 0, gate_relaxed: false } });
  assert.doesNotMatch(out.all, /剔掉了/);
  assert.doesNotMatch(out.all, /已放行/);
});

test('没有semantic字段时不许凭空造一条', () => {
  const out = render({ state: 'ok' });
  assert.doesNotMatch(out.all, /剔掉了|已放行/);
});
