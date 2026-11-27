// 执行产品里的历史状态渲染，且钉住 appendMessage 的实际入口。
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
const source=fs.readFileSync(new URL('../js/chat.js',import.meta.url),'utf8');
const begin=source.indexOf('  function renderGenerationState(');
const end=source.indexOf('  function stopMessage()',begin);
assert.ok(begin>0&&end>begin);
function harness(){
  const host={children:[],querySelector:()=>host.children.find(n=>n.className.includes('message-stopped'))||null,
    appendChild:n=>host.children.push(n)};
  const context=vm.createContext({document:{createElement:tag=>({tag})}});
  vm.runInContext(source.slice(begin,end)+'\nthis.render=renderGenerationState;',context);
  return {host,render:context.render};
}
test('恢复停止的草稿，正文保持且显示内容未完成，只显示一次',()=>{
  const {host,render}=harness();host.textContent='已有草稿片段';
  render(host,'stopped');render(host,'stopped');
  assert.equal(host.textContent,'已有草稿片段');assert.equal(host.children.length,1);
  assert.equal(host.children[0].className,'message-meta message-stopped');
  assert.equal(host.children[0].textContent,'⏹ 已停止 · 内容未完成');
});
test('正常、旧会话和未知状态不猜测为停止',()=>{
  const {host,render}=harness();for(const state of [undefined,null,'done','error','unknown'])render(host,state);
  assert.equal(host.children.length,0);render(null,'stopped');
});
test('历史消息入口读取后端保存的 generation_status，仅标记助手',()=>{
  const start=source.indexOf('  function appendMessage(');
  const body=source.slice(start,source.indexOf('  function ',start+20));
  assert.match(body,/if \(m.role === 'assistant'\) renderGenerationState\(node, m.generation_status\)/);
  assert.ok(body.indexOf('container.appendChild(node)')<body.indexOf('renderGenerationState('));
});
