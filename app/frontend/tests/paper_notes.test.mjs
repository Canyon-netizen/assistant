import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import {readFileSync} from 'node:fs';
import {Element,walk} from './helpers/workflow-dom.mjs';

import { ensureUtilInContext } from './helpers/load-util.mjs';
const source=readFileSync(new URL('../js/paper-notes.js',import.meta.url),'utf8');
function harness(window={}) {
  vm.runInContext(source, ensureUtilInContext({window}));return window.PaperNotes;
}
const dom=html=>{const root=new Element();root.innerHTML=html;return root;};
const provenance={note:'input_chars=9000; input_used=6000; chunks=1; merged=0; truncated=0; source=jina',version:'quick@v2'};

test('inputNote 逐项读取记录，不从旧提示词或来源猜输入范围',()=>{
  const notes=harness();
  const cases=[
    [provenance.note,'读了正文前 6000 字，共 9000 字；全文来自 jina 转换'],
    ['input_chars=9000; input_used=9000; truncated=0','读了全文，共 9000 字'],
    ['input_chars=9000; input_used=9000; truncated=1','读了正文前 9000 字，共 9000 字（输出被截断）'],
    ['input_chars=9000; input_used=9000','读了正文前 9000 字，共 9000 字'],
    ['input_chars=9000; chunks=3; merged=1; truncated=0; source=pymupdf','全文 9000 字，分 3 段解读后合并；全文来自 PDF 抽取'],
    ['input_chars=9000; chunks=3; merged=1; truncated=1; source=chunks','全文 9000 字，分 3 段解读后合并（输出被截断）；全文来自库内已切块的正文'],
    ['prompt=deep-dive@old; source=pymupdf','输入范围未记录；全文来自 PDF 抽取'],
    ['source=custom-converter','输入范围未记录；custom-converter'],
    ['input_chars=oops; input_used=6000','输入范围未记录'],
    ['chunks=3; merged=1','输入范围未记录'],
    ['input_chars=9000','输入范围未记录'],
    ['','输入范围未记录'],
    ['malformed; source = jina ; prompt = x=y','输入范围未记录；全文来自 jina 转换'],
    ['input_chars=0; input_used=0; truncated=0','读了全文，共 0 字']
  ];
  for(const [note,expected] of cases)assert.equal(notes.inputNote({note}),expected,note);
  assert.equal(notes.inputNote(null),'输入范围未记录');assert.equal(notes.inputNote({}),'输入范围未记录');
});

test('versionLabel 是笔记提示词版本，缺失不从论文 ID 或 note.prompt 推断',()=>{
  const notes=harness();assert.equal(notes.versionLabel(provenance),'提示词版本 quick@v2');
  for(const p of [null,{}, {version:''},{paper_id:'2608.18682v3',note:'prompt=deep@v2'}])assert.equal(notes.versionLabel(p),'版本未记录');
});

test('速览字段顺序、证据标签及版本说明；标签不进入数据',()=>{
  const notes=harness(),content={tldr:'一句话',motivation:'动机原文',method:'方法原文',result:'结果原文',conclusion:'结论原文',context:'语境判断',contributions:['贡献一','贡献二'],follow_up_questions:['追问一']};
  const root=dom(notes.quickHtml(content,provenance,{olderVersions:2}));
  assert.match(root.querySelector('.pn-meta').textContent,/读了正文前 6000 字，共 9000 字.*提示词版本 quick@v2.*还有 2 个更早的版本/);
  const fields=walk(root).filter(n=>n.dataset.pnField);
  assert.deepEqual(fields.map(n=>n.dataset.pnField),Object.keys(content));
  const expected=['一句话总结','动机【作者】','方法【作者】','结果【作者】','结论【作者】','主题语境【判断】','贡献【作者】','追问【建议】'];
  assert.deepEqual(fields.map(n=>n.querySelector('h3').textContent),expected);
  assert.equal(root.querySelector('.pn-author').textContent,'【作者】');assert.equal(root.querySelector('.pn-judgment').textContent,'【判断】');
  assert.equal(root.querySelector('.pn-suggestion').textContent,'【建议】');assert.equal(content.motivation,'动机原文');
});

test('缺字段整块省略，不渲染不存在的限制或研究启发',()=>{
  const notes=harness(),html=notes.quickHtml({tldr:'有记录',motivation:'',method:null,result:4,context:[],contributions:[],follow_up_questions:['',null]},null);
  const root=dom(html);assert.deepEqual(walk(root).filter(n=>n.dataset.pnField).map(n=>n.dataset.pnField),['tldr']);
  assert.doesNotMatch(html,/主要限制|研究启发|无<|还有/);
  assert.match(root.textContent,/输入范围未记录.*版本未记录/);
  for(const value of [null,undefined,[],42,'{"tldr":"未解析"}'])assert.match(notes.quickHtml(value),/这条笔记无法显示/);
});

