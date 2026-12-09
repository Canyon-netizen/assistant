// 读真 HTML 并执行真导航代码；MiniDom 只承担 DOM 和 classList。
import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import {readFileSync} from 'node:fs';
import './helpers/mini-dom.mjs';
import { ensureUtilInContext } from './helpers/load-util.mjs';
const html=readFileSync(new URL('../index.html',import.meta.url),'utf8');
const parsed=MiniDom.parseHtml(html);
const button=id=>html.match(new RegExp('<button\\b[^>]*id="'+id+'"[^>]*>[\\s\\S]*?</button>'))?.[0];
function harness({narrow=false, legacyTitle=false}={}) {
  const all=[...parsed.panels.map(p=>MiniDom.mkEl({id:p.id,cls:p.cls,attrs:{'data-view-panel':p.name}})),
    ...parsed.buttons.map(b=>MiniDom.mkEl({id:b.id,cls:b.cls,dataset:{activity:b.activity},attrs:{onclick:b.onclick,'data-activity':b.activity}}))];
  all.push(MiniDom.mkEl({id:'act-projects',dataset:{activity:'projects'},attrs:{'data-activity':'projects'}}));
  if(legacyTitle)all.push(MiniDom.mkEl({id:'shell-page-title'}));
  for(const id of ['sidebar-collapse-btn','chat-history-expand-btn','chat-history-collapse-btn','history-list','shell-nav-toggle','shell-papers-title','shell-proactive-title','composer','papers-list','files-list','input','proactive-list','reading-workbench','ideation-workbench'])all.push(MiniDom.mkEl({id}));
  const {document,byId}=MiniDom.makeDocument(all),listeners={},ready=[];
  document.addEventListener=(type,fn)=>{if(type==='DOMContentLoaded')ready.push(fn);};
  const win={document,console,AbortController,
    fetch:()=>new Promise(()=>{}),setTimeout:()=>0,clearTimeout(){},setInterval:()=>0,clearInterval(){},
    requestAnimationFrame:()=>0,cancelAnimationFrame(){},navigator:{userAgent:'node',language:'zh-CN'},
    localStorage:{getItem:()=>null,setItem(){},removeItem(){}},location:{href:'http://localhost/',search:''},
    addEventListener:(key,fn)=>(listeners[key]||=[]).push(fn),
    dispatchEvent:event=>{for(const fn of listeners[event.type]||[])fn(event);},
    CustomEvent:class {constructor(type,options){this.type=type;this.detail=options.detail;}},
    matchMedia:query=>({matches:narrow && query==='(max-width: 768px)',addEventListener(){}})};
  win.window=win;const ctx=ensureUtilInContext(vm.createContext(win));
  for(const name of ['chat','papers','proactive-client','designer-client','research-shell'])vm.runInContext(readFileSync(new URL('../js/'+name+'.js',import.meta.url),'utf8'),ctx);
  const run=code=>vm.runInContext(code,ctx);
  return {win,document,byId,ready,run,
    click(id){const code=button(id)?.match(/onclick="([^"]+)"/)?.[1];assert.ok(code,id);return run(code);},
    visible(){return parsed.panels.filter(p=>!MiniDom.hasClass(byId[p.id],'hidden')).map(p=>p.name);},
    selected(){return [...parsed.buttons.map(b=>b.id),'act-projects'].filter(id=>byId[id].getAttribute('aria-current')==='page');}};
}

