import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import {Element} from './helpers/workflow-dom.mjs';

import { ensureUtilInContext } from './helpers/load-util.mjs';
const read = path => readFileSync(new URL('../' + path, import.meta.url), 'utf8');
const index = read('index.html');
const inlineScript = index.match(/<script\b[^>]*>([\s\S]*?)<\/script>/i);
const appearanceKey = 'ra_appearance_v1';

function loadAppearance() {
  const window = {localStorage: {getItem: () => null}, addEventListener() {}};
  const document = {
    documentElement: new Element('html'),
    getElementById: () => null,
    querySelectorAll: () => [],
    addEventListener() {},
  };
  document.documentElement.removeAttribute = name => delete document.documentElement[name];
  document.documentElement.style.removeProperty = name => delete document.documentElement.style[name];
  vm.runInContext(read('js/appearance.js'), ensureUtilInContext({window, document}), {filename: 'appearance.js'});
  return window.Appearance;
}

function runBootstrap(entries) {
  assert.ok(inlineScript, 'Missing inline appearance bootstrap');
  const tokens = {};
  const dataset = {theme: index.match(/<html\b[^>]*\bdata-theme="([^"]+)"/i)?.[1]};
  const document = {
    documentElement: {dataset, style: {setProperty: (name, value) => { tokens[name] = value; }}},
  };
  const localStorage = {getItem: key => Object.hasOwn(entries, key) ? entries[key] : null};
  vm.runInContext(inlineScript[1], ensureUtilInContext({document, localStorage}), {filename: 'index.html bootstrap'});
  return {dataset, tokens};
}

