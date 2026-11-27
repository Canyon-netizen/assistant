// 执行真实渲染函数，未知或不完整报告不能显示已定位；实时和历史必须消费同一字段。
import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import { readFileSync } from 'node:fs';
const source = readFileSync(new URL('../js/chat.js', import.meta.url), 'utf8');
const start = source.indexOf('  function renderCitationAudit(');
const end = source.indexOf('  // Edit 工具调用', start);
assert.ok(start > 0 && end > start);
function element() { return { children: [], style: {}, textContent: '', listeners: {}, addEventListener(name, callback) { this.listeners[name]=callback; }, appendChild(child) { this.children.push(child); }, querySelector() { return null; } }; }
function render(audit, sources = [{}], reply = '') {
  const context = vm.createContext({ document: { createElement: element } });
  vm.runInContext(source.slice(start, end), context);
  const host = element(); context.renderCitationAudit(host, audit, sources, reply);
  return host.children[0];
}
const report = changes => ({ version: 1, status: 'resolved', checked: 1, resolved: 1, unresolved: 0, coverage: 'full',
  entries: [{ marker: '[1]', state: 'resolved', reason: '可定位', source: { title: '原文标题' } }], ...changes });

test('可定位只报告本轮片段；范围说明明确没核查论断', () => {
  const node = render(report());
  assert.match(node.children[0].textContent, /1 处可定位到本轮片段/);
  assert.match(node.children[1].textContent, /未核查论文真实性、论断支持或数值/);
  assert.doesNotMatch(node.children[0].textContent, /核查通过|真实|置信度/);
});
test('缺来源展开警告与逐项原因，用户提供文字只能作为文本', () => {
  const node = render(report({ status: 'unresolved', resolved: 0, unresolved: 1,
    entries: [{ marker: '[49]', reason: '<img onerror=bad()> 本轮没有对应来源' }] }));
  assert.equal(node.open, true); assert.match(node.children[0].textContent, /1 处缺少可定位来源/);
  assert.match(node.children[2].children[0].textContent, /<img onerror/);
  assert.equal(node.children[2].children[0].innerHTML, undefined);
});
for (const [data, expected] of [[null, /历史回复尚未核对/], [report({ checked: 0, resolved: 0, status: 'not_checked' }), /未写/],
  [report({ coverage: 'partial', status: 'partial' }), /仅核对了部分/], [report({ checked: null, resolved: null, unresolved: null, status: 'unavailable' }), /未知/],
  [report({ checked: 9 }), /未知/], [report({ status: 'mystery' }), /无法判读/]]) {
  test('不完整状态保持证据边界 ' + expected, () => assert.match(render(data).children[0].textContent, expected));
}
test('没有报告和来源的老寒暄不追加空面板', () => assert.equal(render(null, []), undefined));
test('没有来源与角标的新寒暄也不追加空核对报告', () => assert.equal(render(report({ status: 'not_checked', checked: 0, resolved: 0 }), []), undefined));
test('老回复有角标但无来源，显示未核对而非静默消失', () => {
  const context = vm.createContext({ document: { createElement: element } }); vm.runInContext(source.slice(start, end), context);
  const host = element(); host.querySelector = selector => selector === 'a.citation' ? {} : null;
  context.renderCitationAudit(host, null, []);
  assert.match(host.children[0].children[0].textContent, /尚未核对/);
});
test('历史与实时均消费本条助手消息的核对报告', () => {
  assert.match(source, /m\.thinking, m\.citation_audit\)/);
  assert.match(source, /finalMessage\.citation_audit/);
  assert.match(source, /renderCitationAudit\(currentAiMsg, streamCitationAudit, streamSources, fullText\)/);
});