test('无顶栏壳层依次呈现品牌、全局导航、项目树和底部控制',()=>{
  const sidebar=html.match(/<aside id="activity"[^>]*>[\s\S]*?<\/aside>/)[0];
  assert.doesNotMatch(html, /<[^>]+\bid="tabbar"/);
  assert.match(html, /<main id="main">\s*<button[^>]+id="shell-nav-toggle"[^>]+aria-controls="activity"/);
  const landmarks=['class="shell-brand"','class="shell-new-chat-wrap"','id="sidebar-search-slot"','class="shell-nav-global"',
    'class="shell-nav-section-head"','id="sidebar-projects-tree"','id="sidebar-conversations-list"','class="shell-nav-bottom"','id="sidebar-utility-dock"','class="shell-account"'];
  const indexes=landmarks.map(marker=>sidebar.indexOf(marker));
  assert.ok(indexes.every((index,i)=>index>=0 && (!i || index>indexes[i-1])));
  assert.match(sidebar, /class="shell-brand-copy">Nexus<\/div>/);
  assert.match(button('sidebar-collapse-btn'), /title="折叠侧栏 \(⌘\\\)"[^>]*aria-controls="activity"/);
  assert.match(sidebar, /id="sidebar-projects-tree"[^>]*role="tree"/);
  assert.match(button('act-projects'), />我的项目<\/button>/);
  assert.match(button('sidebar-new-project-btn'), /ProjectContext\?\.openNewProject/);
  const global=sidebar.slice(indexes[3],indexes[4]);
  assert.deepEqual([...global.matchAll(/<button[^>]*id="([^"]+)"/g)].map(match=>match[1]),
    ['act-home','act-papers','act-explore','v2-nav-brainstorm','act-skills']);
  assert.match(global, /id="v2-nav-brainstorm"[^>]*onclick="window\.BrainstormStudio\?\.open\?\.\(\)"/);
  assert.match(html, /id="act-model-config"[^>]*onclick="openSettings\('llm'\)"/);
  assert.match(html.match(/<details id="workspace-more"[^>]*>[\s\S]*?<\/details>/)[0], /id="act-automations"/);
  assert.match(button('act-papers'), /title="论文库与知识库" onclick="Papers\.openPanel\(\)"/);
  const overview = html.match(/<aside id="workspace-overview"[^>]*>[\s\S]*?<\/aside>/)[0];
  for(const id of ['act-discovery','nav-studio-gpu','nav-studio-control','sidebar-runtime-slot']) assert.ok(overview.includes('id="'+id+'"'));
  assert.match(button('btn-new'), /onclick="createNewSession\(\)"/);
});

test('知识库双 Tab 往返保留侧栏高亮，并把列表节点交给 FilesIndex',()=>{
  const h=harness();
  h.click('act-papers');
  assert.deepEqual(h.visible(),['papers']);
  const documents=html.match(/<h3 id="shell-papers-title">[\s\S]*?<\/div>/)[0];
  const localIndex=html.match(/<h3>知识库 · 本地索引<\/h3>[\s\S]*?<\/div>/)[0];
  assert.match(documents,/aria-current="page" onclick="Papers\.openPanel\(\)">文档与笔记/);
  assert.match(localIndex,/aria-current="page" onclick="setActivity\('files'\)">本地索引/);
  const clickTab=(markup,label)=>h.run([...markup.matchAll(/onclick="([^"]+)">([^<]+)<\/button>/g)]
    .find(match=>match[2]===label)[1]);
  clickTab(documents,'本地索引');
  assert.deepEqual(h.visible(),['files']);
  assert.deepEqual(h.selected(),['act-papers']);
  assert.match(h.byId['files-list'].innerHTML,/文件索引面板未能加载/);
  const calls=[];
  h.win.FilesIndex={refresh:container=>calls.push(container)};
  clickTab(localIndex,'文档与笔记');
  assert.deepEqual(h.visible(),['papers']);
  clickTab(documents,'本地索引');
  assert.deepEqual(calls,[h.byId['files-list']]);
  assert.match(html,/<link rel="stylesheet" href="\/static\/css\/ideation-workbench\.css">\s*<link rel="stylesheet" href="\/static\/css\/files-index\.css">/);
  assert.match(html,/<script src="\/static\/js\/files-index\.js" defer><\/script>\s*<script src="\/static\/js\/research-shell\.js" defer><\/script>/);
});

