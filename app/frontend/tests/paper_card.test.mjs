import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import {readFileSync} from 'node:fs';
import {Element,walk} from './helpers/workflow-dom.mjs';

import { ensureUtilInContext } from './helpers/load-util.mjs';
const source=readFileSync(new URL('../js/paper-card.js',import.meta.url),'utf8');
function render(paper,opts) {
  const window={};vm.runInContext(source, ensureUtilInContext({window}));
  const html=window.PaperCard.html(paper,opts),dom=new Element();dom.innerHTML=html;
  return {html,dom,text:dom.textContent};
}
const paper={id:'arxiv:2608.18682v3',title:'An English Title',url:'https://arxiv.org/abs/2608.18682v3',
  version:3,published:'2026-08-19T01:09:51Z',sub:'agent',analysis:{why:'长程规划证据',relevance:'高度相关'},
  reading_depth:'abstract_only',tier:'deep',score:987.654321,summary:'Original abstract'};

test('按标准显示元数据、依据、阅读深度、档位和折叠摘要，完全不泄漏分数',()=>{
  const {html,dom,text}=render(paper,{feedback:true});
  for(const value of ['An English Title','arXiv:2608.18682v3','第 3 版','首次公开 2026-08-19','方向：agent','依据：长程规划证据','只读了摘要','精读'])assert.ok(text.includes(value),value);
  assert.doesNotMatch(html,/987\.654321|score|为什么值得读/);
  assert.doesNotMatch(text,/高度相关/);
  const nodes=walk(dom),link=nodes.find(n=>n.tag==='a');
  assert.equal(link.href,paper.url);assert.equal(link.rel,'noopener noreferrer');assert.equal(link.target,'_blank');
  const details=nodes.find(n=>n.tag==='details');assert.equal(details.open,false);
  assert.equal(details.querySelector('summary').textContent,'摘要');assert.match(details.textContent,/Original abstract/);
  assert.equal(dom.querySelector('.pf-host').dataset.pfPaper,paper.id);
});

test('缺失和异常数据降级，不猜日期、阅读深度或依据',()=>{
  for(const value of [null,undefined,[],42,'paper',{}, {title:42}])assert.match(render(value).text,/这条记录缺少标题/);
  const {html,text,dom}=render({id:'pmlr:example',title:'Title'});
  assert.match(text,/pmlr:example/);assert.match(text,/日期未记录/);assert.match(text,/阅读深度未记录/);
  assert.doesNotMatch(html,/方向：|依据：|pc-tier/);assert.equal(dom.querySelector('.pf-host'),null);
});

test('新旧 arXiv 编号、档位回退与三种阅读深度',()=>{
  for(const [reading_depth,label] of [['abstract_only','只读了摘要'],['body','读了正文'],['verified','核对了正文、表格和附录']])
    assert.match(render({...paper,reading_depth}).text,new RegExp(label));
  assert.match(render({...paper,tier:'quick'}).text,/速览/);
  for(const relevance of ['高度相关','部分相关'])assert.ok(render({...paper,tier:null,analysis:{relevance}}).text.includes(relevance));
  assert.match(render({...paper,id:'cs/0501001v1'}).text,/arXiv:cs\/0501001v1/);
  assert.match(render({...paper,published:'invalid'}).text,/日期未记录/);
  assert.match(render({...paper,reading_depth:'constructor'}).text,/阅读深度未记录/);
  assert.match(render(paper,{compact:true}).html,/pc-compact/);
});

test('只放行 HTTP/HTTPS 协议，所有插值转义',()=>{
  for(const url of ['javascript:alert(1)','data:text/html,test','file:///etc/passwd','//evil.test','https:\\evil.test'])
    assert.equal(walk(render({...paper,url}).dom).some(n=>n.tag==='a'),false,url);
  for(const url of ['http://example.test/p','HTTPS://example.test/p'])assert.equal(walk(render({...paper,url}).dom).some(n=>n.tag==='a'),true);
  const payload='<script>"&\' attack</script>';
  const {html,dom}=render({...paper,title:payload,id:payload,sub:payload,version:payload,analysis:{why:payload},summary:payload,
    url:'https://example.test/?q=" onmouseover="attack'},{feedback:true});
  assert.doesNotMatch(html,/<script>|onmouseover=/);assert.match(html,/&lt;script&gt;&quot;&amp;&#39;/);
  assert.equal(walk(dom).some(n=>n.tag==='script'),false);assert.equal(dom.querySelector('.pf-host').dataset.pfPaper,payload);
});

test('摘要在 600 个字符截断，边界与非 BMP 字符保持完整',()=>{
  const short=render({...paper,summary:'字'.repeat(600)});assert.doesNotMatch(short.text,/已截断/);
  const long=render({...paper,summary:'🧪'.repeat(600)+'最后绝不能出现'});
  assert.match(long.text,/（已截断）/);assert.doesNotMatch(long.text,/最后绝不能出现/);
  assert.equal(Array.from(long.dom.querySelector('details').querySelector('p').textContent.replace('（已截断）','')).length,600);
});

test('index 按顺序在 project-papers 前加载三个 defer 脚本，只加载一份样式',()=>{
  const index=readFileSync(new URL('../index.html',import.meta.url),'utf8').replace(/\r\n/g,'\n');
  const tags=['paper-card','paper-feedback','paper-notes','project-papers'].map(name=>'<script src="/static/js/'+name+'.js" defer></script>');
  tags.forEach(tag=>assert.equal(index.split(tag).length-1,1));
  assert.ok(index.includes(tags.join('\n  ')));
  assert.equal(index.split('<link rel="stylesheet" href="/static/css/paper-ui.css">').length-1,1);
});
