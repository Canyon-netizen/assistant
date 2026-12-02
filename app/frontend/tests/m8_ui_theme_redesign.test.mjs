import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import { Element } from './helpers/workflow-dom.mjs';

const read = path => readFileSync(new URL('../' + path, import.meta.url), 'utf8');
const source = read('js/appearance.js');
const KEY = 'ra_appearance_v1';
const PENDING_KEY = 'ra_appearance_v1_pending';
const API = '/api/ui/appearance';
const DEFAULT_BUTTON_STYLE = 'soft_tactile';
const DEFAULT_PRESET = { theme_mode: 'light', color_style: 'monochrome', button_style: DEFAULT_BUTTON_STYLE };
const REMOTE_CUSTOM = {
  ...DEFAULT_PRESET, color_style: 'custom',
  custom_colors: { accent: '#abcdef', bg: '#101010', surface: '#161616', text: '#f4f4f4' },
};
const CLASSIC_PRESETS = {
  monochrome: '经典黑白', editorial_paper: '暖纸学者', slate_indigo: '极客靛蓝',
  emerald_lab: '松绿实验', rose_crimson: '朱砂学术', custom: '自由配色',
};
const SOFTWARE_PRESETS = {
  claude_default: 'Claude 默认', cursor_default: 'Cursor 默认', chatgpt_default: 'ChatGPT 默认',
  vscode_default: 'VS Code 默认', notion_default: 'Notion 默认', linear_default: 'Linear 默认',
};
const BUTTON_STYLES = {
  soft_tactile: '柔和微立体', airy_tint: '浅底轻盈', outline_clean: '极简线框', solid_bold: '经典实色',
};
const respond = appearance => ({ ok: true, json: async () => ({ status: 'ok', appearance }) });
const settle = () => new Promise(resolve => setImmediate(resolve));

