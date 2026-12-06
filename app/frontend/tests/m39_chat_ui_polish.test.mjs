import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';
const read = path => readFileSync(new URL(`../${path}`, import.meta.url), 'utf8');
const index = read('index.html');
const chat = read('js/chat.js');
const css = read('css/cursor-overhaul.css');

test('版本入口收纳在运行详情，更新脚本仍位于健康脚本之后', () => {
  assert.match(index, /health\.js" defer><\/script>\s*<script src="\/static\/js\/update\.js" defer>/);
  assert.doesNotMatch(index, /id="shell-app-version"/);
  assert.match(index, /<footer id="statusbar">[\s\S]*id="status-version"[\s\S]*?<\/footer>/);
});

test('首屏和新对话共用精简空态，统计不在对话区显示', () => {
  const empty = src => src.match(/<div class="empty-state" id="empty-state">[\s\S]*?\n {8}<\/div>/)?.[0];
  assert.ok(empty(index));
  assert.match(chat, /const defaultEmptyState = document\.getElementById\?\.\('empty-state'\)\?\.outerHTML/);
  assert.match(chat, /container\.innerHTML = defaultEmptyState/);
  assert.equal((empty(index).match(/onclick="useSuggestion\(this.dataset.prompt\)"/g) || []).length, 2);
  assert.doesNotMatch(empty(index), /stat-|empty-brand-mark/);
  assert.match(chat, /diagnostics\?\.addEventListener\('toggle',[\s\S]{0,110}if \(diagnostics\.open\) Chat\.loadWorkspaceStats\(\)/);
});

test('历史缓存按日期分组，筛选标题与预览，重复加载只绑定一次', async () => {
  const list = {innerHTML: ''};
  const filter = {value: '', dataset: {}, listeners: [], addEventListener(type, fn) { this.listeners.push(fn); }};
  const now = new Date();
  const earlier = new Date(now); earlier.setDate(earlier.getDate() - 3);
  const sessions = [
    {id: 'a', title: 'Alpha', updated_at: now.toISOString(), message_count: 4},
    {id: 'b', title: 'Beta', preview: 'needle', created_at: earlier.toISOString()},
    {id: 'c', title: 'Old', created_at: '2000-01-01'},
  ];
  const start = chat.indexOf('  let _historySessions =');
  const end = chat.indexOf('\n  /**', start);
  const context = vm.createContext({Date, Map, currentSessionId: 'a',
    el: id => id === 'history-list' ? list : filter,
    escapeHtml: value => String(value).replaceAll('<', '&lt;'), formatTime: value => value,
    fetch: async () => ({ok: true, json: async () => ({sessions})}),
  });
  vm.runInContext(chat.slice(start, end), context);
  await vm.runInContext('loadHistoryPanel()', context);
  for (const label of ['今天', '近 7 天', '更早']) assert.ok(list.innerHTML.includes(label));
  assert.match(list.innerHTML, /history-item-main[\s\S]*history-meta[\s\S]*<\/div>\s*<\/div>\s*<div class="history-actions">/);
  assert.match(list.innerHTML, /event.stopPropagation\(\); Chat.exportSession/);
  await vm.runInContext('loadHistoryPanel()', context);
  assert.equal(filter.listeners.length, 1);
  filter.value = 'NEEDLE'; filter.listeners[0]();
  assert.ok(list.innerHTML.includes('Beta'));
  assert.ok(!list.innerHTML.includes('Alpha'));
  filter.value = 'absent'; filter.listeners[0]();
  assert.match(list.innerHTML, /没有匹配的对话/);
});

test('历史操作脱离布局，标题单行截断，未知上下文隐藏轨道', () => {
  assert.doesNotMatch(css, /!important/);
  assert.match(css, /\.history-actions\s*\{[^}]*position:\s*absolute/);
  assert.match(css, /\.history-title\s*\{[^}]*white-space:\s*nowrap;[^}]*text-overflow:\s*ellipsis/);
  assert.match(css, /\.shell-version-pill/);
  assert.match(css, /\.update-toast\s*\{/);
  assert.match(css, /#token-counter\[data-state="unknown"\] \.cu-ctx-bar\s*\{\s*display:\s*none/);
});
