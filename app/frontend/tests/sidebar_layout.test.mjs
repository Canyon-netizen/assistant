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
  ['files','文件索引','本地已索引全文与向量'],
  ['ideas','构思','下一步可以做什么'],
  ['workflows','研究执行','把想法做成实验和论文'],
  ['reports','汇报','组会讲什么、这周做了什么'],
  ['tasks','代办与面板','谁在替我干活、什么在等我决定'],
];
const button=id=>html.match(new RegExp('<button\\b[^>]*id="'+id+'"[^>]*>[\\s\\S]*?</button>'))?.[0];
function harness() {
  const all=[...parsed.panels.map(p=>MiniDom.mkEl({id:p.id,cls:p.cls,attrs:{'data-view-panel':p.name}})),
    ...parsed.buttons.map(b=>MiniDom.mkEl({id:b.id,cls:b.cls,dataset:{activity:b.activity},attrs:{onclick:b.onclick,'data-activity':b.activity}}))];
  for(const id of ['shell-page-title','shell-nav-toggle','shell-papers-title','shell-proactive-title','composer','papers-list','files-list','input','proactive-list','reading-workbench','ideation-workbench'])all.push(MiniDom.mkEl({id}));
  const {document,byId}=MiniDom.makeDocument(all),listeners={},ready=[];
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
test('今天和产品入口的顺序、双行文案和对齐一致；既有 ID 保留',()=>{
  const side=html.slice(html.indexOf('<aside id="activity"'),html.indexOf('</aside>'));
  assert.match(side,/<div class="shell-nav-label">产品<\/div>/);
  const ids=[...side.matchAll(/<button[^>]*id="(act-[^"]+)"/g)].map(m=>m[1]);
  assert.deepEqual(ids,['act-home','act-projects','act-discovery','act-reading','act-papers','act-files','act-ideas','act-workflows','act-reports','act-tasks','act-skills']);
  for(const [name,title,question] of products){const markup=button('act-'+name);assert.ok(markup);assert.ok(markup.includes('title="'+title+'"'));assert.ok(markup.includes('<small>'+question+'</small>'));}
  assert.match(button('act-home'),/<span>今天<\/span>/);
  for(const [name] of products) assert.match(button('act-'+name),/class="activity-btn shell-product"/);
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
test('进入文件索引时把列表节点交给 FilesIndex，脚本缺失时显示提示',()=>{
  const h=harness();
  h.click('act-files');
  assert.match(h.byId['files-list'].innerHTML,/文件索引面板未能加载/);
  const calls=[];
  h.win.FilesIndex={refresh:container=>calls.push(container)};
  h.click('act-files');
  assert.deepEqual(calls,[h.byId['files-list']]);
  assert.match(html,/<link rel="stylesheet" href="\/static\/css\/ideation-workbench\.css">\s*<link rel="stylesheet" href="\/static\/css\/files-index\.css">/);
  assert.match(html,/<script src="\/static\/js\/files-index\.js" defer><\/script>\s*<script src="\/static\/js\/research-shell\.js" defer><\/script>/);
});
for(const [entry,panel,title,tab] of [
  ['home','home','今天'],['projects','projects','课题与关注方向'],['discovery','proactive','每日发现','papers'],
  ['reading','reading','阅读'],['papers','papers','论文库与笔记'],['files','files','文件索引'],['ideas','ideas','构思'],
  ['workflows','workflows','研究执行'],['reports','proactive','汇报','daily'],['tasks','proactive','代办与面板','tasks'],
  ['chat','chat','科研对话'],['history','history','对话历史'],['skills','skills','技能工具'],
])test('点击 '+entry+' 落到现有 '+panel+'，标题和高亮一致',()=>{
  const h=harness();h.click('act-'+entry);
  assert.deepEqual(h.visible(),[panel]);assert.equal(h.byId['shell-page-title'].textContent,title);
  assert.equal(h.document.body.dataset.activeView,entry);
  assert.deepEqual(parsed.buttons.filter(b=>h.byId[b.id].getAttribute('aria-current')==='page').map(b=>b.activity),[entry]);
  assert.deepEqual(parsed.buttons.filter(b=>MiniDom.hasClass(h.byId[b.id],'active')).map(b=>b.activity),[entry]);
  if(tab)assert.equal(h.win.ProactiveClient.activeTab,tab);
});
test('阅读和构思已升级为独立工作台且不再含建设中占位；移动菜单仍能展开收起',()=>{
  assert.doesNotMatch(html,/这一块还在建设中/);
  assert.ok(parsed.panels.some(p=>p.name==='reading' && p.id==='view-reading'));
  assert.ok(parsed.panels.some(p=>p.name==='ideas' && p.id==='view-ideas'));
  const h=harness();
  h.ready.at(-1)();const toggle=h.byId['shell-nav-toggle'];
  toggle._evts.click[0]();assert.ok(MiniDom.hasClass(h.document.body,'shell-nav-open'));assert.equal(toggle.getAttribute('aria-expanded'),'true');
  toggle._evts.click[0]();assert.equal(MiniDom.hasClass(h.document.body,'shell-nav-open'),false);assert.equal(toggle.getAttribute('aria-expanded'),'false');
  toggle._evts.click[0]();h.click('act-tasks');assert.equal(MiniDom.hasClass(h.document.body,'shell-nav-open'),false);
});
