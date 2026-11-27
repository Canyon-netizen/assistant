import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {fileURLToPath} from 'node:url';

function element() { return {children:[],style:{},classList:{add(){},remove(){}},textContent:'',
  appendChild(child){this.children.push(child);},querySelector(){return null;}}; }
const document={addEventListener(){},getElementById(){return null;},querySelector(){return null;},
  querySelectorAll(){return [];},createElement:element,body:element()};
const window={document,addEventListener(){}};
const path=fileURLToPath(new URL('../js/chat.js',import.meta.url));
const Chat=new Function('window','document','fetch','console','localStorage',
  readFileSync(path,'utf8')+'\nreturn window.Chat;')(window,document,undefined,console,undefined);
const text=e=>(e.textContent||'')+(e.children||[]).map(text).join('');
let host=element();
Chat.renderLocalSearchStatus({state:'ok',overview_allocation:{state:'used',provided_roles:['opening','contribution','limitations'],missing_roles:[]}},host);
assert.match(text(host),/开篇原文/);assert.match(text(host),/引言贡献/);assert.match(text(host),/局限原文候选/);
assert.match(text(host),/仍需核对/);
host=element();
Chat.renderLocalSearchStatus({state:'ok',overview_allocation:{state:'used',provided_roles:['opening'],missing_roles:['limitations']}},host);
assert.match(text(host),/尚未定位到局限原文/);assert.match(text(host),/不代表论文没有局限/);
assert.doesNotMatch(text(host),/已补充引言贡献/);
host=element();
Chat.renderLocalSearchStatus({state:'ok',overview_allocation:{state:'unavailable',reason:'<img src=x onerror=bad()>',provided_roles:['<script>']}},host);
assert.match(text(host),/保留现有片段/);assert.doesNotMatch(text(host),/img|script|bad/);
const label=Chat.scoreMeta({score:0.99,source:'vector',score_basis:'overview_allocation',overview_role:'limitations'});
assert.match(label,/局限段/);assert.doesNotMatch(label,/0\.99|融合排序分/);
assert.match(Chat.scoreMeta({score_basis:'overview_allocation',overview_role:'__proto__'}),/原文候选/);
console.log('overview allocation DOM and source labels passed');
