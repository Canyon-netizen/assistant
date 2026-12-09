import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import { Element } from './helpers/workflow-dom.mjs';

const read = p => readFileSync(new URL('../' + p, import.meta.url), 'utf8');
const traceScript = read('js/chat-trace.js');

Element.prototype.insertBefore = function (node, before) {
  if (!before) return this.appendChild(node);
  node.remove();
  node.parentNode = this;
  const idx = this.children.indexOf(before);
  this.children.splice(idx >= 0 ? idx : this.children.length, 0, node);
  return node;
};
Object.defineProperty(Element.prototype, 'firstChild', {
  get() { return this.children[0] || null; },
});

function boot() {
  const document = { createElement: tag => new Element(tag) };
  const ctx = vm.createContext({
    document,
    performance: { now: () => 1000 },
    RAUtil: {
      escapeHtml: s => String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;'),
    },
  });
  ctx.window = ctx;
  vm.runInContext(traceScript, ctx);
  return { ChatTrace: ctx.ChatTrace, host: () => {
    const h = new Element('div');
    const content = new Element('div');
    content.className = 'message-content';
    h.appendChild(content);
    return h;
  } };
}

test('纯闲聊无思考无步骤时不渲染空调用链壳', () => {
  const { ChatTrace, host } = boot();
  const h = host();
  ChatTrace.restore(h, { role: 'assistant', content: '你好！', thinking: '' });
  assert.equal(h.querySelector('.chat-trace'), null);
});

test('实时思考与嵌套步骤统一渲染、自动折叠并安全转义', () => {
  const { ChatTrace, host } = boot();
  const h = host();
  const xss = '<img src=x onerror=bad()>';

  assert.equal(ChatTrace.updateThinking(h, '先分析问题\n' + xss, { live: true }), true);
  ChatTrace.upsertStep(h, { id: 'local_retrieval', kind: 'retrieval', label: '检索本地论文库', detail: 'RAG', status: 'running' });
  ChatTrace.upsertStep(h, { id: 'local_retrieval', kind: 'retrieval', label: '检索本地论文库', status: 'ok', summary: '命中 3 篇', duration_ms: 120 });
  ChatTrace.upsertStep(h, { id: 'web_search', kind: 'web_search', label: '联网检索', detail: xss, status: 'error', summary: '超时', hint: '请检查网络' });

  const trace = h.querySelector('.chat-trace');
  assert.ok(trace, '应挂载统一调用链节点');
  assert.equal(h.children[0], trace);
  assert.equal(h.children[1].className, 'message-content');

  const root = h.querySelector('.chat-trace-root');
  assert.equal(root.open, true);
  assert.equal(h.querySelector('.chat-trace-summary-text').textContent, '正在思考…');
  assert.equal(trace.querySelector('img'), null);
  assert.equal(h.querySelectorAll('.chat-trace-step').length, 2);

  ChatTrace.settle(h, { durationMs: 3420 });
  assert.equal(root.open, false);
  assert.match(h.querySelector('.chat-trace-summary-text').textContent, /已完成思考与 2 项调用 · 3\.4s/);
});

test('历史回放合并 thinking、execution_trace 与 tool_trace', () => {
  const { ChatTrace, host } = boot();
  const h = host();
  ChatTrace.restore(h, {
    role: 'assistant',
    content: '结论',
    thinking: '推理过程',
    duration_ms: 1500,
    execution_trace: [
      { id: 'local_retrieval', kind: 'retrieval', label: '检索本地论文库', status: 'ok', summary: '命中 2 篇', duration_ms: 85 },
    ],
    tool_trace: [
      { call_id: 'c1', label: '读取文件', arguments_preview: 'chat.py', ok: true, summary: '已读取', duration_ms: 12 },
    ],
  });
  const root = h.querySelector('.chat-trace-root');
  assert.equal(root.open, false);
  assert.equal(h.querySelectorAll('.chat-trace-step').length, 2);
  assert.match(h.querySelector('.chat-trace-summary-text').textContent, /已完成思考与 2 项调用 · 1\.5s/);
});

test('CLI 多步骤类型与多行命令输出安全渲染并自动折叠', () => {
  const { ChatTrace, host } = boot();
  const h = host();
  ChatTrace.upsertStep(h, { id: 'cli_process', kind: 'cli_stage', label: 'Codex CLI 处理', detail: 'gpt-6.2-sol', status: 'running' });
  ChatTrace.upsertStep(h, { id: 'cli_mcp', kind: 'mcp', label: '启动 MCP · zotero', status: 'ok', summary: 'ready' });
  ChatTrace.upsertStep(h, { id: 'cli_cmd', kind: 'command', label: '执行命令', detail: 'pytest -q', status: 'ok', summary: 'line1\n<script>bad()</script>', duration_ms: 42 });
  ChatTrace.upsertStep(h, { id: 'cli_plan', kind: 'plan', label: '更新执行计划', status: 'ok', summary: '• 步骤一\n✓ 步骤二' });
  ChatTrace.upsertStep(h, { id: 'cli_process', kind: 'cli_stage', label: 'Codex CLI 处理', status: 'ok', summary: '已完成（160 tok）', duration_ms: 1200 });

  assert.equal(h.querySelectorAll('.chat-trace-step').length, 4);
  const outputs = h.querySelectorAll('.chat-trace-output');
  assert.equal(outputs.length, 2);
  assert.equal(h.querySelector('script'), null);

  ChatTrace.settle(h, { durationMs: 1250 });
  assert.equal(h.querySelector('.chat-trace-root').open, false);
  assert.match(h.querySelector('.chat-trace-summary-text').textContent, /已完成 4 项调用 · 1\.3s/);
});
