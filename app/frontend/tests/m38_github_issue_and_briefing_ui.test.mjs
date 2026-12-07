import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import {Element} from './helpers/workflow-dom.mjs';

import { ensureUtilInContext } from './helpers/load-util.mjs';
const read = path => readFileSync(new URL(path, import.meta.url), 'utf8');
const reporterSource = read('../js/github-issue-reporter.js');
const qccSource = read('../js/quota-command-center.js');
const html = read('../index.html');
const cmdkSource = read('../js/command-palette.js');
const guideSource = read('../js/quick-guide.js');

class Dialog extends Element {
  showModal() { this.open = true; }
  close() {
    this.open = false;
    this.emit('close');
  }
}

Object.defineProperty(Element.prototype, 'elements', {
  configurable: true,
  get() {
    const map = {};
    for (const node of this.querySelectorAll('input,select,textarea')) {
      if (node.name) map[node.name] = node;
    }
    return map;
  },
});
Element.prototype.reset = function () {
  for (const node of this.querySelectorAll('input,select,textarea')) {
    if (node.type === 'checkbox') node.checked = node.hasAttribute?.('checked') ?? true;
    else if (node.tag === 'select') node.value = node.querySelector('option')?.value ?? '';
    else node.value = '';
  }
};

class TestElement extends Element {
  focus() {
    let root = this;
    while (root.parentNode) root = root.parentNode;
    root.activeElement = this;
  }
}

class FakeFormData {
  constructor(form) {
    this._entries = [];
    for (const node of form.querySelectorAll('input,select,textarea')) {
      if (!node.name) continue;
      if (node.type === 'checkbox' && !node.checked) continue;
      this._entries.push([node.name, node.value ?? '']);
    }
  }
  [Symbol.iterator]() { return this._entries[Symbol.iterator](); }
}

const okJson = (data, status = 200) => ({ok: status < 400, status, json: async () => structuredClone(data)});

test('GitHubIssueReporter 展示提交模式、支持直连创建与降级草稿，并严格防 XSS 和非法协议链接', async () => {
  const document = new TestElement('document');
  document.head = document.appendChild(new TestElement('head'));
  document.body = document.appendChild(new TestElement('body'));
  document.createElement = tag => tag === 'dialog' ? new Dialog(tag) : new TestElement(tag);
  document.getElementById = id => document.querySelector('#' + id);
  const trigger = document.body.appendChild(new TestElement('button'));
  trigger.focus();

  const requests = [];
  const copies = [];
  const xss = '<img src=x onerror="alert(1)">';
  let submitMode = 'created';
  const window = {};
  const navigator = {clipboard: {async writeText(text) { copies.push(text); }}};

  vm.runInContext(reporterSource, ensureUtilInContext({
    window, document, navigator, FormData: FakeFormData, URL,
    async fetch(url, init = {}) {
      requests.push({url, method: init.method || 'GET', body: init.body ? JSON.parse(init.body) : null, init});
      if (url === '/api/github-issues/status') {
        return okJson({
          status: 'ok', repo: 'Canyon-netizen/assistant', mode: 'gh_cli',
          diagnostics_preview: '{"llm_provider": "codex_cli"}',
          recent_issues: [
            {title: xss, status: 'created', issue_url: 'javascript:alert(1)'},
            {title: '历史问题', status: 'created', issue_url: 'https://github.com/Canyon-netizen/assistant/issues/7'},
          ],
        });
      }
      if (url === '/api/github-issues' && init.method === 'POST') {
        if (submitMode === 'created') {
          return okJson({
            status: 'created', mode: 'gh_cli', repo: 'Canyon-netizen/assistant',
            title: '[Bug] 飞书定时任务异常', issue_number: 12,
            issue_url: 'https://github.com/Canyon-netizen/assistant/issues/12',
            fallback_url: 'https://github.com/Canyon-netizen/assistant/issues/new?title=test',
            detail: 'Issue 已创建。',
          });
        }
        return okJson({
          status: 'fallback', mode: 'web_fallback', repo: 'Canyon-netizen/assistant',
          title: '[Feature] 支持周报导出', issue_url: null, issue_number: null,
          fallback_url: 'https://github.com/Canyon-netizen/assistant/issues/new?title=feature',
          detail: '直连认证不可用，请在浏览器打开链接确认。',
        });
      }
      throw new Error('意外请求: ' + url);
    },
  }));

  await window.GitHubIssueReporter.open({trigger, title: '飞书定时任务异常', description: '早上 9 点未触发推送'});
  assert.equal(window.GitHubIssueReporter.getState().open, true);
  const dialog = document.getElementById('ra-gh-issue-dialog');
  assert.match(dialog.querySelector('#ra-gh-mode').textContent, /Canyon-netizen\/assistant.*直连 gh CLI/);
  assert.equal(dialog.querySelector('img'), null);
  const historyEl = dialog.querySelector('#ra-gh-history');
  assert.ok(historyEl.textContent.includes(xss));
  assert.equal(historyEl.querySelectorAll('a').length, 1);
  assert.equal(historyEl.querySelector('a').href, 'https://github.com/Canyon-netizen/assistant/issues/7');

  const form = dialog.querySelector('#ra-gh-form');
  form.elements.include_diagnostics.checked = true;
  await form.emit('submit');
  const post = requests.find(r => r.method === 'POST');
  assert.equal(post.url, '/api/github-issues');
  assert.equal(post.body.title, '飞书定时任务异常');
  assert.equal(post.body.include_diagnostics, true);
  const resultEl = dialog.querySelector('#ra-gh-result');
  assert.equal(resultEl.dataset.tone, 'created');
  assert.equal(resultEl.querySelector('a').href, 'https://github.com/Canyon-netizen/assistant/issues/12');
  await dialog.querySelector('#ra-gh-copy').onclick();
  assert.deepEqual(copies, ['https://github.com/Canyon-netizen/assistant/issues/12']);

  submitMode = 'fallback';
  form.elements.category.value = 'feature';
  form.elements.title.value = '支持周报导出';
  form.elements.description.value = '希望能导出 Markdown 周报';
  await form.emit('submit');
  assert.equal(resultEl.dataset.tone, 'fallback');
  assert.match(resultEl.querySelector('a').href, /issues\/new/);

  window.GitHubIssueReporter.close();
  assert.equal(window.GitHubIssueReporter.getState().open, false);
  assert.equal(document.activeElement, trigger);
});

