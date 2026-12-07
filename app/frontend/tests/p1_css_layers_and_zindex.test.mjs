import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

const read = path => readFileSync(new URL(path, import.meta.url), 'utf8');
const stripComments = source => source.replace(/\/\*[\s\S]*?\*\//g, ' ');
const css = name => stripComments(read('../css/' + name + '.css'));
const workbenches = [
  'paper-ui', 'reading-workbench', 'ideation-workbench', 'files-index',
  'submission-rebuttal', 'task-reviews',
];
const auditedCss = [
  'chat-blocks', 'studio-host', 'settings', 'cursor-overhaul', 'research-shell', 'v2-workspace', ...workbenches,
];
const layerOrder = 'reset, tokens, base, components, workbenches, overrides';

// 扫描结构符号，跳过字符串内的花括号和分号。
function cssBlocks(source, file) {
  const stack = [];
  const blocks = [];
  let start = 0;
  for (const { 0: token, index } of source.matchAll(/"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|[{};]/g)) {
    if (token === '{') {
      const block = { head: source.slice(start, index).trim(), start: index + 1, depth: stack.length };
      stack.push(block);
      start = index + 1;
    } else if (token === '}') {
      assert.ok(stack.length, file + ' has an unmatched closing brace');
      const block = stack.pop();
      blocks.push({ ...block, body: source.slice(block.start, index) });
      start = index + 1;
    } else if (token === ';') {
      start = index + 1;
    }
  }
  assert.equal(stack.length, 0, file + ' has an unclosed block');
  return blocks;
}

function wrappedInLayer(source, file, name) {
  const blocks = cssBlocks(source, file);
  assert.deepEqual(blocks.filter(block => block.depth === 0).map(block => block.head),
    ['@layer ' + name], file + ' must wrap its rules in the layer');
  return blocks;
}

function selectors(head) {
  // 只在选择器列表顶层拆分，保留 :is() 等函数中的逗号。
  const parts = [];
  let depth = 0;
  let start = 0;
  for (const { 0: token, index } of head.matchAll(/"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|[()[\],]/g)) {
    if (token === '(' || token === '[') depth++;
    if (token === ')' || token === ']') depth--;
    if (token === ',' && depth === 0) {
      parts.push(head.slice(start, index).trim());
      start = index + 1;
    }
  }
  parts.push(head.slice(start).trim());
  return parts;
}

function idSpecificity(selector) {
  let normalized = selector.replace(/"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|\[[^\]]*\]/g, '');
  const idCount = part => (part.match(/#[\w-]+/g) ?? []).length;
  // 各分支独立匹配，:is()、:not()、:has() 只采用最强分支的权重。
  const group = /:(is|not|has|where)\(([^()]*)\)/g;
  let reduced;
  do {
    reduced = normalized.replace(group, (_, name, branches) =>
      name === 'where' ? '' : ' #id'.repeat(Math.max(...selectors(branches).map(idCount))));
    if (reduced === normalized) break;
    normalized = reduced;
  } while (true);
  return idCount(normalized);
}

test('index.html preserves the cascade order and keeps styles external', () => {
  const order = css('layers').match(/@layer\s+([^;{}]+);/)?.[1];
  assert.equal(order?.split(',').map(name => name.trim()).join(', '), layerOrder);

  const html = read('../index.html').replace(/<!--[\s\S]*?-->/g, '');
  const stylesheets = [...html.matchAll(/<link\b[^>]*>/gi)]
    .map(([tag]) => Object.fromEntries([...tag.matchAll(/\s(rel|href)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))/gi)]
      .map(([, key, double, single, bare]) => [key.toLowerCase(), double ?? single ?? bare])))
    .filter(({ rel }) => rel?.toLowerCase().split(/\s+/).includes('stylesheet'))
    .map(({ href }) => href);
  assert.equal(stylesheets[0], '/static/css/layers.css');
  for (const name of ['chat-blocks', 'studio-host', 'settings']) {
    const href = '/static/css/' + name + '.css';
    assert.equal(stylesheets.filter(link => link === href).length, 1, href);
  }
  assert.deepEqual(stylesheets.slice(-2), [
    '/static/css/submission-rebuttal.css', '/static/css/cursor-overhaul.css',
  ]);
  assert.doesNotMatch(html, /<style\b/i);
  assert.doesNotMatch(read('../components/settings.html'), /<style\b/i);
});

test('chat-blocks.css owns the component rules without duplicate search headers or errors', () => {
  const blocks = wrappedInLayer(css('chat-blocks'), 'chat-blocks.css', 'components');
  const rules = blocks.map(({ head }) => selectors(head));
  for (const selector of [
    '.cu-ctx', '.cu-pop', '.composer-btn#web-search-toggle.from-settings', '.ccf-badge',
    '.ccf-badge.selfreported', '.web-search-skip', '.web-search-skip.local-status-broken',
    '.paper-scope-bar', '.sec-chip', '.sec-chip:focus-visible', '.reasoning-select',
    '.wf-route-block', '.web-search-tag',
  ]) {
    assert.ok(rules.some(rule => rule.includes(selector)), 'missing ' + selector);
  }
  for (const selector of ['.web-search-head', '.web-search-err']) {
    assert.equal(rules.filter(rule => rule.includes(selector)).length, 1, selector);
  }
});

test('studio host keeps embedded canvas styles in the components layer', () => {
  const source = css('studio-host');
  assert.ok(cssBlocks(source, 'studio-host.css').some(({ head }) => /^@layer\s+components$/.test(head)));
  assert.match(source, /\[data-studio-embedded\s*=\s*"true"\]/);
  const script = read('../js/studio-host.js');
  for (const content of [source, script]) assert.doesNotMatch(content, /!\s*important\b/i);

  const install = script.match(/function\s+installStyles\s*\([^)]*\)\s*\{([\s\S]*?)^  \}/m);
  assert.ok(install, 'installStyles() body');
  assert.doesNotMatch(install[1], /#(?:studio-canvas-stack|view-studio)\b[^{};]*\{/);
});

test('quick guide styles its own components and cursor overrides avoid specificity escalation', () => {
  const styles = read('../js/quick-guide.js').match(/\bconst\s+STYLES\s*=\s*`([\s\S]*?)`/);
  assert.ok(styles, 'quick-guide.js STYLES');
  const guideRules = wrappedInLayer(stripComments(styles[1]), 'quick-guide.js STYLES', 'components');
  for (const id of ['ra-quick-guide-dialog', 'ra-nav-tooltip']) {
    assert.ok(guideRules.some(({ head }) => new RegExp('#' + id + '(?![\\w-])').test(head)), id);
  }
  for (const { head } of guideRules) {
    assert.doesNotMatch(head, /#(?:tabbar|activity|empty-state|shell-(?:runtime|gpu|budget)-pill)(?![\w-])/);
  }

  const cursor = css('cursor-overhaul');
  assert.doesNotMatch(cursor, /!\s*important\b/i);
  for (const { head, body } of cssBlocks(cursor, 'cursor-overhaul.css')) {
    if (head.startsWith('@')) continue;
    for (const selector of selectors(head)) {
      if (/:root\b/.test(selector)) assert.doesNotMatch(body, /(?:^|;)\s*--font-ui\s*:/);
      assert.ok(idSpecificity(selector) < 4, 'too many IDs in ' + selector);
      assert.doesNotMatch(selector, /#app\s+#main\s+#tabbar(?![\w-])/);
    }
  }
});

for (const name of workbenches) {
  test(name + '.css wraps balanced rules in the workbenches layer', () => {
    wrappedInLayer(css(name), name + '.css', 'workbenches');
  });
}

test('base and legacy sheets stay layered so universal reset never crushes @layer components/workbenches', () => {
  const cursorBlocks = cssBlocks(css('cursor'), 'cursor.css');
  assert.deepEqual(
    cursorBlocks.filter(block => block.depth === 0).map(block => block.head),
    ['@layer reset', '@layer base'],
    'cursor.css must wrap universal reset in @layer reset and base rules in @layer base',
  );
  const themeBlocks = cssBlocks(stripComments(read('../theme.css')), 'theme.css');
  assert.deepEqual(
    themeBlocks.filter(block => block.depth === 0).map(block => block.head),
    ['@layer tokens', '@layer base'],
    'theme.css must wrap tokens in @layer tokens and base rules in @layer base',
  );
  for (const name of ['papers', 'claim-review', 'source-verification', 'settings']) {
    wrappedInLayer(css(name), name + '.css', 'components');
  }
  for (const name of ['project-papers', 'research-shell', 'v2-workspace']) {
    wrappedInLayer(css(name), name + '.css', 'workbenches');
  }
  for (const name of ['cursor-overhaul', 'design-polish']) {
    wrappedInLayer(css(name), name + '.css', 'overrides');
  }
});

test('theme defines eight z-index tiers and audited declarations use tokens or local integers', () => {
  const theme = stripComments(read('../theme.css'));
  const defined = new Set([...theme.matchAll(/(?:^|[;{])\s*(--z-[\w-]+)\s*:/g)].map(([, name]) => name));
  for (const tier of ['base', 'sticky', 'dropdown', 'drawer', 'modal', 'popover', 'overlay', 'toast']) {
    assert.ok(defined.has('--z-' + tier), 'missing --z-' + tier + ' in theme.css');
  }

  const paths = [
    ...auditedCss.map(name => '../css/' + name + '.css'),
    '../components/onboarding.html', '../components/profile-select.html',
    '../js/agent-hub.js', '../js/command-palette.js', '../js/quick-guide.js',
  ];
  for (const path of paths) {
    let source = stripComments(read(path));
    if (path.endsWith('.html')) source = source.replace(/<!--[\s\S]*?-->/g, '');
    if (path.endsWith('.js')) source = source.replace(/(^|[ \t])\/\/[^\n]*/gm, '$1');
    for (const [, declaration] of source.matchAll(/(?<![\w-])z-index\s*:\s*([^;}\n]+)/gi)) {
      const value = declaration.trim();
      const token = value.match(/^var\(\s*(--z-[\w-]+)\s*(?:,\s*.+)?\)$/)?.[1];
      const local = /^[+-]?\d+$/.test(value) && Number(value) <= 10;
      assert.ok(local || defined.has(token), path + ' uses invalid z-index: ' + value);
    }
  }
});

test('audited stylesheets and the CSS architecture suite use LF with a trailing newline', () => {
  for (const path of [
    '../theme.css', ...['layers', ...auditedCss].map(name => '../css/' + name + '.css'),
    './p1_css_layers_and_zindex.test.mjs',
  ]) {
    assert.doesNotMatch(read(path), /\r/, path);
    assert.ok(read(path).endsWith('\n'), path + ' needs a trailing LF');
  }
});
