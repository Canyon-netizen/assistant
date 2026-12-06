import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

const read = file => readFileSync(new URL(file, import.meta.url), 'utf8');
const html = read('../index.html');
const css = read('../css/cursor-overhaul.css').replace(/\/\*[\s\S]*?\*\//g, '');
const rules = [...css.matchAll(/([^{}]+)\{([^{}]*)\}/g)];

// 逐行匹配选择器，避免把其他组件或状态的声明算进当前判据。
function rule(selector, sourceRules = rules) {
  const match = sourceRules.find(([, selectors]) =>
    selectors.trim() === selector ||
    selectors.trim().split(/,(?![^()]*\))/).some(part => part.trim() === selector));
  assert.ok(match, `缺少样式 ${selector}`);
  return match[2];
}

test('视觉层是最后一个样式表，并紧跟投稿答辩样式', () => {
  const styles = [...html.matchAll(/<link rel="stylesheet" href="([^"]+)">/g)].map(([, path]) => path);
  assert.deepEqual(styles.slice(-2), [
    '/static/css/submission-rebuttal.css',
    '/static/css/cursor-overhaul.css',
  ]);
  assert.equal(styles.filter(path => path.endsWith('/cursor-overhaul.css')).length, 1);
  assert.match(html, /href="\/static\/css\/submission-rebuttal\.css">\s*<link rel="stylesheet" href="\/static\/css\/cursor-overhaul\.css">/);
  assert.match(html, /href="\/static\/css\/ideation-workbench\.css">\s*<link rel="stylesheet" href="\/static\/css\/files-index\.css">/);
});

test('延迟脚本按相邻依赖顺序装配', () => {
  assert.match(html, /<script src="\/static\/js\/files-index\.js" defer><\/script>\s*<script src="\/static\/js\/research-shell\.js" defer><\/script>/);
  const scripts = [...html.matchAll(/<script src="\/static\/js\/([^"]+)" defer><\/script>/g)]
    .map(([, file]) => file);
  const hub = scripts.indexOf('agent-hub.js');
  assert.notEqual(hub, -1);
  assert.deepEqual(scripts.slice(hub, hub + 4), [
    'agent-hub.js', 'budget-relay.js', 'command-palette.js', 'copilot-drawer.js',
  ]);
  for (const file of ['command-palette.js', 'copilot-drawer.js']) {
    assert.equal(html.split(`/static/js/${file}`).length - 1, 1);
  }
  assert.match(html, /src="\/static\/js\/agent-hub\.js" defer><\/script>\s*<script src="\/static\/js\/budget-relay\.js" defer><\/script>\s*<script src="\/static\/js\/command-palette\.js" defer><\/script>\s*<script src="\/static\/js\/copilot-drawer\.js" defer><\/script>/);
});

test('全局导航保留入口顺序、标题、点击绑定和独立线性图标', () => {
  const products = [
    ['act-home', '今天', "setActivity('home')", '今天'],
    ['act-papers', '知识库', 'Papers.openPanel()', '论文库与知识库'],
    ['act-explore', '自由探索', 'window.Chat?.openExploration?.()'],
    ['v2-nav-brainstorm', '思维风暴', 'window.BrainstormStudio?.open?.()'],
    ['act-skills', '能力中心', "setActivity('skills')", '能力中心'],
  ];
  const global = html.match(/<div class="shell-nav-global"[^>]*>([\s\S]*?)<div class="shell-nav-section-head"/)?.[1];
  assert.ok(global);
  const navButtons = /<button([^>]*id="(?:act-[^"]+|v2-nav-brainstorm)"[^>]*)>([\s\S]*?)<\/button>/g;
  const buttons = [...global.matchAll(navButtons)];
  assert.equal(buttons.length, products.length);
  for (const [region, id, title, handler] of [
    [html.match(/<aside id="workspace-overview"[\s\S]*?<\/aside>/)[0], 'discovery', '每日发现', "ResearchShell.open('discovery')"],
    [html.match(/<div class="shell-nav-section-head shell-conversations-head">[\s\S]*?<\/div>/)[0], 'chat', '对话', "setActivity('chat')"],
  ]) {
    buttons.push([...region.matchAll(navButtons)][0]);
    products.push([`act-${id}`, id === 'chat' ? '最近对话' : title, handler, title]);
  }
  const shapes = new Set();
  for (const [i, [, attributes, children]] of buttons.entries()) {
    const [id, label, handler, title] = products[i];
    assert.ok(attributes.includes(`id="${id}"`), id);
    assert.ok(attributes.includes(`onclick="${handler}"`), id);
    if (title) assert.ok(attributes.includes(`title="${title}"`), id);
    const icon = children.match(/^\s*<svg(?: class="shell-nav-icon")? viewBox="0 0 24 24" aria-hidden="true">((?:<(?:path|rect|circle) [^>]+\/>)+)<\/svg>\s*/);
    assert.ok(icon, id);
    assert.doesNotMatch(icon[1], /\b(?:fill|stroke|style|on\w+)\s*=/);
    assert.equal(children.slice(icon[0].length).trim(), `<span>${label}</span>`);
    shapes.add(icon[1]);
  }
  assert.equal(shapes.size, products.length);
  assert.match(html.match(/<details id="workspace-more"[\s\S]*?<\/details>/)[0], /id="act-automations"/);
});

