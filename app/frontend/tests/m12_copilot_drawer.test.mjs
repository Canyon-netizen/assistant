import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {createContext, runInContext} from 'node:vm';
import './helpers/mini-dom.mjs';
import {ensureUtilInContext} from './helpers/load-util.mjs';

const read = path => readFileSync(new URL('../' + path, import.meta.url), 'utf8');
const html = read('index.html');
const parsed = MiniDom.parseHtml(html);
const sources = Object.fromEntries(
  ['chat', 'proactive-client', 'research-shell', 'copilot-drawer'].map(name => [name, read('js/' + name + '.js')]),
);
const storageKey = 'ra_copilot_width_v1';

class TestEvent {
  constructor(type, options = {}) {
    this.type = type;
    Object.assign(this, options);
  }
  preventDefault() { this.defaultPrevented = true; }
  stopPropagation() { this.stopped = true; }
}

// 复用 MiniDom 的选择器与 classList，补上节点搬移、焦点和键盘冒泡。
function harness({platform = 'MacIntel', savedWidth, storageDenied, loading, noTabbar = true, noMain = false} = {}) {
  function listen(target) {
    const listeners = new Map();
    target.addEventListener = (type, fn, options) => {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push({fn, options});
    };
    target.deliver = (event, capture) => {
      for (const {fn, options} of [...(listeners.get(event.type) || [])]) {
        if ((options === true) !== capture) continue;
        if (options?.once) listeners.get(event.type).splice(listeners.get(event.type).findIndex(item => item.fn === fn), 1);
        fn(event);
      }
    };
    target.dispatchEvent = event => {
      event.target = target;
      const path = [target];
      for (let parent = target.parentNode; parent; parent = parent.parentNode) path.push(parent);
      for (const node of path.slice().reverse()) {
        node.deliver?.(event, true);
        if (event.stopped) return !event.defaultPrevented;
      }
      for (const node of event.bubbles ? path : [target]) {
        node.deliver?.(event, false);
        if (event.stopped) break;
      }
      return !event.defaultPrevented;
    };
    return target;
  }

  function node(tag, spec = {}) {
    const item = listen(MiniDom.mkEl(spec));
    item.nodeType = tag === '#comment' ? 8 : tag === '#text' ? 3 : 1;
    item.tagName = tag.toUpperCase();
    item.childNodes = [];
    item.parentNode = null;
    Object.defineProperties(item, {
      children: {get: () => item.childNodes.filter(child => child.nodeType === 1)},
      parentElement: {get: () => item.parentNode?.nodeType === 1 ? item.parentNode : null},
      nextSibling: {get: () => item.parentNode?.childNodes[item.parentNode.childNodes.indexOf(item) + 1] || null},
      hidden: {
        get: () => item.hasAttribute('hidden'),
        set: value => value ? item.setAttribute('hidden', '') : item.removeAttribute('hidden'),
      },
    });
    item.insertBefore = (child, anchor) => {
      assert.ok(anchor === null || anchor.parentNode === item);
      child.remove();
      const index = anchor === null ? item.childNodes.length : item.childNodes.indexOf(anchor);
      item.childNodes.splice(index, 0, child);
      child.parentNode = item;
      return child;
    };
    item.appendChild = child => item.insertBefore(child, null);
    item.append = (...children) => children.forEach(child => item.appendChild(typeof child === 'string' ? node('#text', {text: child}) : child));
    item.remove = () => {
      if (!item.parentNode) return;
      const siblings = item.parentNode.childNodes;
      siblings.splice(siblings.indexOf(item), 1);
      item.parentNode = null;
    };
    item.replaceWith = replacement => {
      item.parentNode.insertBefore(replacement, item);
      item.remove();
    };
    item.replaceChildren = (...children) => {
      for (const child of item.childNodes.slice()) child.remove();
      item.append(...children);
    };
    let markup = '';
    Object.defineProperty(item, 'innerHTML', {
      get: () => markup,
      set(value) {
        markup = value;
        item.replaceChildren();
        // SSE 更新聊天消息气泡的子节点。
        if (item.classList.contains('message-container') && value.includes('class="message-content"')) {
          item.append(node('span', {cls: 'message-content'}));
        }
      },
    });
    item.contains = child => child === item || (!!child?.parentNode && item.contains(child.parentNode));
    item.textContent = spec.text || '';
    item.focus = () => { document.activeElement = item; };
    item.click = () => item.dispatchEvent(new TestEvent('click', {bubbles: true}));
    item.style.setProperty = (name, value) => { item.style[name] = value; };
    item.style.getPropertyValue = name => item.style[name] || '';
    item.setSelectionRange = (start, end) => { item.selectionStart = start; item.selectionEnd = end; };
    let captured;
    item.setPointerCapture = id => { captured = id; };
    item.hasPointerCapture = id => captured === id;
    item.releasePointerCapture = () => { captured = undefined; };
    item.querySelectorAll = selector => MiniDom.descendants(item).filter(child => selector.split(',').some(part => {
      part = part.trim();
      if (part === '.mp-bg.open') return child.classList.contains('mp-bg') && child.classList.contains('open');
      const match = part.match(/^(dialog|details)\[open\]$/);
      return match ? child.tagName === match[1].toUpperCase() && child.open : MiniDom.matches(child, part);
    }));
    item.querySelector = selector => item.querySelectorAll(selector)[0] || null;
    return item;
  }

  const root = node('html');
  const document = listen({
    readyState: loading ? 'loading' : 'complete',
    documentElement: root,
    head: node('head'),
    body: node('body'),
    createElement: tag => node(tag),
    createElementNS: (namespace, tag) => Object.assign(node(tag), {namespaceURI: namespace}),
    createComment: text => node('#comment', {text}),
    getElementById: id => root.querySelector('#' + id),
    querySelector: selector => root.querySelector(selector),
    querySelectorAll: selector => root.querySelectorAll(selector),
  });
  root.parentNode = document;
  root.append(document.head, document.body);
  document.activeElement = document.body;
  const main = node('main', {id: 'main'});
  if (!noMain) document.body.appendChild(main);
  const tabbar = node('header', {id: 'tabbar'});
  const newButton = node('button', {id: 'btn-new'});
  if (!noTabbar) (noMain ? document.body : main).append(tabbar);
  tabbar.append(node('strong', {id: 'shell-page-title'}), newButton);
  const banner = node('div', {id: 'designer-banner', cls: 'designer-banner hidden'});
  const composer = node('div', {id: 'composer'});
  const input = node('textarea', {id: 'input'});
  const config = Object.assign(node('div', {id: 'config-panel', attrs: {role: 'dialog'}}), {hidden: true});
  const configPill = node('button', {id: 'config-pill'});
  const ctxPop = Object.assign(node('div', {id: 'ctx-pop', attrs: {role: 'dialog'}}), {hidden: true});
  const tokenCounter = node('button', {id: 'token-counter'});
  const slash = node('div', {id: 'papers-cmd'});
  slash.style.display = 'none';
  composer.append(input, configPill, config, tokenCounter, ctxPop, slash);

  const panels = parsed.panels.map(panel => node('section', {
    id: panel.id, cls: panel.cls, attrs: {'data-view-panel': panel.name},
  }));
  const original = [...panels, banner, composer].sort((a, b) =>
    html.indexOf('id="' + a.id + '"') - html.indexOf('id="' + b.id + '"'));
  for (const child of original) main.append(document.createComment(child.id), child, '\n');
  for (const entry of parsed.buttons) {
    const button = node('button', {
      id: entry.id, cls: entry.cls, attrs: {'data-activity': entry.activity}, dataset: {activity: entry.activity},
    });
    document.body.appendChild(button);
  }

  let attributeChanged;
  document.body.dataset = new Proxy({}, {
    set(target, key, value) {
      target[key] = value;
      if (key === 'activeView') attributeChanged?.();
      return true;
    },
  });
  const stored = new Map(savedWidth === undefined ? [] : [[storageKey, savedWidth]]);
  const opaqueStorage = () => { if (storageDenied) throw Error('storage unavailable'); };
  const win = listen({
    document, console, AbortController, TextDecoder, performance, Event: TestEvent, CustomEvent: TestEvent,
    navigator: {platform, language: 'zh-CN'}, location: {href: 'http://localhost/', search: ''},
    fetch: () => new Promise(() => {}),
    setTimeout: () => 0, clearTimeout() {}, setInterval: () => 0, clearInterval() {},
    requestAnimationFrame: () => 0, cancelAnimationFrame() {},
    matchMedia: () => ({matches: false, addEventListener() {}}),
    getComputedStyle: item => item.style,
    localStorage: {
      getItem(key) { opaqueStorage(); return stored.get(key) ?? null; },
      setItem(key, value) { opaqueStorage(); stored.set(key, value); },
    },
    MutationObserver: class {
      constructor(callback) { this.callback = callback; }
      observe() { attributeChanged = () => queueMicrotask(this.callback); }
      disconnect() { attributeChanged = undefined; }
    },
  });
  win.window = win;
  const context = ensureUtilInContext(createContext(win));
  const run = code => runInContext(code, context);
  const get = document.getElementById;
  const hidden = id => get(id).classList.contains('hidden');
  const activityStates = [];
  if (!loading) {
    for (const name of ['chat', 'proactive-client', 'research-shell']) run(sources[name]);
    win.addEventListener('activity-changed', event => {
      activityStates.push([event.detail.name, hidden('messages'), hidden('composer')]);
    });
  }
  run(sources['copilot-drawer']);
  return {
    win, document, get, main, tabbar, newButton, banner, composer, input, config, configPill, slash,
    stored, hidden, activityStates, drawer: win.CopilotDrawer,
    sideClick(name) {
      const entry = parsed.buttons.find(button => button.activity === name);
      assert.ok(entry?.onclick);
      return run(entry.onclick);
    },
    key(key, flags, target = document.activeElement) {
      const event = new TestEvent('keydown', {key, bubbles: true, ...flags});
      target.dispatchEvent(event);
      return event;
    },
    pointer(target, type, clientX) {
      target.dispatchEvent(new TestEvent(type, {pointerId: 7, button: 0, clientX, bubbles: true}));
    },
    chips: () => get('copilot-quick-prompts').children.map(chip => chip.textContent),
  };
}

