import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import { Element } from './helpers/workflow-dom.mjs';

const read = path => readFileSync(new URL('../' + path, import.meta.url), 'utf8');
const chatScript = read('js/chat.js');
const rawThinking = 'x < y，Array<T>，<script>示例</script>';
const response = (data, status = 200) => ({ ok: status < 400, status, json: async () => data });

// 工作流测试的 DOM 装置默认只支持尾部插入，思考块还需插到正文之前。
Object.defineProperty(Element.prototype, 'firstChild', { get() { return this.children[0] || null; } });
Element.prototype.insertBefore = function (node, before) {
  if (!before) return this.appendChild(node);
  assert.equal(before.parentNode, this);
  node.remove();
  node.parentNode = this;
  this.children.splice(this.children.indexOf(before), 0, node);
  return node;
};
const insertAdjacentHTML = Element.prototype.insertAdjacentHTML;
Element.prototype.insertAdjacentHTML = function (position, html) {
  if (position !== 'afterbegin') return insertAdjacentHTML.call(this, position, html);
  const parsed = new Element();
  parsed.innerHTML = html;
  const before = this.firstChild;
  for (const node of [...parsed.children]) this.insertBefore(node, before);
};

function boot(handler = () => {}) {
  const document = new Element('document');
  document.innerHTML = '<body><textarea id="input"></textarea><button id="btn-send"></button>' +
    '<select id="reasoning-select"><option value="default">默认</option></select>' +
    '<div id="messages"></div><button id="config-pill"><span id="config-pill-model">● 原模型</span></button>' +
    '<div id="config-panel" hidden><div id="config-model-list"></div><div id="config-tier-list"></div>' +
    '<div id="config-note"></div></div></body>';
  document.body = document.querySelector('body');
  document.getElementById = id => document.querySelector('#' + id);
  document.createElement = tag => new Element(tag);
  const calls = [], toasts = [];
  let openedSettings = 0, refreshed = 0;
  const ctx = vm.createContext({
    document, console, AbortController, TextDecoder, performance,
    addEventListener() {}, setTimeout() {}, clearTimeout() {},
    openSettings() { openedSettings++; },
    AgentHub: { refresh() { refreshed++; } },
    async fetch(url, options = {}) {
      const call = { url, method: options.method || 'GET', body: options.body && JSON.parse(options.body) };
      calls.push(call);
      return handler(call) ?? response({}, 404);
    },
  });
  ctx.window = ctx;
  vm.runInContext(read('js/util.js'), ctx);
  vm.runInContext(read('js/llm-runtime.js'), ctx);
  vm.runInContext(chatScript, ctx);
  const { Chat } = ctx;
  Chat.toast = (...args) => toasts.push(args);
  const el = document.getElementById;
  return {
    Chat, el, calls, toasts, openedSettings: () => openedSettings, refreshed: () => refreshed,
    models: () => el('config-model-list').querySelectorAll('[data-model]'),
    click: item => Chat.onConfigPanelClick({ target: item }),
  };
}

test('历史字段和 Markdown 行内思考都只转义一次', () => {
  const { Chat } = boot();
  const html = Chat.thinkingBlockHtml(rawThinking);
  assert.match(html, /x &lt; y/);
  assert.match(html, /Array&lt;T&gt;/);
  assert.match(html, /&lt;script&gt;示例&lt;\/script&gt;/);
  assert.doesNotMatch(html, /<script>|&amp;lt;/);
  const node = new Element();
  for (const markup of [html, Chat.md('<think>' + rawThinking + '</think>\n正文')]) {
    node.innerHTML = markup;
    assert.equal(node.querySelector('script'), null);
    assert.equal(node.querySelector('.thinking-content').textContent, rawThinking);
    assert.equal(node.querySelector('.thinking-preview').textContent.replace(/…$/, ''), rawThinking);
  }
  assert.equal(Chat.thinkingBlockHtml(' \n '), '');
});

test('实时思考更新同一个块，保留手动折叠并把新文本写入 pre', () => {
  const { Chat, el } = boot();
  const host = new Element();
  host.innerHTML = '<div class="harness-trace"></div><div class="message-content"><span>正文</span></div>';
  const messages = el('messages');
  messages.scrollHeight = 120;
  assert.equal(Chat.renderLiveThinking(host, ' ', { live: true }), false);
  assert.equal(Chat.renderLiveThinking(host, rawThinking, { live: true }), true);
  const block = host.querySelector('.thinking-live');
  assert.equal(block, host.querySelector('.message-content').firstChild);
  assert.equal(host.firstChild.className, 'harness-trace');
  assert.equal(block.open, true);
  assert.equal(block.querySelector('.thinking-label').textContent, '思考中…');
  assert.equal(block.querySelector('.thinking-preview').textContent, rawThinking);
  assert.equal(block.querySelector('script'), null);
  assert.equal(messages.scrollTop, 120);

  block.open = false;
  Chat.renderLiveThinking(host, rawThinking + '\n后续分析', { live: true });
  assert.equal(block.open, false);
  assert.equal(host.querySelector('.thinking-live'), block);
  assert.equal(host.querySelectorAll('.thinking-block').length, 1);
  assert.equal(block.querySelector('.thinking-content').textContent, rawThinking + '\n后续分析');
});

