// 真执行客户端入口：accepted→轮询终态→验收/预览/下载，及历史读取失败负控。
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

import { ensureUtilInContext } from './helpers/load-util.mjs';
const source = fs.readFileSync(process.env.REPORT_DELIVERY_CLIENT_SOURCE || new URL('../js/workflow-client.js', import.meta.url), 'utf8');
const outputPath = '/data/workflow_runs/probe/result.md';
const result = { run_id: 'saved', name: 'probe', status: 'partial', elapsed_ms: 19,
  history_status: { state: 'ok' }, acceptance: { declared: 1, passed: 0, failed: 1, not_declared: 0, skipped_or_failed: 0 },
  steps: [{ id: 'draft', status: 'ok', accept: 'failed', accept_declared: true,
    accept_detail: 'file_min_bytes: 10 < 200', output_path: outputPath, warning: '验收未通过' }] };
const response = (data, status = 200) => ({ ok: status < 400, status, json: async () => data });

class Element {
  constructor(tag = 'div') {
    this.tag = tag; this.children = []; this.events = {}; this.dataset = {}; this.style = {};
    this.className = ''; this._html = ''; this.textContent = ''; this.hidden = false;
    this.classList = { add: c => { if (!this.className.includes(c)) this.className += ' ' + c; },
      remove: c => { this.className = this.className.split(' ').filter(v => v !== c).join(' '); },
      toggle: c => { this.className.includes(c) ? this.classList.remove(c) : this.classList.add(c); } };
  }
  set innerHTML(value) { this._html = value; this.children = []; }
  get innerHTML() { return this._html; }
  get parentElement() { return this.parentNode; }
  insertAdjacentHTML(position, html) {
    assert.equal(position, 'beforeend');
    this._html += html;
    if (!html.includes('wf-stop-controls')) return;
    const box = new Element(); box.className = 'wf-stop-controls'; this.appendChild(box);
    for (const match of html.matchAll(/<button[^>]*data-wf-(stop|refresh)="([^"]+)"([^>]*)>([^<]+)<\/button>/g)) {
      const button = new Element('button');
      button.dataset[match[1] === 'stop' ? 'wfStop' : 'wfRefresh'] = match[2];
      button.disabled = match[3].includes('disabled'); button.textContent = match[4];
      box.appendChild(button);
    }
    const note = new Element(); note.dataset.wfStopNote = '';
    note.textContent = html.match(/data-wf-stop-note>([^<]*)/)[1]; box.appendChild(note);
  }
  querySelector(selector) { return walk(this).find(node => matches(node, selector)) || null; }
  remove() { if (this.parentNode) this.parentNode.children = this.parentNode.children.filter(n => n !== this); this.parentNode = null; }
  appendChild(child) { child.parentNode = this; this.children.push(child); return child; }
  addEventListener(event, fn) { (this.events[event] ||= []).push(fn); }
  setAttribute(key, value) { this[key] = value; }
  closest(selector) {
    for (let node = this; node; node = node.parentNode) if (matches(node, selector)) return node;
    return null;
  }
  async click() {
    let stopped = false;
    const event = { target: this, stopPropagation() { stopped = true; } };
    for (let node = this; node && !stopped; node = node.parentNode) for (const fn of [...(node.events.click || [])]) await fn(event);
  }
}
const walk = node => [node, ...node.children.flatMap(walk)];
const matches = (node, selector) => selector.startsWith('.')
  ? node.className.split(' ').includes(selector.slice(1))
  : selector === '[data-wf-stop]' ? 'wfStop' in node.dataset
  : selector === '[data-wf-refresh]' ? 'wfRefresh' in node.dataset
  : selector === '[data-wf-stop-note]' && 'wfStopNote' in node.dataset;
const visibleText = node => walk(node).map(n => n.textContent + n.innerHTML).join('\n');

