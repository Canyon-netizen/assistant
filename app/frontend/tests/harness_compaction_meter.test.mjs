import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';

const read = (p) => readFileSync(new URL(`../${p}`, import.meta.url), 'utf8');
const chatSrc = read('js/chat.js');
const papersSrc = read('js/papers.js');
const indexHtml = read('index.html');

function makeNode(id, tag = 'div') {
  return {
    id,
    tagName: tag.toUpperCase(),
    className: '',
    hidden: false,
    disabled: false,
    value: '',
    textContent: '',
    innerHTML: '',
    style: {},
    attrs: {},
    children: [],
    setAttribute(k, v) {
      this.attrs[k] = String(v);
      if (k === 'hidden') this.hidden = true;
    },
    removeAttribute(k) {
      delete this.attrs[k];
      if (k === 'hidden') this.hidden = false;
    },
    hasAttribute(k) {
      return k === 'hidden' ? Boolean(this.hidden) : k in this.attrs;
    },
    querySelector(sel) {
      if (sel === '.cu-ctx-text') return this._text || (this._text = makeNode(`${id}-t`, 'span'));
      if (sel === '.cu-ctx-fill') return this._fill || (this._fill = makeNode(`${id}-f`, 'i'));
      if (sel === '.compaction-banner-restore') return this._restore || null;
      return null;
    },
    querySelectorAll() {
      return [];
    },
    appendChild(child) {
      this.children.push(child);
      return child;
    },
    insertBefore(child) {
      this.children.unshift(child);
      return child;
    },
    addEventListener() {},
    remove() {},
  };
}

test('index.html 保留原有 ctx-pop ID 并新增压缩与用量明细槽位', () => {
  for (const id of [
    'token-counter', 'ctx-pop', 'ctx-pop-pct', 'ctx-pop-fill', 'ctx-pop-note',
    'ctx-pop-msgs', 'ctx-pop-used', 'ctx-pop-left', 'ctx-pop-src', 'ctx-pop-close',
    'ctx-pop-compacted-row', 'ctx-pop-saved-row', 'ctx-pop-usage-group',
    'ctx-pop-compact-focus', 'ctx-pop-compact-btn', 'ctx-pop-clear-compact-btn',
  ]) {
    assert.match(indexHtml, new RegExp(`id="${id}"`), `缺少 #${id}`);
  }
});

test('renderContextUsage 与 _renderCtxPop 支持压缩状态与上轮精确用量展示', () => {
  const nodes = new Map();
  const getEl = (id) => {
    if (!nodes.has(id)) nodes.set(id, makeNode(id));
    return nodes.get(id);
  };
  getEl('ctx-pop').hidden = false;

  const start = chatSrc.indexOf('  const CTX_IDS =');
  const end = chatSrc.indexOf('  function _onCtxPopClick', start);
  const ctx = vm.createContext({
    el: getEl,
    currentSessionId: 's-demo',
    escapeHtml: (v) => String(v ?? ''),
    document: { createElement: (tag) => makeNode('dyn', tag) },
    fetch: async () => ({ ok: true, json: async () => ({ status: 'ok' }) }),
    setTimeout,
    clearTimeout,
  });
  vm.runInContext(chatSrc.slice(start, end), ctx);

  const state = ctx.renderContextUsage(12000, 32768, {
    messageCount: 14,
    activeMessageCount: 6,
    maxTokensSource: 'config',
    maxTokensNote: '按配置窗口',
    pressureState: 'normal',
    compaction: {
      active: true,
      shadowed_count: 8,
      saved_tokens: 9500,
    },
    lastUsage: {
      input_tokens: 4200,
      output_tokens: 680,
      cache_read_tokens: 2100,
      reasoning_tokens: 320,
    },
  });

  assert.equal(state, 'normal');
  assert.match(getEl('token-counter').querySelector('.cu-ctx-text').textContent, /已压缩/);
  assert.equal(getEl('ctx-pop-compacted-row').hidden, false);
  assert.equal(getEl('ctx-pop-compacted').textContent, '前 8 条已折叠');
  assert.equal(getEl('ctx-pop-saved-row').hidden, false);
  assert.equal(getEl('ctx-pop-usage-group').hidden, false);
  assert.match(getEl('ctx-pop-last-io').textContent, /4\.2k \/ 680/);
  assert.match(getEl('ctx-pop-last-cache').textContent, /缓存 2\.1k/);
  assert.equal(getEl('ctx-pop-clear-compact-btn').hidden, false);
});

test('compactCurrentSession 与 clearCurrentCompaction 调用对应压缩/恢复端点', async () => {
  const calls = [];
  const nodes = new Map();
  const getEl = (id) => {
    if (!nodes.has(id)) nodes.set(id, makeNode(id));
    return nodes.get(id);
  };
  getEl('ctx-pop-compact-focus').value = '保留实验结论';

  const start = chatSrc.indexOf('  const CTX_IDS =');
  const end = chatSrc.indexOf('  function _onCtxPopClick', start);
  const ctx = vm.createContext({
    el: getEl,
    currentSessionId: 's-123',
    escapeHtml: (v) => String(v ?? ''),
    document: { createElement: (tag) => makeNode('dyn', tag) },
    fetch: async (url, init = {}) => {
      calls.push({ url, method: init.method || 'GET', body: init.body || '' });
      if (url.endsWith('/compact') && init.method === 'POST') {
        return {
          ok: true,
          json: async () => ({
            status: 'ok',
            compacted: true,
            checkpoint: { shadowed_count: 4, saved_tokens: 3000, summary: '摘要内容' },
            session: { compaction: { active: { shadowed_count: 4, saved_tokens: 3000, summary: '摘要内容' } } },
          }),
        };
      }
      if (url.endsWith('/compact') && init.method === 'DELETE') {
        return { ok: true, json: async () => ({ status: 'ok', session: { compaction: { active: null } } }) };
      }
      return { ok: true, json: async () => ({ status: 'ok', token_count: 100, max_tokens: 32768 }) };
    },
    setTimeout,
    clearTimeout,
  });
  vm.runInContext(chatSrc.slice(start, end), ctx);

  await ctx.compactCurrentSession();
  assert.equal(calls[0].url, '/api/chat/sessions/s-123/compact');
  assert.equal(calls[0].method, 'POST');
  assert.match(calls[0].body, /保留实验结论/);
  assert.equal(getEl('messages').children.length, 1);

  await ctx.clearCurrentCompaction();
  assert.ok(calls.some((c) => c.url === '/api/chat/sessions/s-123/compact' && c.method === 'DELETE'));
});

test('papers.js 斜杠命令目录包含内置 /compact', () => {
  assert.match(papersSrc, /name:\s*'compact'/);
  assert.match(papersSrc, /非破坏性压缩前序上下文/);
});
