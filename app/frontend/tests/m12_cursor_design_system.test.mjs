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

test('九个产品入口保留标题、顺序、副标题与点击绑定，并各有一枚线性图标', () => {
  const products = [
    ['projects', '课题与关注方向', '我在做什么、关心什么', "setActivity('projects')"],
    ['discovery', '每日发现', '今天有哪些新论文值得看', "ResearchShell.open('discovery')"],
    ['reading', '阅读', '这篇讲了什么、靠不靠谱', "ResearchShell.open('reading')"],
    ['papers', '论文库与笔记', '我读过、存了什么', 'Papers.openPanel()'],
    ['files', '文件索引', '本地已索引全文与向量', "setActivity('files')"],
    ['ideas', '构思', '下一步可以做什么', "ResearchShell.open('ideas')"],
    ['workflows', '研究执行', '把想法做成实验和论文', "setActivity('workflows')"],
    ['reports', '汇报', '组会讲什么、这周做了什么', "ResearchShell.open('reports')"],
    ['tasks', '代办与面板', '谁在替我干活、什么在等我决定', "ResearchShell.open('tasks')"],
  ];
  const sidebar = html.match(/<aside id="activity"[^>]*>[\s\S]*?<\/aside>/)?.[0];
  assert.ok(sidebar);
  const buttons = [...sidebar.matchAll(/<button class="activity-btn shell-product"([^>]*)>([\s\S]*?)<\/button>/g)];
  assert.equal(buttons.length, products.length);
  const shapes = new Set();
  for (const [i, [, attributes, children]] of buttons.entries()) {
    const [id, title, subtitle, handler] = products[i];
    assert.equal(attributes, ` id="act-${id}" data-activity="${id}" title="${title}" onclick="${handler}"`);
    const icon = children.match(/^\s*<svg class="shell-nav-icon" viewBox="0 0 24 24" aria-hidden="true">((?:<(?:path|rect|circle) [^>]+\/>)+)<\/svg>\s*/);
    assert.ok(icon, id);
    assert.doesNotMatch(icon[1], /\b(?:fill|stroke|style|on\w+)\s*=/);
    assert.equal(children.slice(icon[0].length).trim(), `<span>${title}<small>${subtitle}</small></span>`);
    shapes.add(icon[1]);
  }
  assert.equal(shapes.size, products.length);
});

test('侧栏与顶栏共用紧凑尺寸，并保留窄屏抽屉的对齐', () => {
  assert.match(rule(':root'), /--cursor-sidebar-width:\s*220px/);
  assert.match(rule(':root'), /--cursor-tabbar-height:\s*46px/);
  assert.match(rule('#activity'), /border-inline-end:\s*1px solid var\(--cursor-hairline\)/);
  assert.match(rule('#activity .activity-btn'), /height:\s*32px;[\s\S]*?gap:\s*9px;[\s\S]*?border-radius:\s*7px/);
  const icon = rule('#activity .shell-nav-icon');
  assert.match(icon, /width:\s*15px;[\s\S]*?height:\s*15px/);
  assert.match(icon, /fill:\s*none;[\s\S]*?stroke:\s*currentColor;[\s\S]*?stroke-width:\s*1\.65/);
  assert.match(icon, /color:\s*var\(--fg-dim\)\s*;/);
  assert.match(icon, /opacity:\s*1\s*;/);
  assert.match(rule('#activity .activity-btn:is(:hover, .active, [aria-current="page"]) svg'), /color:\s*var\(--fg-strong\)\s*;/);
  assert.match(rule('#activity .activity-btn:is(.active, [aria-current="page"])::before'), /width:\s*2px;\s*height:\s*16px/);
  assert.match(rule('#tabbar'), /flex-wrap:\s*nowrap/);
  const mobile = css.match(/@media \(max-width: 768px\)\s*\{((?:[^{}]|\{[^{}]*\})*)\}/)?.[1];
  assert.ok(mobile);
  const mobileRules = [...mobile.matchAll(/([^{}]+)\{([^{}]*)\}/g)];
  const drawer = rule('body.shell-nav-open #activity', mobileRules);
  assert.match(drawer, /top:\s*max\(58px, var\(--shell-topbar-h, 58px\)\)\s*;/);
  assert.match(rule('#tabbar', mobileRules), /min-height:\s*58px\s*;/);
  const anchored = css.match(/@supports \(top: anchor\(bottom\)\)\s*\{\s*@media \(max-width: 768px\)\s*\{((?:[^{}]|\{[^{}]*\})*)\}/)?.[1];
  assert.ok(anchored);
  const anchoredRules = [...anchored.matchAll(/([^{}]+)\{([^{}]*)\}/g)];
  assert.match(rule('#tabbar', anchoredRules), /anchor-name:\s*--cursor-mobile-tabbar\s*;/);
  assert.match(rule('body.shell-nav-open #activity', anchoredRules), /top:\s*max\(58px, anchor\(--cursor-mobile-tabbar bottom, var\(--shell-topbar-h, 58px\)\)\)\s*;/);
});

test('顶栏选中按钮及其悬停态继续使用按钮风格令牌', () => {
  const shellRules = [...read('../css/research-shell.css').matchAll(/([^{}]+)\{([^{}]*)\}/g)];
  for (const [state, token] of [['.active', '--btn-'], ['.active:hover', '--btn-hover-']]) {
    const selector = '#tabbar .shell-top-action' + state;
    const declarations = rule(selector, shellRules);
    for (const [property, suffix] of [['background', 'bg'], ['border-color', 'border'], ['box-shadow', 'shadow']]) {
      assert.ok(declarations.includes(`${property}:var(${token}${suffix})`), `${selector} ${property}`);
    }
  }
  for (const [, selectors, declarations] of rules) {
    if (!selectors.includes('.shell-top-action')) continue;
    assert.doesNotMatch(declarations, /(?:^|;)\s*(?:background(?:-color)?|border(?:-color)?|box-shadow)\s*:/, selectors.trim());
  }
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
  assert.match(rule('#tabbar > button:focus-visible'), /outline:\s*2px solid var\(--accent\);\s*outline-offset:\s*2px/);
  assert.match(rule('dialog.br-dialog'), /border-radius:\s*14px/);
  assert.match(css, /dialog::backdrop[^{}]*\{[^}]*backdrop-filter:\s*blur\(6px\)/);
  const [motion] = css.match(/@media \(prefers-reduced-motion: reduce\)\s*\{[\s\S]+/) ?? [];
  assert.ok(motion);
  assert.match(motion, /animation:\s*none/);
  assert.match(motion, /transition:\s*none/);
  assert.match(motion, /transform:\s*none/);
  assert.match(css, /@media \(prefers-reduced-motion: no-preference\)\s*\{[\s\S]*?transform:\s*translateY\(-1px\)/);
  assert.doesNotMatch(css, /!important/);
  for (const selector of ['#activity', '#tabbar', '#messages', '#composer', 'dialog.br-dialog', '.mp-modal', '#settings-modal .settings-modal']) {
    assert.doesNotMatch(rule(selector), /\bdisplay\s*:/, selector);
  }
});

test('三个交付文件只使用 LF 换行', () => {
  for (const file of ['../index.html', '../css/cursor-overhaul.css', './m12_cursor_design_system.test.mjs']) {
    assert.ok(!readFileSync(new URL(file, import.meta.url)).includes(0x0d), file);
  }
});
