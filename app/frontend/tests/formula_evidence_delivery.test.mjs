import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {loadPapersExports} from './_load_papers.mjs';
const P=loadPapersExports();
const formula='\\begi n {aligned}x=y\\end{aligned}';
function payload(text,over={}) {
  const start=text.indexOf(formula);
  return {title:'Formula fixture',text,sections:[],chars:text.length,...over,
    formula_evidence:{state:'needs_review',explicit_regions_seen:1,offset_basis:'displayed_text',offset_unit:'utf16',
      display_ranges:[[start,start+formula.length]],ranges_complete:true}};
}
for (const sections of [[],['Methods']]) {
  test('全文实际显示不切开数学环境，继续展开保留原文；路径 '+sections.length,()=>{
    const text='🧪 😀 intro '+formula+' suffix text.';
    const p=payload(text,{sections});
    const small=P.renderFulltextHtml(p,{chunk:20,md:s=>s});
    assert.doesNotMatch(small,/x=y/);
    assert.match(small,/当前显示窗口放不下完整公式/);
    assert.match(small,/原字符未修复/);
    assert.match(small,new RegExp('还剩 '+(text.length-text.indexOf(formula))));
    const whole=P.renderFulltextHtml(p,{chunk:1000,md:s=>s});
    assert.match(whole,/x=y/);
    assert.doesNotMatch(whole,/当前显示窗口放不下完整公式/);
  });
}
test('markdown 小节的精确偏移保留公式边界',()=>{
  const text='# Methods\n🧪 intro '+formula+' suffix';
  const p=payload(text);
  const small=P.renderFulltextHtml(p,{chunk:18,md:s=>s});
  assert.doesNotMatch(small,/x=y/);
  assert.match(small,/当前显示窗口放不下完整公式/);
});
test('残缺元数据在来源卡和历史形态中可见，未检查不宣称残缺',()=>{
  const s={n:1,paper_id:'fixture',title:'<script>bad</script>',snippet:formula,
    formula_evidence:{state:'needs_review',issues:['<img src=x>']}};
  const card=P.renderSourcesHtml([JSON.parse(JSON.stringify(s))]);
  assert.match(card,/公式需核对/);
  assert.doesNotMatch(card,/<script>|<img src=x>/);
  s.formula_evidence.state='not_verified';
  assert.doesNotMatch(P.renderSourcesHtml([s]),/公式需核对/);
});
test('不合法坐标不伪造公式边界；没有数学标记不制造残缺提示',()=>{
  const p=payload('hello literal text');
  p.formula_evidence.display_ranges=[[-10,12],[0,'99'],[0,999]];
  p.formula_evidence.state='not_assessed';
  const html=P.renderFulltextHtml(p,{chunk:7,md:s=>s});
  assert.match(html,/hello/);
  assert.doesNotMatch(html,/当前显示窗口放不下完整公式|原字符未修复/);
});
// 引用弹窗执行产品函数；仅声明其真实全局依赖。
const raw=readFileSync(new URL('../js/chat.js',import.meta.url),'utf8');
const start=raw.indexOf('function scoreMeta(');let cursor=raw.indexOf('{',start),depth=0,end=cursor;
for (;cursor<raw.length;cursor++) { if(raw[cursor]==='{')depth++;else if(raw[cursor]==='}'&&!--depth){end=cursor+1;break;} }
assert.ok(start>=0&&end>start);
const scoreMeta=new Function('fmtScore','return ('+raw.slice(start,end)+')')(String);
test('引用弹窗保留损伤提示，不能显示为理解置信度',()=>{
  const src={formula_evidence:{state:'needs_review'},parameter_keys:['N'],parameter_conditions:[]};
  const note=scoreMeta(src);
  assert.match(note,/公式.*需核对/);
  assert.match(note,/参数 N/);
  assert.doesNotMatch(note,/已验证|理解概率|100%/);
});


test('公式查找来源卡与弹窗标出候选而非已核实原式',()=>{
  const src={n:1,paper_id:'fixture',title:'fixture',formula_candidates:[{question:1,matched_terms:['<img>'],hint_kinds:['unmarked_expression_hint']}],
    formula_evidence:{state:'needs_review'}};
  const card=P.renderSourcesHtml([src]);
  assert.match(card,/公式候选/);assert.match(card,/公式需核对/);assert.doesNotMatch(card,/<img>/);
  const note=scoreMeta(src);
  assert.match(note,/未核实完整原式/);assert.match(note,/未标记的表达式线索/);
  assert.match(note,/需核对原文/);
});
