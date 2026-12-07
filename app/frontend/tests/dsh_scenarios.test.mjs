import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import { readFileSync } from 'node:fs';
import { Element } from './helpers/workflow-dom.mjs';

import { ensureUtilInContext } from './helpers/load-util.mjs';
const read = path => readFileSync(new URL(path, import.meta.url), 'utf8');
const html = read('../index.html');
const shellCss = read('../css/research-shell.css');
const overhaulCss = read('../css/cursor-overhaul.css');

test('index.html 挂载 dsh-scenarios.js 且保留静态双 chip 契约', () => {
  assert.match(html, /<script src="\/static\/js\/dsh-scenarios\.js" defer><\/script>/);
  const empty = html.match(/<div class="empty-state" id="empty-state">[\s\S]*?\n {8}<\/div>/)?.[0] || '';
  assert.equal((empty.match(/class="suggestion-chip"/g) || []).length, 2);
});

test('CSS 保护 AR 徽章不被截断且零 !important', () => {
  assert.match(shellCss, /\.shell-conversation > button > span:not\(\.shell-autoresearch-badge\):not\(\.shell-pin-mark\)/);
  assert.doesNotMatch(overhaulCss, /!important/);
});

test('DshScenarios 挂载精选/科研/办公分类，持久化选择并保留用户草稿', () => {
  const document = new Element('document');
  document.innerHTML = '<body><div id="messages"><div class="empty-state" id="empty-state"><h2>你想研究什么？</h2><div class="suggestion-chips"></div></div></div><textarea id="input"></textarea></body>';
  document.readyState = 'complete';
  document.createElement = tag => new Element(tag);
  document.getElementById = id => document.querySelector('#' + id);

  const storage = new Map();
  const dispatched = [];
  const inputEl = document.getElementById('input');
  inputEl.dispatchEvent = ev => dispatched.push(ev.type);
  inputEl.focus = () => dispatched.push('focus');

  const window = {
    document,
    localStorage: { getItem: k => storage.get(k) ?? null, setItem: (k, v) => storage.set(k, v) },
    Event: class { constructor(type) { this.type = type; } },
    addEventListener: () => {},
  };
  window.window = window;

  vm.runInContext(read('../js/dsh-scenarios.js'), ensureUtilInContext(window));
  const api = window.DshScenarios;
  assert.ok(api);

  // 默认精选 4 张（2 科研 + 2 办公）
  const cardsDefault = document.querySelectorAll('.dsh-scenario-card');
  assert.equal(cardsDefault.length, 4);

  // 切换到科研与办公
  assert.equal(api.setCategory('research'), true);
  assert.equal(storage.get('ra_dsh_scenario_cat_v1'), 'research');
  const researchCards = document.querySelectorAll('.dsh-scenario-card');
  assert.equal(researchCards.length, 4);
  assert.ok(researchCards.some(c => c.dataset.scenarioId === 'lit_review'));

  assert.equal(api.setCategory('office'), true);
  assert.equal(storage.get('ra_dsh_scenario_cat_v1'), 'office');
  const officeCards = document.querySelectorAll('.dsh-scenario-card');
  assert.equal(officeCards.length, 4);
  assert.ok(officeCards.some(c => c.dataset.scenarioId === 'tech_report_docx'));

  // 空输入框直接填充
  api.applyScenario('tech_report_docx');
  assert.ok(inputEl.value.includes('专业方案'));
  assert.ok(dispatched.includes('input'));

  // 已有用户自定义草稿时保留草稿
  inputEl.value = '这是我自己的草稿内容';
  api.applyScenario('weekly_meeting_brief');
  assert.ok(inputEl.value.includes('周报'));
  assert.ok(inputEl.value.endsWith('这是我自己的草稿内容'));
});
