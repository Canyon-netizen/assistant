import assert from 'node:assert/strict';
import {readFileSync, readdirSync} from 'node:fs';
import test from 'node:test';

const frontend = new URL('../', import.meta.url);
const read = path => readFileSync(new URL(path, frontend), 'utf8');
const stripComments = css => css.replace(/\/\*[\s\S]*?\*\//g, '');
const theme = stripComments(read('theme.css'));
const cursor = stripComments(read('css/cursor.css'));
const papers = stripComments(read('css/papers.css'));

function ruleBodies(css, selector) {
  return [...css.matchAll(/([^{}]+)\{([^{}]*)\}/g)]
    .filter(([, selectors]) => selectors.split(',').some(part => part.trim() === selector))
    .map(([, , body]) => body);
}

function declarations(body) {
  return new Map([...body.matchAll(/(?:^|;)\s*([\w-]+)\s*:\s*([^;]+?)\s*(?=;|$)/g)]
    .map(([, name, value]) => [name, value]));
}

const zTokens = ['base', 'sticky', 'dropdown', 'drawer', 'modal', 'popover', 'overlay', 'toast']
  .map(tier => '--z-' + tier);
const fontSizes = ['xs', 'sm', 'base', 'md', 'lg'].map(size => '--fs-' + size);
const rootTokens = declarations(ruleBodies(theme, ':root').join(';'));

test('theme.css owns dark, light, system-light and shared UI tokens', () => {
  assert.match(theme, /(?:^|[{}])\s*:root\s*,\s*\[data-theme="dark"\]\s*\{/);
  assert.ok(ruleBodies(theme, '[data-theme="light"]').length, 'Explicit light theme');
  assert.match(theme, /@media\s*\(\s*prefers-color-scheme\s*:\s*light\s*\)\s*\{[^{}]*\[data-theme="system"\][^{}]*\{/);

  for (const name of [
    '--space-xs', '--space-sm', '--space-md', '--space-lg', '--space-xl',
    '--radius-sm', '--radius', '--radius-md', '--radius-lg',
    '--font-scale', '--font-family', '--font-ui', '--font-mono', ...fontSizes, ...zTokens,
  ]) {
    assert.ok(rootTokens.has(name), `Missing root token ${name}`);
  }

  let previous = -Infinity;
  for (const token of zTokens) {
    const value = rootTokens.get(token);
    assert.match(value, /^-?\d+$/, token);
    assert.ok(Number(value) > previous, `${token} (${value}) must exceed ${previous}`);
    previous = Number(value);
  }

  // 主题属性选择器可以限定组件，主题令牌块本身只由 theme.css 提供。
  assert.doesNotMatch(cursor, /(?:^|[{},])\s*(?::root)?\[data-theme\s*=\s*(?:"(?:dark|light)"|'(?:dark|light)'|(?:dark|light))\]\s*(?=[,{])/);
  for (const body of ruleBodies(cursor, ':root')) {
    for (const token of ['--font-ui', '--font-mono', '--fs-base', '--space-md', '--radius']) {
      assert.ok(!declarations(body).has(token), `cursor.css redeclares ${token} on :root`);
    }
  }
});

test('font preferences update the root scale and the UI font used by html', () => {
  for (const token of fontSizes) {
    assert.match(rootTokens.get(token), /^calc\([^;]+\*\s*var\(\s*--font-scale\s*\)\s*\)$/, token);
  }
  for (const [size, scale] of Object.entries({small: '0.85', medium: '1', large: '1.15', xlarge: '1.3'})) {
    const rules = ruleBodies(theme, `[data-font-size="${size}"]`);
    assert.equal(declarations(rules.join(';')).get('--font-scale'), scale, size);
  }
  for (const family of ['system', 'monospace', 'chinese']) {
    const selector = `:root[data-font-family="${family}"]`;
    const tokens = declarations(ruleBodies(theme, selector).join(';'));
    assert.ok(tokens.get('--font-family'), selector);
    assert.match(tokens.get('--font-ui'), /^var\(\s*--font-family\s*\)$/, selector);
  }

  const html = declarations(ruleBodies(theme, 'html').join(';'));
  assert.match(html.get('font-family'), /^var\(\s*--font-ui\s*\)$/);
  assert.match(html.get('font-size'), /^var\(\s*--fs-base\s*\)$/);
});

const auditedPaths = [
  'theme.css', 'css/cursor.css', 'css/papers.css', 'css/settings.css', 'components/settings.html',
  'components/model-manager.html', 'components/settings-shortcuts.html',
  'js/designer-client.js', 'js/workflow-client.js', 'js/paper-figure-studio.js', 'js/settings-search.js',
];
const ghosts = new Set([
  '--text', '--text-primary', '--text-muted', '--fg-muted', '--bg-secondary', '--bg-panel',
  '--bg-card', '--bg-main', '--bg-subtle', '--surface-2', '--border-subtle', '--pa-line',
  '--pa-accent', '--warn', '--red',
]);
const references = source => new Set([...source.matchAll(/\bvar\(\s*(--[\w-]+)\s*(?=[,)])/g)]
  .map(([, token]) => token));

test('all ten audited files reference defined, non-ghost CSS properties', () => {
  const cssPaths = readdirSync(new URL('css/', frontend), {withFileTypes: true})
    .filter(entry => entry.isFile() && entry.name.endsWith('.css'))
    .map(entry => 'css/' + entry.name);
  const defined = new Set(['theme.css', ...cssPaths].flatMap(path =>
    [...stripComments(read(path)).matchAll(/(?:^|[;{])\s*(--[\w-]+)\s*:/g)].map(([, token]) => token)));
  const undefinedReferences = [];
  const ghostReferences = [];

  for (const path of auditedPaths) {
    for (const token of references(read(path))) {
      if (!defined.has(token)) undefinedReferences.push(`${path} uses ${token}`);
      if (ghosts.has(token)) ghostReferences.push(`${path} uses ${token}`);
    }
  }
  assert.deepEqual({undefinedReferences, ghostReferences}, {undefinedReferences: [], ghostReferences: []});
});

test('warnings, errors and success states use semantic foreground colors', () => {
  for (const [css, colors, forbidden] of [
    [cursor, {
      '.config-note[data-kind="warn"]': '--warning',
      '.badge-danger': '--error',
      '.badge-ok': '--success',
      '.design-card .dc-star.voted': '--warning',
    }, /#(?:e8a33d|e74c3c|2ecc71|ffcb47)(?![\w-])/i],
    [papers, {
      '.excerpt-error': '--warning',
      '.excerpt-gone': '--error',
      '.excerpt-unknown': '--warning',
      '.papers-digest-warn': '--warning',
    }, /#(?:d97706|dc2626|b45309)(?![\w-])/i],
  ]) {
    for (const [selector, token] of Object.entries(colors)) {
      const body = ruleBodies(css, selector).join(';');
      assert.match(declarations(body).get('color'), new RegExp(`^var\\(\\s*${token}\\s*\\)$`), selector);
      assert.doesNotMatch(body, forbidden, selector);
    }
  }
});

test('designer and workflow clients use the shared error and foreground tokens', () => {
  const designer = references(read('js/designer-client.js'));
  const workflow = references(read('js/workflow-client.js'));
  assert.ok(designer.has('--error'));
  assert.ok(!designer.has('--red'));
  assert.ok(workflow.has('--fg'));
  assert.ok(workflow.has('--fg-dim'));
  assert.ok(!workflow.has('--text'));
  assert.ok(!workflow.has('--text-muted'));
});
