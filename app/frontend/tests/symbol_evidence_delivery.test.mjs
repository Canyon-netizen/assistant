import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {fileURLToPath} from 'node:url';
import {getUtilExports} from './helpers/load-util.mjs';
function element(){return {children:[],style:{},classList:{add(){},remove(){}},textContent:'',appendChild(c){this.children.push(c);},querySelector(){return null;}};}
const document={addEventListener(){},getElementById(){return null;},querySelector(){return null;},querySelectorAll(){return [];},createElement:element,body:element()};
const window={document,addEventListener(){}};
const path=fileURLToPath(new URL('../js/chat.js',import.meta.url));
const {escapeHtml,formatRelativeTime}=getUtilExports();
const Chat=new Function('window','document','fetch','console','localStorage','escapeHtml','formatRelativeTime',readFileSync(path,'utf8')+'\nreturn window.Chat;')(window,document,undefined,console,undefined,escapeHtml,formatRelativeTime);
const text=e=>(e.textContent||'')+(e.innerHTML||'')+(e.children||[]).map(text).join('');

let host=element();
Chat.renderLocalSearchStatus({state:'ok',symbol_lookup:{state:'used',candidate_keys:['Z'],missing_keys:['β'],meaning_verified:false}},host);
assert.match(text(host),/Z 有定义句式原文候选/);
assert.match(text(host),/本轮未投递 β/);
assert.match(text(host),/不代表含义或概率解释已核实/);
assert.match(text(host),/不代表整篇论文未定义/);
host=element();
Chat.renderLocalSearchStatus({state:'ok',symbol_lookup:{state:'unavailable',stop:'<script>bad</script>',candidate_keys:['<img>',5,'__proto__'],missing_keys:['Z','fakehtml']}},host);
assert.match(text(host),/查找受限/);assert.match(text(host),/Z/);
assert.doesNotMatch(text(host),/img|script|bad|__proto__|fakehtml/);
assert.match(Chat.scoreMeta({score:0.99,symbol_keys:['Z']}),/符号定义句式原文候选/);
assert.doesNotMatch(Chat.scoreMeta({score:0.99,symbol_keys:['<script>']}),/0.99|script|已核实/);
console.log('symbol evidence notices and source labels passed');
