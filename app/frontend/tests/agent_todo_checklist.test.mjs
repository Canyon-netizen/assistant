import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const chatSrc = fs.readFileSync(new URL('../js/chat.js', import.meta.url), 'utf8');

function extractRenderAgentTodos() {
  const start = chatSrc.indexOf('  function renderAgentTodos(');
  const end = chatSrc.indexOf('\n  function renderCitationAudit(', start);
  assert.ok(start !== -1 && end !== -1, 'renderAgentTodos must exist in chat.js');
  return chatSrc.slice(start, end);
}

function makeDom() {
  function makeEl(tag) {
    const node = {
      tagName: String(tag).toUpperCase(),
      className: '',
      dataset: {},
      children: [],
      open: false,
      _text: '',
      get textContent() {
        return this.children.length ? this.children.map(c => c.textContent).join('') : this._text;
      },
      set textContent(v) {
        this._text = String(v ?? '');
        if (this._text === '') this.children = [];
      },
      append(...items) {
        for (const item of items) {
          item.parentNode = this;
          this.children.push(item);
        }
      },
      appendChild(item) {
        item.parentNode = this;
        this.children.push(item);
        return item;
      },
      insertBefore(item, ref) {
        item.parentNode = this;
        const idx = ref ? this.children.indexOf(ref) : -1;
        if (idx >= 0) this.children.splice(idx, 0, item);
        else this.children.push(item);
        return item;
      },
      remove() {
        if (!this.parentNode) return;
        this.parentNode.children = this.parentNode.children.filter(c => c !== this);
      },
      querySelector(selector) {
        const cls = selector.startsWith('.') ? selector.slice(1) : '';
        for (const child of this.children) {
          if (cls && child.className.split(/\s+/).includes(cls)) return child;
          const nested = child.querySelector(selector);
          if (nested) return nested;
        }
        return null;
      },
    };
    return node;
  }
  return {
    document: { createElement: makeEl },
    makeEl,
  };
}

test('renderAgentTodos 实时更新执行清单、防 XSS 注入并支持空清单移除', () => {
  const { document, makeEl } = makeDom();
  const host = makeEl('div');
  const content = makeEl('div');
  content.className = 'message-content';
  host.appendChild(content);

  const context = vm.createContext({
    document,
    currentAiMsg: host,
    toolTraces: new WeakMap(),
    updateToolTraceSummary() {},
  });
  vm.runInContext(extractRenderAgentTodos(), context);

  context.renderAgentTodos({
    todos: [
      { id: '1', content: '检索工作区', status: 'completed' },
      { id: '2', content: '<img src=x onerror=alert(1)>', status: 'in_progress' },
      { id: '3', content: '运行验证', status: 'pending' },
    ],
  }, host);

  const card = host.querySelector('.agent-todo-card');
  assert.ok(card);
  assert.equal(host.children[0], card);
  assert.equal(card.querySelector('.agent-todo-summary').textContent, '执行计划 · 已完成 1 / 共 3 项');
  assert.equal(card.querySelector('.agent-todo-list').children.length, 3);
  assert.equal(card.querySelector('.agent-todo-list').children[1].dataset.status, 'in_progress');
  assert.equal(card.querySelector('img'), null);

  context.renderAgentTodos({ todos: [] }, host);
  assert.equal(host.querySelector('.agent-todo-card'), null);
});