test('侧栏使用紧凑尺寸，窄屏抽屉从无顶栏画布顶边展开', () => {
  assert.doesNotMatch(html, /<[^>]+\bid="tabbar"/);
  assert.match(rule(':root'), /--cursor-sidebar-width:\s*244px/);
  assert.match(rule('#activity'), /border-inline-end:\s*1px solid var\(--cursor-hairline\)/);
  assert.match(rule('#activity .activity-btn'), /height:\s*32px;[\s\S]*?gap:\s*9px;[\s\S]*?border-radius:\s*7px/);
  const icon = rule('#activity .shell-nav-icon');
  assert.match(icon, /width:\s*15px;[\s\S]*?height:\s*15px/);
  assert.match(icon, /fill:\s*none;[\s\S]*?stroke:\s*currentColor;[\s\S]*?stroke-width:\s*1\.65/);
  assert.match(icon, /color:\s*var\(--fg-dim\)\s*;/);
  assert.match(icon, /opacity:\s*1\s*;/);
  const shell = read('../css/research-shell.css');
  const mobile = shell.match(/@media \(max-width:\s*768px\)\s*\{((?:[^{}]|\{[^{}]*\})*)\}/g);
  assert.ok(mobile);
  const mobileRules = [...mobile.join('\n').matchAll(/([^{}]+)\{([^{}]*)\}/g)];
  const drawer = rule('body.shell-nav-open #activity', mobileRules);
  assert.match(drawer, /position:\s*absolute;[^}]*top:\s*0;[^}]*width:\s*min\(var\(--cursor-sidebar-width\), 100%\);[^}]*z-index:\s*var\(--z-drawer\)/);
  assert.match(rule('#main > #shell-nav-toggle', mobileRules), /display:\s*inline-grid/);
});

test('侧栏选中项、悬停图标和画布角按钮使用主题令牌', () => {
  const state = rule('#activity .activity-btn:is(.active, [aria-current="page"])');
  assert.match(state, /background:\s*var\(--bg-active\)/);
  assert.match(state, /color:\s*var\(--fg-strong\)/);
  assert.match(rule('#activity .activity-btn:is(:hover, .active, [aria-current="page"]) svg'), /color:\s*var\(--fg-strong\)/);
  assert.match(rule('#activity .activity-btn:is(.active, [aria-current="page"])::before'),
    /width:\s*2px;\s*height:\s*16px;\s*background:\s*var\(--accent\)/);
  assert.match(read('../css/research-shell.css'),
    /:is\(\.shell-icon-btn, \.shell-nav-inline-action, \.shell-corner-btn\):hover\s*\{[^}]*background:\s*var\(--bg-hover\)/);
});