function harness(handler) {
  const elements = Object.fromEntries(['wf-list', 'wf-history-detail', 'wf-runner-probe', 'wf-log-probe'].map(id => [id, new Element()]));
  const bar = new Element(), text = new Element(), card = new Element();
  card.className = 'wf-card'; card.dataset.name = 'probe';
  elements['wf-log-probe'].parentNode = elements['wf-runner-probe'];
  elements['wf-runner-probe'].parentNode = card;
  elements['wf-list'].querySelectorAll = selector => selector === '.wf-card' ? [card] : [];
  card.querySelector = selector => selector === '.wf-progress-fill' ? bar
    : selector === '.wf-progress-text' ? text : null;
  card.querySelectorAll = () => [];
  const listeners = {}, calls = [];
  const context = ensureUtilInContext(vm.createContext({ window: {}, Date, Math, console, CSS: { escape: x => x },
    setTimeout: fn => { queueMicrotask(fn); return 1; }, clearTimeout() {}, setInterval: () => 1, clearInterval() {},
    document: { getElementById: id => elements[id], createElement: tag => new Element(tag),
      querySelector: selector => selector.startsWith('.wf-card') ? card : null,
      querySelectorAll: selector => [...new Set(Object.values(elements).flatMap(walk))].filter(n => matches(n, selector)),
      addEventListener: (event, fn) => { (listeners[event] ||= []).push(fn); } },
    fetch: async (url, options = {}) => { calls.push({ url, options }); return handler(url, options, { bar, text, elements }); }
  }));
  vm.runInContext(source, context);
  for (const fn of listeners.DOMContentLoaded || []) fn();
  return { api: context.window.WorkflowClient, elements, bar, text, calls, listeners };
}


test('异步完成后呈现真实验收、产物按钮、安全文本预览与下载链接', async () => {
  let polls = 0;
  let runningWidth;
  const h = harness((url, options, state) => {
    if (url === '/api/workflows') return response({ templates: [{ name: 'probe', steps: [{ id: 'draft' }] }] });
    if (options.method === 'POST') return response({ status: 'accepted', run_id: 'saved' });
    if (url === '/api/workflows/runs/saved') {
      if (!polls++) return response({ ...result, status: 'running', steps: [] });
      runningWidth = state.bar.style.width;
      return response(result);
    }
    if (url.startsWith('/api/workflows/output?')) return response({ status: 'ok', content: '<script>不能执行</script>\n真实正文' });
    throw new Error('未提供测试响应：' + url);
  });
  await h.api.refresh();
  await h.api.run('probe');
  assert.notEqual(runningWidth, '100%', '终态返回前不应显示完成');
  const nodes = walk(h.elements['wf-log-probe']);
  const button = nodes.find(n => n.className === 'wf-out-btn');
  assert.ok(button, '异步收尾必须挂出产物按钮');
  assert.match(h.text.textContent, /部分完成/);
  assert.match(visibleText(h.elements['wf-log-probe']), /file_min_bytes: 10 &lt; 200/);
  const link = nodes.find(n => n.className === 'wf-download');
  assert.equal(link.href, '/api/workflows/output/download?path=' + encodeURIComponent(outputPath));
  assert.equal(link.download, '');
  const listBeforePreview = h.elements['wf-list'].innerHTML;
  await button.click();
  assert.equal(h.elements['wf-list'].innerHTML, listBeforePreview, '预览点击冒泡不能重建卡片或清掉结果');
  const pre = nodes.find(n => n.className.split(' ').includes('wf-out-body'));
  assert.equal(pre.textContent, '<script>不能执行</script>\n真实正文');
  assert.equal(pre.innerHTML, '', '文件内容只能作为文本显示');
  assert.equal(pre.className.includes('hidden'), false);
  assert.equal(h.calls.filter(c => c.options.method === 'POST').length, 1);
});

test('实际异步运行入口挂上停止按钮，POST 回执只显示等待，轮询终态后才显示停止', async () => {
  let polls = 0;
  let waiting;
  const h = harness(async (url, options, state) => {
    if (url === '/api/workflows/probe/run') return response({ status: 'accepted', run_id: 'saved' });
    if (url.endsWith('/stop')) {
      return response({ status: 'stop_requested', message: '已接收；等待当前步骤返回。' });
    }
    if (url === '/api/workflows/runs/saved') {
      const button = walk(state.elements['wf-runner-probe']).find(n => 'wfStop' in n.dataset);
      if (!polls++) {
        if (button) await h.api.stopRun(button);
        waiting = { label: button && button.textContent, width: state.bar.style.width, text: state.text.textContent };
        return response({ ...result, status: 'running', stop_requested: true });
      }
      return response({ ...result, status: 'interrupted', stop_reason: 'user', stop_requested: true });
    }
    throw new Error(url);
  });
  await h.api.run('probe');
  // 断言必须在模拟 I/O 回调外；产品会捕获 I/O 异常并重试，不能吞掉测试失败。
  assert.ok(waiting, '真实运行入口必须进入等待阶段');
  assert.match(waiting.label, /等待/);
  assert.notEqual(waiting.width, '100%');
  assert.doesNotMatch(waiting.text, /已按请求停止|运行已结束/);
  assert.equal(h.calls.find(call => call.url.endsWith('/stop')).options.method, 'POST');
  assert.match(h.text.textContent, /已按请求停止/);
  const button = walk(h.elements['wf-runner-probe']).find(n => 'wfStop' in n.dataset);
  assert.equal(button.disabled, true);
  assert.equal(button.textContent, '运行已结束');
  assert.match(visibleText(h.elements['wf-log-probe']), /已停止后续步骤/);
  assert.doesNotMatch(visibleText(h.elements['wf-log-probe']), /应用退出时/);
});

