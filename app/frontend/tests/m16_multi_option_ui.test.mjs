import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import {Element} from './helpers/workflow-dom.mjs';

import { ensureUtilInContext } from './helpers/load-util.mjs';
const API = '/api/proposals';
const XSS = '<img src=x onerror="alert(1)">';
const SINGLE = 'single_model_diverse';
const PARALLEL = 'multi_model_parallel';
const source = readFileSync(new URL('../js/multi-option.js', import.meta.url), 'utf8');

function proposal(overrides = {}) {
  return {proposal_id: 'test-proposal', prompt: '如何设计消融实验？', preset: 'experiment', mode: SINGLE,
    created_at: '2026-12-01T08:00:00Z', total_tokens: 252, total_latency_ms: 240,
    selected_option_id: null, synthesized_result: null,
    options: [1, 2, 3].map(index => ({option_id: 'opt_' + index, index, title: '研究方案 ' + index,
      angle: '实验视角 ' + index, summary: '控制随机种子', steps: ['固定数据划分', '重复三次'],
      pros: ['容易复现'], cons: ['需额外算力'], effort_level: 'low', best_for: '前期筛选',
      draft_content: '记录预算和指标。', provider: 'ollama', model_name: 'mock-local',
      latency_ms: 240, tokens_used: 84, usage_source: 'estimated'})), ...overrides};
}

const synthesis = {title: '分阶段实验', summary: '先筛选再扩展', merged_content: '先固定随机种子，再补全消融。',
  rationale: '先节约预算，再补齐证据。', source_option_ids: ['opt_1', 'opt_3'], model_name: 'mock-local',
  latency_ms: 200, tokens_used: 110};

Object.defineProperty(Element.prototype, 'isConnected', {
  get() { return this.tag === 'document' || Boolean(this.parentNode?.isConnected); },
});
Element.prototype.focus = function () {
  let root = this;
  while (root.parentNode) root = root.parentNode;
  root.activeElement = this;
};
Element.prototype.showModal = function () { this.open = true; };
Element.prototype.close = function () { this.open = false; };
Element.prototype.dispatchEvent = function (event) { void this.emit(event.type, {bubbles: event.bubbles}); };

function harness(answer, draft = '如何设计消融实验？') {
  const document = new Element('document');
  document.innerHTML = '<head></head><body><textarea id="input"></textarea></body>';
  document.head = document.querySelector('head');
  document.body = document.querySelector('body');
  document.getElementById = id => document.querySelector('#' + id);
  document.createElement = tag => new Element(tag);
  const input = document.getElementById('input');
  input.value = draft;
  input.focus();
  const calls = [], toasts = [], copied = [], inputEvents = [];
  input.addEventListener('input', event => inputEvents.push(event.bubbles));
  const window = {Chat: {currentSession: () => 'session-1'}, showToast: message => toasts.push(message)};
  vm.runInContext(source, ensureUtilInContext({
    window, document, AbortController, Event, navigator: {clipboard: {writeText: async value => copied.push(value)}},
    fetch: async (url, init) => {
      const call = {url, method: init.method || 'GET', body: init.body ? JSON.parse(init.body) : undefined, signal: init.signal};
      calls.push(call);
      const data = await answer(call);
      return {ok: true, status: 200, json: async () => structuredClone(data)};
    },
  }));
  const el = id => document.getElementById('mo-' + id);
  const cards = () => el('options').querySelectorAll('.mo-card');
  const action = (node, name) => node.querySelectorAll('[data-mo-action]').find(item => item.dataset.moAction === name);
  return {studio: window.MultiOptionStudio, document, input, inputEvents, calls, toasts, copied, el, cards, action};
}