function contrastRatio(relativeLuminance, left, right) {
  const [a, b] = [left, right].map(relativeLuminance);
  return (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
}

function declarations(block) {
  return Object.fromEntries(
    [...block.matchAll(/(--[\w-]+):\s*([^;]+);/g)].map(([, token, value]) => [token, value.trim()]),
  );
}

function resolveColor(value, tokens, mode) {
  const variable = /^var\((--[\w-]+)\)$/.exec(value);
  if (variable) return resolveColor(tokens[variable[1]], tokens, mode);
  if (/^#[0-9a-f]{6}$/.test(value)) return value;
  if (/^#[0-9a-f]{3}$/.test(value)) return '#' + [...value.slice(1)].map(digit => digit.repeat(2)).join('');
  const call = /^(light-dark|color-mix)\(([\s\S]+)\)$/.exec(value);
  assert.ok(call, `不支持的颜色值 ${value}`);
  // 只在最外层逗号拆分，保留 light-dark 内部的 color-mix。
  const args = [];
  let depth = 0;
  let start = 0;
  for (const [i, char] of [...call[2]].entries()) {
    if (char === '(') depth++;
    if (char === ')') depth--;
    if (char === ',' && depth === 0) {
      args.push(call[2].slice(start, i).trim());
      start = i + 1;
    }
  }
  args.push(call[2].slice(start).trim());
  if (call[1] === 'light-dark') return resolveColor(args[mode === 'light' ? 0 : 1], tokens, mode);
  const [space, weighted, end] = args;
  assert.equal(space, 'in srgb');
  const [, first, weight] = /^(.+) ([\d.]+)%$/.exec(weighted);
  const channels = color => resolveColor(color, tokens, mode).slice(1).match(/../g).map(hex => parseInt(hex, 16));
  const toward = channels(end);
  return '#' + channels(first).map((channel, i) =>
    Math.round(channel * weight / 100 + toward[i] * (1 - weight / 100)).toString(16).padStart(2, '0'),
  ).join('');
}

function harness({ storage = new Map(), request = async () => ({ ok: false }), systemDark = false } = {}) {
  const calls = [];
  const timers = new Map();
  const tokens = new Map();
  const root = {
    dataset: {},
    setAttribute(name, value) {
      assert.equal(name, 'data-button-style');
      this.dataset.buttonStyle = value;
    },
    removeAttribute() {},
    style: { setProperty: tokens.set.bind(tokens), removeProperty: tokens.delete.bind(tokens) },
  };
  const status = {};
  const icon = { setAttribute: (_, value) => { icon.path = value; } };
  const button = { setAttribute() {}, querySelector: () => icon };
  const document = {
    documentElement: root,
    getElementById: id => ({ 'status-theme': status })[id] ?? null,
    querySelectorAll: () => [],
    addEventListener() {},
  };
  const media = { matches: systemDark, addEventListener(_, callback) { media.change = callback; } };
  const window = {
    localStorage: {
      getItem: key => storage.get(key) ?? null,
      setItem: (key, value) => storage.set(key, value),
      removeItem: key => storage.delete(key),
    },
    fetch: (url, init) => {
      const call = { url, method: init?.method ?? 'GET', body: init && JSON.parse(init.body) };
      calls.push(call);
      return request(call);
    },
    matchMedia: () => media,
    addEventListener() {},
  };
  let timerId = 0;
  vm.runInNewContext(source, {
    window, document,
    setTimeout(callback) {
      timers.set(++timerId, callback);
      return timerId;
    },
    clearTimeout: id => timers.delete(id),
  });
  document.getElementById = id => ({ 'btn-theme': button, 'status-theme': status })[id] ?? null;
  async function flush() {
    const callbacks = [...timers.values()];
    timers.clear();
    await Promise.all(callbacks.map(callback => callback()));
  }
  return { appearance: window.Appearance, window, document, root, tokens, calls, storage, flush, status, button, icon, media };
}

test('默认白天黑白，经典与软件配色均提供白天和黑夜预览', () => {
  const { appearance, root, calls } = harness();
  assert.equal(appearance.getState().theme_mode, 'light');
  assert.equal(appearance.getState().color_style, 'monochrome');
  assert.equal(appearance.getState().button_style, DEFAULT_BUTTON_STYLE);
  assert.deepEqual({ ...appearance.BUTTON_STYLES }, BUTTON_STYLES);
  assert.deepEqual(root.dataset, { theme: 'light', colorStyle: 'monochrome', buttonStyle: DEFAULT_BUTTON_STYLE });
  assert.deepEqual(Object.keys(appearance.PRESETS), Object.keys({ ...CLASSIC_PRESETS, ...SOFTWARE_PRESETS }));
  for (const [group, labels] of [['classic', CLASSIC_PRESETS], ['software', SOFTWARE_PRESETS]]) {
    for (const [id, label] of Object.entries(labels)) {
      const preset = appearance.PRESETS[id];
      assert.equal(preset.group, group);
      assert.equal(preset.label, label);
      for (const mode of ['light', 'dark']) {
        assert.equal(preset[mode].length, 3);
        assert.ok(preset[mode].every(hex => /^#[a-f0-9]{6}$/.test(hex)));
      }
    }
  }
  assert.equal(calls[0].url, API);
  assert.equal(calls[0].method, 'GET');
});

test('外观面板按组显示软件配色，点击后即时应用并保存，每套都能切换昼夜', async () => {
  const h = harness({ request: ({ method }) => method === 'GET' ? respond(REMOTE_CUSTOM) : { ok: true } });
  const panel = new Element('section');
  const body = new Element('body');
  body.append = node => body.appendChild(node);
  h.document.body = body;
  h.document.createElement = tag => {
    assert.equal(tag, 'section');
    return panel;
  };
  const query = panel.querySelector.bind(panel);
  let focused;
  // 复用仓库的 HTML 解析和事件冒泡装置，补充面板打开时的焦点记录。
  panel.querySelector = selector => {
    if (selector !== '[data-mode][aria-pressed="true"]') return query(selector);
    const selected = panel.querySelectorAll('[data-mode]').find(button => button['aria-pressed'] === 'true');
    selected.focus = () => { focused = selected; };
    return selected;
  };
  await settle();
  h.appearance.openStudio();
  assert.equal(body.querySelector('#appearance-studio'), panel);
  assert.equal(panel.hidden, false);
  const sections = panel.querySelectorAll('.appearance-preset-group');
  assert.equal(sections.length, 2);
  const [classic, software] = sections;
  for (const [section, title, labels] of [
    [classic, '经典与色系', CLASSIC_PRESETS], [software, '主流软件默认风格', SOFTWARE_PRESETS],
  ]) {
    const heading = section.querySelector('h3');
    assert.equal(heading.id, section['aria-labelledby']);
    assert.equal(heading.textContent, title);
    assert.deepEqual(section.querySelectorAll('[data-preset]').map(button => [
      button.dataset.preset, button.querySelectorAll('span').at(-1).textContent,
    ]), Object.entries(labels));
  }
  const [day, night, system] = panel.querySelectorAll('[data-mode]');
  assert.equal(focused, day);
  assert.deepEqual([day.textContent, night.textContent], ['☀️ 白天', '🌙 黑夜']);
  for (const button of panel.querySelectorAll('button')) {
    button.hasAttribute = name => Object.hasOwn(button.dataset, name.slice('data-'.length));
  }
  const custom = classic.querySelectorAll('[data-preset]').find(button => button.dataset.preset === 'custom');
  for (const button of software.querySelectorAll('[data-preset]')) {
    const id = button.dataset.preset;
    await custom.emit('click');
    assert.equal(h.tokens.get('--accent'), REMOTE_CUSTOM.custom_colors.accent);
    await button.emit('click');
    assert.deepEqual(h.root.dataset, { theme: 'light', colorStyle: id, buttonStyle: DEFAULT_BUTTON_STYLE });
    assert.equal(h.tokens.size, 0);
    assert.equal(panel.querySelector('.appearance-colors').hidden, true);
    assert.deepEqual(panel.querySelectorAll('[data-preset]').filter(preset => preset['aria-pressed'] === 'true'), [button]);
    const assertSwatches = mode => assert.deepEqual(
      button.querySelectorAll('.appearance-swatch').map(swatch => swatch.style.backgroundColor),
      [...h.appearance.PRESETS[id][mode]],
    );
    async function checkMode(mode) {
      const theme = mode.dataset.mode;
      assert.equal(mode['aria-pressed'], 'true');
      assert.deepEqual(h.root.dataset, { theme, colorStyle: id, buttonStyle: DEFAULT_BUTTON_STYLE });
      assertSwatches(theme);
      const saved = JSON.parse(h.storage.get(KEY));
      assert.deepEqual(saved, { ...REMOTE_CUSTOM, theme_mode: theme, color_style: id });
      await h.flush();
      assert.deepEqual(h.calls.at(-1), { url: API, method: 'PUT', body: saved });
    }
    await checkMode(day);
    await night.emit('click');
    await checkMode(night);
    await day.emit('click');
    await checkMode(day);
    await system.emit('click');
    assert.deepEqual(h.root.dataset, { theme: 'system', colorStyle: id, buttonStyle: DEFAULT_BUTTON_STYLE });
    assertSwatches('light');
    h.media.matches = true;
    h.media.change();
    assertSwatches('dark');
    h.media.matches = false;
    await day.emit('click');
  }
  const styleSection = panel.querySelector('.appearance-button-styles');
  assert.equal(styleSection.querySelector('h3').textContent, '按钮风格');
  assert.equal(panel.children.indexOf(styleSection), panel.children.indexOf(classic) - 1);
  assert.equal(panel.children.indexOf(styleSection), panel.children.indexOf(panel.querySelector('.appearance-modes')) + 1);
  const styleButtons = styleSection.querySelectorAll('[data-button-style]');
  assert.deepEqual(styleButtons.map(button => [button.dataset.buttonStyle, button.textContent]), Object.entries(BUTTON_STYLES));
  for (const button of styleButtons) {
    await button.emit('click');
    const id = button.dataset.buttonStyle;
    assert.equal(h.root.dataset.buttonStyle, id);
    assert.deepEqual(styleButtons.filter(option => option['aria-pressed'] === 'true'), [button]);
    const saved = JSON.parse(h.storage.get(KEY));
    assert.equal(saved.button_style, id);
    await h.flush();
    assert.deepEqual(h.calls.at(-1), { url: API, method: 'PUT', body: saved });
  }
  await night.emit('click');
  assert.equal(h.root.dataset.buttonStyle, 'solid_bold');
  await panel.querySelector('[data-reset]').emit('click');
  await settle();
  assert.deepEqual(h.root.dataset, { theme: 'light', colorStyle: 'monochrome', buttonStyle: DEFAULT_BUTTON_STYLE });
  assert.deepEqual(styleButtons.filter(option => option['aria-pressed'] === 'true'), [styleButtons[0]]);
  assert.equal(JSON.parse(h.storage.get(KEY)).button_style, DEFAULT_BUTTON_STYLE);
  assert.equal(h.calls.at(-1).body.button_style, DEFAULT_BUTTON_STYLE);
});

test('侧栏与快捷键都在白天和黑夜之间切换，系统选项保留', () => {
  const { appearance, window, root, status, button, icon, media } = harness({ systemDark: true });
  window.cycleTheme();
  assert.equal(root.dataset.theme, 'dark');
  assert.equal(button.title, '切换到白天模式');
  assert.equal(status.textContent, 'theme: dark');
  const sunIcon = icon.path;
  appearance.toggleDayNight();
  assert.equal(root.dataset.theme, 'light');
  assert.equal(button.title, '切换到黑夜模式');
  assert.notEqual(icon.path, sunIcon);
  appearance.applyAppearance({ theme_mode: 'system' });
  assert.equal(root.dataset.theme, 'system');
  assert.equal(button.title, '切换到白天模式');
  media.matches = false;
  media.change();
  assert.equal(button.title, '切换到黑夜模式');
  appearance.toggleDayNight();
  assert.equal(root.dataset.theme, 'dark');
});

test('十六进制颜色只接受完整的 #RRGGBB', () => {
  const { normalizeHex } = harness().appearance;
  const fallback = '#123456';
  for (const value of ['red; background:url(x)', '#fff', 'javascript:alert(1)', '#aabbcc\n', '#aabbccdd', null]) {
    assert.equal(normalizeHex(value, fallback), fallback);
  }
  assert.equal(normalizeHex('#A1b2C3', fallback), '#a1b2c3');
});

test('WCAG 亮度与黑白前景选择', () => {
  const { relativeLuminance, pickContrastColor } = harness().appearance;
  assert.equal(relativeLuminance('#000000'), 0);
  assert.equal(relativeLuminance('#ffffff'), 1);
  assert.ok(Math.abs(relativeLuminance('#808080') - 0.2158605) < 0.000001);
  for (const hex of ['#111111', '#000000', '#1d4ed8']) assert.equal(pickContrastColor(hex), '#ffffff');
  for (const hex of ['#ffffff', '#f7f7f7', '#fde047']) assert.equal(pickContrastColor(hex), '#111111');
});

test('自定义按钮、画布与卡片上的文字始终至少 4.5:1', () => {
  const { deriveCustomTokens, relativeLuminance } = harness().appearance;
  const contrast = (left, right) => contrastRatio(relativeLuminance, left, right);
  for (const [accent, bg, surface, text] of [
    ['#777777', '#ffffff', '#000000', '#111111'],
    ['#757575', '#777777', '#777777', '#777777'],
    ['#ffffff', '#101010', '#111111', '#101010'],
    ['#fad988', '#faf8f1', '#fffdef', '#37322c'],
    ['#330088', '#005500', '#ffffff', '#9988bb'],
  ]) {
    const tokens = deriveCustomTokens({ accent, bg, surface, text }, 'light');
    assert.equal(tokens['--accent'], accent);
    assert.equal(tokens['--bg'], bg);
    for (const key of ['--accent', '--accent-hover']) assert.ok(contrast(tokens[key], tokens['--on-accent']) >= 4.5);
    for (const key of ['--bg', '--bg-elevated', '--bg-input', '--bg-hover', '--bg-active', '--accent-soft']) {
      for (const ink of ['--fg', '--fg-strong', '--fg-dim', '--accent-ink', '--focus-ring']) {
        assert.ok(contrast(tokens[key], tokens[ink]) >= 4.5, `${key}, ${ink}, ${bg}`);
      }
    }
  }
  const readable = deriveCustomTokens({ bg: '#faf8f1', surface: '#fffdef', text: '#37322c' }, 'light');
  assert.equal(readable['--bg-elevated'], '#fffdef');
  assert.equal(readable['--fg'], '#37322c');
});

test('黑色画布使用黑色主色调时，链接与焦点环仍达到 4.5:1', () => {
  const { deriveCustomTokens, relativeLuminance } = harness().appearance;
  const tokens = deriveCustomTokens({ accent: '#000000', bg: '#000000', surface: '#121212', text: '#000000' }, 'dark');
  assert.equal(tokens['--accent'], '#000000');
  for (const ink of ['--accent-ink', '--focus-ring']) {
    for (const surface of ['--bg', '--bg-elevated', '--bg-input', '--bg-hover', '--bg-active']) {
      assert.ok(contrastRatio(relativeLuminance, tokens[ink], tokens[surface]) >= 4.5, `${ink} / ${surface}`);
    }
  }
});

test('应用并恢复自定义变量，合并连续编辑并通过 PUT 持久化', async () => {
  const { appearance, root, tokens, calls, storage, flush } = harness({
    request: async ({ method }) => method === 'GET' ? respond(DEFAULT_PRESET) : { ok: true },
  });
  tokens.set('--unrelated', 'preserved');
  appearance.applyAppearance({
    theme_mode: 'dark', color_style: 'custom',
    custom_colors: { accent: '#FDE047', bg: '#050505', surface: '#121212', text: '#f5f5f5' },
  });
  assert.deepEqual(root.dataset, { theme: 'dark', colorStyle: 'custom', buttonStyle: DEFAULT_BUTTON_STYLE });
  assert.equal(tokens.get('--accent'), '#fde047');
  assert.equal(tokens.get('--on-accent'), '#111111');
  assert.equal(tokens.get('--bg-elevated'), '#121212');
  assert.equal(storage.get('theme'), 'dark');
  appearance.applyAppearance({ custom_colors: { accent: '#ffd555' } });
  assert.equal(calls.length, 1);
  await settle();
  await flush();
  assert.deepEqual(calls[1], { url: API, method: 'PUT', body: JSON.parse(storage.get(KEY)) });
  assert.equal(calls[1].body.custom_colors.accent, '#ffd555');
  appearance.applyAppearance({ color_style: 'monochrome' });
  assert.equal(root.dataset.colorStyle, 'monochrome');
  assert.deepEqual([...tokens], [['--unrelated', 'preserved']]);
  await flush();
  assert.equal(calls.at(-1).body.color_style, 'monochrome');
  await appearance.reset();
  assert.deepEqual(root.dataset, { theme: 'light', colorStyle: 'monochrome', buttonStyle: DEFAULT_BUTTON_STYLE });
  assert.equal(calls.at(-1).body.custom_colors.accent, '#111111');
});

test('启动时先渲染缓存，切换主题后等待 GET 合并远端自定义配色再写入', async () => {
  const stored = { theme_mode: 'dark', color_style: 'slate_indigo' };
  let finishGet;
  const startup = new Promise(resolve => { finishGet = resolve; });
  const { appearance, root, tokens, calls, storage, flush } = harness({
    storage: new Map([[KEY, JSON.stringify(stored)]]),
    request: ({ method }) => method === 'GET' ? startup : { ok: true },
  });
  assert.deepEqual(root.dataset, { theme: 'dark', colorStyle: 'slate_indigo', buttonStyle: DEFAULT_BUTTON_STYLE });
  appearance.toggleDayNight();
  assert.deepEqual(root.dataset, { theme: 'light', colorStyle: 'slate_indigo', buttonStyle: DEFAULT_BUTTON_STYLE });
  await flush();
  assert.deepEqual(calls.map(call => call.method), ['GET']);

  finishGet(respond({ ...REMOTE_CUSTOM, theme_mode: 'dark' }));
  await settle();
  assert.deepEqual(root.dataset, { theme: 'light', colorStyle: 'custom', buttonStyle: DEFAULT_BUTTON_STYLE });
  assert.equal(tokens.get('--accent'), REMOTE_CUSTOM.custom_colors.accent);
  assert.deepEqual(JSON.parse(storage.get(KEY)), REMOTE_CUSTOM);
  await flush();
  assert.deepEqual(calls[1], { url: API, method: 'PUT', body: REMOTE_CUSTOM });
});

test('启动读取失败后保留局部编辑，下次读取成功再和远端合并', async () => {
  const h = harness();
  h.appearance.applyAppearance({ custom_colors: { accent: '#0088aa' } });
  await settle();
  await h.flush();
  assert.deepEqual(h.calls.map(call => call.method), ['GET']);
  assert.deepEqual(JSON.parse(h.storage.get(PENDING_KEY)), { custom_colors: { accent: '#0088aa' } });

  const restarted = harness({
    storage: h.storage,
    request: async ({ method }) => method === 'GET' ? respond(REMOTE_CUSTOM) : { ok: true },
  });
  await settle();
  await restarted.flush();
  assert.deepEqual(restarted.calls.at(-1).body, {
    ...REMOTE_CUSTOM, custom_colors: { ...REMOTE_CUSTOM.custom_colors, accent: '#0088aa' },
  });
  assert.equal(h.storage.has(PENDING_KEY), false);
});

test('GET 加载远端状态，离线编辑保留在本机并于下次启动同步', async () => {
  const remote = { theme_mode: 'dark', color_style: 'rose_crimson', button_style: 'outline_clean' };
  const { appearance, root, storage, flush } = harness({
    request: async ({ method }) => method === 'GET' ? respond(remote) : { ok: false },
  });
  await settle();
  assert.deepEqual(root.dataset, { theme: 'dark', colorStyle: 'rose_crimson', buttonStyle: 'outline_clean' });
  appearance.applyAppearance({ theme_mode: 'light', color_style: 'editorial_paper', button_style: 'airy_tint' });
  appearance.applyAppearance({ button_style: 'unknown' });
  await flush();
  const restarted = harness({
    storage,
    request: async ({ method }) => method === 'GET' ? respond(remote) : { ok: true },
  });
  assert.equal(restarted.root.dataset.buttonStyle, 'airy_tint');
  await settle();
  assert.deepEqual(restarted.root.dataset, { theme: 'light', colorStyle: 'editorial_paper', buttonStyle: 'airy_tint' });
  await restarted.flush();
  assert.equal(restarted.calls.at(-1).body.color_style, 'editorial_paper');
  assert.equal(restarted.calls.at(-1).body.button_style, 'airy_tint');
});

test('新写入等待前一条请求完成，后端最终收到最新配色', async () => {
  let finishPut;
  const firstPut = new Promise(resolve => { finishPut = resolve; });
  const h = harness({
    request: ({ method, body }) => {
      if (method === 'GET') return respond(DEFAULT_PRESET);
      return body.theme_mode === 'dark' ? firstPut : { ok: true };
    },
  });
  await settle();
  h.appearance.toggleDayNight();
  const first = h.flush();
  h.appearance.toggleDayNight();
  const second = h.flush();
  assert.deepEqual(h.calls.map(call => call.method), ['GET', 'PUT']);
  finishPut({ ok: true });
  await Promise.all([first, second]);
  assert.deepEqual(h.calls.slice(1).map(call => call.body.theme_mode), ['dark', 'light']);
});

test('旧设置回放不会切换配色，显式改色匹配预设或使用自定义颜色', async () => {
  const h = harness({
    storage: new Map([[KEY, JSON.stringify({ ...DEFAULT_PRESET, color_style: 'editorial_paper' })]]),
    request: async () => respond({ ...DEFAULT_PRESET, color_style: 'editorial_paper' }),
  });
  const settings = read('js/settings.js');
  const applyAccent = vm.runInNewContext(
    '(' + settings.match(/function applyAccent\(color, options\) \{[\s\S]*?\n\}/)[0] + ')',
    { window: h.window },
  );
  await settle();
  for (const value of ['', 'blue', '#2c2520', '#3b5bdb']) applyAccent(value);
  assert.equal(h.appearance.getState().color_style, 'editorial_paper');
  await h.flush();
  assert.deepEqual(h.calls.map(call => call.method), ['GET']);

  applyAccent('#3b5bdb', { explicit: true });
  assert.equal(h.appearance.getState().color_style, 'slate_indigo');
  applyAccent('green', { explicit: true });
  assert.equal(h.appearance.getState().color_style, 'custom');
  assert.equal(h.tokens.get('--accent'), '#22c55e');
});

test('头部脚本在样式加载前恢复有效的自定义色并拒绝无效值', () => {
  const html = read('index.html');
  const bootstrap = html.match(/<script>([\s\S]*?)<\/script>/);
  assert.ok(bootstrap.index < html.indexOf('<link rel="stylesheet"'));
  const run = saved => {
    const tokens = new Map();
    const root = { dataset: {}, style: { setProperty: tokens.set.bind(tokens) } };
    vm.runInNewContext(bootstrap[1], {
      document: { documentElement: root },
      localStorage: { getItem: () => JSON.stringify(saved) },
    });
    return { dataset: root.dataset, tokens };
  };
  const { dataset, tokens } = run(REMOTE_CUSTOM);
  assert.deepEqual(dataset, { theme: 'light', colorStyle: 'custom', buttonStyle: 'soft_tactile' });
  assert.deepEqual(Object.fromEntries(tokens), {
    '--bg': '#101010', '--bg-sidebar': '#161616', '--fg': '#f4f4f4', '--accent': '#abcdef',
  });
  const invalid = run({
    ...REMOTE_CUSTOM,
    custom_colors: { bg: '#fff', surface: '#abcdef\n', text: 'red; color:blue', accent: '#ABCDEF' },
  });
  assert.deepEqual([...invalid.tokens], [['--accent', '#abcdef']]);
  assert.equal(run({ ...REMOTE_CUSTOM, color_style: 'monochrome' }).tokens.size, 0);
});

test('白天和黑夜的次要文字在画布及工作台表面均达到 4.5:1', () => {
  const { relativeLuminance } = harness().appearance;
  const css = read('theme.css');
  const blocks = [...css.matchAll(/\[data-theme="(?:light|dark)"\]\s*\{([^}]+)\}/g)];
  assert.equal(blocks.length, 2);
  const contrast = (ink, surface) => contrastRatio(relativeLuminance, ink, surface);
  for (const [, block] of blocks) {
    const tokens = Object.fromEntries([...block.matchAll(/(--[\w-]+):\s*(#[0-9a-f]{6});/g)].map(([, name, color]) => [name, color]));
    for (const surface of ['--bg', '--bg-sidebar', '--bg-elevated', '--bg-input', '--bg-hover', '--bg-active']) {
      assert.ok(contrast(tokens['--fg-faint'], tokens[surface]) >= 4.5, `${tokens['--fg-faint']} / ${surface}`);
    }
  }
  // cursor.css 不再重复定义颜色令牌，唯一真源在 theme.css。
  assert.equal([...read('css/cursor.css').matchAll(/\[data-theme="(?:light|dark)"\]\s*\{([^}]+)\}/g)].length, 0);
});

test('每套软件配色的昼夜令牌均完整，文字、链接、焦点环和填色按钮达到 4.5:1', () => {
  const { PRESETS, relativeLuminance } = harness().appearance;
  const css = read('theme.css');
  const [, sharedSelectors, sharedBlock] = css.match(/:root:is\(([^)]+)\)\s*\{([^}]+)\}/);
  const backgrounds = [
    '--bg', '--bg-sidebar', '--bg-elevated', '--bg-input', '--bg-hover', '--bg-active',
    '--bg-code', '--bg-code-edit', '--bg-message', '--accent-soft', '--user-bubble',
  ];
  const readable = ['--fg', '--fg-strong', '--fg-dim', '--fg-faint', '--accent', '--accent-ink', '--accent-dim', '--focus-ring'];
  for (const id of Object.keys(SOFTWARE_PRESETS)) {
    assert.ok(sharedSelectors.includes(`[data-color-style="${id}"]`), id);
    const block = css.match(new RegExp(`:root\\[data-color-style="${id}"\\]\\s*\\{([^}]+)\\}`))?.[1];
    assert.ok(block, id);
    const tokens = { ...declarations(sharedBlock), ...declarations(block) };
    for (const mode of ['light', 'dark']) {
      const color = token => resolveColor(tokens[token], tokens, mode);
      function check(ink, surface) {
        const ratio = contrastRatio(relativeLuminance, color(ink), color(surface));
        assert.ok(ratio >= 4.5, `${id} ${mode} ${ink} / ${surface}: ${ratio.toFixed(3)}:1`);
      }
      for (const surface of backgrounds) {
        for (const ink of readable) check(ink, surface);
      }
      for (const fill of ['--accent', '--accent-hover']) check('--on-accent', fill);
      for (const border of ['--border', '--border-strong']) color(border);
      assert.deepEqual([...PRESETS[id][mode]], ['--bg', '--bg-sidebar', '--accent'].map(color));
    }
  }
});

test('四种按钮风格在每套昼夜配色下的常态与悬停文字均达到 4.5:1', () => {
  const { PRESETS, relativeLuminance, deriveCustomTokens } = harness().appearance;
  const css = read('theme.css');
  const block = selector => declarations(css.split(`${selector} {`)[1].split('}')[0]);
  const roots = Object.assign({}, ...[...css.matchAll(/^:root \{([^}]+)\}/gm)].map(([, body]) => declarations(body)));
  const [, , presetDefaults] = css.match(/:root:is\(([^)]+)\)\s*\{([^}]+)\}/);
  const softMonochrome = declarations(css.match(/^:root:where\(\[data-color-style="monochrome"\].*\{([^}]+)\}/m)[1]);
  for (const mode of ['light', 'dark']) {
    const theme = block(`[data-theme="${mode}"]`);
    for (const preset of Object.keys(PRESETS)) {
      const palette = preset === 'monochrome' ? softMonochrome : preset === 'custom'
        ? deriveCustomTokens({ accent: '#757575', bg: '#777777', surface: '#777777', text: '#777777' }, mode)
        : { ...declarations(presetDefaults), ...block(`:root[data-color-style="${preset}"]`) };
      for (const style of Object.keys(BUTTON_STYLES)) {
        const styleTokens = style === DEFAULT_BUTTON_STYLE ? {} : block(`:root[data-button-style="${style}"]`);
        const tokens = { ...theme, ...roots, ...palette, ...styleTokens };
        const color = token => resolveColor(tokens[token], tokens, mode);
        for (const [ink, surface] of [
          ['--btn-fg', '--btn-bg'], ['--btn-fg', '--btn-hover-bg'],
          ['--btn-primary-fg', '--btn-primary-bg'], ['--btn-primary-fg', '--btn-primary-hover-bg'],
        ]) {
          const ratio = contrastRatio(relativeLuminance, color(ink), color(surface));
          assert.ok(ratio >= 4.5, `${mode} / ${preset} / ${style} / ${ink} / ${surface}: ${ratio.toFixed(3)}:1`);
        }
        if (preset === 'monochrome' && style === DEFAULT_BUTTON_STYLE) {
          assert.equal(color('--btn-bg'), mode === 'light' ? '#ffffff' : '#1e2025');
          assert.equal(color('--btn-primary-bg'), mode === 'light' ? '#383c45' : '#e6e8ed');
          assert.ok(contrastRatio(relativeLuminance, color('--btn-primary-fg'), color('--btn-primary-bg')) >= 10);
        }
      }
    }
  }
});

test('新对话、发送、论文库及消息编辑保存共用主按钮令牌，核查和搜索共用可读令牌', () => {
  const theme = read('theme.css');
  const shell = read('css/research-shell.css');
  const cursor = read('css/cursor.css');
  const [, primary] = theme.match(/^:root :where\(([^{}]+)\) \{\s*--button-bg: var\(--btn-primary-bg\);/m);
  for (const selector of ['#btn-new', '.send-btn', '.papers-btn-primary', '.cm-edit-save']) {
    assert.ok(primary.includes(selector), selector);
  }
  assert.match(theme, /--button-fg: var\(--btn-primary-fg\);/);
  assert.match(theme, /--button-hover-bg: var\(--btn-primary-hover-bg\);/);
  assert.match(theme, /&:disabled\s*\{[^}]*background: var\(--btn-disabled-bg\);[^}]*color: var\(--btn-disabled-fg\);/);
  assert.doesNotMatch(shell, /\.cm-edit-actions button(?::hover)?\s*\{[^}]*background:/);
  assert.match(cursor, /\.message-content a\.md-link\s*\{[^}]*color:\s*var\(--accent-ink\);/);
  assert.match(cursor, /\.message-content a\.md-link:hover\s*\{[^}]*color:\s*var\(--accent-ink\);/);
  for (const css of [shell, read('css/claim-review.css'), read('css/source-verification.css')]) {
    assert.match(css, /:focus-visible\s*\{[^}]*outline:\s*2px solid var\(--focus-ring\);/);
  }
  assert.match(read('css/chat-blocks.css'), /\.web-search-tag\s*\{[^}]*background:\s*var\(--bg-active\);[^}]*color:\s*var\(--fg-strong\);/);
});

test('样式表定义纯白和纯黑、内联核查摘要及限高的引用审计', () => {
  const cursor = read('css/cursor.css');
  const shell = read('css/research-shell.css');
  const theme = read('theme.css');
  assert.match(theme, /\[data-theme="light"\]\s*\{[^}]*--bg:\s*#ffffff;/);
  assert.match(theme, /\[data-theme="dark"\]\s*\{[^}]*--bg:\s*#000000;/);
  assert.doesNotMatch(cursor, /\[data-theme="(?:light|dark)"\]\s*\{/);
  for (const [selector, css] of [
    ['generation-provenance', cursor],
    ['claim-review', read('css/claim-review.css')],
    ['source-verification', read('css/source-verification.css')],
  ]) {
    assert.match(css, new RegExp(`\\.${selector}:not\\(\\[open\\]\\)\\s*\\{[^}]*display: inline-block;[^}]*width: auto;`));
  }
  assert.match(shell, /\.source-verification\):not\(\[open\]\)\s*\{[^}]*border-radius:\s*999px;/);
  assert.match(shell, /\.source-verification\)\[open\]\s*\{[^}]*width:\s*100%;/);
  assert.doesNotMatch(shell, /\.generation-provenance[^{}]*\{[^}]*\border\s*:/);
  assert.match(cursor, /\.citation-audit\s*\{[^}]*max-height:\s*112px;[^}]*overflow-y:\s*auto;/);
  assert.match(shell, /body\[data-active-view="chat"\] #status-tokens\s*\{\s*display:\s*none;/);
});

test('侧栏副标题在视觉上隐藏，同时保留给屏幕阅读器', () => {
  const shell = read('css/research-shell.css');
  assert.match(shell, /\.shell-product\s*\{[^}]*position:\s*relative;/);
  const [, subtitle] = shell.match(/\.shell-product small\s*\{([^}]+)\}/);
  for (const declaration of [
    'position: absolute', 'width: 1px', 'height: 1px', 'padding: 0', 'margin: -1px',
    'overflow: hidden', 'clip: rect(0, 0, 0, 0)', 'white-space: nowrap', 'border: 0',
  ]) {
    assert.ok(subtitle.includes(declaration + ';'), declaration);
  }
  assert.doesNotMatch(subtitle, /display:\s*none|visibility:\s*hidden/);
});
