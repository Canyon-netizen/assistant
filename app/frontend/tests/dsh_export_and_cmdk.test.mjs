import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createContext, runInContext } from 'node:vm';
import { Element } from './helpers/workflow-dom.mjs';
import { ensureUtilInContext } from './helpers/load-util.mjs';

const read = rel => readFileSync(new URL(rel, import.meta.url), 'utf8');

function setupEnv({ sessionId = 'sess-42' } = {}) {
  const document = new Element('document');
  document.readyState = 'complete';
  document.createElement = tag => new Element(tag);
  document.getElementById = id => document.querySelector('#' + id);
  document.innerHTML = '<html><head></head><body>' +
    '<div id="sidebar-search-slot"></div>' +
    '<header id="tabbar"><span class="shell-breadcrumb">工作区</span><span class="tabbar-spacer"></span></header>' +
    '<textarea id="input"></textarea>' +
    '<aside id="workspace-overview"><div class="wo-header"><h3>工作区概览</h3></div></aside>' +
    '</body></html>';
  document.head = document.querySelector('head');
  document.body = document.querySelector('body');
  document.activeElement = document.body;

  const toasts = [];
  const fetchCalls = [];
  const downloads = [];
  const overviewToggles = [];
  const appliedPrompts = [];

  class FakeBlob {
    constructor(parts, opts) {
      this.parts = parts;
      this.type = opts?.type || '';
    }
  }

  const windowObj = {
    navigator: { userAgent: 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)' },
    addEventListener() {},
    getComputedStyle: node => ({ ...node.style, visibility: 'visible' }),
    ResearchShell: { toast: (msg, lvl) => toasts.push({ msg, lvl }) },
    WorkspaceOverview: { toggle: force => overviewToggles.push(force) },
    Chat: { currentSessionId: sessionId },
    useSuggestion: prompt => appliedPrompts.push(prompt),
  };

  const context = createContext({
    window: windowObj,
    document,
    Blob: FakeBlob,
    URL: {
      createObjectURL: blob => {
        downloads.push(blob);
        return 'blob:mock-1';
      },
      revokeObjectURL() {},
    },
    URLSearchParams,
    AbortController,
    Event,
    Date,
    atob: str => Buffer.from(str, 'base64').toString('binary'),
    Uint8Array,
    setTimeout,
    clearTimeout,
    fetch: async (url, init) => {
      fetchCalls.push({ url, init });
      if (url === '/api/export/document') {
        const body = JSON.parse(init.body);
        const content = body.format === 'docx'
          ? Buffer.from('PK\x03\x04mockdocx', 'binary').toString('base64')
          : '# Exported';
        return {
          ok: true,
          status: 200,
          json: async () => ({
            status: 'ok',
            filename: `${body.title}.${body.format}`,
            content,
            encoding: body.format === 'docx' ? 'base64' : 'utf-8',
            media_type: 'application/octet-stream',
          }),
        };
      }
      if (url.includes('/export?format=')) {
        return {
          ok: true,
          status: 200,
          json: async () => ({
            status: 'ok',
            filename: 'session.docx',
            content: Buffer.from('PK\x03\x04sess', 'binary').toString('base64'),
            encoding: 'base64',
            media_type: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
          }),
        };
      }
      return { ok: true, status: 200, json: async () => ({ items: [] }) };
    },
  });
  context.window = context;
  Object.assign(context, windowObj);
  ensureUtilInContext(context);

  runInContext(read('../js/dsh-scenarios.js'), context, { filename: 'dsh-scenarios.js' });
  runInContext(read('../js/dsh-inspector.js'), context, { filename: 'dsh-inspector.js' });
  runInContext(read('../js/command-palette.js'), context, { filename: 'command-palette.js' });

  return { context, document, toasts, fetchCalls, downloads, overviewToggles, appliedPrompts };
}

test('DshInspector.exportDocument exports Word/LaTeX/PPT via /api/export/document and uses honest browser toast', async () => {
  const { context, document, toasts, fetchCalls, downloads } = setupEnv();
  context.DshInspector.openPreview({ title: '周报总结', trackLabel: '测试', body: '# 标题\n正文内容' });

  const pane = document.getElementById('dsh-pane-deliverables');
  const acts = pane.querySelectorAll('[data-dsh-doc-act]').map(n => n.dataset.dshDocAct);
  assert.ok(acts.includes('export-docx'));
  assert.ok(acts.includes('export-tex'));
  assert.ok(acts.includes('export-pptx'));

  const ok = await context.DshInspector.exportDocument('周报总结', '# 标题\n正文', 'docx', '办公');
  assert.equal(ok, true);
  assert.equal(fetchCalls[0].url, '/api/export/document');
  assert.equal(downloads.length, 1);
  assert.ok(downloads[0].parts[0] instanceof Uint8Array);
  assert.match(toasts.at(-1).msg, /已交给浏览器处理/);
  assert.doesNotMatch(toasts.at(-1).msg, /已保存/);

  const sessOk = await context.DshInspector.exportSessionAs('sess-42', 'docx');
  assert.equal(sessOk, true);
  assert.equal(fetchCalls[1].url, '/api/chat/sessions/sess-42/export?format=docx');
});

