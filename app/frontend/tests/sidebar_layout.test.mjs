// 读真 HTML 并执行真导航代码；MiniDom 只承担 DOM 和 classList。
import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import {readFileSync} from 'node:fs';
import './helpers/mini-dom.mjs';
const html=readFileSync(new URL('../index.html',import.meta.url),'utf8');
const parsed=MiniDom.parseHtml(html);
// 产品问题是验收文案，不从样张运行代码动态推导。
const products=[
  ['projects','课题与关注方向','我在做什么、关心什么'],
  ['discovery','每日发现','今天有哪些新论文值得看'],
  ['reading','阅读','这篇讲了什么、靠不靠谱'],
  ['papers','论文库与笔记','我读过、存了什么'],
  ['ideas','构思','下一步可以做什么'],
  ['workflows','研究执行','把想法做成实验和论文'],
  ['reports','汇报','组会讲什么、这周做了什么'],
  ['tasks','代办与面板','谁在替我干活、什么在等我决定'],
];
const button=id=>html.match(new RegExp('<button\\b[^>]*id="'+id+'"[^>]*>[\\s\\S]*?</button>'))?.[0];
function harness() {
  const all=[...parsed.panels.map(p=>MiniDom.mkEl({id:p.id,cls:p.cls,attrs:{'data-view-panel':p.name}})),
    ...parsed.buttons.map(b=>MiniDom.mkEl({id:b.id,cls:b.cls,dataset:{activity:b.activity},attrs:{onclick:b.onclick,'data-activity':b.activity}}))];
  for(const id of ['shell-page-title','shell-nav-toggle','shell-reading-note','shell-ideas-note','shell-papers-title','shell-proactive-title','composer','papers-list','input','proactive-list'])all.push(MiniDom.mkEl({id,cls:id.endsWith('-note')?'hidden':''}));
  const {document,byId}=MiniDom.makeDocument(all),listeners={},ready=[];
  const readingNote=html.match(/<p id="shell-reading-note"[^>]*>([^<]*)<\/p>/);
  byId['shell-reading-note'].textContent=readingNote?.[1]||'';
  byId['papers-panel'].appendChild(byId['shell-reading-note']);
  document.addEventListener=(type,fn)=>{if(type==='DOMContentLoaded')ready.push(fn);};
  const win={document,console,AbortController,
    fetch:()=>new Promise(()=>{}),setTimeout:()=>0,clearTimeout(){},setInterval:()=>0,clearInterval(){},
    requestAnimationFrame:()=>0,cancelAnimationFrame(){},navigator:{userAgent:'node',language:'zh-CN'},
    localStorage:{getItem:()=>null,setItem(){},removeItem(){}},location:{href:'http://localhost/',search:''},
    addEventListener:(key,fn)=>(listeners[key]||=[]).push(fn),
    dispatchEvent:event=>{for(const fn of listeners[event.type]||[])fn(event);},
    CustomEvent:class {constructor(type,options){this.type=type;this.detail=options.detail;}},
    matchMedia:()=>({matches:false,addEventListener(){}})};
  win.window=win;const ctx=vm.createContext(win);
  for(const name of ['chat','papers','proactive-client','designer-client','research-shell'])vm.runInContext(readFileSync(new URL('../js/'+name+'.js',import.meta.url),'utf8'),ctx);
  return {win,document,byId,ready,click(id){const code=parsed.buttons.find(b=>b.id===id)?.onclick;assert.ok(code,id);vm.runInContext(code,ctx);},
    visible(){return parsed.panels.filter(p=>!MiniDom.hasClass(byId[p.id],'hidden')).map(p=>p.name);}};
}
test('今天加八块的顺序、问题文案逐字一致；旧 ID 除指定删除项外保留',()=>{
  const side=html.slice(html.indexOf('<aside id="activity"'),html.indexOf('</aside>'));
  assert.match(side,/<div class="shell-nav-label">产品<\/div>/);
  const ids=[...side.matchAll(/<button[^>]*id="(act-[^"]+)"/g)].map(m=>m[1]);
  assert.deepEqual(ids,['act-home','act-projects','act-discovery','act-reading','act-papers','act-files','act-ideas','act-workflows','act-reports','act-tasks','act-skills']);
  for(const [name,title,question] of products){const markup=button('act-'+name);assert.ok(markup);assert.ok(markup.includes('title="'+title+'"'));assert.ok(markup.includes('<small>'+question+'</small>'));}
  assert.match(button('act-home'),/<span>今天<\/span>/);
  assert.match(button('act-files'),/shell-nav-child/);
  for(const name of ['home','projects','papers','files','workflows','chat','history','skills'])assert.equal(parsed.buttons.filter(b=>b.id==='act-'+name).length,1,name);
  assert.equal(button('act-proactive'),undefined);assert.ok(parsed.panels.some(p=>p.name==='proactive'));
});
test('科研对话和历史在顶栏新对话旁，底部工具顺序保持',()=>{
  const top=html.slice(html.indexOf('<header id="tabbar"'),html.indexOf('</header>'));
  for(const id of ['act-chat','act-history','btn-new'])assert.ok(top.includes('id="'+id+'"'));
  assert.match(button('act-chat'),/setActivity\('chat'\)/);assert.match(button('act-history'),/setActivity\('history'\)/);
  const tools=html.slice(html.indexOf('<span class="activity-spacer"'),html.indexOf('</aside>'));
  const order=['btn-monitor-side','act-skills','btn-theme','btn-settings','activity-profile'].map(id=>tools.indexOf('id="'+id+'"'));
  assert.ok(order.every((index,i)=>index>=0&&(i===0||index>order[i-1])));
});
for(const [entry,panel,title,tab] of [
  ['home','home','今天'],['projects','projects','课题与关注方向'],['discovery','proactive','每日发现','papers'],
  ['reading','papers','阅读'],['papers','papers','论文库与笔记'],['files','files','文件索引'],['ideas','chat','构思'],
  ['workflows','workflows','研究执行'],['reports','proactive','汇报','daily'],['tasks','proactive','代办与面板','tasks'],
  ['chat','chat','科研对话'],['history','history','对话历史'],['skills','skills','技能工具'],
])test('点击 '+entry+' 落到现有 '+panel+'，标题和高亮一致',()=>{
  const h=harness();h.click('act-'+entry);
  assert.deepEqual(h.visible(),[panel]);assert.equal(h.byId['shell-page-title'].textContent,title);
  assert.equal(h.document.body.dataset.activeView,entry);
  assert.deepEqual(parsed.buttons.filter(b=>h.byId[b.id].getAttribute('aria-current')==='page').map(b=>b.activity),[entry]);
  assert.deepEqual(parsed.buttons.filter(b=>MiniDom.hasClass(h.byId[b.id],'active')).map(b=>b.activity),[entry]);
  if(tab)assert.equal(h.win.ProactiveClient.activeTab,tab);
  if(entry==='ideas'){assert.equal(h.win.Designer.active,true);assert.equal(MiniDom.hasClass(h.byId['shell-ideas-note'],'hidden'),false);}
  if(entry==='reading'){
    assert.equal(h.byId['shell-papers-title'].textContent,'阅读');assert.equal(MiniDom.hasClass(h.byId['shell-reading-note'],'hidden'),false);
    assert.match(h.byId['shell-reading-note'].textContent,/阅读：打开任意一篇论文，就是速览和精读/);
  }
});
test('阅读和构思有建设中说明，切走后说明收起；移动菜单仍能展开收起',()=>{
  assert.match(html,/阅读：打开任意一篇论文，就是速览和精读/);
  assert.match(html,/这一块还在建设中，现在先看方案生成/);
  const h=harness();h.click('act-reading');h.click('act-chat');
  assert.ok(MiniDom.hasClass(h.byId['shell-reading-note'],'hidden'));
  h.click('act-ideas');h.click('act-papers');assert.ok(MiniDom.hasClass(h.byId['shell-ideas-note'],'hidden'));
  h.ready.at(-1)();const toggle=h.byId['shell-nav-toggle'];
  toggle._evts.click[0]();assert.ok(MiniDom.hasClass(h.document.body,'shell-nav-open'));assert.equal(toggle.getAttribute('aria-expanded'),'true');
  toggle._evts.click[0]();assert.equal(MiniDom.hasClass(h.document.body,'shell-nav-open'),false);assert.equal(toggle.getAttribute('aria-expanded'),'false');
  toggle._evts.click[0]();h.click('act-tasks');assert.equal(MiniDom.hasClass(h.document.body,'shell-nav-open'),false);
});
