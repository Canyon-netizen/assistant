import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const read = path => readFileSync(new URL('../' + path, import.meta.url), 'utf8');
const source = read('js/appearance.js');
const KEY = 'ra_appearance_v1';
const PENDING_KEY = 'ra_appearance_v1_pending';
const API = '/api/ui/appearance';
const DEFAULT_PRESET = { theme_mode: 'light', color_style: 'monochrome' };
const REMOTE_CUSTOM = {
  theme_mode: 'light', color_style: 'custom',
  custom_colors: { accent: '#abcdef', bg: '#101010', surface: '#161616', text: '#f4f4f4' },
};
const respond = appearance => ({ ok: true, json: async () => ({ status: 'ok', appearance }) });
const settle = () => new Promise(resolve => setImmediate(resolve));

function contrastRatio(relativeLuminance, left, right) {
  const [a, b] = [left, right].map(relativeLuminance);
  return (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
}

function harness({ storage = new Map(), request = async () => ({ ok: false }), systemDark = false } = {}) {
  const calls = [];
  const timers = new Map();
  const tokens = new Map();
  const root = {
    dataset: {},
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
  return { appearance: window.Appearance, window, root, tokens, calls, storage, flush, status, button, icon, media };
}

test('默认白天黑白，提供六套带预览的配色', () => {
  const { appearance, root, calls } = harness();
  assert.equal(appearance.getState().theme_mode, 'light');
  assert.equal(appearance.getState().color_style, 'monochrome');
  assert.deepEqual(root.dataset, { theme: 'light', colorStyle: 'monochrome' });
  assert.deepEqual(Object.keys(appearance.PRESETS), [
    'monochrome', 'editorial_paper', 'slate_indigo', 'emerald_lab', 'rose_crimson', 'custom',
  ]);
  for (const preset of Object.values(appearance.PRESETS)) {
    assert.match(preset.label, /[\p{Script=Han}]/u);
    for (const mode of ['light', 'dark']) assert.ok(preset[mode].every(hex => /^#[a-f0-9]{6}$/.test(hex)));
  }
  assert.equal(calls[0].url, API);
  assert.equal(calls[0].method, 'GET');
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
  assert.deepEqual(root.dataset, { theme: 'dark', colorStyle: 'custom' });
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
  assert.deepEqual(root.dataset, { theme: 'light', colorStyle: 'monochrome' });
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
  assert.deepEqual(root.dataset, { theme: 'dark', colorStyle: 'slate_indigo' });
  appearance.toggleDayNight();
  assert.deepEqual(root.dataset, { theme: 'light', colorStyle: 'slate_indigo' });
  await flush();
  assert.deepEqual(calls.map(call => call.method), ['GET']);

  finishGet(respond({ ...REMOTE_CUSTOM, theme_mode: 'dark' }));
  await settle();
  assert.deepEqual(root.dataset, { theme: 'light', colorStyle: 'custom' });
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
  const remote = { theme_mode: 'dark', color_style: 'rose_crimson' };
  const { appearance, root, storage, flush } = harness({
    request: async ({ method }) => method === 'GET' ? respond(remote) : { ok: false },
  });
  await settle();
  assert.deepEqual(root.dataset, { theme: 'dark', colorStyle: 'rose_crimson' });
  appearance.applyAppearance({ theme_mode: 'light', color_style: 'editorial_paper' });
  await flush();
  const restarted = harness({
    storage,
    request: async ({ method }) => method === 'GET' ? respond(remote) : { ok: true },
  });
  await settle();
  assert.deepEqual(restarted.root.dataset, { theme: 'light', colorStyle: 'editorial_paper' });
  await restarted.flush();
  assert.equal(restarted.calls.at(-1).body.color_style, 'editorial_paper');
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
  assert.deepEqual(dataset, { theme: 'light', colorStyle: 'custom' });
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
  for (const css of [read('theme.css'), read('css/cursor.css')]) {
    const blocks = [...css.matchAll(/\[data-theme="(?:light|dark)"\]\s*\{([^}]+)\}/g)];
    assert.equal(blocks.length, 2);
    const contrast = (ink, surface) => contrastRatio(relativeLuminance, ink, surface);
    for (const [, block] of blocks) {
      const tokens = Object.fromEntries([...block.matchAll(/(--[\w-]+):\s*(#[0-9a-f]{6});/g)].map(([, name, color]) => [name, color]));
      for (const surface of ['--bg', '--bg-sidebar', '--bg-elevated', '--bg-input', '--bg-hover', '--bg-active']) {
        assert.ok(contrast(tokens['--fg-faint'], tokens[surface]) >= 4.5, `${tokens['--fg-faint']} / ${surface}`);
      }
    }
  }
});

test('消息编辑保存按钮常态和悬停配对填色及文字色，核查和搜索共用可读令牌', () => {
  const theme = read('theme.css');
  const shell = read('css/research-shell.css');
  const cursor = read('css/cursor.css');
  assert.match(theme, /\.cm-edit-save\s*\{[^}]*background:\s*var\(--accent\);[^}]*color:\s*var\(--on-accent\);[^}]*border-color:\s*var\(--accent\);/);
  assert.match(theme, /\.cm-edit-save:hover\s*\{[^}]*background:\s*var\(--accent-hover\);[^}]*color:\s*var\(--on-accent\);/);
  assert.doesNotMatch(shell, /\.cm-edit-actions button(?::hover)?\s*\{[^}]*background:/);
  assert.match(cursor, /\.message-content a\.md-link\s*\{[^}]*color:\s*var\(--accent-ink\);/);
  assert.match(cursor, /\.message-content a\.md-link:hover\s*\{[^}]*color:\s*var\(--accent-ink\);/);
  for (const css of [shell, read('css/claim-review.css'), read('css/source-verification.css')]) {
    assert.match(css, /:focus-visible\s*\{[^}]*outline:\s*2px solid var\(--focus-ring\);/);
  }
  assert.match(read('index.html'), /\.web-search-tag\s*\{[^}]*background:\s*var\(--bg-active\);[^}]*color:\s*var\(--fg-strong\);/);
});

test('样式表定义纯白和纯黑、内联核查摘要及限高的引用审计', () => {
  const cursor = read('css/cursor.css');
  const shell = read('css/research-shell.css');
  const theme = read('theme.css');
  for (const css of [cursor, theme]) {
    assert.match(css, /\[data-theme="light"\]\s*\{[^}]*--bg:\s*#ffffff;/);
    assert.match(css, /\[data-theme="dark"\]\s*\{[^}]*--bg:\s*#000000;/);
  }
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
