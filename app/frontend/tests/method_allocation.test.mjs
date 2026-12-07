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
Chat.renderLocalSearchStatus({state:'ok',method_lookup:{state:'used',candidate_roles:['procedure','input','training'],missing_roles:['conditions']}},host);
assert.match(text(host),/方法步骤/);assert.match(text(host),/输入处理/);assert.match(text(host),/训练或固定/);assert.match(text(host),/尚缺线索.*适用条件/);assert.match(text(host),/不代表论文没有/);assert.match(text(host),/仍需核对/);
host=element();Chat.renderLocalSearchStatus({state:'ok',method_lookup:{state:'unavailable',stop:'<img onerror=bad()>',candidate_roles:['__proto__','<script>']}},host);
assert.match(text(host),/定位受限/);assert.doesNotMatch(text(host),/img|script|bad|__proto__/);
assert.match(Chat.scoreMeta({score:0.99,score_basis:'method_allocation',method_roles:['procedure','input']}),/方法正文候选/);
assert.doesNotMatch(Chat.scoreMeta({score:0.99,score_basis:'method_allocation',method_roles:['__proto__']}),/0.99|__proto__|融合排序分/);
console.log('method evidence status and source labels passed');

host=element();
Chat.renderLocalSearchStatus({state:'ok',method_lookup:{state:'used',mode:'training_details',candidate_roles:['training'],missing_roles:[],training_lookup:{basis:'literal_window_cues',candidate_topics:['stages','fixed_items'],missing_topics:['gradient_routing','deployment','__proto__','<script>']}}},host);
assert.match(text(host),/训练细节定位/);assert.match(text(host),/尚缺细节线索：梯度路径、推理或部署/);
assert.match(text(host),/字词线索不证明训练状态或梯度语义已核实/);assert.doesNotMatch(text(host),/script|__proto__/);