test('速览的字段、数组、输入说明和提示词版本全部转义',()=>{
  const notes=harness(),payload='<script>"&\' attack</script>';
  const html=notes.quickHtml({tldr:payload,method:payload,contributions:[payload],follow_up_questions:[payload]},
    {version:payload,note:'source='+payload});
  assert.doesNotMatch(html,/<script>/);assert.match(html,/&lt;script&gt;&quot;&amp;&#39;/);
  assert.equal(walk(dom(html)).some(n=>n.tag==='script'),false);assert.ok(dom(html).textContent.includes(payload));
});

test('精读八章按序号而非位置加证据标签，未知标题无标签，目录锚点有效',()=>{
  const notes=harness();
  const titles=['一、研究背景','2. 方法','第三章 结果','4．实验','五、Related Work 与本文定位','第6章 优点与局限性','七、复现要点','8. 适用场景与延伸思考','未编号附录','9. 其他'];
  const html=notes.deepHtml(titles.map(t=>'## '+t+'\n\n正文').join('\n\n'),provenance,{olderVersions:1}),root=dom(html);
  const chapters=Array.from(root.querySelectorAll('.pn-chapter'));
  const expected=['作者','作者','作者','作者','判断','判断','作者','建议','',''];
  assert.equal(chapters.length,titles.length);
  chapters.forEach((n,i)=>assert.equal(n.querySelector('.pn-evidence')?.textContent||'',expected[i]?'【'+expected[i]+'】':''));
  const links=walk(root.querySelector('.pn-toc')).filter(n=>n.tag==='a');
  assert.deepEqual(links.map(n=>n.textContent),titles);
  links.forEach((n,i)=>assert.equal(n.href,'#'+chapters[i].querySelector('h2').id));
  assert.match(root.querySelector('.pn-meta').textContent,/还有 1 个更早的版本/);
  const second=dom(notes.deepHtml('## 一、另一个笔记\n正文'));
  assert.notEqual(second.querySelector('h2').id,chapters[0].querySelector('h2').id);
  // 一章单独出现时仍依其编号判断，不能按数组下标贴标签。
  assert.match(dom(notes.deepHtml('## 六、局限性\n正文')).querySelector('.pn-evidence').textContent,/判断/);
});

test('精读最小 Markdown 安全降级：段落、标题、列表、粗体和代码，原 HTML 仅显示为文本',()=>{
  const notes=harness(),payload='<script>"&\' attack</script>';
  const html=notes.deepHtml('前言\n\n## 一、'+payload+'\n\n### 子标题\n\n**加粗** 和 `'+payload+'`\n\n- 第一条\n- 第二条\n\n1. 有序一\n2. 有序二\n\n'+payload,null);
  const root=dom(html);assert.doesNotMatch(html,/<script>/);assert.match(html,/&lt;script&gt;/);
  assert.equal(root.querySelector('h3').textContent,'子标题');assert.equal(root.querySelector('strong').textContent,'加粗');
  assert.equal(root.querySelector('code').textContent,payload);
  assert.equal(root.querySelector('ul').children.length,2);
  const lists=walk(root).filter(n=>n.tag==='ol');assert.ok(lists.some(n=>n.textContent.includes('有序一')&&n.children.length===2));
  assert.equal(walk(root).some(n=>n.tag==='script'),false);
  for(const value of [null,undefined,{},[],42])assert.match(notes.deepHtml(value),/这条笔记无法显示/);
});

test('复用产品 window.Chat.md / window.md，正文只传入一次并关闭聊天引用角标',()=>{
  for(const alias of ['Chat','md']){
    const calls=[],renderer=(text,opts)=>{calls.push({text,opts});return '<p>产品渲染结果</p>';};
    const notes=harness(alias==='Chat'?{Chat:{md:renderer}}:{md:renderer});
    const html=notes.deepHtml('前言\n## 一、标题\n**正文** [1]',null);
    assert.match(html,/产品渲染结果/);assert.equal(calls.length,2);
    assert.equal(calls[0].text,'前言');assert.equal(calls[1].text,'**正文** [1]');
    calls.forEach(c=>assert.equal(c.opts.citations,false));
  }
});

test('代码围栏内的 ## 不拆章，精读没有章标题时仍保留正文',()=>{
  const notes=harness();
  const root=dom(notes.deepHtml('## 一、正文\n```text\n## 这只是代码\n```\n## 八、建议\n内容'));
  assert.equal(root.querySelectorAll('.pn-chapter').length,2);
  const plain=dom(notes.deepHtml('没有章节的旧笔记'));
  assert.equal(plain.querySelector('.pn-toc'),null);assert.match(plain.textContent,/没有章节的旧笔记/);
});

test('load 逐段转义保留 /，原样返回 unavailable 和成功响应',async()=>{
  const notes=harness(),paths=[];
  for(const id of ['cs/0501001v1','arxiv:cs/0501001v1','pmlr:volume/paper name?#%']){
    const data={status:'ok',notes:[{content:'original'}]};
    const result=await notes.load(id,async path=>{paths.push(path);return {ok:true,json:async()=>data};});
    assert.equal(result,data);
  }
  assert.deepEqual(paths,['/api/paper-notes/cs/0501001v1','/api/paper-notes/arxiv%3Acs/0501001v1','/api/paper-notes/pmlr%3Avolume/paper%20name%3F%23%25']);
  const data={status:'unavailable',notes:[],reason:'库不可用'};
  assert.equal(await notes.load('paper',async()=>({ok:true,json:async()=>data})),data);
  await assert.rejects(notes.load('paper',async()=>({ok:false,status:503,json:async()=>({detail:'暂不可读'})})),/暂不可读/);
  await assert.rejects(notes.load('paper',async()=>{throw Error('网络中断');}),/网络中断/);
  const defaults=harness({fetch:async path=>({ok:true,json:async()=>({status:'ok',notes:[],path})})});
  assert.equal((await defaults.load('cs/0501001v1')).path,'/api/paper-notes/cs/0501001v1');
});