test('first inline script restores all 12 presets and all 4 button styles before CSS loads', () => {
  const stylesheet = index.search(/<link\b[^>]*\brel\s*=\s*["']stylesheet["']/i);
  assert.ok(inlineScript && stylesheet >= 0 && inlineScript.index + inlineScript[0].length <= stylesheet);

  const {PRESETS, BUTTON_STYLES} = loadAppearance();
  const presets = Object.keys(PRESETS);
  const buttonStyles = Object.keys(BUTTON_STYLES);
  assert.equal(presets.length, 12);
  for (const preset of ['claude_default', 'cursor_default', 'chatgpt_default', 'vscode_default', 'notion_default', 'linear_default']) {
    assert.ok(presets.includes(preset), preset);
  }
  assert.deepEqual(buttonStyles.sort(), ['airy_tint', 'outline_clean', 'soft_tactile', 'solid_bold']);

  for (const colorStyle of presets) {
    for (const buttonStyle of buttonStyles) {
      const saved = {theme_mode: 'dark', color_style: colorStyle, button_style: buttonStyle};
      const {dataset} = runBootstrap({[appearanceKey]: JSON.stringify(saved)});
      assert.deepEqual(dataset, {theme: 'dark', colorStyle, buttonStyle}, `${colorStyle} / ${buttonStyle}`);
    }
  }
});

test('appearance bootstrap ignores invalid preferences and restores a legacy theme', () => {
  const initial = {dataset: {theme: 'light'}, tokens: {}};
  assert.deepEqual(runBootstrap({}), initial);
  const invalid = {theme_mode: 'sepia', color_style: 'unknown', button_style: 'unknown'};
  assert.deepEqual(runBootstrap({[appearanceKey]: JSON.stringify(invalid)}), initial);
  assert.deepEqual(runBootstrap({[appearanceKey]: '{"theme_mode":'}), initial);

  for (const customColors of [null, '#123456', {bg: '#fff', surface: 'red', text: 123456, accent: '#12345g'}]) {
    const saved = {theme_mode: 'system', color_style: 'custom', button_style: 'solid_bold', custom_colors: customColors};
    assert.deepEqual(runBootstrap({[appearanceKey]: JSON.stringify(saved)}), {
      dataset: {theme: 'system', colorStyle: 'custom', buttonStyle: 'solid_bold'},
      tokens: {},
    });
  }
  const validCustom = {color_style: 'custom', custom_colors: {bg: '#ABCDEF', surface: '#123456', text: '#654321', accent: '#112233'}};
  assert.deepEqual(runBootstrap({[appearanceKey]: JSON.stringify(validCustom)}).tokens, {
    '--bg': '#abcdef', '--bg-sidebar': '#123456', '--fg': '#654321', '--accent': '#112233',
  });
  for (const theme of ['dark', 'light', 'system']) {
    assert.deepEqual(runBootstrap({theme}).dataset, {theme});
  }
});

function ruleBody(css, selector) {
  const rules = [...css.replace(/\/\*[\s\S]*?\*\//g, '').matchAll(/([^{}]+)\{([^{}]*)\}/g)];
  const normalize = value => value.trim().replace(/\s+/g, ' ').replace(/,\s*/g, ',');
  const bodies = rules.filter(([, selectors]) => normalize(selectors) === normalize(selector))
    .map(([, , body]) => body);
  assert.ok(bodies.length, `Missing CSS rule ${selector}`);
  return bodies.join(';');
}

function property(body, name) {
  // 重复声明以最后一次为准。
  const values = [...body.matchAll(/(?:^|;)\s*([\w-]+)\s*:\s*([^;]+?)\s*(?=;|$)/g)];
  return values.filter(([, key]) => key === name).at(-1)?.[2];
}

test('model and shortcut buttons use the semantic accent foreground and warning colors', () => {
  const models = read('components/model-manager.html').match(/<style\b[^>]*>([\s\S]*?)<\/style>/i)[1];
  const shortcuts = read('components/settings-shortcuts.html').match(/<style\b[^>]*>([\s\S]*?)<\/style>/i)[1];
  for (const body of [ruleBody(models, '.mm-btn.primary'), ruleBody(shortcuts, '.sc-btn')]) {
    assert.match(property(body, 'color'), /^var\(\s*--on-accent\s*\)$/);
    assert.doesNotMatch(body, /(?:^|;)\s*color\s*:\s*(?:white|#fff(?:fff)?)\s*(?:!important\s*)?(?:;|$)/i);
  }
  for (const selector of ['.ms-badge.warn', '.ms-offline']) {
    const body = ruleBody(models, selector);
    assert.match(body, /var\(\s*--warning\s*[,)]/, selector);
    assert.doesNotMatch(body, /var\(\s*--warn\s*[,)]/, selector);
  }
  assert.match(property(ruleBody(shortcuts, '.sc-btn:hover'), 'background'), /^var\(\s*--accent-hover\s*\)$/);
});

function luminance(hex) {
  assert.match(hex, /^#(?:[\da-f]{3}|[\da-f]{6})$/i);
  const bytes = hex.length === 4 ? [...hex.slice(1)].map(digit => digit.repeat(2)) : hex.slice(1).match(/../g);
  const channels = bytes.map(byte => {
    const value = parseInt(byte, 16) / 255;
    return value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2];
}

test('monochrome accent and hover contrast meet WCAG in both themes', () => {
  const theme = read('theme.css');
  const monochrome = ruleBody(theme, ':root:where([data-color-style="monochrome"], :not([data-color-style]))');
  const dark = ruleBody(theme, ':root, [data-theme="dark"]');
  const light = ruleBody(theme, '[data-theme="light"]');
  for (const [mode, body, minimum] of [['dark', dark, 15], ['light', light, 4.5]]) {
    const tokens = body + ';' + monochrome;
    const foreground = luminance(property(tokens, '--on-accent'));
    for (const token of ['--accent', '--accent-hover']) {
      const background = luminance(property(tokens, token));
      const ratio = (Math.max(foreground, background) + 0.05) / (Math.min(foreground, background) + 0.05);
      assert.ok(ratio >= minimum, `${mode} monochrome ${token} is ${ratio.toFixed(2)}:1, expected ≥ ${minimum}:1`);
    }
  }
});

test('PaperFigureStudio injects dual-theme colors when opened', () => {
  const document = new Element('document');
  document.innerHTML = '<head></head><body></body>';
  document.head = document.querySelector('head');
  document.body = document.querySelector('body');
  document.getElementById = id => document.querySelector('#' + id);
  Element.prototype.focus = function () {
    let root = this;
    while (root.parentNode) root = root.parentNode;
    root.activeElement = this;
  };
  Element.prototype.showModal = function () { this.open = true; };
  document.createElement = tag => new Element(tag);
  const window = {};
  vm.runInContext(read('js/paper-figure-studio.js'), ensureUtilInContext({window, document}), {filename: 'paper-figure-studio.js'});
  window.PaperFigureStudio.open();
  assert.equal(window.PaperFigureStudio.isOpen(), true);

  const style = document.head.querySelector('#ra-pfs-styles');
  assert.ok(style?.textContent, 'Opening the studio must inject #ra-pfs-styles');
  const css = style.textContent;
  const oldColors = new Set([
    '#fff', '#ffffff', '#18212d', '#ccd4de', '#dbe0e7', '#f7f8fa', '#202b3a', '#bdc7d4',
    '#edf2f8', '#155baf', '#24344a', '#354d6b', '#e6f0ff', '#3b6fa7', '#49596b', '#d5dce5',
    '#f7f9fc', '#83182a', '#fff0f2', '#664710', '#fff4d6',
  ]);
  const hexColors = css.match(/#[\da-f]+(?![\w-])/gi) || [];
  assert.deepEqual(hexColors.filter(color => oldColors.has(color.toLowerCase())), []);

  const root = '#ra-paper-figure-studio';
  for (const [suffix, expected] of Object.entries({
    '': ['var(--fg)', 'var(--bg-elevated)'],
    ' .pfs-header': ['var(--bg-elevated)', 'var(--border)'],
    ' .pfs-pane:first-child': ['var(--bg-sidebar)', 'var(--border)'],
    ' .pfs-primary': ['var(--accent)', 'var(--on-accent)'],
    ' .pfs-card': ['var(--bg-elevated)', 'var(--border)'],
    ' .pfs-block': ['var(--error)', 'var(--bg-elevated)', 'color-mix('],
    ' .pfs-warn': ['var(--warning)', 'var(--bg-elevated)', 'color-mix('],
    ' .pfs-preview': ['var(--bg-elevated)', 'var(--border)'],
    '.ra-studio-embedded': ['var(--fg)', 'var(--bg)'],
    ' :is(button,select,textarea,input:not([type="checkbox"]),.pfs-export a)': ['var(--fg)', 'var(--bg-input)', 'var(--border)'],
    '.ra-studio-embedded .pfs-primary': ['var(--accent)', 'var(--on-accent)'],
  })) {
    const body = ruleBody(css, root + suffix).replace(/\s+/g, '');
    for (const token of expected) {
      assert.ok(body.includes(token), `${root}${suffix} must use ${token}`);
    }
  }
});