test('打开工作台时预填主输入，提交生成并渲染三张方案卡', async () => {
  const row = proposal();
  const h = harness(() => row);
  h.studio.open({projectId: 'lab-project', context: '只能用一张 GPU'});
  const modal = h.document.getElementById('multi-option-modal');
  assert.equal(modal.open, true);
  assert.equal(h.el('prompt').value, h.input.value);
  assert.equal(h.document.activeElement, h.el('prompt'));
  assert.equal(h.el('count').value, '3');
  h.el('preset').value = 'experiment';
  await h.el('form').emit('submit');
  assert.deepEqual({...h.calls[0], signal: undefined}, {url: API + '/generate', method: 'POST', signal: undefined,
    body: {prompt: h.input.value, preset: 'experiment', mode: SINGLE, num_options: 3, context: '只能用一张 GPU',
      project_id: 'lab-project', session_id: 'session-1'}});
  assert.equal(h.cards().length, 3);
  for (const [i, card] of h.cards().entries()) {
    assert.match(card.textContent, new RegExp('研究方案 ' + (i + 1)));
    assert.match(card.querySelector('ol').textContent, /重复三次/);
    assert.match(card.querySelector('.mo-pros').textContent, /容易复现/);
    assert.match(card.querySelector('.mo-cons').textContent, /需额外算力/);
    assert.equal(card.querySelector('.mo-token').textContent, '约 84 Token');
  }
  assert.match(h.el('totals').textContent, /252 Token.*已平摊/);
  assert.equal(h.el('synthesize').disabled, true);
  h.studio.close();
  assert.equal(h.document.getElementById('multi-option-modal'), null);
  assert.equal(h.document.activeElement, h.input);
  h.studio.open('明确传入的问题');
  assert.equal(h.el('prompt').value, '明确传入的问题');
  assert.equal(h.document.head.querySelectorAll('style').length, 1);
});