test('QuotaCommandCenter 定时任务表单支持 daily_work_briefing 并提交正确参数', async () => {
  const document = new TestElement('document');
  document.head = document.appendChild(new TestElement('head'));
  document.body = document.appendChild(new TestElement('body'));
  document.createElement = tag => tag === 'dialog' ? new Dialog(tag) : new TestElement(tag);
  document.getElementById = id => document.querySelector('#' + id);
  const window = {navigator: {clipboard: {async writeText() {}}}};
  const requests = [];

  vm.runInContext(qccSource, ensureUtilInContext({
    window, document, AbortController, URLSearchParams,
    async fetch(url, init = {}) {
      const body = init.body ? JSON.parse(init.body) : null;
      requests.push({url, method: init.method || 'GET', body});
      if (url === '/api/quota-center/overview') {
        return okJson({status: 'ok', pools: [], allocation_plan: [], projects: [], tasks: [], proposals: [], charter: {}});
      }
      if (url === '/api/scheduled-tasks' && (init.method || 'GET') === 'GET') {
        return okJson({status: 'ok', jobs: [], runs: [], presets: []});
      }
      return okJson({status: 'ok'});
    },
  }));

  await window.QuotaCommandCenter.open({initialTab: 'schedules'});
  const modal = document.getElementById('quota-command-modal');
  const form = modal.querySelectorAll('[data-qcc-form]').find(el => el.dataset.qccForm === 'schedule');
  assert.ok(form, 'schedule form should be rendered');
  const field = name => form.querySelectorAll('input,select,textarea').find(el => el.name === name);
  field('name').value = '每日早9点工作简报';
  field('schedule_kind').value = 'daily';
  field('time_of_day').value = '09:00';
  field('action_kind').value = 'daily_work_briefing';
  field('briefing_focus_prompt').value = '重点看实验进展';
  field('briefing_max_tasks').value = '2';
  field('briefing_push_im').checked = true;
  await form.emit('submit', {submitter: form.querySelector('[data-qcc-action]')});

  const post = requests.find(r => r.url === '/api/scheduled-tasks' && r.method === 'POST');
  assert.ok(post);
  assert.deepEqual(post.body, {
    name: '每日早9点工作简报',
    enabled: true,
    schedule_kind: 'daily',
    time_of_day: '09:00',
    action_kind: 'daily_work_briefing',
    notes: '',
    action_params: {focus_prompt: '重点看实验进展', max_tasks: 2, push_im: true, channels: []},
  });
  window.QuotaCommandCenter.close();
});

test('桌面端入口（index.html / 命令面板 / 使用指南）已接入 GitHubIssueReporter', () => {
  assert.match(html, /src="\/static\/js\/github-issue-reporter\.js"/);
  assert.match(cmdkSource, /report-github-issue/);
  assert.match(cmdkSource, /GitHubIssueReporter\?\.open/);
  assert.match(guideSource, /GitHubIssueReporter/);
});

test('原生模态 dialog 恢复 margin:auto 居中，不被全局 * { margin: 0 } 推到左上角（refs #33）', () => {
  const cursorCss = read('../css/cursor.css');
  const paperUiCss = read('../css/paper-ui.css');
  const squadSource = read('../js/subagent-squad-studio.js');
  assert.match(cursorCss, /@layer\s+reset\s*\{[\s\S]*?dialog:modal\s*\{\s*margin:\s*auto;\s*\}/);
  assert.match(reporterSource, /#ra-gh-issue-dialog\{[^}]*position:fixed;inset:0;margin:auto/);
  assert.match(reporterSource, /#ra-gh-issue-dialog #ra-gh-submit\{/);
  assert.match(squadSource, /#subagent-squad-modal\s*\{[^}]*margin:\s*auto/);
  assert.match(paperUiCss, /\.pa-dialog\s*\{[^}]*margin:\s*auto/);
});