test('编号可定位而引句不属于该来源时展开，保存原字与另一来源不会变成支持认证', () => {
  const node=render(report({quote_attribution:{version:1,status:'needs_review',coverage:'bounded',entries:[{state:'needs_review',quote:'<img onerror=bad()>原句',checks:[{n:2,reason:'该编号未找到同字'}],matches:[{n:1,origin:'snippet',raw_excerpt:'保存原句'}]}],pdf_page_reference_missing:true,pdf_pages:[{n:1,page:18}]}}));
  assert.equal(node.open,true);assert.match(node.children[0].textContent,/1 段引句需要核对/);
  const all=JSON.stringify(node);assert.match(all,/保存原句/);assert.match(all,/PDF 第 18 页/);assert.match(all,/<img onerror/);
  assert.doesNotMatch(node.children[0].textContent,/核查通过|科学正确/);
});
test('旧编号报告明确未做引句核对',()=>assert.match(JSON.stringify(render(report())),/尚未进行引句出处核对/));
test('引句检查异常保持未知',()=>assert.match(JSON.stringify(render(report({quote_attribution:{version:1,status:'unavailable',entries:[]}}))),/状态未知/));


function quantityFixture() {
  const q = {version:1,state:'used',source_n:7,page:13,table:9,row_labels:['Variant Encoder-Z','Control Encoder-Z'],
    difference_requested:true,relative_requested:true,statistics_declaration:{raw:'The values represent means and standard deviations',caption_span:[0,49]},
    entries:[{column_id:1,headers:['Dataset-A','R@2 ↑'],left:{raw:'19.10±.25'},right:{raw:'17.20±.40'},
      raw_difference:'1.9',relative_to_right_percent:'11.05',unit_state:'not_explicit_in_selected_headers_or_cells'}]};
  q.statistics_declaration.caption_span[1]=q.statistics_declaration.raw.length;
  const sources=[{n:7,paper_id:'p',pdf_tables:[{page:13,table:9,state:'coordinate_consistent',caption:q.statistics_declaration.raw,
    columns:[{id:1,headers:q.entries[0].headers.map(text=>({text}))}],
    rows:q.row_labels.map((text,i)=>({label:{text},cells:[{column:1,text:i?q.entries[0].right.raw:q.entries[0].left.raw}]}))}]}];
  return {q,sources};
}

test('表格计算显示原始±、精确差和相对变化，未知标度显式展开',()=>{
  const {q,sources}=quantityFixture();const node=render(report({table_quantities:q}),sources);const text=JSON.stringify(node);
  assert.equal(node.open,true);assert.match(node.children[0].textContent,/原值标度待核实/);
  for(const pattern of [/19.10±.25/,/17.20±.40/,/11.05%/,/PDF 第 13 页/,/只有假设原值为 0–100/,/相对变化的百分号不证明原表单位/])assert.match(text,pattern);
  assert.doesNotMatch(node.children[0].textContent,/核查通过|科学正确/);
});

test('零基线与未请求相对变化分别显示，不把null当0%',()=>{
  const {q,sources}=quantityFixture();q.entries[0].relative_to_right_percent=null;
  assert.match(JSON.stringify(render(report({table_quantities:q}),sources)),/基准为零，未定义/);
  q.relative_requested=false;assert.match(JSON.stringify(render(report({table_quantities:q}),sources)),/本题未请求/);
});

test('来源缺失、单元格变更或错误标题跨度不能显示可用计算',()=>{
  for(const mutate of [({sources})=>sources[0].n=99,({sources})=>sources[0].pdf_tables[0].rows[0].cells[0].text='99.9',
    ({q})=>q.statistics_declaration.caption_span=[0,4],({q})=>q.entries[0].raw_difference=null]) {
    const f=quantityFixture();mutate(f);const node=render(report({table_quantities:f.q}),f.sources);
    assert.match(JSON.stringify(node),/报告无法判读，状态未知/);assert.doesNotMatch(JSON.stringify(node),/11.05%/);
  }
});

test('原始行标签只作文字，不把论文或保存载荷的HTML执行',()=>{
  const {q,sources}=quantityFixture();const label='<img onerror=bad()> Variant';q.row_labels[0]=label;sources[0].pdf_tables[0].rows[0].label.text=label;
  const node=render(report({table_quantities:q}),sources);assert.match(JSON.stringify(node),/<img onerror=bad/);
  function walk(n){assert.equal(n.innerHTML,undefined);for(const c of n.children||[])walk(c);}walk(node);
});

test('旧历史无计算报告明确未记录，结构题不追加数值计算',()=>{
  const {sources}=quantityFixture();assert.match(JSON.stringify(render(report(),sources)),/没有保存表格计算依据/);
  assert.doesNotMatch(JSON.stringify(render(report({table_quantities:{version:1,state:'not_applicable',entries:[]}}),sources)),/没有保存表格计算依据|表格计算依据：/);
});

