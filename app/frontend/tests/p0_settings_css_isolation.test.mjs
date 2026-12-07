import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import {Element, walk} from './helpers/workflow-dom.mjs';

const read = path => readFileSync(new URL('../' + path, import.meta.url), 'utf8');
const settings = read('components/settings.html');
const searchSource = read('js/settings-search.js');
const hiddenAttr = 'data-search-hidden';

function splitSelectors(list) {
  const selectors = [];
  let depth = 0;
  let start = 0;
  for (const token of list.matchAll(/"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|[(),\[\]]/g)) {
    const [char] = token;
    if (char === '(' || char === '[') depth++;
    if (char === ')' || char === ']') depth--;
    if (char === ',' && depth === 0) {
      selectors.push(list.slice(start, token.index).trim());
      start = token.index + 1;
    }
  }
  selectors.push(list.slice(start).trim());
  return selectors;
}

function styleRules(css) {
  // 跟踪外层块，检查媒体查询内的选择器并跳过整组动画帧。
  const blocks = [];
  const rules = [];
  const source = css.replace(/\/\*[\s\S]*?\*\//g, '');
  let start = 0;
  for (const token of source.matchAll(/"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|[{};]/g)) {
    if (token[0] === '{') {
      const prelude = source.slice(start, token.index).trim();
      const inKeyframes = blocks.at(-1)?.inKeyframes || /^@(?:-\w+-)?keyframes\b/i.test(prelude);
      const rule = !inKeyframes && !prelude.startsWith('@')
        ? {selectors: splitSelectors(prelude), body: ''} : null;
      if (rule) rules.push(rule);
      blocks.push({inKeyframes, rule, bodyStart: token.index + 1});
    } else if (token[0] === '}') {
      const block = blocks.pop();
      if (block?.rule) block.rule.body = source.slice(block.bodyStart, token.index);
    } else if (token[0] !== ';') {
      continue;
    }
    start = token.index + 1;
  }
  return rules;
}

test('cursor tab rules are confined to the workbench tab bar', () => {
  const selectors = styleRules(read('css/cursor.css')).flatMap(rule => rule.selectors)
    .map(selector => selector.replace(/\s*>\s*/g, ' > '));
  assert.deepEqual(selectors.filter(selector => /^\.tab(?![\w-])/.test(selector)), []);
  for (const selector of ['#tabbar > .tab', '#tabbar > .tab:hover', '#tabbar > .tab.active']) {
    assert.ok(selectors.includes(selector), selector);
  }
});

test('settings CSS is scoped, has one warning rule per selector, and preserves layout contracts', () => {
  assert.doesNotMatch(settings, /<style\b/i, 'settings.html should not inline <style>');
  assert.match(read('index.html'), /<link\s+rel="stylesheet"\s+href="\/static\/css\/settings\.css">/);
  const style = read('css/settings.css');
  assert.ok(style, 'Missing settings styles');
  const rules = styleRules(style);
  const selectors = rules.flatMap(rule => rule.selectors);
  assert.deepEqual(selectors.filter(selector => !/^#settings-modal(?![\w-])/.test(selector)), []);

  const bodies = suffix => rules.filter(rule => rule.selectors.includes('#settings-modal ' + suffix))
    .map(rule => rule.body);
  for (const [selector, declaration] of [
    ['.llm-status.warn', /(?:^|;)\s*border-left-color:\s*var\(\s*--warning\s*\)\s*(?=;|$)/],
    ['.llm-status.warn .llm-dot', /(?:^|;)\s*background:\s*var\(\s*--warning\s*\)\s*(?=;|$)/],
  ]) {
    const matches = bodies(selector);
    assert.equal(matches.length, 1, selector);
    assert.match(matches[0], declaration, selector);
  }
  assert.doesNotMatch(style, /var\(\s*--warn\s*[,)]/);

  assert.match(bodies('[data-search-hidden="true"]').join(';'), /(?:^|;)\s*display\s*:\s*none\s*!\s*important\s*(?=;|$)/);
  const reasoning = bodies('#settings-reasoning.reasoning-select').join(';');
  assert.match(reasoning, /(?:^|;)\s*width\s*:\s*100%\s*(?=;|$)/);
  assert.match(reasoning, /(?:^|;)\s*max-width\s*:\s*none\s*(?=;|$)/);

  const modalGrid = bodies('.settings-modal').join(';');
  assert.match(modalGrid, /(?:^|;)\s*display\s*:\s*grid\s*(?=;|$)/);
  assert.match(modalGrid, /grid-template-areas\s*:/);

  const chipRow = bodies('.llm-chip-row').join(';');
  assert.match(chipRow, /(?:^|;)\s*display\s*:\s*flex\s*(?=;|$)/);
  assert.match(chipRow, /(?:^|;)\s*gap\s*:\s*8px\s*(?=;|$)/);
  assert.ok(bodies('.llm-chip').length >= 1, '#settings-modal .llm-chip rule must exist');

  const statusText = bodies('.llm-status-text').join(';');
  assert.match(statusText, /(?:^|;)\s*flex-direction\s*:\s*column\s*(?=;|$)/);
  assert.ok(bodies('.provider-grid').length >= 1, '#settings-modal .provider-grid rule must exist');
});

function hasClass(element, name) {
  return element.className.split(/\s+/).includes(name);
}

function selectorMatches(element, selector) {
  // 设置搜索使用标签、ID、类名和后代选择器。
  const parts = selector.trim().split(/\s+/);
  const matches = (node, part) => {
    if (part.startsWith('#')) return node.id === part.slice(1);
    if (part.startsWith('.')) return part.slice(1).split('.').every(name => hasClass(node, name));
    return node.tag === part;
  };
  if (!matches(element, parts.pop())) return false;
  let parent = element.parentElement;
  while (parts.length) {
    const part = parts.pop();
    while (parent && !matches(parent, part)) parent = parent.parentElement;
    if (!parent) return false;
    parent = parent.parentElement;
  }
  return true;
}

function makeDocument() {
  const markup = settings.replace(/<!--[\s\S]*?-->|<(style|script)\b[^>]*>[\s\S]*?<\/\1>/gi, '');
  const document = new Element('document');
  document.innerHTML = `
    <head></head><body>
      <header id="tabbar"><button class="tab active">主标签</button></header>
      <div class="tab-panel active" id="ext-panel"><div class="setting-row" id="ext-row">外部设置行 推理</div></div>
      ${markup}
    </body>`;

  function adapt(element) {
    const matches = (node, list) => list.split(',').some(selector => selectorMatches(node, selector));
    element.querySelectorAll = selector => walk(element).filter(node => matches(node, selector));
    element.closest = selector => {
      for (let node = element; node; node = node.parentElement) {
        if (matches(node, selector)) return node;
      }
      return null;
    };
    element.contains = node => node === element || walk(element).includes(node);
    element.getAttribute = name => {
      assert.equal(name, hiddenAttr);
      return element.dataset.searchHidden ?? null;
    };
    element.removeAttribute = name => {
      assert.equal(name, hiddenAttr);
      delete element.dataset.searchHidden;
    };
    element.classList.contains = name => hasClass(element, name);
    element.classList.toggle = (name, force = !hasClass(element, name)) => {
      if (force) element.classList.add(name);
      else element.classList.remove(name);
      return force;
    };
    return element;
  }

  [document, ...walk(document)].forEach(adapt);
  document.getElementById = id => document.querySelector('#' + id);
  document.createElement = tag => adapt(new Element(tag));
  document.head = document.querySelector('head');
  document.body = document.querySelector('body');
  return document;
}

test('settings component retains the search, preference and tab IDs', () => {
  const document = makeDocument();
  for (const id of [
    'settings-modal', 'settings-search', 'settings-search-bar', 'settings-search-clear', 'settings-font-size',
    'settings-font-family', 'settings-reasoning', 'settings-paper-budget', 'settings-cli-model-picker',
    'settings-cli-model-chips', 'settings-cli-model-clear', 'settings-cli-provider-group',
    'settings-cli-rescan', 'settings-cli-scan-empty', 'settings-pi-install-cmd', 'settings-pi-install-copy',
    'tab-general', 'tab-llm',
    'tab-models', 'tab-memory', 'tab-im-bot', 'tab-shortcuts', 'tab-about',
  ]) {
    assert.ok(document.getElementById(id), `Missing #${id}`);
  }
});

test('settings search leaves inline display to the component', () => {
  assert.doesNotMatch(searchSource, /\.\s*style\s*(?:\.\s*display\b|\[\s*['"]display['"]\s*\])/);
});

test('matching, no results and clearing search only change settings search state', () => {
  const document = makeDocument();
  const byId = document.getElementById;
  const modal = byId('settings-modal');
  const general = byId('tab-general');
  const llm = byId('tab-llm');
  const reasoning = byId('settings-reasoning').closest('.setting-row');
  const budget = byId('settings-paper-budget-row');
  const generalRow = byId('settings-font-size').closest('.setting-row');
  const panels = modal.querySelectorAll('.tab-panel');
  const units = modal.querySelectorAll('.setting-row, .sg-group, .sg-checkbox-row, .sl-group, .sl-slider-row, .shortcut-table tbody tr, .about-info');
  const tabs = modal.querySelectorAll('.settings-tabs .tab');
  const externals = [document.querySelector('#tabbar .tab'), byId('ext-panel'), byId('ext-row')];
  const snapshot = nodes => nodes.map(node => ({
    className: node.className, dataset: {...node.dataset}, style: {...node.style},
  }));
  const externalBefore = snapshot(externals);
  budget.style.display = 'none';
  const displayBefore = [...panels, ...units].map(node => node.style.display);
  const assertIsolation = empty => {
    assert.deepEqual(snapshot(externals), externalBefore);
    assert.deepEqual([...panels, ...units].map(node => node.style.display), displayBefore);
    assert.equal(empty.style.display, undefined, 'Empty state must use attributes and classes');
  };
  const isHidden = node => node.getAttribute(hiddenAttr);
  const isActive = node => node.classList.contains('active');
  const isHit = node => node.classList.contains('search-hit');

  const window = {};
  vm.runInNewContext(searchSource, {document, window, getComputedStyle: () => ({display: 'flex'})},
    {filename: 'settings-search.js'});

  llm.setAttribute(hiddenAttr, 'true');
  reasoning.setAttribute(hiddenAttr, 'true');
  window.applySettingsSearch('推理');
  const empty = byId('settings-search-empty');
  assert.ok(modal.contains(empty));
  assert.deepEqual(panels.filter(isActive), [llm]);
  assert.equal(isHidden(llm), null);
  assert.equal(isHidden(general), 'true');
  assert.ok(isHit(reasoning));
  assert.equal(isHidden(reasoning), null);
  for (const row of [generalRow, budget]) {
    assert.equal(isHidden(row), 'true');
    assert.ok(!isHit(row));
  }
  assertIsolation(empty);

  const noMatch = '绝不存在的关键词xyz999';
  const clearMethods = [window.clearSettingsSearch, () => window.applySettingsSearch('')];
  for (const clear of clearMethods) {
    window.applySettingsSearch(noMatch);
    for (const panel of panels) {
      assert.equal(isHidden(panel), 'true', panel.id);
      assert.ok(!isActive(panel), panel.id);
    }
    for (const unit of units) {
      assert.equal(isHidden(unit), 'true', unit.id || unit.className);
      assert.ok(!isHit(unit), unit.id || unit.className);
    }
    assert.ok(empty.classList.contains('is-visible'));
    assert.equal(isHidden(empty), null);
    assertIsolation(empty);

    clear();
    for (const element of [...panels, ...units]) {
      assert.equal(isHidden(element), null, element.id || element.className);
      assert.ok(!isHit(element), element.id || element.className);
    }
    assert.equal(isHidden(empty), 'true');
    assert.ok(!empty.classList.contains('is-visible'));
    assert.deepEqual(panels.filter(isActive), [general]);
    assert.deepEqual(tabs.filter(isActive).map(tab => tab.dataset.tab), ['general']);
    assert.ok(tabs.every(tab => !tab.classList.contains('search-dim')));
    assertIsolation(empty);
  }
});
