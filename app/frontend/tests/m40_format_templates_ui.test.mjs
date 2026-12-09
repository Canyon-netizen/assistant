import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import {readFileSync} from 'node:fs';
import {Element} from './helpers/workflow-dom.mjs';
import { ensureUtilInContext } from './helpers/load-util.mjs';
const read = p => readFileSync(new URL(p,import.meta.url),'utf8');
const xss = '<img src=x onerror="alert(1)">';
function setup() {
  class Dialog extends Element { showModal(){this.open=true;} close(){this.open=false;this.emit('close');} }
  const document = new Element('document');
  document.head=document.appendChild(new Element('head')); document.body=document.appendChild(new Element('body'));
  document.createElement=t=>t==='dialog'?new Dialog(t):new Element(t);
  document.getElementById=id=>document.querySelector('#'+id);
  let focused=false;
  const trigger={focus(){focused=true;}};
  const templates=['daily_briefing','research_report','meeting_pack','paper_export','github_issue'].map(id=>({id,name:id+ xss,description:xss,preset_id:'standard',customized:false,title_template:xss,empty_placeholder:'暂无记录',style_instructions:'',footer_note:'',sections:[{key:'required',title:xss,hint:xss,enabled:true,required:true},{key:'progress',title:'进展',enabled:true,required:false}],presets:[{id:'standard',label:xss},{id:'compact',label:'精简'}]}));
  const requests=[]; let failure=0, deferred;
  const window={};
  vm.runInContext(read('../js/format-templates.js'), ensureUtilInContext({window,document,async fetch(url,options={}){
    const body=options.body?JSON.parse(options.body):null; requests.push({url,method:options.method,body});
    if(deferred) await deferred;
    if(failure) return {ok:false,json:async()=>({detail:xss})};
    const id=url.split('/')[3], template=structuredClone(templates.find(t=>t.id===id)||templates[0]);
    if(body?.sections) Object.assign(template,body);
    return {ok:true,json:async()=>({status:'ok',templates,template,preview:xss,markdown:xss})};
  }}));
  const q=id=>document.querySelector('#ra-fmt-'+id);
  const buttons=()=>document.querySelectorAll('button');
  const click=(key,value)=>buttons().find(b=>b.dataset[key]===value).emit('click');
  const field=name=>document.querySelectorAll('input,textarea').find(n=>n.name===name);
  return {window,document,trigger,requests,q,click,field,focused:()=>focused,fail:n=>{failure=n;},defer:p=>{deferred=p;}};
}
test('加载、左右分栏、折叠高级项、排版与源码预览防 XSS、章节编辑、保存、预设与恢复默认',async()=>{
  const h=setup(); const api=h.window.FormatTemplates;
  await api.open({templateId:'daily_briefing',trigger:h.trigger});
  assert.equal(api.getState().templates.length,5); assert.equal(api.getState().activeId,'daily_briefing');
  assert.equal(h.document.querySelector('img'),null);
  assert.ok(h.document.querySelector('.ra-fmt-workspace'));
  assert.ok(h.document.querySelector('.ra-fmt-preview-pane'));
  assert.equal(Boolean(h.q('advanced').open),false);
  assert.equal(h.q('preview-rendered').hidden,false); assert.equal(h.q('preview').hidden,true);
  assert.equal(h.q('preview').textContent,xss);
  await h.click('fmtPreviewMode','source');
  assert.equal(h.q('preview-rendered').hidden,true); assert.equal(h.q('preview').hidden,false);
  await h.click('fmtPreviewMode','rendered');
  assert.equal(h.q('preview-rendered').hidden,false); assert.equal(h.q('preview').hidden,true);
  const required=h.q('sections').children[0];
  assert.equal(required.querySelector('input').disabled,true); assert.equal(required.querySelector('input').checked,true);
  assert.equal(required.querySelectorAll('button').some(b=>b.dataset.fmtAction==='remove-section'),false);
  h.field('title_template').value='新标题'; h.field('style_instructions').value=xss; h.field('footer_note').value='附注';
  required.querySelectorAll('input')[1].value='必选标题';
  await h.q('sections').children[1].querySelectorAll('button')[0].emit('click');
  assert.equal(api.getState().draft.sections[0].key,'progress');
  await h.q('sections').children[0].querySelectorAll('button')[1].emit('click');
  h.field('custom_title').value=xss; await h.click('fmtAction','add-section');
  assert.equal(api.getState().draft.sections[2].key,'custom_1');
  await h.click('fmtAction','preview');
  assert.equal(h.requests.at(-1).method,'POST'); assert.match(h.requests.at(-1).url,/\/preview$/); assert.equal(h.q('preview').textContent,xss);
  assert.equal(h.document.querySelector('img'),null);
  await h.q('form').emit('submit');
  assert.equal(h.requests.at(-1).method,'PUT'); assert.equal(h.requests.at(-1).body.sections[0].title,'必选标题');
  assert.equal(h.requests.at(-1).body.style_instructions,xss); assert.equal(h.requests.at(-1).body.footer_note,'附注');
  await h.click('fmtAction','remove-section'); assert.equal(api.getState().draft.sections.length,2);
  await h.click('fmtPreset','compact'); assert.deepEqual(h.requests.at(-1).body,{preset_id:'compact'});
  await h.click('fmtAction','reset'); assert.match(h.requests.at(-1).url,/\/reset$/);
  await h.click('fmtTab','github_issue'); assert.equal(api.getState().activeId,'github_issue');
  const snapshot=api.getState(); snapshot.draft.sections=[]; assert.equal(api.getState().draft.sections.length,2);
  api.close(); assert.equal(h.focused(),true);
});
test('503 / 422 错误按纯文本显示，不宣称保存成功',async()=>{
  for(const status of [503,422]) {const h=setup(); await h.window.FormatTemplates.open(); h.fail(status); await h.q('form').emit('submit'); assert.equal(h.q('status').textContent,xss); assert.equal(h.document.querySelector('img'),null); assert.equal(h.window.FormatTemplates.getState().busy,false);}
});
test('关闭后的响应不污染新会话，并发操作防重入',async()=>{
  const h=setup(); await h.window.FormatTemplates.open(); let resolve; h.defer(new Promise(r=>{resolve=r;}));
  const pending=h.click('fmtAction','preview'); const count=h.requests.length; await h.click('fmtAction','preview'); assert.equal(h.requests.length,count);
  h.window.FormatTemplates.close(); h.defer(null); await h.window.FormatTemplates.open({templateId:'github_issue'}); resolve(); await pending;
  assert.equal(h.window.FormatTemplates.getState().activeId,'github_issue');
});
test('入口接线与 LF',()=>{
  const html=read('../index.html'), cmd=read('../js/command-palette.js'), shell=read('../js/research-shell.js');
  assert.match(html,/github-issue-reporter.js" defer><\/script>\s*<script src="\/static\/js\/format-templates.js" defer><\/script>/);
  assert.match(cmd,/'format-templates'.*FormatTemplates/); assert.match(shell,/data-home-action="todo-edit-template"/); assert.match(shell,/FormatTemplates.open\(\{templateId: 'daily_briefing', trigger: target\}\)/);
  for(const source of [html,cmd,shell,read('../js/format-templates.js')]) assert.equal(source.includes('\r'),false);
});
