import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import {Element, walk} from './helpers/workflow-dom.mjs';

const read = path => readFileSync(new URL('../' + path, import.meta.url), 'utf8');
const settings = read('components/settings.html')
  .replace(/<(style|script)\b[^>]*>[\s\S]*?<\/\1>/gi, '')
  .replace(/<!--[\s\S]*?-->/g, '');
const hasClass = (element, name) => element.className.split(/\s+/).includes(name);

function settingsDocument(extra = '') {
  const document = new Element('document');
  document.innerHTML = settings + extra;
  return document;
}

test('会话计数只更新编辑器标签，设置里的通用标签保持原样', async () => {
  // 设置在 DOM 中排在前面，重现全局 .tab.active 首先命中通用页的情况。
  const document = settingsDocument('<header id="tabbar"><button class="tab active">当前会话</button></header>');
  const tabbar = document.querySelector('#tabbar');
  const editorTab = tabbar.children[0];
  const generalTab = document.querySelector('.settings-tabs').children[0];
  document.querySelector = selector => {
    const compound = selector.match(/^(?:(#[\w-]+) )?\.tab\.active$/);
    if (!compound) return Element.prototype.querySelector.call(document, selector);
    const root = compound[1] ? Element.prototype.querySelector.call(document, compound[1]) : document;
    return root?.querySelectorAll('.tab').find(tab => hasClass(tab, 'active')) ?? null;
  };
  const window = {addEventListener() {}};
  const requests = [];
  vm.runInNewContext(read('js/chat.js'), {
    document, window, console,
    fetch: async url => {
      requests.push(url);
      return {json: async () => ({sessions: [{id: 'first'}, {id: 'second'}]})};
    },
  });
  await window.Chat.loadSessions();
  assert.deepEqual(requests, ['/api/chat/sessions']);
  assert.match(editorTab.textContent, /Composer· 2/);
  assert.equal(generalTab.textContent, '通用');
  assert.ok(hasClass(generalTab, 'active'));

  editorTab.remove();
  await window.Chat.loadSessions();
  assert.equal(generalTab.textContent, '通用');
});

test('设置内容区有八个独立面板，联网检索设置项归属独立 tab-web-search', () => {
  const modal = settingsDocument().querySelector('#settings-modal');
  const content = modal.querySelector('.settings-content');
  assert.deepEqual(content.children.map(panel => panel.id),
    ['tab-memory', 'tab-general', 'tab-llm', 'tab-web-search', 'tab-models', 'tab-im-bot', 'tab-shortcuts', 'tab-about']);
  assert.ok(content.children.every(panel => hasClass(panel, 'tab-panel')));
  assert.equal(content.querySelectorAll('.tab-panel').length, 8);
  const webSearch = content.querySelector('#tab-web-search');
  const llm = content.querySelector('#tab-llm');
  const searchControls = walk(modal).filter(node =>
    node.id === 'web-search-title' || node.id.startsWith('settings-web-search-'));
  for (const id of ['web-search-title', 'settings-web-search-enabled', 'settings-web-search-test-q']) {
    assert.ok(searchControls.some(control => control.id === id), id);
  }
  for (const control of searchControls) {
    assert.equal(webSearch.querySelector('#' + control.id), control, control.id);
    assert.equal(llm.querySelector('#' + control.id), null, control.id);
  }
});

test('设置关闭按钮独立于标签切换，通用页保留有样式的配置向导入口', () => {
  const modal = settingsDocument().querySelector('#settings-modal');
  const tabs = modal.querySelector('.settings-tabs');
  const close = tabs.querySelector('.settings-close-btn');
  assert.equal(close.parentElement, tabs);
  assert.equal(close.tag, 'button');
  assert.equal(close.type, 'button');
  assert.equal(close.onclick, 'closeSettings()');
  assert.equal(close['aria-label'], '关闭设置');
  assert.ok(!hasClass(close, 'tab'));
  assert.equal(close.dataset.tab, undefined);

  const row = modal.querySelector('#tab-general').querySelector('.settings-onboarding-row');
  assert.ok(hasClass(row, 'setting-row'));
  const onboarding = row.querySelector('.shell-button');
  assert.equal(onboarding.tag, 'button');
  assert.equal(onboarding.textContent, '重新运行开始设置');
  assert.equal(onboarding.onclick, 'closeSettings(); openOnboarding();');
});

test('博客卡片底部动作齐平，状态栏有全宽顶边框和独立层级', () => {
  const css = read('css/research-shell.css');
  const actions = css.match(/^\.shell-blog-actions\s*\{([^}]+)\}/m)[1];
  assert.match(actions, /margin-top:\s*auto;/);
  assert.match(actions, /padding-top:\s*6px;/);
  const statusbar = css.match(/#statusbar\s*\{([^}]+)\}/)[1];
  assert.match(statusbar, /grid-column:\s*1\s*\/\s*-1;/);
  assert.match(statusbar, /border-top:\s*1px solid var\(--border\);/);
  assert.match(statusbar, /background:\s*var\(--bg-surface, var\(--bg-elevated\)\);/);
  assert.match(statusbar, /position:\s*relative;/);
  assert.match(statusbar, /z-index:\s*var\(--z-sticky\);/);
});