test('实际 SSE 正文首帧折叠思考，后续帧保留同一节点，done 使用累计内容', async () => {
  const thought = rawThinking + '\n补充分析';
  const lateThought = thought + '\n补充核对';
  const frames = [
    { type: 'web_search_started' },
    { type: 'thinking_delta', text: rawThinking },
    { type: 'thinking_delta', text: '\n补充分析' },
    { type: 'delta', text: '' },
    { type: 'delta', text: '回答' },
    { type: 'thinking_delta', text: '\n补充核对' },
    { type: 'delta', text: '正文' },
    { type: 'done', reply: '回答正文' },
  ];
  let next = 0, block;
  const saw = [];
  const h = boot(({ url }) => {
    if (url !== '/api/chat/stream') return;
    return { ok: true, body: { getReader: () => ({ read: async () => {
      const messages = h.el('messages');
      const details = messages.querySelector('.thinking-block');
      if (next === 2) block = details;
      if (next === 4 || next === 5 || next === 7) {
        saw.push([details === block, details?.open, details?.className.includes('thinking-live'),
          details?.querySelector('.thinking-label').textContent, details?.querySelector('pre').textContent,
          messages.querySelector('.stream-stage')?.textContent, messages.querySelector('.stream-reply').textContent]);
      }
      if (next === frames.length) return { done: true };
      const value = new TextEncoder().encode('data: ' + JSON.stringify(frames[next++]) + '\n\n');
      return { done: false, value };
    } }) } };
  });
  h.el('input').value = '请回答';
  await h.Chat.sendMessage();
  assert.deepEqual(saw, [
    [true, true, true, '思考中…', thought, undefined, ''],
    [true, false, false, `思考过程 · ${thought.length} 字`, thought, undefined, '回答'],
    [true, false, false, `思考过程 · ${lateThought.length} 字`, lateThought, undefined, '回答正文'],
  ]);
  const content = h.el('messages').querySelector('.assistant').querySelector('.message-content');
  assert.equal(content.querySelectorAll('.thinking-block').length, 1);
  assert.equal(content.querySelector('.thinking-live'), null);
  assert.equal(content.querySelector('.thinking-content').textContent, lateThought);
  assert.equal(content.querySelector('p').textContent, '回答正文');
});

test('done 的权威思考内容替换实时和行内思考块', async () => {
  const frames = [
    { type: 'thinking_delta', text: '临时分析' },
    { type: 'done', thinking: rawThinking, reply: '<think>重复一</think><thinking>重复二</thinking>答案' },
  ];
  const h = boot(({ url }) => {
    if (url !== '/api/chat/stream') return;
    return { ok: true, body: { getReader: () => ({ read: async () => {
      const frame = frames.shift();
      return frame
        ? { done: false, value: new TextEncoder().encode('data: ' + JSON.stringify(frame) + '\n\n') }
        : { done: true };
    } }) } };
  });
  h.el('input').value = '请回答';
  await h.Chat.sendMessage();
  const messages = h.el('messages');
  assert.equal(messages.querySelectorAll('.thinking-block').length, 1);
  assert.equal(messages.querySelector('.thinking-block').open, false);
  assert.equal(messages.querySelector('.thinking-content').textContent, rawThinking);
  assert.equal(messages.querySelector('script'), null);
  assert.equal(messages.querySelector('p').textContent, '答案');
});

const openAIStatus = { signed_in: true, auth_type: 'chatgpt', plan_type: 'pro', models: ['现用模型', '待选模型'] };
function openAI(post = response({ applied: 2 }), status = response(openAIStatus)) {
  let model = '现用模型';
  return boot(({ url, body }) => {
    if (url === '/api/settings/llm') return response({ provider: 'codex_cli', llm_model: model });
    if (url === '/api/auth/openai/status') return status;
    if (url === '/health') return response({ uptime_s: 20 });
    if (url === '/api/llm/status') return response({ configured_provider: 'codex_cli', model });
    if (url === '/settings') return {
      ...post,
      async json() {
        const data = await post.json();
        if (post.ok && data.applied > 0) model = body.llm_model;
        return data;
      },
    };
  });
}

