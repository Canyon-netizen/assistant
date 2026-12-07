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
Chat.renderLocalSearchStatus({state:'ok',study_lookup:{state:'used',caption_tables:[4],missing_tables:[9],limitations_requested:true,limitations_candidate:true,layout_verified:false}},host);
assert.match(text(host),/表 4 有标题原文候选/);assert.match(text(host),/尚未定位表 9/);assert.match(text(host),/作者局限声明候选/);
assert.match(text(host),/相邻文本不证明表内归属/);assert.match(text(host),/列映射/);assert.match(text(host),/未定位不代表论文没有/);
host=element();Chat.renderLocalSearchStatus({state:'ok',study_lookup:{state:'unavailable',stop:'<script>bad</script>',caption_tables:['<img>',4.2,-1],missing_tables:[4,'__proto__'],limitations_requested:true,limitations_candidate:false}},host);
assert.match(text(host),/查找受限/);assert.match(text(host),/尚未定位作者局限/);assert.match(text(host),/表 4/);assert.doesNotMatch(text(host),/img|script|bad|__proto__|4.2/);
assert.match(Chat.scoreMeta({score:0.99,score_basis:'study_allocation',study_role:'adjacent_table_text'}),/表内归属与列映射未核实/);
assert.match(Chat.scoreMeta({score:0.99,score_basis:'study_allocation',study_role:'author_limitations'}),/作者局限原文候选/);
assert.doesNotMatch(Chat.scoreMeta({score:0.99,score_basis:'study_allocation',study_role:'<script>'}),/0.99|script|已核实/);
console.log('study evidence notices and source labels passed');

assert.match(Chat.scoreMeta({score_basis:'study_allocation',study_role:'table_caption',study_section_boundary:{reason:'explicit_appendix_after_reference_label'}}),/原块标为参考文献，仅取明确设置附录区间/);