test('历史详情提供停止与刷新入口，终态历史不提供停止按钮', async () => {
  let status = 'running';
  const h = harness(() => response({ ...result, status }));
  await h.api.viewRun('saved');
  const detail = h.elements['wf-history-detail'];
  const button = walk(detail).find(n => 'wfStop' in n.dataset);
  assert.equal(button.dataset.wfStop, 'saved');
  assert.match(visibleText(detail), /当前步骤需等待返回/);
  status = 'ok';
  await h.api.viewRun('saved');
  assert.equal(walk(detail).some(n => 'wfStop' in n.dataset), false);
});

test('停止失败可重试，不把未知回执或 HTTP 错误当作已停止', async () => {
  for (const reply of [response({ detail: '没有可用的停止控制器' }, 409), response({ status: 'ok' })]) {
    const h = harness(() => reply);
    const parent = new Element(); parent.insertAdjacentHTML('beforeend', h.api.stopControlsHtml('saved', { status: 'running' }));
    const button = walk(parent).find(n => 'wfStop' in n.dataset);
    await h.api.stopRun(button);
    assert.equal(button.disabled, false);
    assert.match(visibleText(parent), /停止请求未确认/);
    assert.doesNotMatch(visibleText(parent), /已按请求停止|运行已结束/);
  }
});

test('迟到停止回执展示运行已结束；按钮标签不能把接收请求叫作已停止', async () => {
  const h = harness(() => response({ status: 'already_finished', message: '结果保持原样。' }));
  const parent = new Element(); parent.insertAdjacentHTML('beforeend', h.api.stopControlsHtml('saved', { status: 'running' }));
  const button = walk(parent).find(n => 'wfStop' in n.dataset);
  await h.api.stopRun(button);
  assert.equal(button.disabled, true); assert.equal(button.textContent, '运行已结束');
  assert.match(visibleText(parent), /结果保持原样/);
  const waiting = h.api.stopControlsHtml('saved', { status: 'running', stop_requested: true });
  assert.match(waiting, /disabled/); assert.match(waiting, /等待当前步骤返回/);
  assert.doesNotMatch(waiting, /已按请求停止/);
});

test('历史视图和详情只读取已存记录，保留中断原因和可用产物', async () => {
  const interrupted = { ...result, status: 'interrupted', elapsed_ms: null, error: '上次应用退出，本次没有自动重跑' };
  const h = harness(url => {
    if (url.startsWith('/api/workflows/runs?')) return response({ status: 'ok', runs: [interrupted], total: 1,
      tracking_since: 123, names: ['probe'], legacy_artifacts: [{ name: 'early.md', folder: '旧目录', path: '/old/early.md' }], legacy_status: { state: 'ok' } });
    if (url === '/api/workflows/runs/saved') return response(interrupted);
    throw new Error(url);
  });
  await h.api.switchView('history');
  assert.match(h.elements['wf-list'].innerHTML, /运行中断/);
  assert.match(h.elements['wf-list'].innerHTML, /耗时未知/);
  assert.match(h.elements['wf-list'].innerHTML, /不能据此判断运行成功或通过验收/);
  await h.api.viewRun('saved');
  assert.match(visibleText(h.elements['wf-history-detail']), /本次没有自动重跑/);
  assert.ok(walk(h.elements['wf-history-detail']).some(n => n.className === 'wf-out-btn'));
  assert.equal(h.calls.some(c => c.options.method === 'POST'), false);
});