test('OpenAI 面板读取可用模型并用已验证的保存响应切换模型', async () => {
  const h = openAI();
  await h.Chat.toggleConfigPanel(true);
  assert.deepEqual(h.models().map(item => item.dataset.model), ['现用模型', '待选模型']);
  assert.equal(h.models()[0]['aria-checked'], 'true');
  assert.match(h.models()[0].textContent, /使用中/);
  assert.match(h.el('config-note').textContent, /ChatGPT Pro.*点击模型立即切换并保存/);
  assert.equal(h.el('config-note').dataset.kind, undefined);
  assert.match(h.el('config-model-list').querySelector('[data-act]').textContent, /管理 OpenAI 账号/);
  await h.click(h.models()[1]);
  assert.deepEqual(h.calls.find(({ method }) => method === 'POST'),
    { url: '/settings', method: 'POST', body: { provider: 'codex_cli', llm_model: '待选模型' } });
  assert.equal(h.el('config-pill-model').textContent, '● 待选模型');
  assert.equal(h.el('config-panel').hidden, true);
  assert.deepEqual(h.toasts, [['已切换模型：待选模型']]);
  assert.equal(h.refreshed(), 1);
  await h.Chat.toggleConfigPanel(true);
  assert.equal(h.models()[1]['aria-checked'], 'true');
});

test('保存期间忽略重复点击，保存前发出的探测回包不会覆盖新模型', async () => {
  let resolveSave, resolveStatus;
  const h = boot(({ url }) => {
    if (url === '/api/settings/llm') return response({ provider: 'codex_cli', llm_model: '现用模型' });
    if (url === '/api/auth/openai/status') return response(openAIStatus);
    if (url === '/health') return response({ uptime_s: 20 });
    if (url === '/api/llm/status') {
      if (!resolveStatus) return new Promise(resolve => { resolveStatus = resolve; });
      return response({ configured_provider: 'codex_cli', model: '待选模型' });
    }
    if (url === '/settings') return new Promise(resolve => { resolveSave = resolve; });
  });
  await h.Chat.toggleConfigPanel(true);
  const poll = h.Chat.refreshHealth();
  await new Promise(resolve => setImmediate(resolve));
  const save = h.click(h.models()[1]);
  await h.click(h.models()[0]);
  assert.equal(h.calls.filter(({ method }) => method === 'POST').length, 1);
  resolveSave(response({ applied: 2 }));
  await save;
  resolveStatus(response({ configured_provider: 'codex_cli', model: '现用模型' }));
  await poll;
  assert.equal(h.el('config-pill-model').textContent, '● 待选模型');
});

for (const [caseName, reply, reason] of [
  ['HTTP 错误', response({ detail: '磁盘不可写' }, 500), /磁盘不可写/],
  ['applied 为 false', response({ applied: false }), /后端未确认/],
  ['applied 为 0', response({ applied: 0 }), /后端未确认/],
]) {
  test(`OpenAI 切换失败时保留原模型（${caseName}）`, async () => {
    const h = openAI(reply);
    await h.Chat.toggleConfigPanel(true);
    const item = h.models()[1];
    await h.click(item);
    assert.equal(item.disabled, false);
    assert.equal(h.el('config-panel').hidden, false);
    assert.equal(h.el('config-pill-model').textContent, '● 原模型');
    assert.equal(h.models()[0]['aria-checked'], 'true');
    assert.equal(h.toasts.length, 1);
    assert.match(h.toasts[0][0], reason);
    assert.equal(h.toasts[0][1], 'warn');
    assert.equal(h.refreshed(), 0);
  });
}

test('OpenAI 未登录或状态不可读时保留当前模型和登录入口', async () => {
  for (const status of [response({ signed_in: false, models: ['不可用'] }), response({}, 503)]) {
    const h = openAI(undefined, status);
    await h.Chat.toggleConfigPanel(true);
    assert.equal(h.models().length, 0);
    assert.match(h.el('config-model-list').textContent, /现用模型.*当前模型.*去设置登录 OpenAI 账号/);
    await h.click(h.el('config-model-list').querySelector('[data-act]'));
    assert.equal(h.openedSettings(), 1);
    assert.equal(h.el('config-panel').hidden, true);
  }
});

