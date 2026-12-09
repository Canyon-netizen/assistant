import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import {Element} from './helpers/workflow-dom.mjs';

import { ensureUtilInContext } from './helpers/load-util.mjs';
const source = readFileSync(new URL('../js/token-efficiency.js', import.meta.url), 'utf8');
const API = '/api/efficiency/summary?days=';
const XSS = '<img src=x onerror="alert(1)">&\'';
const ESCAPED = '&lt;img src=x onerror=&quot;alert(1)&quot;&gt;&amp;&#39;';
const response = (data, status = 200) => ({ok: status < 400, status, json: async () => data});
const empty = {
  efficiency_score: {
    score: null, grade: 'N/A',
    summary: '暂无调用数据，完成对话或任务后自动生成 Token 使用效率评估。',
  },
  overview: {calls_total: 0, wasted_tokens: 0},
  adoption: {total_feedback: 0, adoption_rate_pct: null},
  recommendations: [], by_model: [], by_caller: [], daily_trend: [],
  quota_window: {available: false},
};

class Dialog extends Element {
  showModal() { this.open = true; }
  close() { this.open = false; }
  getBoundingClientRect() { return {left: 20, right: 900, top: 20, bottom: 700}; }
}

Element.prototype.focus = function () {
  let root = this;
  while (root.parentNode) root = root.parentNode;
  root.activeElement = this;
};
Object.defineProperty(Element.prototype, 'isConnected', {
  configurable: true,
  get() { return this.tag === 'document' || this.parentNode?.isConnected === true; },
});

function harness(answer) {
  const document = new Element('document');
  document.innerHTML = '<head></head><body><button id="test-trigger">打开</button></body>';
  document.head = document.querySelector('head');
  document.body = document.querySelector('body');
  document.createElement = tag => tag === 'dialog' ? new Dialog(tag) : new Element(tag);
  document.getElementById = id => document.querySelector('#' + id);
  const trigger = document.getElementById('test-trigger');
  trigger.focus();
  const window = {};
  const requests = [];
  vm.runInContext(source, ensureUtilInContext({
    window, document, AbortController,
    fetch(url, init) {
      assert.equal(init.method, 'GET');
      assert.equal(init.cache, 'no-store');
      assert.equal(init.credentials, 'same-origin');
      requests.push({url, signal: init.signal});
      return answer(url);
    },
  }));
  const modal = () => document.getElementById('token-efficiency-modal');
  const find = id => document.getElementById('te-' + id);
  const days = count => modal().querySelectorAll('[data-te-days]').find(el => Number(el.dataset.teDays) === count);
  return {panel: window.TokenEfficiencyPanel, modal, find, days, trigger, document, requests};
}

test('打开默认拉取 30 天，切换 7 天和 90 天，刷新沿用当前窗口，空数据明确显示破折号', async () => {
  const {panel, modal, find, requests, days, document, trigger} = harness(url =>
    response({...empty, days: Number(url.slice(API.length))}));
  assert.deepEqual(Object.keys(panel), ['open', 'close', 'refresh', 'renderSummary']);
  await panel.open();
  assert.equal(modal().open, true);
  assert.match(modal().textContent, /📊 Token 使用效率分析/);
  assert.equal(days(30)['aria-pressed'], 'true');
  assert.equal(find('content')['aria-busy'], 'false');
  assert.equal(find('content').querySelector('.te-score-badge').querySelector('strong').textContent, '—');
  assert.match(find('content').textContent, /暂无调用数据，完成对话或任务后自动生成/);
  assert.doesNotMatch(find('content').textContent, /0%|满分 100|配额窗口实时燃烧/);
  assert.match(find('styles').textContent, /var\(--bg-elevated\)/);
  assert.match(find('styles').textContent, /var\(--fg-strong\)/);

  await days(7).emit('click');
  assert.equal(days(7)['aria-pressed'], 'true');
  assert.equal(days(30)['aria-pressed'], 'false');
  await panel.refresh();
  await days(90).emit('click');
  await modal().querySelectorAll('[data-te-action]').find(el => el.dataset.teAction === 'refresh').emit('click');
  assert.deepEqual(requests.map(item => item.url), [30, 7, 7, 90, 90].map(day => API + day));
  await find('close').emit('click');
  assert.equal(modal(), null);
  assert.equal(document.activeElement, trigger);
});

