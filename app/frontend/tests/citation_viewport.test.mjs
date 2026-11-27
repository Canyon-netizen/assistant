import {test} from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
const src=readFileSync(new URL('../js/chat.js',import.meta.url),'utf8');
function cut(sig){const start=src.indexOf(sig);assert.ok(start>=0,sig);let i=src.indexOf('{',start),depth=0;for(;i<src.length;i++){if(src[i]==='{')depth++;else if(src[i]==='}'&&!--depth)return src.slice(start,i+1);}assert.fail(sig);}
const table=new Function('return '+src.match(/const SOURCE_MATCH_LABEL\s*=\s*(\{[\s\S]*?\n\s*\});/)[1])();
const score=new Function('return '+cut('function scoreMeta('))();
function render({w=1280,h=720,x=500,y=100,scrollX=0,scrollY=0,height=1600}={}){
 const nodes={};for(const name of ['.cp-num','.cp-title','.cp-source-text','.cp-abstract','.cp-meta','.cp-open','.cp-body'])nodes[name]={textContent:'',dataset:{},scrollTop:99};
 const pop={style:{},classList:{remove(){},add(){}},querySelector:n=>nodes[n],
   getBoundingClientRect(){return {width:Math.min(320,w-24),height:Math.min(height,parseFloat(this.style.maxHeight)||height)};}};
 const anchor={getBoundingClientRect:()=>({left:x,top:y,bottom:y+16})};
 const source={paper_id:'local',snippet:'Header\nN = 13\n\noriginal tail',section:'Methods'};
 new Function('window','document','_citationSource','_ensureCitPopover','SOURCE_MATCH_LABEL','scoreMeta','escapeHtml','pdfTablePreview','return '+cut('function _showCitPopover('))(
  {innerWidth:w,innerHeight:h,scrollX,scrollY},{createElement:()=>({})},()=>source,()=>pop,table,score,String,new Function('return '+cut('function pdfTablePreview('))())(anchor,1);
 return {pop,nodes,source};
}
for(const item of [{},{w:320,h:480,x:315,y:460},{x:-50,y:-20},{x:1270,y:700,scrollX:300,scrollY:900}]){
 test('真实弹窗函数约束长原文到视窗 '+JSON.stringify(item),()=>{
  const {pop,nodes,source}=render(item),r=pop.getBoundingClientRect(),w=item.w||1280,h=item.h||720;
  assert.ok(parseFloat(pop.style.top)>=8,'顶部不能出视窗');
  assert.ok(parseFloat(pop.style.top)+r.height<=h-8,'底部不能出视窗');
  assert.ok(parseFloat(pop.style.left)>=8&&parseFloat(pop.style.left)+r.width<=w-8,'左右不能出视窗');
  assert.equal(nodes['.cp-body'].scrollTop,0,'再次打开从原文开头阅读');
  assert.equal(nodes['.cp-abstract'].textContent,source.snippet,'不能以截断原文来修布局');
 });
}
test('弹窗正文内部滚动可继续读原文，页面滚动关闭失去锚点的弹窗',()=>{
 let hidden=0;const fn=new Function('_citPopover','_hideCitPopover','return '+cut('function _onCitationScroll('))({},()=>hidden++);
 fn({target:{closest:()=>({})}});assert.equal(hidden,0);
 fn({target:{closest:()=>null}});assert.equal(hidden,1);
 fn({target:{}});assert.equal(hidden,2);
});