test('DshScenarios exposes all 8 scenarios and CommandPalette integrates workspace, export, and scenarios', async () => {
  const { context, overviewToggles, fetchCalls } = setupEnv();
  const allScenarios = context.DshScenarios.getScenarios('all');
  assert.equal(allScenarios.length, 8);

  const palette = context.CommandPalette;
  const reviewCmds = palette.filterCommands('综述');
  assert.ok(reviewCmds.some(c => c.id === 'dsh-scenario-lit_review'));

  const wordCmd = palette.filterCommands('word').find(c => c.id === 'export-session-docx');
  assert.ok(wordCmd);
  await wordCmd.run();
  assert.equal(fetchCalls.at(-1).url, '/api/chat/sessions/sess-42/export?format=docx');

  const inspectorCmd = palette.filterCommands('产物预览').find(c => c.id === 'open-inspector-deliverables');
  assert.ok(inspectorCmd);
  await inspectorCmd.run();
  assert.equal(overviewToggles.at(-1), true);
  assert.equal(context.DshInspector.getState().activeTab, 'deliverables');

  const previewToggleCmd = palette.filterCommands('预览').find(c => c.id === 'toggle-workspace-overview');
  assert.ok(previewToggleCmd);
});

test('chat.js adds subtle assistant hover preview/export actions without breaking exportSession contract', () => {
  const chatJs = read('../js/chat.js');
  assert.match(chatJs, /function injectAssistantActions\(/);
  assert.match(chatJs, /dsh-assistant-actions/);
  assert.match(chatJs, /DshInspector\?\.openPreview/);
  assert.match(chatJs, /DshInspector\?\.exportDocument/);
});

test('cursor-overhaul.css wraps long code blocks in preview pane and has zero !important + LF only', () => {
  const css = read('../css/cursor-overhaul.css');
  assert.doesNotMatch(css, /\r/);
  assert.doesNotMatch(css, /!important/);
  assert.match(css, /\.dsh-doc-code\s*\{[^}]*white-space:\s*pre-wrap;\s*word-break:\s*break-word/);
  assert.match(css, /\.message-container\.assistant\s*>\s*\.dsh-assistant-actions\s*\{/);
});

test('DshInspector supports MiniMax/Codex source filtering, ultra_dossier chip, sync button, and fullscreen QCC', async () => {
  const { context, document, fetchCalls, toasts, overviewToggles } = setupEnv();
  const qccCalls = [];
  context.QuotaCommandCenter = { open: opts => qccCalls.push(opts) };

  await context.DshInspector.setTab('deliverables');
  const pane = document.getElementById('dsh-pane-deliverables');
  const mmBtn = pane.querySelectorAll('[data-dsh-source]').find(n => n.dataset.dshSource === 'minimax');
  assert.ok(mmBtn);
  await mmBtn.emit('click');
  assert.ok(fetchCalls.some(c => c.url.includes('/api/quota-knowledge/recent?') && c.url.includes('source=minimax')));

  const ultraBtn = pane.querySelectorAll('[data-dsh-track]').find(n => n.dataset.dshTrack === 'ultra_dossier');
  assert.ok(ultraBtn);
  await ultraBtn.emit('click');
  assert.ok(fetchCalls.some(c => c.url.includes('track=ultra_dossier')));

  const syncBtn = pane.querySelector('[data-dsh-deliv-sync]');
  assert.ok(syncBtn);
  await syncBtn.emit('click');
  await new Promise(r => setImmediate(r));
  assert.ok(fetchCalls.some(c => c.url === '/api/quota-knowledge/sync' && c.init?.method === 'POST'));
  assert.match(toasts.at(-1).msg, /索引同步完成/);

  const fullBtn = pane.querySelector('[data-dsh-deliv-full]');
  assert.ok(fullBtn);
  await fullBtn.emit('click');
  assert.equal(overviewToggles.at(-1), false);
  assert.deepEqual(qccCalls.map(o => ({ ...o })), [{ initialTab: 'knowledge' }]);
});