test('渲染真实分数、建议、调用趋势与配额，表格可排序且所有动态文字均转义', async () => {
  const data = {
    efficiency_score: {score: 87, grade: 'A', summary: XSS, formula_note: XSS},
    overview: {
      calls_total: 8, effective_token_ratio_pct: 83.33, wasted_tokens: 1200,
      output_to_input_ratio: 0.12, thinking_overhead_pct: 40,
    },
    adoption: {total_feedback: 4, adoption_rate_pct: 75},
    recommendations: [
      {severity: 'high', title: '排查失败调用', detail: XSS, estimated_saving_pct: 16.67},
      {severity: 'medium', title: XSS, detail: '降低 Top-K', estimated_saving_pct: null},
      {severity: 'info', title: '继续观察', detail: '记录少量反馈。'},
      {severity: XSS, title: '未知级别', detail: '采用信息样式。'},
    ],
    by_model: [
      {model_name: '高消耗模型', software_label: XSS, efficiency_score: 65, effective_token_ratio_pct: 62,
        avg_output_tok_per_sec: 110, total_tokens: 5500, adoption_rate_pct: null},
      {model_name: XSS, software_label: '本机 Ollama', efficiency_score: 95, effective_token_ratio_pct: 89,
        avg_output_tok_per_sec: 74, total_tokens: 800, adoption_rate_pct: 100},
      {model_name: '高有效率模型', software_label: '本机 Ollama', efficiency_score: 80, effective_token_ratio_pct: 99,
        avg_output_tok_per_sec: null, total_tokens: 2000, adoption_rate_pct: 50},
    ],
    by_caller: [{label: XSS, calls: 2, effective_tokens: 900, wasted_tokens: 300,
      effective_token_ratio_pct: 75, avg_output_tok_per_sec: 50}],
    daily_trend: [
      {date: XSS, calls: 2, effective_tokens: 900, wasted_tokens: 300, effective_token_ratio_pct: 75},
      {date: '2026-11-30', calls: 1, effective_tokens: 600, wasted_tokens: 0, effective_token_ratio_pct: 100},
    ],
    quota_window: {available: true, window_id: 4, phase: XSS, cache_hit_rate_pct: 25,
      tokens_per_deliverable: 1800, burn_rate_tok_per_min: 750, effective_call_rate_pct: 80},
  };
  const {panel, modal, find, document} = harness(() => response(data));
  const html = panel.renderSummary(data);
  assert.ok(html.includes(ESCAPED));
  assert.ok(html.includes('width:75.000%') && html.includes('width:25.000%') && html.includes('width:50.000%'));
  assert.doesNotMatch(html, /<img|te-badge te-&lt;/);
  await panel.open();
  const content = find('content');
  assert.equal(content.querySelector('img'), null);
  assert.equal(content.querySelector('.te-score-badge').querySelector('strong').textContent, '87');
  for (const text of ['A 级', '排查失败调用', '预估可省 16.7%', '降低 Top-K', '继续观察',
    '83.3%', '1,200', '0.12×', '思考占比 40%', '75%', 'Window #4', '750 tok/min', '25%', '1,800 Token']) {
    assert.ok(content.textContent.includes(text), '缺少 ' + text);
  }
  for (const severity of ['high', 'medium', 'info']) {
    assert.ok(content.querySelector('.te-' + severity), '缺少级别 ' + severity);
  }
  assert.equal(content.querySelector('.te-bar')['aria-label'], '有效 900 Token，浪费 300 Token，2 次调用');
  assert.equal(find('callers-title').textContent, '功能模块效率');

  const firstModel = () => find('models').querySelector('tbody').querySelector('th').textContent.trim();
  const sort = key => find('sort-' + key);
  assert.ok(firstModel().startsWith(XSS));
  await sort('efficiency_score').emit('click');
  assert.ok(firstModel().startsWith('高消耗模型'));
  assert.equal(sort('efficiency_score').parentNode['aria-sort'], 'ascending');
  await sort('effective_token_ratio_pct').emit('click');
  assert.ok(firstModel().startsWith('高有效率模型'));
  await sort('avg_output_tok_per_sec').emit('click');
  assert.ok(firstModel().startsWith('高消耗模型'));
  await sort('avg_output_tok_per_sec').emit('click');
  assert.ok(firstModel().startsWith(XSS), '缺少速度的模型应保持在已知速度之后');
  await sort('total_tokens').emit('click');
  assert.ok(firstModel().startsWith('高消耗模型'));
  assert.equal(document.activeElement, sort('total_tokens'));
  assert.equal(modal().querySelector('img'), null);
});

test('旧请求和关窗后的响应不会覆盖当前窗口，Esc 和遮罩可关闭', async () => {
  const pending = new Map();
  const {panel, modal, find, requests, days, document, trigger} = harness(url =>
    new Promise(resolve => pending.set(url, resolve)));
  const opening = panel.open();
  assert.equal(panel.open(), opening);
  const switching = days(7).emit('click');
  assert.equal(requests[0].signal.aborted, true);
  pending.get(API + 7)(response({...empty, efficiency_score: {...empty.efficiency_score, summary: '7 天结果'}}));
  await switching;
  pending.get(API + 30)(response({...empty, efficiency_score: {...empty.efficiency_score, summary: '旧请求结果'}}));
  await opening;
  assert.match(find('content').textContent, /7 天结果/);
  assert.doesNotMatch(find('content').textContent, /旧请求结果/);

  const refresh = panel.refresh();
  await modal().emit('keydown', {key: 'Escape'});
  assert.equal(modal(), null);
  assert.equal(requests.at(-1).signal.aborted, true);
  assert.equal(document.activeElement, trigger);
  const lateResponse = pending.get(API + 7);
  const reopen = panel.open();
  lateResponse(response(empty));
  await refresh;
  await modal().emit('click', {clientX: 100, clientY: 100});
  assert.ok(modal(), '点击窗口内部不会关闭');
  await modal().emit('click', {clientX: 0, clientY: 0});
  assert.equal(modal(), null);
  pending.get(API + 30)(response(empty));
  await reopen;
  assert.equal(document.querySelectorAll('style').length, 1);
});

test('请求失败显示读取错误，刷新后可恢复', async () => {
  let attempts = 0;
  const {panel, find} = harness(() => ++attempts === 1 ? response({}, 503) : response(empty));
  await panel.open();
  assert.match(find('status').textContent, /无法读取 Token 使用效率/);
  assert.doesNotMatch(find('content').textContent, /暂无调用数据/);
  await panel.refresh();
  assert.equal(find('status').hidden, true);
  assert.match(find('content').textContent, /暂无调用数据/);
});