test('计算字段异常保持未知，显式百分号仅按标记说明',()=>{
  const {q,sources}=quantityFixture();const broken=render(report({table_quantities:{version:1,state:'unknown'}}),sources);
  assert.match(JSON.stringify(broken),/状态未知/);
  q.entries[0].unit_state='explicit_percent_marker';assert.match(JSON.stringify(render(report({table_quantities:q}),sources)),/按该标记计算/);
});


test('标题含非BMP数学字形时仍按后端字符偏移绑定统计声明',()=>{
  const {q,sources}=quantityFixture();const raw=q.statistics_declaration.raw;
  sources[0].pdf_tables[0].caption='𝛼 '+raw;q.statistics_declaration.caption_span=[2,2+Array.from(raw).length];
  const text=JSON.stringify(render(report({table_quantities:q}),sources));
  assert.match(text,/11.05%/);assert.doesNotMatch(text,/报告无法判读/);
});


function fieldFixture() {
  const {sources} = quantityFixture(); sources.push({n:8,paper_id:'p',snippet:'adjacent numbers'});
  const reply='𝛼 [8] PDF坐标候选。'; const claim=reply.slice(0,-1);
  const start=Array.from(reply.slice(0,reply.indexOf('PDF'))).length;
  const f={version:1,status:'needs_review',coverage:'bounded',attention:1,reply_chars:Array.from(reply).length,
    source_fields:[{n:7,state:'recorded',identity:{key:'paper_id',value:'p'},tables:[{page:13,table:9,caption:sources[0].pdf_tables[0].caption}]},
      {n:8,state:'not_recorded',identity:{key:'paper_id',value:'p'},tables:[]}],
    entries:[{field:'pdf_coordinates',state:'needs_review',span:[0,Array.from(claim).length],claim,
      field_span:[start,start+Array.from('PDF坐标候选').length],cited_numbers:[8],requested_page:null,requested_table:null,
      checks:[{n:8,state:'not_recorded',reason:'该编号本轮没有保存PDF字段；不证明原论文中不存在'}]}]};
  return {f,sources,reply};
}

test('非引句坐标归属具体指出原句和编号，原回复按码点绑定',()=>{
  const {f,sources,reply}=fieldFixture();const node=render(report({field_attribution:f}),sources,reply);
  assert.equal(node.open,true);assert.match(node.children[0].textContent,/1 处 PDF 字段归属需核对/);
  assert.match(JSON.stringify(node),/𝛼 \[8\] PDF坐标候选/);assert.match(JSON.stringify(node),/不证明原论文中不存在/);
  assert.doesNotMatch(node.children[0].textContent,/核查通过|科学正确/);
});

test('原回复、页号、身份或候选结构漂移只显示字段未知',()=>{
  for(const mutate of [x=>x.reply+='changed',x=>x.sources[0].pdf_tables[0].page=14,x=>x.sources[1].paper_id='other',
    x=>x.sources[0].pdf_tables[0].rows=[],x=>x.sources[0].pdf_tables[0].columns[0].id=16,
    x=>x.sources.push(structuredClone(x.sources[1]))]){
    const x=fieldFixture();mutate(x);const node=render(report({field_attribution:x.f}),x.sources,x.reply);
    assert.match(JSON.stringify(node),/本条原回复\/保存来源不一致/);assert.doesNotMatch(node.children[0].textContent,/字段归属需核对/);
  }
});

test('非法字段报告不崩溃或显示认证',()=>{
  for(const mutate of [x=>x.f.entries={},x=>x.f.source_fields[0].tables=[null],x=>x.f.attention=99,
    x=>x.f.entries[0].span=[0,4],x=>x.f.source_fields[0].tables=[]]){
    const x=fieldFixture();mutate(x);const node=render(report({field_attribution:x.f}),x.sources,x.reply);
    assert.match(JSON.stringify(node),/状态未知/);assert.doesNotMatch(node.children[0].textContent,/字段归属需核对/);
  }
});