test('对话列和输入框共用宽度、轻描边与主题阴影', () => {
  assert.match(rule(':root'), /--cursor-reading-width:\s*780px/);
  assert.match(rule(':root'), /--cursor-hairline:\s*color-mix\(in srgb, var\(--border\) 68%, transparent\)/);
  assert.match(css, /#messages > :is\([^{]+\)\s*\{\s*max-width:\s*var\(--cursor-reading-width\)/);
  const composer = rule('.composer-wrap');
  assert.match(composer, /max-width:\s*var\(--cursor-reading-width\)/);
  assert.match(composer, /border-radius:\s*14px/);
  assert.match(composer, /box-shadow:\s*var\(--cursor-composer-shadow\)/);
  assert.match(rule('.composer-wrap:focus-within'), /box-shadow:[^;]*color-mix/);
  assert.match(rule(':root[data-theme="dark"]'), /--cursor-composer-shadow:\s*0 6px 24px -6px/);
  assert.match(rule('.assistant > .message-content :is(.md-table-wrap, pre:not(.thinking-content))'), /border-radius:\s*10px/);
});

test('聊天输入框的焦点环由圆角外层绘制', () => {
  for (const selector of ['.composer-wrap #input:focus-visible', ':root[data-color-style="custom"] .composer-wrap #input:focus-visible']) {
    const inputFocus = rule(selector);
    assert.match(inputFocus, /outline:\s*none\s*;/);
    assert.match(inputFocus, /outline-offset:\s*0\s*;/);
  }
  assert.match(rule('.composer-wrap:focus-within'), /box-shadow:[^;]*var\(--focus-ring\)/);
});

test('分段托盘和画布使用主题表面并保留执行徽章', () => {
  for (const selector of ['.wf-view-switcher', '.pro-tabs', '#research-project-workbench .rp-section-tabs', '#reading-workbench .rw-tabs', '.iw-tabs']) {
    const tabs = rule(selector);
    assert.match(tabs, /padding:\s*3px/);
    assert.match(tabs, /border-radius:\s*9px/);
    assert.match(tabs, /background:\s*var\(--bg-input\)/);
  }
  assert.match(rule('.wf-editor-inline .wf-editor-box'), /padding-block-start:\s*2px/);
  const viewport = rule('.wf-editor-inline .wf-graph-viewport');
  assert.match(viewport, /min-height:\s*440px\s*;/);
  assert.match(viewport, /;\s*height:\s*clamp\(440px, 58vh, 660px\)\s*;/);
  assert.match(rule('.wf-graph-viewport'), /border-radius:\s*12px;[\s\S]*?radial-gradient\(color-mix\(in srgb, var\(--border-strong\) 55%, transparent\) 1px, transparent 1px\)/);
  assert.match(rule('.wf-graph-node'), /border-radius:\s*10px;\s*box-shadow:\s*var\(--cursor-shadow\)/);
  assert.match(rule('.wf-graph-run-badge'), /var\(--wf-run-color,/);
});

test('滚动条、焦点、模态和减少动效都有明确样式，组件仍管理显隐', () => {
  assert.match(rule('::-webkit-scrollbar'), /width:\s*6px;\s*height:\s*6px/);
  assert.match(rule('::-webkit-scrollbar-track'), /background:\s*transparent/);
  assert.match(rule('::-webkit-scrollbar-thumb'), /border-radius:\s*999px/);
  assert.match(rule('.shell-corner-btn:focus-visible'), /outline:\s*2px solid var\(--accent\);\s*outline-offset:\s*2px/);
  assert.match(rule('dialog.br-dialog'), /border-radius:\s*14px/);
  assert.match(css, /dialog::backdrop[^{}]*\{[^}]*backdrop-filter:\s*blur\(6px\)/);
  const [motion] = css.match(/@media \(prefers-reduced-motion: reduce\)\s*\{[\s\S]+/) ?? [];
  assert.ok(motion);
  assert.match(motion, /animation:\s*none/);
  assert.match(motion, /transition:\s*none/);
  assert.match(motion, /transform:\s*none/);
  assert.match(css, /@media \(prefers-reduced-motion: no-preference\)\s*\{[\s\S]*?transform:\s*translateY\(-1px\)/);
  assert.doesNotMatch(css, /!important/);
  for (const selector of ['#activity', '#messages', '#composer', 'dialog.br-dialog', '.mp-modal', '#settings-modal .settings-modal']) {
    assert.doesNotMatch(rule(selector), /\bdisplay\s*:/, selector);
  }
});

test('用户气泡将时间戳移至气泡外并屏蔽默认关闭的联网与记忆噪声提示', () => {
  assert.match(css, /\.message-container\.user\s*\{[^}]*background:\s*transparent/);
  assert.match(rule('.message-container.user > .message-content'), /background:\s*var\(--user-bubble\)/);
  assert.match(css, /\.message-container\.assistant > \.web-search-skip:has\(\.web-search-skip-btn\)/);
  assert.match(css, /\.message-container\.assistant > \.personal-memory-status:is\(\[data-state="disabled"\],\s*\[data-state="empty"\]\)/);
  assert.match(css, /\.message-container\.assistant\.thinking > :is\(\.message-meta:not\(\.message-stopped\),\s*\.perf-line\)\s*\{\s*display:\s*none;\s*\}/);
});

test('三个交付文件只使用 LF 换行', () => {
  for (const file of ['../index.html', '../css/cursor-overhaul.css', './m12_cursor_design_system.test.mjs']) {
    assert.ok(!readFileSync(new URL(file, import.meta.url)).includes(0x0d), file);
  }
});
