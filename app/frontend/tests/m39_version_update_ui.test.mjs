import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import fs from 'node:fs';
import { ensureUtilInContext } from './helpers/load-util.mjs';
const source = fs.readFileSync(new URL('../js/update.js', import.meta.url), 'utf8');
function harness(auto = false) {
  const nodes = new Map();
  function node(id = '') {
    const classes = new Set();
    const el = {id, dataset: {}, style: {}, children: [], textContent: '', checked: true,
      classList: {toggle(k,v) { v ? classes.add(k) : classes.delete(k); }, add(k) { classes.add(k); }, remove(k) { classes.delete(k); }, contains(k) { return classes.has(k); }},
      setAttribute(k,v) { this[k] = v; }, addEventListener() {}, appendChild(el) { this.children.push(el); if(el.id) nodes.set(el.id, el); }, remove() { nodes.delete(this.id); }};
    return el;
  }
  for (const id of ['shell-app-version','status-version','about-version','settings-general-version','about-release-link','settings-auto-update','about-auto-update','settings-update-status','about-update-status','btn-check-update-general','btn-check-update-about']) nodes.set(id,node(id));
  const calls = [], timers = [];
  const context = {document: {getElementById: id => nodes.get(id), createElement: () => node(), body: node()}, sessionStorage: {getItem() {},setItem() {}}, setTimeout: fn => timers.push(fn), console};
  context.window = context;
  let result = {has_update:true,current:'1.1.3',latest:'1.2.0'};
  context.fetch = async (url, options) => {
    calls.push({url,options});
    return {ok:true,json:async () => url === '/api/update/version' ? {version:'1.1.3',build:'113',auto_check_update:auto} : options?.method === 'PUT' ? {status:'ok'} : result};
  };
  ensureUtilInContext(vm.createContext(context)); vm.runInContext(source,context);
  return {context,nodes,calls,timers,node,setResult(value) {result=value;}};
}
test('启动填充所有版本位置，关闭自动检查时不调度请求', async () => {
  const h=harness(); await h.context.initVersionAndUpdate();
  for(const id of ['shell-app-version','status-version','settings-general-version']) assert.equal(h.nodes.get(id).textContent,'v1.1.3');
  assert.match(h.nodes.get('about-version').textContent,/Build 113/);
  assert.equal(h.timers.length,0); assert.equal(h.calls.length,1);
});
test('自动检查延迟启动且尊重开关', async () => {
  const h=harness(true); await h.context.initVersionAndUpdate(); assert.equal(h.timers.length,1);
  await h.context.setAutoUpdateEnabled(false); await h.timers[0]();
  assert.ok(!h.calls.some(c=>c.url.includes('/check')));
});
test('两个开关即时同步且保存布尔偏好', async () => {
  const h=harness();
  for(const value of [false,true]) {
    await h.context.setAutoUpdateEnabled(value);
    for(const id of ['settings-auto-update','about-auto-update']) {assert.equal(h.nodes.get(id).checked,value);assert.equal(h.nodes.get(id)['aria-checked'],String(value));}
    const call=h.calls.at(-1); assert.equal(call.url,'/api/update/preferences'); assert.equal(call.options.method,'PUT'); assert.deepEqual(JSON.parse(call.options.body),{auto_check_update:value});
  }
});
test('手动检查强制请求并区分可更新、最新、网络失败', async () => {
  const h=harness();
  for(const [result,pattern,state] of [[{has_update:true,current:'1.1.3',latest:'1.2.0'},/发现新版本 v1.2.0/,'available'],[{has_update:false,current:'1.1.3'},/已是最新/,'ok'],[{error:'网络失败'},/网络失败/,'error']]) {
    h.setResult(result);await h.context.checkForUpdate({manual:true});
    assert.equal(h.calls.at(-1).url,'/api/update/check?force=1');
    for(const id of ['settings-update-status','about-update-status']) {assert.match(h.nodes.get(id).textContent,pattern);assert.equal(h.nodes.get(id).dataset.state,state);}
    assert.equal(h.nodes.get('btn-check-update-general').disabled,false);
  }
});
test('偏好接口失败后回退，全部失败则回滚', async () => {
  const h=harness(); let count=0;
  h.context.fetch=async()=>{count++;throw Error('离线');};
  await h.context.setAutoUpdateEnabled(false);
  assert.equal(count,2);assert.equal(h.nodes.get('about-auto-update').checked,true);
  assert.match(h.nodes.get('about-update-status').textContent,/保存更新偏好失败/);
});
test('openSettings about 直达面板，关于页没有硬编码旧版本', () => {
  const h=harness();const tabs=['general','about'].map(name=>{const el=h.node();el.dataset.tab=name;return el;});
  const panels=['general','about'].map(name=>h.node(`tab-${name}`));
  const modal=h.node('settings-modal'); modal.querySelectorAll=q=>q.includes('settings-tabs')?tabs:panels;
  h.nodes.set('settings-modal',modal);
  h.context.document.readyState='loading'; h.context.document.addEventListener=()=>{};
  vm.runInContext(fs.readFileSync(new URL('../js/settings.js',import.meta.url),'utf8'),h.context);
  for(const fn of ['syncSettingsFooter','syncLLMSettingsSection','loadSettingsToUI','refreshLLMStatus','setSettingsFeedback','loadAppVersionInfo']) h.context[fn]=()=>{};
  h.context.openSettings('about');assert.ok(tabs[1].classList.contains('active'));assert.ok(panels[1].classList.contains('active'));assert.ok(!panels[0].classList.contains('active'));
  assert.ok(!fs.readFileSync(new URL('../components/settings.html',import.meta.url),'utf8').includes('v1.0.0'));
});