test('字段存在只显示实际保存页表，不把来源存在当论断支持',()=>{
  const x=fieldFixture();x.reply=x.reply.replace('[8]','[7]');x.f.entries[0].claim=x.f.entries[0].claim.replace('[8]','[7]');
  x.f.entries[0].checks=[{n:7,state:'recorded',reason:'该编号有对应保存字段，仅证明字段存在'}];x.f.entries[0].state='recorded_fields_only';x.f.attention=0;x.f.status='recorded_fields_only';
  const text=JSON.stringify(render(report({field_attribution:x.f}),x.sources,x.reply));
  assert.match(text,/实际保存位置/);assert.match(text,/PDF 第 13 页，表 9/);assert.match(text,/字段存在不证明语义支持/);
  assert.doesNotMatch(text,/字段归属需核对/);
});

test('字段原句中的HTML只作为文本，旧历史明确未检查',()=>{
  const x=fieldFixture();const prefix='<img onerror=bad()> ';x.reply=prefix+x.reply;x.f.reply_chars=Array.from(x.reply).length;
  x.f.entries[0].claim=prefix+x.f.entries[0].claim;x.f.entries[0].span[1]+=prefix.length;x.f.entries[0].field_span=x.f.entries[0].field_span.map(v=>v+prefix.length);
  const node=render(report({field_attribution:x.f}),x.sources,x.reply);
  assert.match(JSON.stringify(node),/<img onerror/);
  function walk(n){assert.equal(n.innerHTML,undefined);for(const c of n.children||[])walk(c);}walk(node);
  assert.match(JSON.stringify(render(report(),x.sources,x.reply)),/尚未进行非引句 PDF 字段归属核对/);
});


function methodReport(reply, length=600) {
 const chars=Array.from(reply),start=Array.from(reply.slice(0,reply.indexOf('不可采样'))).length;
 return {version:1,status:'needs_review',coverage:'bounded',attention:1,entries:[{topic:'sampling',span:[start,start+4],claim:'不可采样',cited_numbers:[1],source_checks:[{n:1,state:'not_located',candidates:[]}]}],length:{count_unit:'unicode_codepoints_in_saved_reply',saved_characters:chars.length,requested_max:length,generation_completeness_verified:false,state:chars.length>length?'over_limit':'within_saved_limit'}};
}
test('方法可行性断言与保存字数消费实际原答，字面缺口不当作科学判错',()=>{
 const reply='q*不可采样[1]。';const node=render(report({method_review:methodReport(reply)}),[{}],reply);
 assert.equal(node.open,true);const all=JSON.stringify(node);assert.match(all,/1 处可行性断言需核对/);assert.match(all,/不可采样/);assert.match(all,/不代表论文没有或论断已判错/);assert.match(all,/字数不证明答复完整/);
});
test('错误方法报告与字数不伪造核对',()=>{
 for(const value of [null,{}, {...methodReport('q*不可采样[1]。'),entries:'bad'}, {...methodReport('q*不可采样[1]。'),entries:[{claim:'<img>'}]}]){
  const node=render(report({method_review:value}),[{}],'原答');assert.doesNotMatch(node.children[0].textContent,/可行性断言需核对|核查通过/);
 }
});
test('超出保存字符上限独立提示，不硬截原答',()=>{
 const reply='q*不可采样[1]。'+'x'.repeat(601);const node=render(report({method_review:methodReport(reply)}),[{}],reply);
 assert.match(node.children[0].textContent,/超出所要求篇幅/);assert.equal(node.open,true);
});


test('方法字面候选按非BMP码点绑定来源，漂移降为未知',()=>{
 const reply='😀 q*不可采样[1]。',raw='😀 q cannot be sampled.';
 const m=methodReport(reply);m.entries[0].source_checks=[{n:1,state:'literal_candidate',candidates:[{source_span:[4,21],raw:'cannot be sampled'}]}];
 const sources=[{n:1,paper_id:'p',snippet:raw}];
 const ok=JSON.stringify(render(report({method_review:m}),sources,reply));assert.match(ok,/找到同类字面候选/);
 sources[0].snippet='other';const bad=JSON.stringify(render(report({method_review:m}),sources,reply));assert.match(bad,/无法绑定，状态未知/);assert.doesNotMatch(bad,/找到同类字面候选/);
});