test('历史存储错误不伪装成没有记录，早期目录读取错误不伪装成空目录', async () => {
  const broken = harness(() => response({ detail: '数据库损坏' }, 503));
  await broken.api.switchView('history');
  assert.match(broken.elements['wf-list'].innerHTML, /数据库损坏/);
  assert.doesNotMatch(broken.elements['wf-list'].innerHTML, /没有已保存的运行记录/);
  const partial = harness(() => response({ status: 'ok', runs: [], total: 0, names: [],
    legacy_status: { state: 'unavailable', reason: '产物目录不可读' } }));
  await partial.api.switchView('history');
  assert.match(partial.elements['wf-list'].innerHTML, /产物目录不可读/);
  assert.doesNotMatch(partial.elements['wf-list'].innerHTML, /没有未登记的早期产物/);
});

test('进行中历史不能宣称已完成或虚构剩余百分比', async () => {
  const h = harness(() => response({ ...result, status: 'running' }));
  await h.api.viewRun('saved');
  const text = visibleText(h.elements['wf-history-detail']);
  assert.match(text, /尚未结束/);
  assert.doesNotMatch(text, /工作流完成|工作流部分完成|100%/);
});

test('预览读失败和空文件分别呈现，失败可重试', async () => {
  let previews = 0;
  const h = harness(url => url.startsWith('/api/workflows/output?')
    ? response(previews++ ? { status: 'ok', content: '' } : { status: 'error', error: '文件被删除' }) : response(result));
  await h.api.viewRun('saved');
  const nodes = walk(h.elements['wf-history-detail']);
  const button = nodes.find(n => n.className === 'wf-out-btn'), pre = nodes.find(n => n.className.split(' ').includes('wf-out-body'));
  await button.click();
  assert.match(pre.textContent, /文件被删除/);
  assert.equal(button.disabled, false);
  await button.click();
  assert.match(pre.textContent, /产出是空文件/);
});

test('HTTP 拒绝提交时显示具体原因', async () => {
  const h = harness(() => response({ detail: '运行 ID 已存在' }, 409));
  await h.api.run('probe');
  assert.match(h.text.textContent, /运行 ID 已存在/);
  assert.equal(h.calls.length, 1);
});

test('历史筛选和翻页使用实际参数，改变筛选回到第一页', async () => {
  const h = harness(() => response({ status: 'ok', runs: [], total: 120, names: ['probe'], legacy_status: { state: 'ok' } }));
  await h.api.switchView('history');
  for (const fn of h.listeners.click) fn({ target: { closest: selector => selector === '[data-wf-page]' ? { dataset: { wfPage: '50' } } : null } });
  await new Promise(resolve => setImmediate(resolve));
  assert.match(h.calls.at(-1).url, /offset=50/);
  for (const fn of h.listeners.change) fn({ target: { id: 'wf-history-status', value: 'partial' } });
  await new Promise(resolve => setImmediate(resolve));
  assert.match(h.calls.at(-1).url, /offset=0&status=partial/);
});

test('较慢的旧详情不能覆盖后来选择的运行', async () => {
  let release;
  const slow = new Promise(resolve => { release = resolve; });
  const h = harness(url => url.endsWith('/first') ? slow : response({ ...result, name: '后来选择的运行' }));
  const old = h.api.viewRun('first');
  await h.api.viewRun('second');
  release(response({ ...result, name: '慢返回的旧运行' }));
  await old;
  assert.match(visibleText(h.elements['wf-history-detail']), /后来选择的运行/);
  assert.doesNotMatch(visibleText(h.elements['wf-history-detail']), /慢返回的旧运行/);
});

test('真实返回报告材料包时提供原路径下载；旧记录没有包时不虚构下载入口', async () => {
  for (const present of [true,false]) {
    const packagePath='/data/workflow_runs/probe/report.zip';
    const h=harness((url,options)=>{
      if(url==='/api/workflows')return response({templates:[{name:'probe',steps:[{id:'draft'}]}]});
      if(options.method==='POST')return response({status:'accepted',run_id:'saved'});
      if(url==='/api/workflows/runs/saved')return response({...result,steps:[{...result.steps[0],...(present?{bundle_path:packagePath}:{})}]});
      throw Error('未提供响应 '+url);
    });
    await h.api.refresh();await h.api.run('probe');
    const links=walk(h.elements['wf-log-probe']).filter(n=>n.tag==='a');
    const bundle=links.find(n=>n.textContent==='下载报告与原始材料');
    if(present){assert.ok(bundle);assert.equal(bundle.href,'/api/workflows/output/download?path='+encodeURIComponent(packagePath));assert.equal(bundle.download,'');}
    else assert.equal(bundle,undefined);
    assert.equal(links.some(n=>n.textContent==='下载产物'),true);
  }
});
