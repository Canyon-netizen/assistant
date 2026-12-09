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
Chat.renderLocalSearchStatus({state:'ok',pdf_table_lookup:{state:'used',candidate_tables:[4],missing_tables:[9],layout_verified:false}},host);
assert.match(text(host),/表 4 有 PDF 坐标组织候选/);assert.match(text(host),/表 9 尚未投递坐标/);
assert.match(text(host),/不代表列含义已核实/);
host=element();Chat.renderLocalSearchStatus({state:'ok',pdf_table_lookup:{state:'unavailable',candidate_tables:['<script>'],missing_tables:[4],stop:'secretpath'}},host);
assert.match(text(host),/PDF 获取或解析受限/);assert.doesNotMatch(text(host),/script|secretpath/);
assert.match(Chat.pdfTablePreview({pdf_tables:[{page:3,table:4,text:'C1=17.2'}]}),/非原文串/);
assert.match(Chat.pdfTablePreview({pdf_tables:[{page:3,table:4,text:'C1=17.2'}]}),/C1=17.2/);
assert.equal(Chat.pdfTablePreview({pdf_tables:[{page:'bad',table:4,text:'secret'}]}),'');
console.log('PDF table candidate preview and notices passed');