for(const [entry,panel] of [
  ['home','home'],['discovery','proactive'],['papers','papers'],
  ['chat','chat'],['projects','projects'],['skills','skills'],
])test('点击 '+entry+' 显示对应视图并同步侧栏高亮',()=>{
  const h=harness();
  h.win.Chat.toggleHistoryPane(false);
  h.click('act-'+entry);
  assert.deepEqual(h.visible(),[panel]);
  assert.equal(h.document.body.dataset.activeView,entry);
  assert.deepEqual(h.selected(),['act-'+entry]);
  assert.ok(MiniDom.hasClass(h.byId['act-'+entry],'active'));
  if(entry==='discovery')assert.equal(h.win.ProactiveClient.activeTab,'papers');
});

for(const [entry,panel,title,tab] of [
  ['reading','reading','资料与精读'],['ideas','ideas','构思与推演'],['workflows','workflows','研究执行'],
  ['reports','proactive','汇报','daily'],['tasks','proactive','代办与面板','tasks'],
])test('应用路由 '+entry+' 保留视图与旧壳层标题更新',()=>{
  const h=harness({legacyTitle:true});
  h.win.ResearchShell.open(entry);
  assert.deepEqual(h.visible(),[panel]);
  assert.equal(h.document.body.dataset.activeView,entry);
  assert.equal(h.byId['shell-page-title'].textContent,title);
  assert.deepEqual(h.selected(),[]);
  if(tab)assert.equal(h.win.ProactiveClient.activeTab,tab);
});

test('阅读与构思保留独立工作台容器',()=>{
  assert.match(html, /<section id="view-reading"[^>]*data-view-panel="reading"[^>]*>[\s\S]*?<div id="reading-workbench">/);
  assert.match(html, /<section id="view-ideas"[^>]*data-view-panel="ideas"[^>]*>[\s\S]*?<div id="ideation-workbench">/);
  assert.doesNotMatch(html, /这一块还在建设中/);
});

test('对话历史可折叠，切走自动隐藏，回到对话恢复展开状态',()=>{
  const h=harness();
  h.click('act-chat');
  assert.deepEqual(h.visible(),['chat']);
  assert.equal(h.byId['chat-history-expand-btn'].getAttribute('aria-expanded'),'false');
  h.click('chat-history-expand-btn');
  assert.deepEqual(h.visible(),['chat','history']);
  assert.equal(h.byId['chat-history-collapse-btn'].getAttribute('aria-expanded'),'true');
  h.click('act-home');
  assert.deepEqual(h.visible(),['home']);
  h.click('act-chat');
  assert.deepEqual(h.visible(),['chat','history']);
  h.click('chat-history-collapse-btn');
  assert.deepEqual(h.visible(),['chat']);
});

test('桌面折叠和窄屏抽屉同步两个侧栏按钮的展开状态',()=>{
  for(const narrow of [false,true]){
    const h=harness({narrow});
    h.ready.at(-1)();
    const expand=h.byId['shell-nav-toggle'],collapse=h.byId['sidebar-collapse-btn'];
    const state=expected=>{
      assert.equal(expand.getAttribute('aria-expanded'),String(expected));
      assert.equal(collapse.getAttribute('aria-expanded'),String(expected));
    };
    state(!narrow);
    if(!narrow){
      collapse._evts.click[0]();
      assert.ok(MiniDom.hasClass(h.document.body,'shell-sidebar-collapsed'));
      state(false);
    }
    expand._evts.click[0]();
    state(true);
    const mode=narrow?'shell-nav-open':'shell-sidebar-collapsed';
    assert.equal(MiniDom.hasClass(h.document.body,mode),narrow);
    collapse._evts.click[0]();
    state(false);
    expand._evts.click[0]();
    h.click('act-discovery');
    assert.equal(MiniDom.hasClass(h.document.body,'shell-nav-open'),false);
    state(!narrow);
  }
});
