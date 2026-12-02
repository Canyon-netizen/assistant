import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

const read = path => readFileSync(new URL(path, import.meta.url), 'utf8');
const stripComments = source => source.replace(/\/\*[\s\S]*?\*\//g, ' ');
const standardWidths = [420, 640, 768, 1024, 1280];
const sources = [
  ...[
    'cursor-overhaul', 'research-shell', 'paper-ui', 'reading-workbench',
    'ideation-workbench', 'files-index', 'submission-rebuttal', 'task-reviews',
    'chat-blocks', 'studio-host',
  ].map(name => '../css/' + name + '.css'),
  ...['agent-hub', 'command-palette', 'quick-guide'].map(name => '../js/' + name + '.js'),
];

function widthThresholds(source) {
  const px = '([+-]?(?:\\d+(?:\\.\\d+)?|\\.\\d+))px\\b';
  const forward = new RegExp('(?<![\\w-])(?:(?:min-|max-)?width\\s*:\\s*|width\\s*[<>=]=?\\s*)' + px, 'gi');
  const reverse = new RegExp(px + '\\s*[<>=]=?\\s*width\\b', 'gi');
  return [...stripComments(source).matchAll(/@media\b([^{}]+)\{/gi)].flatMap(([, condition]) =>
    [...condition.matchAll(forward), ...condition.matchAll(reverse)]
      .map(([, value]) => ({ width: Number(value), condition: condition.trim() })));
}

function declarations(source, selector, property) {
  return [...stripComments(source).matchAll(/([^{}]+)\{([^{}]*)\}/g)]
    .filter(([, head]) => head.split(',').some(part => part.trim().replace(/\s+/g, ' ') === selector))
    .flatMap(([, , body]) => [...body.matchAll(new RegExp('(?:^|;)\\s*' + property + '\\s*:\\s*([^;]+)', 'g'))]
      .map(([, value]) => value.trim()));
}

test('media width extraction distinguishes height queries and detects legacy widths', () => {
  const media = `
    @media (max-height: 720px) {}
    @media (max-height: 460px) and (width <= 640px) {}
    @media (min-width: 701px), (width > 768px) {}
    @media (420px <= width < 1024px) and (460px < height) {}
  `;
  assert.deepEqual(widthThresholds(media).map(({ width }) => width).sort((a, b) => a - b),
    [420, 640, 701, 768, 1024]);
});

test('audited CSS and inline styles use only the five standard media widths', () => {
  for (const path of sources) {
    const source = path.endsWith('.js') ? read(path).replace(/^[ \t]*\/\/[^\n]*/gm, '') : read(path);
    for (const { width, condition } of widthThresholds(source)) {
      assert.ok(standardWidths.includes(width), path + ' uses ' + width + 'px in ' + condition);
    }
  }
});

test('shell stylesheets actively use the required responsive tiers', () => {
  for (const [name, expected] of [
    ['cursor-overhaul', standardWidths],
    ['research-shell', [420, 640, 768, 1024]],
  ]) {
    const actual = new Set(widthThresholds(read('../css/' + name + '.css')).map(({ width }) => width));
    for (const width of expected) assert.ok(actual.has(width), name + '.css is missing ' + width + 'px');
  }
});

test('popover and toast widths fit a 375px viewport', () => {
  const shell = read('../css/research-shell.css');
  const plugins = declarations(shell, '.ag-composer .chat-academic-plugins[open]', 'width');
  assert.ok(plugins.length, 'missing academic plugins width');
  for (const value of plugins) {
    const sizing = value.match(/^min\(\s*(370)px\s*,\s*calc\(\s*100vw\s+-\s+(24)px\s*\)\s*\)$/);
    assert.ok(sizing, 'academic plugins width must be capped by the viewport: ' + value);
    const [, limit, inset] = sizing;
    const mobileWidth = Math.min(Number(limit), 375 - Number(inset));
    assert.equal(mobileWidth, 351);
    assert.ok(mobileWidth <= 375);
  }

  const chat = read('../css/chat-blocks.css');
  assert.ok(declarations(chat, '.cu-pop', 'max-width')
    .some(value => /^calc\(\s*100vw\s+-\s+24px\s*\)$/.test(value)), '.cu-pop max-width');
  for (const selector of ['.shell-toast', '.appearance-popover']) {
    assert.ok(declarations(shell, selector, '(?:max-)?width')
      .some(value => /calc\(\s*100vw\s+-\s+[1-9]\d*px\s*\)/.test(value)), selector + ' viewport width cap');
  }
});

test('responsive architecture suite uses LF with a trailing newline', () => {
  const source = read('./p1_responsive_breakpoints.test.mjs');
  assert.doesNotMatch(source, /\r/);
  assert.ok(source.endsWith('\n'));
});
