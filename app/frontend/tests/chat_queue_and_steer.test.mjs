import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import { readFileSync } from 'node:fs';
import { Element } from './helpers/workflow-dom.mjs';

import { ensureUtilInContext } from './helpers/load-util.mjs';
const read = rel => readFileSync(new URL(rel, import.meta.url), 'utf8');
const chatJs = read('../js/chat.js');
const settingsHtml = read('../components/settings.html');
const overhaulCss = read('../css/cursor-overhaul.css');
const projectsJs = read('../js/research-projects.js');

test('settings.html 与 cursor-overhaul.css 包含单侧栏、队列/引导与聚焦项目样式且零 !important', () => {
  assert.match(settingsHtml, /name="settings-send-during-stream"\s+value="queue"/);
  assert.match(settingsHtml, /name="settings-send-during-stream"\s+value="steer"/);
  assert.doesNotMatch(overhaulCss, /\r/);
  assert.doesNotMatch(overhaulCss, /!important/);
  assert.match(overhaulCss, /body\.overview-collapsed\s+#workspace-overview-toggle\s*\{\s*display:\s*none;/);
  assert.match(overhaulCss, /#view-projects\.is-project-focused\s+\.rp-workbench-chrome/);
  assert.match(overhaulCss, /#research-project-workbench\s+\.pro-item\s*\{[^}]*display:\s*block/);
  assert.match(overhaulCss, /#composer\s+\.ag-composer-bar\s+#ag-composer-plus\s*\{\s*display:\s*none;/);
  assert.match(overhaulCss, /\.composer-footer\s*>\s*\.right\s+#v2-perm-wrap/);
  assert.match(overhaulCss, /\.composer-footer\s*>\s*\.right\s+\.v2-perm-menu\s*\{[^}]*right:\s*0/);
  assert.match(overhaulCss, /\.papers-cmd-icon\s+svg/);
  assert.match(overhaulCss, /#view-skills:has\(#ra-asset-studio-host\)\s*>\s*details\.panel-body\s*\{\s*display:\s*none;/);
});

function createChatHarness() {
  const document = new Element('document');
  if (!Element.prototype.insertBefore) {
    Element.prototype.insertBefore = function (node, before) {
      node.remove();
      const idx = before ? this.children.indexOf(before) : this.children.length;
      this.children.splice(idx >= 0 ? idx : this.children.length, 0, node);
      node.parentNode = this;
      return node;
    };
  }
  document.innerHTML = '<html><body>' +
    '<div id="messages"></div>' +
    '<div id="composer"><div class="composer-wrap"><textarea id="input"></textarea>' +
    '<div class="composer-footer"><div class="left"></div><div class="right"><button id="btn-send"></button></div></div>' +
    '</div></div>' +
    '</body></html>';
  document.body = document.querySelector('body');
  document.createElement = tag => new Element(tag);
  document.getElementById = id => document.querySelector('#' + id);

  const storage = new Map();
  const requests = [];
  const sseResolvers = [];
  const toasts = [];
  let streamIdx = 0;

  const ctx = ensureUtilInContext(vm.createContext({
    document,
    Element,
    console,
    Date,
    Math,
    AbortController,
    TextEncoder,
    TextDecoder,
    performance,
    setTimeout,
    clearTimeout,
    setInterval: () => 1,
    clearInterval() {},
    Event: class { constructor(type, opts = {}) { this.type = type; this.bubbles = !!opts.bubbles; } },
    CustomEvent: class { constructor(type, opts = {}) { this.type = type; this.detail = opts.detail; } },
    localStorage: {
      getItem: k => storage.get(k) ?? null,
      setItem: (k, v) => storage.set(k, String(v)),
    },
    fetch: async (url, init = {}) => {
      requests.push({ url, method: init.method || 'GET', body: init.body ? JSON.parse(init.body) : null });
      if (url === '/api/chat/stream') {
        const myIdx = ++streamIdx;
        return {
          ok: true,
          status: 200,
          body: {
            getReader: () => {
              let done = false;
              return {
                read: () => {
                  if (done) return Promise.resolve({ done: true });
                  return new Promise((resolve, reject) => {
                    if (init.signal?.aborted) {
                      const err = new Error('Aborted');
                      err.name = 'AbortError';
                      return reject(err);
                    }
                    init.signal?.addEventListener?.('abort', () => {
                      const err = new Error('Aborted');
                      err.name = 'AbortError';
                      reject(err);
                    });
                    sseResolvers.push({
                      idx: myIdx,
                      finish: replyText => {
                        done = true;
                        const payload = [
                          { type: 'start', session_id: 's1' },
                          { type: 'delta', text: replyText },
                          { type: 'done', reply: replyText, session: { id: 's1', messages: [{ role: 'user', content: 'q' }, { role: 'assistant', content: replyText }] } },
                        ].map(f => 'data: ' + JSON.stringify(f) + '\n\n').join('');
                        resolve({ done: false, value: new TextEncoder().encode(payload) });
                      },
                    });
                  });
                },
              };
            },
          },
        };
      }
      if (url.startsWith('/api/chat/sessions/')) {
        return { ok: true, status: 200, json: async () => ({ status: 'ok', session: { id: 's2', title: 's2', messages: [] } }) };
      }
      return { ok: true, status: 200, json: async () => ({ status: 'ok', sessions: [] }) };
    },
  }));
  ctx.window = ctx;
  ctx.globalThis = ctx;
  ctx.el = id => document.getElementById(id);
  ctx.toast = (msg, level) => toasts.push({ msg, level });

  // Run only the minimal inner slice of Chat needed for queue & steer logic
  const start = chatJs.indexOf('const Chat = (() => {');
  const end = chatJs.indexOf('  function parseResponse(');
  assert.ok(start >= 0 && end > start);
  const stopStart = chatJs.indexOf('  function stopMessage() {');
  const stopEnd = chatJs.indexOf('\n  // ============ 状态栏', stopStart);
  assert.ok(stopStart >= 0 && stopEnd > stopStart);

  const slice = `
    let currentSessionId = 's1';
    let isStreaming = false;
    let abortController = null;
    let currentAiMsg = null;
    let currentView = 'chat';
    const SEND_MODE_KEY = 'ra_send_during_stream_v1';
    let _sendDuringStreamMode = 'queue';
    let _pendingSendQueue = [];
    let _streamRunSeq = 0;
    let _manualStopFlag = false;
    const _steeredRunTokens = new Set();
    let sessionScopeReady = true;
    let _viewMessages = [];
    let _attachments = [];
    let paperScope = null;
    function _pushInputHistory() {}
    function attachmentContext() { return ''; }
    function _renderAttachments() {}
    function setActivity() {}
    function appendMessage(m) { _viewMessages.push(m); }
    function renderAssistantMessage() { const n = new Element('div'); n.innerHTML = '<div class="message-content"></div>'; return n; }
    function scrollToBottom() {}
    function showStopButton() {}
    function showSendButton() {}
    function _webSearchTouched() { return false; }
    function ccfOnlyEnabled() { return false; }
    function getReasoningMode() { return 'default'; }
    function escapeHtml(s) { return String(s ?? '').replace(/[<>&"]/g, c => ({'<':'&lt;','>':'&gt;','&':'&amp;','"':'&quot;'}[c])); }
    function md(s) { return String(s ?? ''); }
    function formatTime() { return '12:00'; }
    function _highlightCodeBlocks() {}
    function renderCitationAudit() {}
    function renderToolTrace() {}
    function renderGenerationState() {}
    function loadSessions() {}
    function scheduleContextUsage() {}
    function refreshHealth() {}
    function renderPerfLine() {}
    function isUserAbort(e) { return e?.name === 'AbortError'; }
    function abortedText() { return '⏹ 已停止'; }
    function parseResponse(t) { return { text: t, tools: [] }; }
    ${chatJs.slice(chatJs.indexOf('  function getSendDuringStreamMode()'), chatJs.indexOf('\n  function parseResponse('))}
    ${chatJs.slice(stopStart, stopEnd)}
    this.Chat = {
      getSendDuringStreamMode,
      setSendDuringStreamMode,
      getSendQueue: () => _pendingSendQueue.slice(),
      clearSendQueue,
      steerNow,
      mountStreamModeControls,
      sendMessage,
      stopMessage,
      get isStreaming() { return isStreaming; },
      setSession(id) { currentSessionId = id; clearSendQueue(); },
    };
  `;
  vm.runInContext(slice, ctx);
  ctx.Chat.mountStreamModeControls();
  return { ctx, document, storage, requests, sseResolvers, toasts };
}

test('Chat 排队模式：底栏不额外塞入排队按钮，生成中发送进队列并在完成后自动发送；手动停止不自动续发', async () => {
  const h = createChatHarness();
  const input = h.document.getElementById('input');
  assert.equal(h.document.getElementById('composer-stream-mode-btn'), null, '排队设置放在设置页，底栏不重复占位');
  assert.equal(h.ctx.Chat.getSendDuringStreamMode(), 'queue');

  // 第 1 条消息进入流式生成
  input.value = '第一个问题';
  const p1 = h.ctx.Chat.sendMessage();
  await new Promise(r => setImmediate(r));
  assert.equal(h.ctx.Chat.isStreaming, true);
  assert.equal(h.requests.filter(r => r.url === '/api/chat/stream').length, 1);

  // 生成中发送第 2 条消息 -> 进入队列而非打断
  input.value = '第二个排队问题';
  const p2 = await h.ctx.Chat.sendMessage();
  assert.equal(p2, false);
  assert.equal(h.ctx.Chat.getSendQueue().length, 1);
  assert.equal(input.value, '');
  const queueHost = h.document.getElementById('chat-send-queue');
  assert.equal(queueHost.hidden, false);
  assert.match(queueHost.textContent, /第二个排队问题/);

  // 完成第 1 条 -> 自动发送第 2 条
  h.sseResolvers.shift().finish('回复一');
  await p1;
  await new Promise(r => setTimeout(r, 20));
  assert.equal(h.requests.filter(r => r.url === '/api/chat/stream').length, 2);
  assert.equal(h.requests.filter(r => r.url === '/api/chat/stream')[1].body.message, '第二个排队问题');
  assert.equal(h.ctx.Chat.getSendQueue().length, 0);

  // 第 2 条流式过程中再排队第 3 条，然后点手动停止 -> 不应自动发出第 3 条
  input.value = '第三个被停止保留';
  await h.ctx.Chat.sendMessage();
  assert.equal(h.ctx.Chat.getSendQueue().length, 1);
  h.ctx.Chat.stopMessage();
  await new Promise(r => setTimeout(r, 20));
  assert.equal(h.requests.filter(r => r.url === '/api/chat/stream').length, 2);
  assert.equal(h.ctx.Chat.getSendQueue().length, 1);

  // 切换会话清空队列
  h.ctx.Chat.setSession('s2');
  assert.equal(h.ctx.Chat.getSendQueue().length, 0);
});

test('Chat 引导模式：通过 setSendDuringStreamMode 切到引导后立即中断当前回复并发送新指令，且旧流 finally 不覆盖新流状态', async () => {
  const h = createChatHarness();
  const input = h.document.getElementById('input');
  h.ctx.Chat.setSendDuringStreamMode('steer', { persist: false });
  assert.equal(h.ctx.Chat.getSendDuringStreamMode(), 'steer');

  input.value = '初始问题';
  const p1 = h.ctx.Chat.sendMessage();
  await new Promise(r => setImmediate(r));
  assert.equal(h.ctx.Chat.isStreaming, true);

  input.value = '改为只看核心结论';
  const p2 = h.ctx.Chat.sendMessage();
  await new Promise(r => setImmediate(r));
  await p1;
  assert.equal(h.ctx.Chat.isStreaming, true, '旧流中止不应把新流状态重置为 false');
  assert.equal(h.requests.filter(r => r.url === '/api/chat/stream').length, 2);
  assert.equal(h.requests.filter(r => r.url === '/api/chat/stream')[1].body.message, '改为只看核心结论');

  h.sseResolvers.pop().finish('已按新指令输出');
  await p2;
  assert.equal(h.ctx.Chat.isStreaming, false);
});

test('research-projects.js 渲染当前课题专属目标与任务卡片，并支持 AI 梳理与手动编辑切换', async () => {
  const doc = new Element('document');
  const viewProjects = new Element('section');
  viewProjects.id = 'view-projects';
  viewProjects.classList.toggle = cls => {
    const has = viewProjects.className.split(/\s+/).includes(cls);
    viewProjects.classList[has ? 'remove' : 'add'](cls);
    return !has;
  };
  const container = new Element('div');
  container.id = 'proactive-list';
  viewProjects.appendChild(container);
  doc.appendChild(viewProjects);
  doc.getElementById = id => {
    const walk = n => [n, ...(n.children || []).flatMap(walk)];
    return walk(doc).find(x => x.id === id) || null;
  };

  const PID = 'a'.repeat(32);
  const OTHER = 'b'.repeat(32);
  const project = {
    id: PID, title: '课题A', objective: '验证核心假设', stage: 'experiment', status: 'active', revision: 1,
    workspace_dir: '/tmp/proj-a',
    tasks: [{ task_id: 'c'.repeat(32), title_at_link: '跑消融实验', state: 'available', task: { id: 'c'.repeat(32), title: '跑消融实验', task_status: 'in_progress' }, run_state: 'none' }],
  };
  const win = {
    setInterval: () => 1,
    clearInterval() {},
    Chat: { toast() {}, setActivity() {} },
    ProjectContext: { getActiveProject: () => project, enterProjectChat: async () => {} },
    useSuggestion: () => {},
  };
  const ctx = ensureUtilInContext(vm.createContext({
    window: win, document: doc, console, AbortController, setTimeout, clearTimeout, Date,
    fetch: async url => {
      if (url.endsWith('?include_archived=true')) {
        return { ok: true, json: async () => ({ status: 'ok', projects: [project, { ...project, id: OTHER, title: '课题B' }] }) };
      }
      if (url === '/api/research-projects/' + PID) {
        return { ok: true, json: async () => ({ status: 'ok', project }) };
      }
      if (url.startsWith('/api/proactive/task-reminders')) {
        return { ok: true, json: async () => ({ status: 'ok', tasks: [] }) };
      }
      return { ok: true, json: async () => ({ status: 'ok' }) };
    },
  }));
  vm.runInContext(projectsJs, ctx);
  await win.ProjectWorkbench.refresh(container);
  await container.querySelectorAll('[data-rp-action]').find(n => n.dataset.pid === PID).emit('click');
  await new Promise(r => setImmediate(r));

  const focused = doc.getElementById('rp-focused-overview');
  assert.ok(focused);
  assert.match(focused.textContent, /验证核心假设/);
  assert.match(focused.textContent, /跑消融实验/);
  assert.doesNotMatch(focused.textContent, /课题B/);

  const toggleBtn = focused.querySelector('[data-rp-focused-toggle]');
  assert.ok(toggleBtn);
  await toggleBtn.emit('click');
  assert.ok(viewProjects.className.includes('is-project-advanced'));
});

test('AgentPermissions 优先挂载到 .composer-footer .right，与左侧模型选择分离', async () => {
  const doc = new Element('document');
  doc.readyState = 'complete';
  doc.body = new Element('body');
  doc.innerHTML = '<body><div id="composer"><div class="composer-wrap"><div class="composer-footer"><div class="left"><button id="config-pill"></button></div><div class="right"><button id="token-counter"></button><button id="btn-send"></button></div></div></div></div></body>';
  doc.createElement = tag => new Element(tag);
  doc.getElementById = id => doc.querySelector('#' + id);
  const win = {
    document: doc,
    console,
    addEventListener() {},
    localStorage: { getItem: () => null, setItem() {} },
    fetch: async () => ({ ok: true, json: async () => ({ status: 'ok', policy: { default_mode: 'smart' }, cli_mappings: {}, hard_redlines: [], recent_audit: [] }) }),
  };
  win.window = win;
  vm.runInContext(read('../js/agent-permissions.js'), ensureUtilInContext(win));
  await new Promise(r => setImmediate(r));
  const right = doc.querySelector('.right');
  const left = doc.querySelector('.left');
  assert.ok(right.querySelector('#v2-perm-wrap'), '权限胶囊应挂载在输入框右侧');
  assert.equal(left.querySelector('#v2-perm-wrap'), null, '权限胶囊不应和左侧模型放在一起');
});

test('papers.js 斜杠菜单为快捷工具与技能渲染 SVG 图标并支持执行快捷工具', async () => {
  const doc = new Element('document');
  doc.readyState = 'complete';
  doc.innerHTML = '<body><textarea id="input"></textarea><div id="papers-cmd"><ul id="papers-cmd-list"></ul></div><button id="web-search-toggle"></button><button id="btn-attach"></button></body>';
  doc.getElementById = id => doc.querySelector('#' + id);
  let webClicks = 0;
  const webToggle = doc.getElementById('web-search-toggle');
  webToggle.addEventListener('click', () => { webClicks += 1; });
  webToggle.click = () => webToggle.emit('click');
  const win = {
    document: doc,
    console,
    Event: class { constructor(type, opt = {}) { this.type = type; this.bubbles = !!opt.bubbles; } },
    fetch: async url => {
      if (url.startsWith('/api/skills/list')) return { ok: true, json: async () => ({ skills: [{ name: 'arxiv_search', category: 'research' }] }) };
      return { ok: true, json: async () => ({}) };
    },
  };
  win.window = win;
  const ctx = ensureUtilInContext(vm.createContext({
    ...win,
    document: doc,
    setTimeout,
    clearTimeout,
    URLSearchParams,
    AbortController,
  }));
  ctx.window = ctx;
  vm.runInContext(read('../js/papers.js'), ctx);
  const input = doc.getElementById('input');
  input.focus = () => {};
  input.dispatchEvent = e => input.emit(e.type, e);
  input.value = '/';
  input.dispatchEvent(new ctx.Event('input'));
  await new Promise(r => setTimeout(r, 20));
  const cmdList = doc.getElementById('papers-cmd-list');
  const html = cmdList.innerHTML;
  assert.ok(cmdList.querySelector('.papers-cmd-svg'));
  assert.match(html, /\/web/);
  assert.match(html, /\/attach/);

  input.value = '/web';
  input.dispatchEvent(new ctx.Event('input'));
  const enterEv = { type: 'keydown', key: 'Enter', preventDefault() {}, stopImmediatePropagation() {}, stopPropagation() {} };
  input.dispatchEvent(enterEv);
  assert.equal(webClicks, 1);
  assert.equal(input.value, '');
});