function assertDocked(h) {
  assert.equal(h.drawer.isOpen(), true);
  assert.equal(h.get('copilot-dock-shell').hidden, false);
  assert.equal(h.get('copilot-resizer').hidden, false);
  assert.equal(h.document.body.classList.contains('copilot-docked'), true);
  assert.equal(h.get('shell-copilot-toggle').getAttribute('aria-pressed'), 'true');
  assert.equal(h.hidden('messages'), false);
  assert.equal(h.hidden('composer'), false);
}

function assertClosed(h, chatVisible) {
  assert.equal(h.drawer.isOpen(), false);
  assert.equal(h.get('copilot-dock-shell').hidden, true);
  assert.equal(h.get('copilot-resizer').hidden, true);
  assert.equal(h.document.body.classList.contains('copilot-docked'), false);
  assert.equal(h.get('shell-copilot-toggle').getAttribute('aria-pressed'), 'false');
  assert.equal(h.hidden('messages'), !chatVisible);
  assert.equal(h.hidden('composer'), !chatVisible);
}

test('DOMContentLoaded 装载顶栏按钮，重复 mount 只装载一次', () => {
  const h = harness({loading: true, noTabbar: false, noMain: true});
  assert.equal(h.get('shell-copilot-toggle'), null);
  h.document.dispatchEvent(new TestEvent('DOMContentLoaded'));
  const toggle = h.get('shell-copilot-toggle');
  assert.equal(toggle.parentNode, h.tabbar);
  assert.equal(toggle.nextSibling, h.newButton);
  assert.equal(toggle.getAttribute('aria-pressed'), 'false');
  assert.equal(toggle.getAttribute('aria-controls'), 'copilot-dock-shell');
  assert.equal(toggle.children.find(node => node.tagName === 'KBD').textContent, '⌘L');
  h.drawer.mount();
  h.document.dispatchEvent(new TestEvent('DOMContentLoaded'));
  assert.equal(h.document.querySelectorAll('#shell-copilot-toggle').length, 1);
  assert.equal(h.document.querySelectorAll('#ra-copilot-styles').length, 1);
  assert.equal(h.get('copilot-dock-shell'), null);
});

