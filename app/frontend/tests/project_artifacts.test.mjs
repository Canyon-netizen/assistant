import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import {readFileSync} from 'node:fs';
import {Element,walk} from './helpers/workflow-dom.mjs';
import { ensureUtilInContext } from './helpers/load-util.mjs';
const source=readFileSync(new URL('../js/project-artifacts.js',import.meta.url),'utf8');
const PID='a'.repeat(32),OTHER='b'.repeat(32),TID='c'.repeat(32);
const p={id:PID,revision:2};
const item=(rid='old-report',path='/data/workflow_runs/old/report.md')=>({run_id:rid,workflow:'experiment_report',run_status:'partial',started_ts:1700000000,step_id:'report',step_status:'ok',accept:null,accept_declared:false,path,filename:'report.md',kind:'output_path',task_id:TID,task_title:'核对真实实验',file:{state:'available',reason:'',size_bytes:17,modified_at:1700000000},review:{state:'none',summary:null,reason:''}});
const payload=(items=[item()],project=p,next_cursor=null)=>({status:'ok',project,scope:'registered_terminal_artifacts_current_files',notice:'文件可用性不核验科研质量',items,next_cursor});
const response=(x,status=200)=>({ok:status<300,json:async()=>structuredClone(x)});
const deferred=()=>{let resolve;const promise=new Promise(r=>resolve=r);return{promise,resolve};};
const settle=async()=>{for(let i=0;i<8;i++)await new Promise(r=>setImmediate(r));};
function harness(answer=async()=>response(payload())){
  const doc=new Element('document'),container=new Element('section');container.id='rp-artifacts';doc.appendChild(container);
  doc.getElementById=id=>[doc,...walk(doc)].find(n=>n.id===id)||null;
  const calls=[],opened=[],errors=[];
  const window={WorkflowClient:{openRun:async id=>opened.push(id)},Chat:{toast:s=>errors.push(s)}};
  const ctx=ensureUtilInContext(vm.createContext({window,document:doc,console,AbortController,setTimeout,clearTimeout,Date,fetch:async(url,init)=>{calls.push({url,init});return answer(url,init);}}));
  vm.runInContext(source,ctx);
  return{window,doc,container,calls,opened,errors,async mount(project=p){window.ProjectArtifacts.mount(container,project);await settle();},async click(kind){const b=container.querySelectorAll('[data-artifacts-action]').find(n=>n.dataset.artifactsAction===kind);assert.ok(b);await b.emit('click');await settle();}};
}
test('真实模块显示保存产物、运行和独立验收，可查看原运行及实际下载路径',async()=>{
  const h=harness();await h.mount();
  assert.match(h.container.textContent,/report.md/);assert.match(h.container.textContent,/部分完成/);assert.match(h.container.textContent,/文件可用/);assert.match(h.container.textContent,/尚无人工科研验收/);
  const a=h.container.querySelector('a');assert.equal(a.href,'/api/workflows/output/download?path='+encodeURIComponent(item().path));
  await h.container.querySelector('[data-artifact-run]').emit('click');assert.deepEqual(h.opened,['old-report']);
  assert.equal(h.calls.length,1);
});
test('同一容器再次挂载不重复绑定原运行按钮',async()=>{
  const h=harness();await h.mount();await h.mount();await h.container.querySelector('[data-artifact-run]').emit('click');assert.deepEqual(h.opened,['old-report']);assert.equal(h.calls.length,1);
});
test('键集分页累积旧产物，重新读取回到第一页',async()=>{
  const h=harness(async url=>response(url.includes('cursor=')?payload([item('earlier')]):payload([item('later')],p,'opaque-cursor')));
  await h.mount();await h.click('more');assert.match(h.container.textContent,/report.md/);assert.equal(h.container.querySelectorAll('[data-artifact-run]').length,2);assert.match(h.calls[1].url,/cursor=opaque-cursor/);
  await h.click('refresh');assert.equal(h.container.querySelectorAll('[data-artifact-run]').length,1);assert.equal(h.calls[2].url.includes('cursor='),false);
});
test('切换课题后的迟到旧响应不会显示，也不会阻塞切回重读',async()=>{
  const old=deferred(),back=deferred();let n=0;
  const h=harness(async url=>{n++;return n===1?old.promise:n===2?response(payload([item('other')],{id:OTHER,revision:1})):back.promise;});
  await h.mount();await h.mount({id:OTHER,revision:1});await h.mount();assert.equal(h.calls.length,3);
  old.resolve(response(payload([item('obsolete')])));await settle();assert.equal(h.container.querySelectorAll('[data-artifact-run]').length,0);
  back.resolve(response(payload([item('fresh')])));await settle();await h.container.querySelector('[data-artifact-run]').emit('click');assert.deepEqual(h.opened,['fresh']);
});
test('错误、错误课题回执与坏数据不能冒充空目录',async()=>{
  for(const r of [response({detail:'账本损坏'},503),response(payload([],{id:OTHER,revision:2})),response({...payload(),items:[{...item(),file:{state:'ok',reason:''}}]})]){
    const h=harness(async()=>r);await h.mount();assert.match(h.container.textContent,/读取未完成/);assert.doesNotMatch(h.container.textContent,/尚无已登记/);assert.equal(h.container.querySelectorAll('a').length,0);
  }
});
test('分页重复与选择范围变化明确失败，保留刷新入口',async()=>{
  const h=harness(async()=>response(payload([item()],p,'cursor')));await h.mount();await h.click('more');assert.match(h.container.textContent,/分页重复/);assert.equal(h.container.querySelectorAll('[data-artifact-run]').length,1);
});
test('当前文件缺失或空文件不给下载链接，历史通过不变成当前科研成功',async()=>{
  const a={...item(),file:{state:'missing',reason:'文件已清理'},review:{state:'recorded',summary:{run_id:'old-report',label:'人工验收通过 · 需核对当前证据'},reason:''}};
  const h=harness(async()=>response(payload([a,{...item('empty'),file:{state:'empty',reason:'空文件'}}])));await h.mount();
  assert.match(h.container.textContent,/文件缺失/);assert.match(h.container.textContent,/当前文件未按该验收重验/);assert.equal(h.container.querySelectorAll('a').length,0);
});
test('其它运行的验收与原任务已删除分别提示',async()=>{
  const a={...item(),review:{state:'recorded',summary:{run_id:'different',label:'人工验收通过'},reason:''}};
  const b={...item('deleted'),review:{state:'unavailable',summary:null,reason:'原任务已不存在'}};
  const h=harness(async()=>response(payload([a,b])));await h.mount();assert.match(h.container.textContent,/其它运行有人工验收/);assert.match(h.container.textContent,/原任务已不存在/);assert.equal(h.container.querySelectorAll('[data-task-review]').length,1);
});
test('文件名、任务名及错误文本按文本显示，首页全局范围不能接受课题结果',()=>{
  const h=harness();const a={...item(),filename:'<img src=x onerror=bad()>',task_title:'<script>bad()</script>'};
  assert.doesNotMatch(h.window.ProjectArtifacts.cards([a]),/<img|<script/);
  assert.throws(()=>h.window.ProjectArtifacts.validate(payload(),null),/课题不一致/);
  assert.equal(h.window.ProjectArtifacts.validate(payload([],null)).items.length,0);
});

test('机器验收已声明但未完成时，不得显示未声明或通过',async()=>{
  const a={...item(),step_status:'failed',accept_declared:true,accept:''};const h=harness(async()=>response(payload([a])));await h.mount();
  assert.match(h.container.textContent,/步骤执行失败/);assert.match(h.container.textContent,/已声明机器验收，结果未确认/);assert.doesNotMatch(h.container.textContent,/步骤未声明机器验收|机器验收通过/);
});