function qualifierFixture(phrase='梯度为零') {
 const reply=`😀GRPO无价值函数；${phrase} [4]。`,raw='😀If R1 = R2, no task gradient.';
 const chars=Array.from(reply),a=Array.from(reply.slice(0,reply.indexOf(phrase))).length;
 const quote=raw.slice(2),sources=[{n:4,paper_id:'p',chunk_id:9,snippet:raw}];
 const q={version:1,status:'needs_review',coverage:'bounded',attention:1,reply_chars:chars.length,meaning_verified:false,entries:[{
  kind:'task_gradient',span:[a,a+Array.from(phrase).length],claim:phrase,context_span:[0,chars.length],context:reply,cited_numbers:[4],meaning_verified:false,
  source_checks:[{n:4,state:'literal_candidate',source_identity:{paper_id:'p',chunk_id:9},candidates:[{source_span:[1,Array.from(raw).length],raw:quote}]}]
 }]};return {reply,sources,q};
}
test('限定回看绑定非BMP原答原文并展示可点击保存出处，不能把差异当科学错误',()=>{
 const x=qualifierFixture(),node=render(report({qualifier_review:x.q}),x.sources,x.reply);
 assert.equal(node.open,true);assert.match(node.children[0].textContent,/1 处限定词需核对/);
 const text=JSON.stringify(node);assert.match(text,/If R1 = R2/);assert.match(text,/不证明语义错误/);assert.match(text,/#ref-4/);
 assert.doesNotMatch(node.children[0].textContent,/核查通过|科学错误/);
});
test('限定报告正文来源或身份漂移不能继续显示原文已绑定',()=>{
 for (const change of [x=>x.q.reply_chars++,x=>x.q.attention=2,x=>x.q.entries[0].span=[0,4],
  x=>x.q.entries[0].cited_numbers=[5],x=>x.q.entries[0].context='wrong',
  x=>x.sources[0].snippet='wrong',x=>x.sources[0].paper_id='different',x=>x.sources[0].chunk_id=10,
  x=>x.sources.push(structuredClone(x.sources[0])),x=>x.q.meaning_verified=true]) {
  const x=qualifierFixture();change(x);const node=render(report({qualifier_review:x.q}),x.sources,x.reply);
  assert.match(JSON.stringify(node),/无法绑定，状态未知/);assert.doesNotMatch(node.children[0].textContent,/限定词需核对/);
 }
});
test('限定候选HTML只能作为原字文本，未触发和受限不伪装语义通过',()=>{
 const x=qualifierFixture();const html='<img onerror=bad()> no task gradient.';
 x.sources[0].snippet=html;x.q.entries[0].source_checks[0].candidates=[{source_span:[0,Array.from(html).length],raw:html}];
 const node=render(report({qualifier_review:x.q}),x.sources,x.reply);
 function walk(n){assert.equal(n.innerHTML,undefined);for(const c of n.children||[])walk(c);}walk(node);
 assert.match(JSON.stringify(node),/<img onerror/);
 x.q.entries=[];x.q.attention=0;x.q.status='not_checked';x.q.coverage='partial';
 const empty=render(report({qualifier_review:x.q}),x.sources,x.reply);assert.match(JSON.stringify(empty),/其它条件和语义未核对/);assert.match(JSON.stringify(empty),/受处理预算限制/);
});

test('限定警告的真实按钮只在点击时调用本消息入口，并保留渲染时的位置',async()=>{
 const x=qualifierFixture(),calls=[],context=vm.createContext({document:{createElement:element}});
 vm.runInContext(source.slice(start,end),context);const host=element();host._reviewQualifierSpan=async span=>calls.push(Array.from(span));
 context.renderCitationAudit(host,report({qualifier_review:x.q}),x.sources,x.reply);assert.equal(calls.length,0);
 const b=host.children[0].children.find(n=>n.textContent==='单独核查这句');assert.ok(b);
 const expected=Array.from(x.q.entries[0].span);x.q.entries[0].span=[0,1];await b.listeners.click();
 assert.deepEqual(calls,[expected]);assert.equal(b.disabled,false);
});

test('保留原文限定草稿按钮只在点击时调用本条原位置',async()=>{
 const x=qualifierFixture(),calls=[],context=vm.createContext({document:{createElement:element}});vm.runInContext(source.slice(start,end),context);
 const host=element();host._reviseQualifierSpan=async span=>calls.push(Array.from(span));context.renderCitationAudit(host,report({qualifier_review:x.q}),x.sources,x.reply);
 assert.equal(calls.length,0);const b=host.children[0].children.find(n=>n.textContent==='保留原文限定草稿');assert.ok(b);await b.listeners.click();assert.deepEqual(calls,[Array.from(x.q.entries[0].span)]);
});


test('结果状态卡保留TBD原句与未引用定位，来源漂移未知，不作科学判断',()=>{
 const reply='😀方法 [1]。',quote='Tables use TBD cells until artifacts are inserted; these are not numerical claims.';
 const sources=[{n:1,paper_id:'fixture',chunk_id:1,snippet:'Method.'},{n:5,paper_id:'fixture',chunk_id:5,study_role:'validation_scope',snippet:quote}];
 const evidence={version:1,status:'candidates',coverage:'bounded',reply_chars:Array.from(reply).length,meaning_verified:false,uncited_sources:[5],entries:[{kind:'pending_wording',n:5,raw:quote,source_span:[0,quote.length],source_identity:{paper_id:'fixture',chunk_id:5,study_role:'validation_scope'},source_cited:false,citation_spans:[],meaning_verified:false}]};
 const audit=report({entries:[{n:1,marker:'[1]',span:[4,7],state:'resolved'}],reading_status_evidence:evidence});
 const node=render(audit,sources,reply);assert.equal(node.open,true);assert.match(node.children[0].textContent,/1 个状态来源/);
 const text=n=>n.textContent+' '+n.children.map(text).join(' ');assert.match(text(node),/not numerical claims/);assert.match(text(node),/不证明内容已遗漏/);assert.doesNotMatch(text(node),/实验已完成|已核查通过/);
 const changed=structuredClone(sources);changed[1].chunk_id=99;const bad=render(audit,changed,reply);assert.match(text(bad),/状态未知/);assert.doesNotMatch(text(bad),/not numerical claims/);
});


test('无独立价值函数的限定回看保留完整原字，按钮使用完整选区而不丢修饰词',async()=>{
 const reply='😀GRPO无独立价值函数 [4]。',raw='Without a learned value function, GRPO cannot assign earlier credit.';
 const chars=Array.from(reply),claim='无独立价值函数',a=chars.join('').indexOf(claim)-1;
 const sources=[{n:4,paper_id:'p',chunk_id:9,snippet:raw}];
 const q={version:1,status:'needs_review',coverage:'bounded',attention:1,reply_chars:chars.length,meaning_verified:false,entries:[{
  kind:'learned_value',span:[a,a+Array.from(claim).length],claim,context_span:[0,chars.length],context:reply,cited_numbers:[4],meaning_verified:false,
  source_checks:[{n:4,state:'literal_candidate',source_identity:{paper_id:'p',chunk_id:9},candidates:[{source_span:[0,Array.from(raw).length],raw}]}]
 }]};
 const calls=[],context=vm.createContext({document:{createElement:element}});vm.runInContext(source.slice(start,end),context);
 const host=element();host._reviseQualifierSpan=async span=>calls.push(Array.from(span));context.renderCitationAudit(host,report({qualifier_review:q}),sources,reply);
 const node=host.children[0];assert.equal(node.open,true);assert.match(JSON.stringify(node),/回复原字：无独立价值函数/);assert.match(JSON.stringify(node),/Without a learned value function/);
 assert.doesNotMatch(node.children[0].textContent,/核查通过|科学错误/);assert.equal(calls.length,0);
 const button=node.children.find(n=>n.textContent==='保留原文限定草稿');assert.ok(button);await button.listeners.click();assert.deepEqual(calls,[[a,a+Array.from(claim).length]]);
});

function relationFixture(){
 const reply='😀方法 [1]。',raw='The critic and rollout policy stay ﬁxed within each actor update; updated controls are used to construct next target weights.';
 const sources=[{n:1,paper_id:'p',chunk_id:9,method_roles:['procedure'],section:'Method',snippet:raw}];
 const r={version:1,status:'candidates',coverage:'bounded',wanted:['fixed_scope','next_use'],reply_chars:Array.from(reply).length,meaning_verified:false,entries:[{kinds:['fixed_scope','next_use'],n:1,raw,source_span:[0,Array.from(raw).length],source_identity:{paper_id:'p',chunk_id:9},citation_spans:[[4,7]],source_cited:true,meaning_verified:false}]};
 return{reply,sources,r};
}
test('方法关系原文保留固定阶段和后续主体、合并标签，实际点击打开对应保存来源',()=>{
 const x=relationFixture(),calls=[],context=vm.createContext({document:{createElement:element},showSourceDetail:(...args)=>calls.push(args)});vm.runInContext(source.slice(start,end),context);
 const host=element();context.renderCitationAudit(host,report(),x.sources,x.reply); // 无新报告保持旧路径。
 const h=element();context.renderCitationAudit(h,report({entries:[{n:1,state:'resolved',span:[4,7]}],method_relation_evidence:x.r}),x.sources,x.reply);
 const text=JSON.stringify(h);assert.match(text,/单次更新固定范围 \/ 更新后量的用途/);assert.match(text,/updated controls/);assert.match(text,/未核实回答完整性或科学支持/);assert.equal(calls.length,0);
 const link=h.children[0].children.find(n=>n.textContent==='查看方法原文 [1]');assert.ok(link);link.listeners.click({preventDefault(){}});assert.equal(calls.length,1);assert.equal(calls[0][0],x.sources[0]);
});
test('方法关系报告原字、角色、引用或标签漂移不显示已绑定候选',()=>{
 for(const change of [x=>x.r.reply_chars++,x=>x.sources[0].chunk_id=10,x=>x.sources[0].method_roles=[],x=>x.sources[0].snippet='changed',x=>x.r.entries[0].source_cited=false,x=>x.r.entries[0].kinds=['target_definition'],x=>x.r.wanted=['target_definition'],x=>x.r.meaning_verified=true]){
  const x=relationFixture();change(x);const node=render(report({entries:[{n:1,state:'resolved',span:[4,7]}],method_relation_evidence:x.r}),x.sources,x.reply);assert.match(JSON.stringify(node),/方法关系报告.*状态未知/);assert.doesNotMatch(JSON.stringify(node),/查看方法原文/);
 }
});
test('方法关系候选含HTML仅以原字显示，缺独立角标不被当内容遗漏',()=>{
 const x=relationFixture();x.sources[0].snippet='<img onerror=bad()> '+x.sources[0].snippet;x.r.entries[0].raw=x.sources[0].snippet;x.r.entries[0].source_span=[0,Array.from(x.sources[0].snippet).length];x.r.entries[0].source_cited=false;x.r.entries[0].citation_spans=[];
 const node=render(report({entries:[],method_relation_evidence:x.r}),x.sources,x.reply);assert.match(JSON.stringify(node),/<img onerror/);assert.match(JSON.stringify(node),/不证明内容遗漏/);
 function walk(n){assert.equal(n.innerHTML,undefined);for(const c of n.children||[])walk(c)}walk(node);
});


test('否定式梯度原字完整显示并将实际码点位置交给单句核查',async()=>{
 for(const phrase of ['无梯度','没有任何梯度信号']) {
  const x=qualifierFixture(phrase),calls=[],context=vm.createContext({document:{createElement:element}});
  vm.runInContext(source.slice(start,end),context);const host=element();
  host._reviewQualifierSpan=async span=>calls.push(Array.from(span));
  context.renderCitationAudit(host,report({qualifier_review:x.q}),x.sources,x.reply);
  const node=host.children[0];assert.equal(node.open,true);
  assert.match(node.children[0].textContent,/1 处限定词需核对/);
  assert.ok(JSON.stringify(node).includes('回复原字：'+phrase));assert.match(JSON.stringify(node),/不证明语义错误/);
  const b=node.children.find(n=>n.textContent==='单独核查这句');assert.ok(b);assert.equal(calls.length,0);
  await b.listeners.click();assert.deepEqual(calls,[x.q.entries[0].span]);
 }
});


function groupedReadingFixture(group='[1,6]') {
 const x=relationFixture();x.reply='😀方法 '+group+'。';x.r.version=2;x.r.reply_chars=Array.from(x.reply).length;
 const chars=Array.from(x.reply),pair=[4,4+Array.from(group).length];x.r.entries[0].citation_spans=[pair];
 const raw='Both external sources remain locked until model selection is complete.';
 x.sources.push({n:6,paper_id:'p',chunk_id:60,study_role:'external_validation_scope',snippet:raw});
 x.state={version:2,status:'candidates',coverage:'bounded',reply_chars:chars.length,meaning_verified:false,uncited_sources:[],entries:[{kind:'locked_wording',n:6,raw,source_span:[0,raw.length],source_identity:{paper_id:'p',chunk_id:60,study_role:'external_validation_scope'},source_cited:true,citation_spans:[pair],meaning_verified:false}]};
 x.audit={version:2,status:'resolved',coverage:'full',checked:2,resolved:2,unresolved:0,
  entries:x.sources.map(src=>({n:src.n,marker:group,span:pair,state:'resolved',source:{paper_id:src.paper_id,chunk_id:src.chunk_id}})),
  method_relation_evidence:x.r,reading_status_evidence:x.state};
 return x;
}
for(const group of ['[1,6]','[1，6]','[1、6]','[1 6]','[ 1, 6 ]','[1,1,6]'])test('v2编号组跨摘要和两张原文卡一致，点击打开实际来源 '+group,()=>{
 const x=groupedReadingFixture(group),calls=[],ctx=vm.createContext({document:{createElement:element},showSourceDetail:(...args)=>calls.push(args)});
 vm.runInContext(source.slice(start,end),ctx);const host=element();ctx.renderCitationAudit(host,x.audit,x.sources,x.reply);
 const node=host.children[0],all=JSON.stringify(node);
 assert.match(node.children[0].textContent,/2 个编号可定位/);assert.match(all,/回答含该来源数字引用组编号/);
 assert.doesNotMatch(all,/方法关系报告.*状态未知|结果状态报告.*状态未知|未检测到该来源|核查通过/);assert.equal(calls.length,0);
 for(const [label,n] of [['查看方法原文 [1]',1],['查看保存原文 [6]',6]]){
  const link=node.children.find(e=>e.textContent===label);assert.ok(link);link.listeners.click({preventDefault(){}});assert.equal(calls.at(-1)[0],x.sources.find(s=>s.n===n));
 }
});
test('v2实际编号组含不存在来源时保留未知，不把全部定位当正确',()=>{
 const x=groupedReadingFixture();x.audit.entries[1].state='unresolved';x.audit.entries[1].reason='本轮没有对应来源';x.audit.status='unresolved';x.audit.resolved=1;x.audit.unresolved=1;
 const node=render(x.audit,x.sources,x.reply);assert.equal(node.open,true);assert.match(node.children[0].textContent,/1 个编号缺少可定位来源/);assert.match(JSON.stringify(node),/\[1,6\] → \[6\] 本轮没有对应来源/);assert.match(JSON.stringify(node),/状态未知/);
});
test('v2组原字、码点、编号或来源身份漂移时不展示绑定原文入口',()=>{
 for(const change of [x=>x.audit.entries[0].marker='[6]',x=>x.audit.entries[0].span=[5,10],x=>x.audit.entries[0].source.chunk_id=10,x=>x.r.entries[0].citation_spans=[[0,5]],x=>x.r.version=3]){
  const x=groupedReadingFixture();change(x);const node=render(x.audit,x.sources,x.reply);
  assert.match(JSON.stringify(node),/方法关系报告.*状态未知/);assert.ok(!node.children.find(e=>e.textContent==='查看方法原文 [1]'));
 }
});
for(const group of ['[1-6]','[0,1,6]','[1,6,2,3,4,5,7,8,9]'])test('v2伪造resolved的无效编号组仍不绑定 '+group,()=>{
 const x=groupedReadingFixture(group),node=render(x.audit,x.sources,x.reply);
 assert.match(JSON.stringify(node),/方法关系报告.*状态未知/);assert.match(JSON.stringify(node),/结果状态报告.*状态未知/);
 assert.ok(!node.children.find(e=>e.textContent==='查看方法原文 [1]'));
});