test('无顶栏时主画布挂载右上角副驾驶，抽屉占满主画布高度', () => {
  const h = harness();
  assert.equal(h.get('tabbar'), null);
  const toggle = h.get('shell-copilot-toggle');
  assert.equal(toggle.parentNode, h.main);
  assert.ok(toggle.classList.contains('shell-corner-btn--right'));
  assert.equal(toggle.getAttribute('aria-label'), '副驾驶');
  assert.equal(toggle.getAttribute('aria-controls'), 'copilot-dock-shell');
  assert.equal(toggle.querySelector('[fill="currentColor"]').getAttribute('d'), 'M12 16V4h5z');
  h.drawer.mount();
  assert.equal(h.document.querySelectorAll('#shell-copilot-toggle').length, 1);
  const styles = h.get('ra-copilot-styles').textContent;
  assert.match(styles, /#main > #shell-copilot-toggle\.shell-corner-btn--right\s*\{[^}]*inset-block-start:\s*8px;[^}]*inset-inline:\s*auto 8px;/);
  assert.match(styles, /#main:not\(:has\(> #tabbar\)\) > #copilot-dock-shell\s*\{\s*grid-area:\s*1 \/ 3;/);
  h.win.setActivity('papers');
  toggle.click();
  assertDocked(h);
  assert.equal(h.get('copilot-dock-shell').style.getPropertyValue('--copilot-top'), '0px');
  h.drawer.close();
  assertClosed(h, false);
});

test('主画布与旧顶栏均缺失时跳过初始化', () => {
  const h = harness({loading: true, noMain: true});
  h.document.dispatchEvent(new TestEvent('DOMContentLoaded'));
  h.drawer.mount();
  h.drawer.open();
  assert.equal(h.get('shell-copilot-toggle'), null);
  assert.equal(h.get('ra-copilot-styles'), null);
  assert.equal(h.drawer.isOpen(), false);
});

for (const view of ['workflows', 'papers']) {
  test(view + ' 停靠真实聊天，关闭后精确还原 DOM 和草稿', () => {
    const h = harness();
    h.win.setActivity(view);
    h.input.value = '未发送的草稿';
    const original = h.main.childNodes.slice();
    const messages = h.get('messages');
    const message = h.document.createElement('p');
    messages.appendChild(message);
    let clicks = 0;
    message.addEventListener('click', () => { clicks += 1; });
    h.get('shell-copilot-toggle').click();
    h.drawer.open();
    assertDocked(h);
    assert.deepEqual(h.get('copilot-chat-slot').children, [h.banner, messages, h.composer]);
    assert.equal(h.hidden('designer-banner'), true);
    message.click();
    assert.equal(clicks, 1);
    h.drawer.close();
    h.drawer.close();
    assertClosed(h, false);
    assert.deepEqual(h.main.childNodes.slice(0, -2), original);
    assert.equal(h.input.value, '未发送的草稿');
    assert.equal(h.get('messages').children[0], message);
    h.win.setActivity('chat');
    assertClosed(h, true);
    h.win.setActivity(view);
    assertClosed(h, false);
    assert.equal(h.main.querySelectorAll('[data-view-panel]').filter(panel => !panel.classList.contains('hidden')).length, 1);
  });
}

test('真实 setActivity 切换工作台后同步恢复聊天，切到聊天后还原原位', () => {
  const h = harness();
  h.win.setActivity('workflows');
  const original = h.main.childNodes.slice();
  h.drawer.open();
  assert.equal(h.get('copilot-context-badge').textContent, '当前视图：研究执行');
  assert.deepEqual(h.chips(), ['检查当前工作流漏洞', '推荐补充人工拍板节点']);
  h.win.setActivity('papers');

  assert.deepEqual(h.activityStates.at(-1), ['papers', true, true]);
  assertDocked(h);
  assert.equal(h.hidden('view-workflows'), true);
  assert.equal(h.hidden('papers-panel'), false);
  assert.equal(h.get('messages').parentNode.id, 'copilot-chat-slot');
  assert.equal(h.get('copilot-context-badge').textContent, '当前视图：论文库与笔记');
  assert.deepEqual(h.chips(), ['总结当前筛选论文空白', '对比这些论文方法差异']);

  h.sideClick('chat');
  assertClosed(h, true);
  assert.deepEqual(h.main.childNodes.slice(0, -2), original);
  assert.equal(h.hidden('papers-panel'), true);
});

test('共享主动面板入口和日报、周报、任务内页更新上下文', async () => {
  const h = harness();
  h.win.setActivity('workflows');
  h.drawer.open();
  h.win.ResearchShell.open('reports');
  assertDocked(h);
  assert.equal(h.get('copilot-context-badge').textContent, '当前视图：汇报');
  assert.equal(h.chips()[0], '把本期汇报提炼为组会 3 条结论');
  h.win.ProactiveClient.switchTab('weekly');
  await Promise.resolve();
  assert.equal(h.get('copilot-context-badge').textContent, '当前视图：汇报');
  h.win.ProactiveClient.switchTab('tasks');
  await Promise.resolve();
  assert.equal(h.get('copilot-context-badge').textContent, '当前视图：代办与面板');
  h.sideClick('discovery');
  assert.equal(h.get('copilot-context-badge').textContent, '当前视图：每日发现');
  assertDocked(h);
  assert.equal(h.drawer.contextForView('projects').label, '课题与关注方向');
  assert.equal(h.drawer.contextForView('reading').prompts[0], '总结当前筛选论文空白');
  assert.equal(h.drawer.contextForView('<img onerror=alert(1)>').label, '科研助手');
});

test('快捷提示触发原输入事件，保留草稿并把焦点和光标放回输入框', () => {
  const h = harness();
  h.win.setActivity('projects');
  h.drawer.open();
  const [first, second] = h.get('copilot-quick-prompts').children;
  const edits = [];
  h.composer.addEventListener('input', event => edits.push(event.target.value));
  first.click();
  assert.equal(h.input.value, '基于课题目标规划下周实验');
  assert.equal(h.document.activeElement, h.input);
  h.input.value += '\n我的实验日志\n';
  second.click();
  assert.equal(h.input.value, first.textContent + '\n我的实验日志\n' + second.textContent);
  first.click();
  assert.equal(h.input.value, first.textContent + '\n我的实验日志\n' + second.textContent + '\n' + first.textContent);
  assert.equal(h.input.selectionStart, h.input.value.length);
  assert.equal(h.document.activeElement, h.input);
  assert.deepEqual(edits, [first.textContent, first.textContent + '\n我的实验日志\n' + second.textContent, h.input.value]);
});

test('拖动和键盘改变宽度，屏幕阅读器值与持久化宽度一致', () => {
  const h = harness({savedWidth: '415'});
  h.win.setActivity('papers');
  h.drawer.open();
  const resizer = h.get('copilot-resizer');
  const width = () => h.main.style.getPropertyValue('--copilot-width');
  assert.equal(width(), '415px');
  assert.equal(resizer.tabIndex, 0);
  assert.equal(resizer.getAttribute('role'), 'separator');
  assert.equal(resizer.getAttribute('aria-orientation'), 'vertical');
  assert.equal(resizer.getAttribute('aria-valuemin'), '320');
  assert.equal(resizer.getAttribute('aria-valuemax'), '580');

  h.pointer(resizer, 'pointerdown', 700);
  assert.equal(resizer.hasPointerCapture(7), true);
  h.pointer(resizer, 'pointermove', 420);
  assert.equal(width(), '580px');
  assert.equal(resizer.getAttribute('aria-valuenow'), '580');
  h.pointer(resizer, 'pointermove', 950);
  h.pointer(resizer, 'pointerup', 950);
  assert.equal(resizer.hasPointerCapture(7), false);
  assert.equal(width(), '320px');
  assert.equal(h.stored.get(storageKey), '320');
  assert.equal(h.key('ArrowRight', {}, resizer).defaultPrevented, true);
  assert.equal(width(), '320px');
  assert.equal(h.key('ArrowLeft', {}, resizer).defaultPrevented, true);
  assert.equal(width(), '340px');
  assert.equal(resizer.getAttribute('aria-valuenow'), '340');
  assert.equal(h.stored.get(storageKey), '340');

  const reopened = harness({savedWidth: h.stored.get(storageKey)});
  reopened.win.setActivity('papers');
  reopened.drawer.open();
  assert.equal(reopened.main.style.getPropertyValue('--copilot-width'), '340px');
});

test('宽度限制支持存储异常，键盘调整仍可用', () => {
  const h = harness({storageDenied: true});
  const {clampWidth} = h.drawer;
  assert.equal(clampWidth(null), 400);
  assert.equal(clampWidth('bad'), 400);
  assert.equal(clampWidth(100), 320);
  assert.equal(clampWidth('410'), 410);
  assert.equal(clampWidth(800), 580);
  assert.equal(clampWidth(580, 450), 450);
  assert.equal(clampWidth('bad', 380), 380);
  assert.equal(clampWidth(580, 250), 320);
  h.win.setActivity('papers');
  h.drawer.open();
  assert.equal(h.main.style.getPropertyValue('--copilot-width'), '400px');
  h.key('ArrowLeft', {}, h.get('copilot-resizer'));
  assert.equal(h.main.style.getPropertyValue('--copilot-width'), '420px');
});

test('打开、拖动和窗口缩放均按主区宽度限位，窄屏浮层跟随顶栏底边', () => {
  const h = harness({savedWidth: '580', noTabbar: false});
  let mainWidth = 800;
  let barBottom = 61;
  h.main.getBoundingClientRect = () => ({width: mainWidth});
  h.tabbar.getBoundingClientRect = () => ({bottom: barBottom});
  h.win.setActivity('workflows');
  h.drawer.open();
  const resizer = h.get('copilot-resizer');
  const dock = h.get('copilot-dock-shell');
  const width = () => h.main.style.getPropertyValue('--copilot-width');
  assert.equal(width(), '376px');
  assert.equal(resizer.getAttribute('aria-valuemax'), '376');
  assert.equal(dock.style.getPropertyValue('--copilot-top'), '61px');
  assert.equal(h.stored.get(storageKey), '580');

  mainWidth = 1050;
  barBottom = 72;
  h.win.dispatchEvent(new TestEvent('resize'));
  assert.equal(width(), '580px');
  assert.equal(dock.style.getPropertyValue('--copilot-top'), '72px');

  h.pointer(resizer, 'pointerdown', 700);
  mainWidth = 850;
  h.pointer(resizer, 'pointermove', 470);
  assert.equal(width(), '426px');
  assert.equal(resizer.getAttribute('aria-valuemax'), '426');
  h.pointer(resizer, 'pointerup', 470);
  assert.equal(h.stored.get(storageKey), '426');
  mainWidth = 700;
  barBottom = 0;
  h.win.dispatchEvent(new TestEvent('resize'));
  assert.equal(width(), '320px');
  assert.equal(dock.style.getPropertyValue('--copilot-top'), '52px');
});

for (const [platform, modifier, other, hint, aria] of [
  ['MacIntel', 'metaKey', 'ctrlKey', '⌘L', 'Meta+L Meta+Shift+L'],
  ['Linux', 'ctrlKey', 'metaKey', 'Ctrl L', 'Control+L Control+Shift+L'],
  ['Win32', 'ctrlKey', 'metaKey', 'Ctrl L', 'Control+L Control+Shift+L'],
]) {
  test(platform + ' 的快捷键打开和关闭抽屉，聊天页聚焦输入框', () => {
    const h = harness({platform, noTabbar: false});
    const toggle = h.get('shell-copilot-toggle');
    assert.equal(toggle.children.find(node => node.tagName === 'KBD').textContent, hint);
    assert.equal(toggle.getAttribute('aria-keyshortcuts'), aria);
    h.win.setActivity('chat');
    const key = flags => h.key(flags?.shiftKey ? 'L' : 'l', {[modifier]: true, ...flags});
    assert.equal(key().defaultPrevented, true);
    assert.equal(h.get('copilot-dock-shell'), null);
    assert.equal(h.document.activeElement, h.input);
    h.win.setActivity('reading');
    assert.ok(!h.key('l', {[other]: true}).defaultPrevented);
    assert.equal(h.drawer.isOpen(), false);

    assert.equal(key().defaultPrevented, true);
    assertDocked(h);
    assert.equal(h.document.activeElement, h.input);
    assert.equal(key({repeat: true}).defaultPrevented, true);
    assertDocked(h);
    assert.equal(key({shiftKey: true}).defaultPrevented, true);
    assertClosed(h, false);
    assert.equal(h.document.activeElement, h.get('shell-copilot-toggle'));
  });
}

test('模态窗口打开时快捷键保留原焦点和当前抽屉状态，隐藏的对话框不拦截', () => {
  const h = harness({platform: 'Linux'});
  h.win.setActivity('papers');
  const parent = h.document.body.appendChild(h.document.createElement('section'));
  const modal = h.document.createElement('div');
  const native = h.document.createElement('dialog');
  const backdrop = h.document.createElement('div');
  modal.setAttribute('aria-modal', 'true');
  parent.append(modal, native, backdrop);
  modal.focus();
  assert.ok(!h.key('l', {ctrlKey: true}).defaultPrevented);
  assert.equal(h.drawer.isOpen(), false);
  assert.equal(h.document.activeElement, modal);

  modal.hidden = true;
  native.open = true;
  native.focus();
  assert.ok(!h.key('L', {ctrlKey: true, shiftKey: true}).defaultPrevented);
  assert.equal(h.drawer.isOpen(), false);
  assert.equal(h.document.activeElement, native);

  native.open = false;
  backdrop.className = 'mp-bg open';
  backdrop.focus();
  h.drawer.open();
  assert.ok(!h.key('l', {ctrlKey: true}).defaultPrevented);
  assertDocked(h);
  assert.equal(h.document.activeElement, backdrop);

  backdrop.classList.remove('open');
  modal.hidden = false;
  parent.style.display = 'none';
  h.document.body.focus();
  assert.equal(h.key('l', {ctrlKey: true}).defaultPrevented, true);
  assertClosed(h, false);
  parent.style.display = '';
  parent.hidden = true;
  assert.equal(h.key('l', {ctrlKey: true}).defaultPrevented, true);
  assertDocked(h);
});

test('Escape 在输入法组合中保留抽屉，焦点离开输入框后先关闭斜杠菜单', () => {
  const h = harness();
  h.win.setActivity('papers');
  h.drawer.open();
  h.input.focus();
  for (const flags of [{isComposing: true}, {keyCode: 229}]) {
    assert.ok(!h.key('Escape', flags).defaultPrevented);
    assertDocked(h);
    assert.equal(h.document.activeElement, h.input);
  }
  const prompt = h.get('copilot-quick-prompts').children[0];
  prompt.focus();
  h.slash.style.display = 'flex';
  let dismissed = 0;
  h.win.Papers = {closePalette: () => { dismissed += 1; }};
  assert.equal(h.key('Escape').defaultPrevented, true);
  assertDocked(h);
  assert.equal(dismissed, 1);
  assert.equal(h.slash.style.display, 'none');
  assert.equal(h.document.activeElement, prompt);
  assert.equal(h.key('Escape').defaultPrevented, true);
  assertClosed(h, false);
});

test('Escape 由内层弹层优先处理，再次按下时关闭抽屉并恢复焦点', () => {
  const h = harness();
  h.win.setActivity('papers');
  h.drawer.open();
  let documentEscapes = 0;
  h.document.addEventListener('keydown', () => { documentEscapes += 1; });
  assert.ok(!h.key('Escape', {}, h.get('papers-panel')).defaultPrevented);
  assertDocked(h);

  h.config.hidden = false;
  h.input.focus();
  h.key('Escape');
  assertDocked(h);
  assert.equal(h.config.hidden, true);
  assert.equal(h.document.activeElement, h.configPill);
  assert.equal(documentEscapes, 1);

  h.get('ctx-pop').hidden = false;
  h.key('Escape');
  assertDocked(h);
  assert.equal(h.get('ctx-pop').hidden, true);
  assert.equal(h.document.activeElement, h.get('token-counter'));
  assert.equal(documentEscapes, 1);

  h.slash.style.display = 'flex';
  h.input.addEventListener('keydown', () => { h.slash.style.display = 'none'; });
  h.input.focus();
  h.key('Escape');
  assertDocked(h);
  assert.equal(h.slash.style.display, 'none');
  assert.equal(h.key('Escape').defaultPrevented, true);
  assertClosed(h, false);
  assert.equal(documentEscapes, 2);
  assert.equal(h.document.activeElement, h.get('shell-copilot-toggle'));
});

test('抽屉的新会话按钮调用现有入口，全屏按钮返回真实 chat 视图', () => {
  const h = harness();
  h.win.setActivity('papers');
  h.drawer.open();
  let newSessions = 0;
  h.win.createNewSession = () => { newSessions += 1; };
  const [full, create, close] = h.get('copilot-dock-shell').querySelector('.copilot-actions').children;
  create.click();
  assert.equal(newSessions, 1);
  close.click();
  assertClosed(h, false);
  assert.equal(h.document.activeElement, h.get('shell-copilot-toggle'));
  h.drawer.open();
  full.click();
  assertClosed(h, true);
  assert.equal(h.win.Chat.currentView, 'chat');
  assert.equal(h.document.activeElement, h.input);
});

test('真实发送入口在工作区旁流式渲染回复，点击科研对话仍退出停靠', async () => {
  const h = harness();
  h.win.setActivity('papers');
  h.drawer.open();
  h.input.value = '这篇论文有什么方法？';
  let releaseDone;
  const finish = new Promise(resolve => { releaseDone = resolve; });
  let signalDelta;
  const deltaRendered = new Promise(resolve => { signalDelta = resolve; });
  let reads = 0;
  h.win.fetch = async (url, options) => {
    if (url !== '/api/chat/stream') return new Promise(() => {});
    assert.equal(JSON.parse(options.body).message, '这篇论文有什么方法？');
    return {ok: true, body: {getReader: () => ({
      async read() {
        reads += 1;
        if (reads === 1) {
          return {value: Buffer.from('data: {"type":"delta","text":"正在流式回答"}\n\n')};
        }
        if (reads === 2) {
          signalDelta();
          await finish;
          return {value: Buffer.from('data: {"type":"done","reply":"完整回复"}\n\n')};
        }
        return {done: true};
      },
    })}};
  };
  const sending = h.win.sendMessage();
  await Promise.race([deltaRendered, sending]);
  assertDocked(h);
  assert.equal(h.win.Chat.currentView, 'papers');
  assert.equal(h.hidden('papers-panel'), false);
  const messages = h.get('messages');
  const replies = messages.querySelectorAll('.assistant');
  assert.equal(replies.length, 1);
  assert.equal(messages.parentNode.id, 'copilot-chat-slot');
  const reply = replies[0].querySelector('.message-content');
  assert.match(reply.innerHTML, /正在流式回答/);
  releaseDone();
  await sending;
  assert.match(reply.innerHTML, /完整回复/);
  assertDocked(h);
  h.sideClick('chat');
  assertClosed(h, true);
  assert.equal(messages.parentNode, h.main);
});

for (const sessionId of ['new-session', null]) {
  test('点击抽屉的＋后保留真实工作区' + (sessionId ? '，并读取新会话' : '，兼容无会话 ID 的回退'), async () => {
    const h = harness();
    h.win.setActivity('workflows');
    h.drawer.open();
    const [full, create] = h.get('copilot-dock-shell').querySelector('.copilot-actions').children;
    let finishCreation;
    const created = new Promise(resolve => { finishCreation = resolve; });
    const requests = [];
    h.win.fetch = async (url, options) => {
      if (options?.method === 'POST') {
        requests.push(url);
        return {ok: true, json: async () => ({session: {id: sessionId}})};
      }
      if (url === '/api/chat/sessions/' + sessionId) {
        requests.push(url);
        return {ok: true, json: async () => ({status: 'ok', session: {id: sessionId, messages: [{role: 'user', content: '新会话记录'}]}})};
      }
      if (url === '/api/chat/sessions') finishCreation();
      return new Promise(() => {});
    };
    create.click();
    await created;
    assert.deepEqual(requests, sessionId ? ['/api/chat/sessions', '/api/chat/sessions/' + sessionId] : ['/api/chat/sessions']);
    assert.equal(h.win.Chat.currentSessionId, sessionId);
    assert.equal(h.win.Chat.currentView, 'workflows');
    assert.equal(h.hidden('view-workflows'), false);
    assertDocked(h);
    full.click();
    assertClosed(h, true);
  });
}