test('MiniMax 只显示自身非空模型，模型名安全转义且可直接保存', async () => {
  const h = boot(({ url }) => {
    if (url === '/api/settings/llm') return response({ provider: 'minimax_code', llm_model: 'MiniMax-A' });
    if (url === '/api/cli-agents/status') return response({ agents: [
      { provider: 'claude_code', model_names: ['其他 CLI 模型'] },
      { provider: 'minimax_code', model_names: ['MiniMax-A', '', '  ', null, rawThinking, 'MiniMax-A'] },
    ] });
    if (url === '/settings') return response({ applied: 2 });
    if (url === '/health') return response({ uptime_s: 20 });
    if (url === '/api/llm/status') return response({ configured_provider: 'minimax_code', model: rawThinking });
  });
  await h.Chat.toggleConfigPanel(true);
  const [current, candidate] = h.models();
  assert.deepEqual(h.models().map(item => item.dataset.model), ['MiniMax-A', rawThinking]);
  assert.equal(current['aria-checked'], 'true');
  assert.equal(candidate.dataset.provider, 'minimax_code');
  assert.equal(candidate.querySelector('script'), null);
  assert.equal(candidate.textContent, rawThinking);
  await h.click(candidate);
  assert.deepEqual(h.calls.find(({ method }) => method === 'POST')?.body, { provider: 'minimax_code', llm_model: rawThinking });
  assert.equal(h.el('config-pill-model').textContent, '● ' + rawThinking);
});

test('MiniMax 状态失败时仍可查看当前模型并进入设置', async () => {
  const h = boot(({ url }) => {
    if (url === '/api/settings/llm') return response({ provider: 'minimax_code', llm_model: 'MiniMax-A' });
    if (url === '/api/cli-agents/status') return response({}, 503);
  });
  await h.Chat.toggleConfigPanel(true);
  assert.equal(h.models().length, 0);
  assert.match(h.el('config-model-list').textContent, /MiniMax-A.*当前模型.*去设置/);
  await h.click(h.el('config-model-list').querySelector('[data-act]'));
  assert.equal(h.openedSettings(), 1);
});

test('每次开启读取最新 provider，Anthropic 和 Ollama 保留原行为', async () => {
  let provider = 'codex_cli';
  let resolveOpenAI;
  const h = boot(({ url }) => {
    if (url === '/api/settings/llm') return response({ provider, llm_model: '云端模型', ollama_model: '本地模型' });
    if (url === '/api/auth/openai/status') return new Promise(resolve => { resolveOpenAI = resolve; });
    if (url === '/api/llm/models') return response({ models: ['本地模型', '另一本地模型'] });
  });
  const oldRender = h.Chat.toggleConfigPanel(true);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(typeof resolveOpenAI, 'function');
  h.Chat.toggleConfigPanel(false);
  provider = 'anthropic';
  await h.Chat.toggleConfigPanel(true);
  resolveOpenAI(response(openAIStatus));
  await oldRender;
  assert.equal(h.models().length, 0);
  assert.match(h.el('config-model-list').textContent, /云端模型.*当前模型.*切换模型….*去设置/);
  assert.equal(h.el('config-note').dataset.kind, undefined);
  h.Chat.toggleConfigPanel(false);
  provider = 'ollama';
  await h.Chat.toggleConfigPanel(true);
  assert.equal(h.calls.filter(({ url }) => url === '/api/settings/llm').length, 3);
  assert.deepEqual(h.models().map(item => item.dataset.model), ['本地模型', '另一本地模型']);
  assert.equal(h.el('config-note').dataset.kind, 'warn');
  assert.match(h.el('config-note').textContent, /不能仅凭档位确认思考深度/);
  await h.click(h.models()[1]);
  assert.equal(h.openedSettings(), 1);
  assert.equal(h.el('config-panel').hidden, true);
  assert.equal(h.calls.some(call => call.method === 'POST'), false);
});

test('设置的 hidden 规则覆盖 flex，检测按钮保持一个分组', () => {
  const html = read('components/settings.html');
  const css = read('css/settings.css');
  assert.match(css, /\.llm-status\[hidden\],\s*#settings-modal \[hidden\]\s*\{\s*display: none !important;/);
  assert.match(css, /\.llm-hidden\s*\{\s*display: none !important;/);
  assert.match(html, /<span class="llm-hint-actions">\s*<button[^>]+data-llm-action="test-current"[^>]*>[^<]*<\/button>\s*<button[^>]+data-llm-action="refresh-status"[^>]*>[^<]*<\/button>\s*<\/span>/);
});

test('M25 交付文件统一使用 LF', () => {
  for (const path of ['components/settings.html', 'css/settings.css', 'js/chat.js', 'css/cursor-overhaul.css',
    'tests/m25_streaming_thinking_and_model_picker.test.mjs']) {
    assert.doesNotMatch(read(path), /\r/, path);
  }
});