test('点击采纳会持久化、标记卡片并将后端 Markdown 回填对话', async () => {
  const row = proposal();
  const adoptedPrompt = '## 后端整理稿\n\n执行选中的方案。';
  const h = harness(call => call.url.endsWith('/select') ? {status: 'ok',
    proposal: {...row, selected_option_id: 'opt_2'}, selected_option: row.options[1], adopted_prompt: adoptedPrompt} : row);
  const adopted = [];
  h.studio.open(undefined, {onAdopt: (text, receipt) => adopted.push([text, receipt.selected_option.option_id])});
  await h.studio.generate();
  await h.action(h.cards()[1], 'adopt').emit('click');
  const select = h.calls[1];
  assert.equal(select.method, 'POST');
  assert.equal(select.url, API + '/test-proposal/select');
  assert.deepEqual(select.body, {option_id: 'opt_2', note: ''});
  assert.equal(h.input.value, adoptedPrompt);
  assert.deepEqual(h.inputEvents, [true]);
  assert.deepEqual(adopted, [[adoptedPrompt, 'opt_2']]);
  assert.match(h.toasts[0], /已采纳并填入对话/);
  assert.deepEqual(h.el('options').querySelectorAll('.is-adopted').map(card => card.dataset.optionId), ['opt_2']);
  await h.action(h.cards()[1], 'copy').emit('click');
  assert.match(h.copied[0], /## 研究方案 2[\s\S]*### 执行步骤[\s\S]*记录预算和指标。/);
  assert.equal(h.calls.length, 2);
});

test('勾选两张卡片可融合，终稿可采纳至对话', async () => {
  const h = harness(call => call.url.endsWith('/synthesize') ? {status: 'ok', synthesis} : proposal());
  h.studio.open();
  await h.studio.generate();
  for (const [index, count] of [[2, 1], [0, 2]]) {
    const checkbox = h.cards()[index].querySelector('[data-mo-check]');
    checkbox.checked = true;
    await checkbox.emit('change');
    assert.match(h.el('synthesize').textContent, new RegExp('\\(' + count + '\\)'));
    assert.equal(h.el('synthesize').disabled, count < 2);
    assert.equal(h.el('instruction').disabled, count < 2);
  }
  h.el('instruction').value = '优先控制算力';
  await h.el('synthesize').emit('click');
  assert.equal(h.calls[1].url, API + '/test-proposal/synthesize');
  assert.deepEqual(h.calls[1].body, {option_ids: ['opt_1', 'opt_3'], instruction: '优先控制算力'});
  const card = h.el('synthesis').querySelector('.mo-synthesis');
  assert.match(card.textContent, /融合终稿/);
  assert.match(card.textContent, /分阶段实验/);
  assert.ok(card.textContent.includes(synthesis.rationale));
  await h.action(card, 'adopt-synthesis').emit('click');
  assert.equal(h.input.value, '## 分阶段实验\n\n' + synthesis.merged_content);
  assert.match(h.el('synthesis').querySelector('.is-adopted').textContent, /已填入对话/);
});

test('并行模式提交明确选中的提供方，失败卡保留且不能采纳', async () => {
  const row = proposal({mode: PARALLEL});
  row.options = [{...row.options[0], provider: 'minimax_code', error: '连接超时'}, row.options[1]];
  const h = harness(() => row);
  h.studio.open();
  h.el('mode').value = PARALLEL;
  await h.el('mode').emit('change');
  assert.equal(h.el('providers').hidden, false);
  assert.equal(h.el('generate').disabled, true);
  const providers = h.el('providers').querySelectorAll('[data-mo-provider]');
  for (const input of providers.filter(input => ['minimax_code', 'ollama'].includes(input.value))) {
    input.checked = true;
    await input.emit('change');
  }
  assert.equal(h.el('count').value, '2');
  await h.el('form').emit('submit');
  assert.deepEqual(h.calls[0].body.models, [{provider: 'minimax_code', model: ''}, {provider: 'ollama', model: ''}]);
  assert.equal(h.calls[0].body.num_options, 2);
  assert.match(h.cards()[0].textContent, /连接超时/);
  assert.equal(h.action(h.cards()[0], 'adopt'), undefined);
  assert.equal(h.el('fusion').hidden, true);
});

test('问题、方案字段、属性及历史与融合内容按纯文本渲染', async () => {
  const row = proposal({prompt: XSS, synthesized_result: {...synthesis, title: XSS, merged_content: XSS}});
  const injectedId = 'opt_1" data-injected="yes';
  Object.assign(row.options[0], {option_id: injectedId, title: XSS, angle: XSS, summary: XSS,
    steps: [XSS], pros: [XSS], cons: [XSS], best_for: XSS, draft_content: XSS, model_name: XSS});
  const h = harness(call => call.url.startsWith(API + '/history') ? [row] : row, XSS);
  h.studio.open({projectId: 'project / 特殊'});
  assert.equal(h.el('prompt').value, XSS);
  assert.equal(h.el('prompt').querySelector('img'), null);
  await h.studio.generate();
  const first = h.cards()[0];
  assert.equal(first.querySelector('h3').textContent, XSS);
  assert.equal(first.querySelector('.mo-cons').querySelector('li').textContent, XSS);
  assert.equal(h.action(first, 'adopt').dataset.id, injectedId);
  assert.equal(first.querySelectorAll('[data-injected]').length, 0);
  assert.equal(first.querySelector('img'), null);
  assert.equal(h.el('synthesis').querySelector('img'), null);
  assert.equal(h.el('synthesis').querySelector('h3').textContent, XSS);
  await h.el('tab-history').emit('click');
  assert.equal(h.calls[1].url, API + '/history?project_id=project%20%2F%20%E7%89%B9%E6%AE%8A');
  assert.equal(h.el('history').querySelector('img'), null);
  assert.ok(h.el('history').textContent.includes(XSS));
  await h.action(h.el('history'), 'history').emit('click');
  assert.equal(h.el('history').hidden, true);
  assert.equal(h.el('prompt').value, XSS);
  assert.equal(h.cards().length, 3);
});

test('关闭后忽略仍在返回的旧请求', async () => {
  let respond;
  const pending = new Promise(resolve => { respond = resolve; });
  const h = harness(() => pending);
  h.studio.open('第一轮');
  const generating = h.studio.generate();
  h.studio.close();
  assert.equal(h.calls[0].signal.aborted, true);
  h.studio.open('第二轮');
  respond(proposal());
  await generating;
  assert.equal(h.el('prompt').value, '第二轮');
  assert.equal(h.cards().length, 0);
});
