import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';
import {Element, walk} from './helpers/workflow-dom.mjs';

import { ensureUtilInContext } from './helpers/load-util.mjs';
const CLI = '/api/cli-agents';
const JOBS = CLI + '/jobs';
const LIST = JOBS + '?project_id=&limit=20';
const FIRST = JOBS + '/first';
const SECOND = JOBS + '/second';
const XSS = '<img src=x onerror="alert(1)">';
const first = {job_id: 'first', agent: 'codex_cli', status: 'running', task: XSS};
const second = {job_id: 'second', agent: 'claude_code', status: 'done', task: '审阅实验'};
const providers = [
  {provider: 'minimax_code', label: 'MiniMax Code', installed: true, default_model: 'm3', models: ['m3-flash']},
  {provider: 'claude_code', label: 'Claude Code', installed: true, default_model: 'sonnet'},
  {provider: 'codex_cli', label: 'Codex CLI', installed: true, default_model: 'gpt'},
];
const tracked = {
  path: 'src/a & #.py', revertible: true, additions: 1, deletions: 1,
  diff_text: '--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-old\n+' + XSS,
};
const untracked = {path: 'src/' + XSS, revertible: false, additions: 1, deletions: 0, diff_text: '+new'};
const receipt = files => ({status: 'ok', is_git_repo: true, branch: 'main', files});
const response = (data, status = 200) => ({ok: status < 400, status, json: async () => structuredClone(data)});
const settle = () => new Promise(resolve => setImmediate(resolve));

function deferred() {
  let resolve;
  const promise = new Promise(done => { resolve = done; });
  return {promise, resolve};
}

Object.defineProperties(Element.prototype, {
  firstChild: {get() { return this.children[0] || (this._text ? {textContent: this._text} : null); }},
  nextSibling: {get() {
    const siblings = this.parentNode?.children;
    return siblings?.[siblings.indexOf(this) + 1] ?? null;
  }},
  isConnected: {get() { return this.tag === 'document' || !!this.parentNode?.isConnected; }},
});
Element.prototype.focus = function () {
  let root = this;
  while (root.parentNode) root = root.parentNode;
  root.activeElement = this;
};
Element.prototype.showModal = function () { this.open = true; };
Element.prototype.close = function () { this.open = false; };
Element.prototype.contains = function (node) { return node === this || walk(this).includes(node); };
Element.prototype.insertBefore = function (node, before) {
  if (!before) return this.appendChild(node);
  node.remove();
  this.children.splice(this.children.indexOf(before), 0, node);
  node.parentNode = this;
};

function harness(answer, {sse = true} = {}) {
  const document = new Element('document');
  document.innerHTML = '<head></head><body><div id="tabbar"></div><button id="trigger">入口</button></body>';
  document.head = document.querySelector('head');
  document.body = document.querySelector('body');
  document.readyState = 'loading';
  document.documentElement = {clientWidth: 1200};
  document.getElementById = id => document.querySelector('#' + id);
  document.createElement = tag => new Element(tag);
  const calls = [], streams = [], copied = [], confirms = [], timers = new Map();
  class MockEventSource {
    constructor(url) {
      this.url = url;
      this.listeners = new Map();
      this.closed = false;
      streams.push(this);
    }
    addEventListener(event, callback) { this.listeners.set(event, callback); }
    close() { this.closed = true; }
    // 允许触发已关闭实例的回调，验证选择令牌确实丢弃迟到事件。
    emit(event, payload) { this.listeners.get(event)?.({data: JSON.stringify(payload)}); }
  }
  const window = {
    addEventListener() {},
    EventSource: sse ? MockEventSource : undefined,
    confirm(message) { confirms.push(message); return false; },
    navigator: {clipboard: {writeText: async value => copied.push(value)}},
    localStorage: {getItem: () => null, setItem() {}},
  };
  const context = ensureUtilInContext(vm.createContext({
    window, document, AbortController,
    setTimeout: (fn, delay) => {
      const id = Symbol();
      timers.set(id, {fn, delay});
      return id;
    },
    clearTimeout: id => timers.delete(id),
    setInterval: () => Symbol(),
    clearInterval() {},
    fetch: async (url, init) => {
      const call = {url, method: init?.method || 'GET', signal: init?.signal,
        body: init?.body ? JSON.parse(init.body) : null};
      calls.push(call);
      const result = await answer(url, call);
      if (result !== undefined) return result;
      if (url === CLI || url === CLI + '/status') return response({agents: providers});
      if (url.includes('/diff')) return response(receipt([]));
      if (url.endsWith('/files?limit=120')) return response({status: 'ok', workdir: '/repo', files: []});
      if (url.startsWith(JOBS + '?')) return response({status: 'ok', active_count: 0, jobs: []});
      if (url === '/api/chat/status') return response({provider: 'ollama'});
      throw new Error('Unexpected request: ' + url);
    },
  }));
  const load = name => vm.runInContext(readFileSync(new URL('../js/' + name + '.js', import.meta.url), 'utf8'), context);
  load('code-workbench');
  return {api: window.CodeWorkbench, window, document, el: document.getElementById, load,
    calls, streams, timers, copied, confirms,
    async tick() {
      const ready = [...timers].filter(([, timer]) => timer.delay === 2500);
      for (const [id, timer] of ready) {
        if (!timers.delete(id)) continue;
        await timer.fn();
      }
      await settle();
    }};
}

const jobList = (...jobs) => response({status: 'ok', active_count: jobs.filter(job => job.status === 'running').length, jobs});
const jobDetail = job => response({status: 'ok', job});
const byData = (host, attribute, value) =>
  host.querySelectorAll('[data-' + attribute + ']').find(node => Object.values(node.dataset).includes(value));

test('统一差异按类型着色，SSE 解析与 HTML 转义拒绝畸形输入', () => {
  const {api} = harness(() => {});
  const html = api.renderUnifiedDiffHtml(tracked.diff_text);
  assert.match(html, /class="cw-diff-context">--- a\/a.py/);
  assert.match(html, /class="cw-diff-context">\+\+\+ b\/a.py/);
  assert.match(html, /class="cw-diff-hunk">@@ -1 \+1 @@/);
  assert.match(html, /class="cw-diff-del">-old/);
  assert.match(html, /class="cw-diff-add">\+&lt;img src=x onerror=&quot;alert\(1\)&quot;&gt;/);
  assert.doesNotMatch(html, /<img/);
  const chunk = {seq: 12, stream: 'stderr', text: XSS, at: '2026-11-30T00:00:00Z'};
  assert.deepEqual({...api.parseSseChunk({data: JSON.stringify(chunk)})}, chunk);
  for (const bad of ['broken', 'null', '{"seq":-1,"stream":"stderr","text":"a"}', '{"seq":1,"text":"a"}']) {
    assert.equal(api.parseSseChunk(bad), null);
  }
});

test('顶栏和 Studio 都能打开工作台，关闭时还原焦点并保留课题上下文', async () => {
  const h = harness(() => {});
  h.load('agent-hub');
  const pill = h.window.AgentHub.mountTopbar();
  await pill.emit('click');
  const popover = h.el('agent-hub-runtime-popover');
  const action = byData(popover, 'ah-open', 'code-workbench');
  assert.match(action.textContent, /代码与实验工作台/);
  await action.emit('click');
  assert.equal(popover.hidden, true);
  const dialog = h.el('ra-code-workbench');
  assert.equal(dialog.role, 'dialog');
  assert.equal(dialog['aria-modal'], 'true');
  assert.equal(h.document.activeElement, h.el('cw-close'));
  await h.el('cw-task').emit('keydown', {key: 'Escape', isComposing: true});
  assert.equal(h.api.isOpen(), true);
  await h.el('cw-task').emit('compositionstart');
  await dialog.emit('cancel');
  assert.equal(h.api.isOpen(), true);
  await h.el('cw-task').emit('compositionend');
  await h.el('cw-task').emit('keydown', {key: 'Escape'});
  assert.equal(h.document.activeElement, pill);
  assert.equal(h.api.isOpen(), false);

  await h.window.AgentHub.openStudio({projectId: 'p & 1', projectTitle: XSS, defaultWorkdir: '/repo/default'});
  h.el('ah-workdir').value = '/repo/current';
  const entry = h.el('ah-open-code-workbench');
  await entry.emit('click');
  assert.equal(h.el('cw-project').textContent, XSS);
  assert.equal(h.el('cw-workdir').value, '/repo/current');
  assert.ok(h.calls.some(call => call.url === JOBS + '?project_id=p%20%26%201&limit=20'));
  await h.el('cw-close').emit('click');
  assert.equal(h.document.activeElement, entry);
  assert.equal(h.el('agent-hub-studio').open, true);
  assert.equal(h.document.querySelectorAll('#ra-cw-styles').length, 1);
  assert.equal(h.timers.size, 0);
});

test('完整派发回执接通 SSE，输出逐块追加，终态刷新差异与任务队列', async () => {
  let queued = [];
  const done = {...first, status: 'done', output: XSS + '\n更多\n', stderr: 'stderr\n',
    usage: {total_tokens: 842, source: 'exact_cli_json'}};
  const h = harness((url, call) => {
    if (url === JOBS && call.method === 'POST') { queued = [first]; return jobDetail(first); }
    if (url.startsWith(JOBS + '?')) return jobList(...queued);
    if (url === FIRST + '/diff') return response(receipt(queued[0].status === 'done' ? [tracked] : []));
  });
  await h.api.open({projectId: 'p1', defaultWorkdir: '/repo'});
  assert.deepEqual(h.el('cw-agent').children.map(node => node.value), providers.map(agent => agent.provider));
  assert.deepEqual(h.el('cw-models').children.map(node => node.value), ['m3', 'm3-flash']);
  h.el('cw-agent').value = 'codex_cli';
  await h.el('cw-agent').emit('change');
  h.el('cw-model').value = 'gpt-custom';
  h.el('cw-auto-relay').checked = true;
  h.el('cw-write').checked = true;
  h.el('cw-task').value = XSS;
  await h.el('cw-launch').emit('submit');
  await settle();
  const launch = h.calls.find(call => call.method === 'POST');
  assert.deepEqual(launch.body, {agent: 'codex_cli', task: XSS, workdir: '/repo', project_id: 'p1',
    allow_write: true, model: 'gpt-custom', timeout: 240, auto_relay: true, role: 'orchestrator'});
  assert.match(h.el('cw-jobs').textContent, /运行中/);
  assert.equal(h.el('cw-jobs').querySelector('img'), null);
  const [stream] = h.streams;
  assert.equal(stream.url, FIRST + '/stream?after_seq=0');
  const terminal = h.el('cw-terminal');
  terminal.scrollHeight = 100;
  stream.emit('open');
  stream.emit('chunk', {seq: 1, stream: 'stdout', text: XSS + '\n'});
  const preserved = terminal.firstChild;
  assert.equal(terminal.scrollTop, 100);
  h.el('cw-autoscroll').checked = false;
  terminal.scrollHeight = 260;
  stream.emit('chunk', {seq: 2, stream: 'stderr', text: 'stderr\n'});
  stream.emit('chunk', {seq: 2, stream: 'stdout', text: '重复'});
  assert.equal(terminal.firstChild, preserved);
  assert.equal(terminal.scrollTop, 100);
  assert.equal(terminal.querySelector('img'), null);
  assert.equal(terminal.textContent, XSS + '\nstderr\n');
  await h.el('cw-copy').emit('click');
  assert.deepEqual(h.copied, [terminal.textContent]);
  stream.emit('status', {job_id: 'first', status: 'cancelling', elapsed_s: 1});
  stream.emit('status', {job_id: 'first', status: 'running'});
  assert.match(h.el('cw-status').textContent, /取消中/);
  queued = [done];
  const before = h.calls.length;
  stream.emit('done', done);
  assert.equal(stream.closed, true);
  await settle();
  assert.match(h.el('cw-status').textContent, /已完成/);
  assert.match(h.el('cw-usage').textContent, /842 Token/);
  assert.match(h.el('cw-jobs').textContent, /已完成/);
  assert.equal(terminal.textContent, XSS + '\nstderr\n更多\n');
  assert.match(h.el('cw-files').textContent, /src\/.*a & #\.py.*\+1-1/s);
  assert.equal(h.el('cw-diff').querySelector('img'), null);
  assert.ok(h.calls.slice(before).some(call => call.url === FIRST + '/diff'));
  assert.ok(h.calls.slice(before).some(call => call.url.startsWith(JOBS + '?')));
  h.api.close();
  assert.equal(h.timers.size, 0);
});

for (const sse of [true, false]) {
  test(sse ? 'SSE 失败后降级轮询，完成后保留已收到的输出' : '旧后端无 SSE 与新目录接口时仍可轮询与取消', async () => {
    let current = first;
    const h = harness(url => {
      if (!sse && url === CLI) return response({detail: 'Not Found'}, 404);
      if (url === LIST) return jobList(current);
      if (url === FIRST) return jobDetail(current);
      if (url === FIRST + '/cancel') {
        current = {...first, status: 'cancelling'};
        return jobDetail(current);
      }
    }, {sse});
    await h.api.open();
    await settle();
    if (sse) {
      h.streams[0].emit('chunk', {seq: 1, stream: 'stdout', text: '开始\n'});
      h.streams[0].emit('error');
      assert.equal(h.streams[0].closed, true);
      await settle();
    } else {
      assert.equal(h.streams.length, 0);
      assert.ok(h.calls.some(call => call.url === CLI + '/status'));
    }
    assert.match(h.el('cw-terminal-note').textContent, /正在轮询/);
    await h.el('cw-cancel').emit('click');
    assert.ok(h.calls.some(call => call.url.endsWith('/cancel') && call.method === 'POST'));
    assert.equal(h.el('cw-cancel').disabled, true);
    current = {...first, status: 'cancelled', output: '开始\n取消\n', usage: {total_tokens: 14}};
    await h.tick();
    assert.equal(h.el('cw-terminal').textContent, '开始\n取消\n');
    assert.equal(h.el('cw-cancel').hidden, true);
    assert.match(h.el('cw-jobs').textContent, /已取消/);
    h.api.close();
    assert.equal(h.timers.size, 0);
  });
}

test('切换任务和关闭立即取消全部旧读取，忽略迟到的流、文件和差异', async () => {
  const diff = deferred(), files = deferred(), nextDetails = deferred(), queue = deferred();
  let holdQueue = false;
  const h = harness(url => {
    if (url === LIST) return holdQueue ? queue.promise : jobList(first, second);
    if (url === FIRST + '/diff') return diff.promise;
    if (url === FIRST + '/files?limit=120') return files.promise;
    if (url === SECOND) return nextDetails.promise;
    if (url === SECOND + '/diff') return response(receipt([tracked]));
  });
  await h.api.open();
  await settle();
  const stream = h.streams[0];
  holdQueue = true;
  const refresh = h.el('cw-refresh').emit('click');
  const pending = h.calls.filter(call => call.url === FIRST + '/diff' || call.url === FIRST + '/files?limit=120');
  assert.equal(h.calls.at(-1).url, LIST);
  pending.push(h.calls.at(-1));
  await byData(h.el('cw-jobs'), 'cw-job', 'second').emit('click');
  assert.equal(stream.closed, true);
  assert.equal(pending.length, 3);
  assert.ok(pending.every(call => call.signal.aborted));
  stream.emit('chunk', {seq: 99, stream: 'stdout', text: '迟到的输出'});
  stream.emit('done', {...first, status: 'failed'});
  files.resolve(response({files: [{path: 'old-file', changed: true}]}));
  diff.resolve(response(receipt([{path: 'old-diff'}])));
  queue.resolve(jobList(first));
  await refresh;
  await settle();
  assert.doesNotMatch(h.el('cw-files').textContent, /old-file|old-diff/);
  assert.doesNotMatch(h.el('cw-terminal').textContent, /迟到/);
  assert.match(h.el('cw-diff').textContent, /src\/a & #.py/);
  const oldDetail = h.calls.find(call => call.url === SECOND);
  h.api.close();
  assert.ok(oldDetail.signal.aborted);
  assert.equal(h.timers.size, 0);
  nextDetails.resolve(jobDetail({...second, output: '迟到详情'}));
  await settle();
  assert.equal(h.el('ra-code-workbench'), null);
});

test('实时流未收到首个有效事件时自动切到轮询，关闭清理轮询计时器', async () => {
  const h = harness(url => {
    if (url === LIST) return jobList(first);
    if (url === FIRST) return jobDetail({...first, output: '轮询输出'});
  });
  await h.api.open();
  const [stream] = h.streams;
  stream.emit('open');
  const [id, deadline] = [...h.timers].find(([, timer]) => timer.delay === 10000);
  h.timers.delete(id);
  deadline.fn();
  await settle();
  assert.equal(stream.closed, true);
  assert.equal(h.el('cw-terminal').textContent, '轮询输出');
  h.api.close();
  assert.equal(h.timers.size, 0);
});

for (const sendsDone of [false, true]) {
  test(sendsDone ? '终态 status 后及时收到 done 时取消兜底读取' : '终态 status 缺少 done 时限时刷新详情、差异和队列', async () => {
    const done = {...first, status: 'done', output: '最后一块\n', usage: {total_tokens: 34}};
    let queued = first;
    const h = harness(url => {
      if (url === LIST) return jobList(queued);
      if (url === FIRST) return jobDetail(done);
      if (url === FIRST + '/diff') return response(receipt([tracked]));
    });
    await h.api.open();
    await settle();
    const [stream] = h.streams;
    const oldTimers = new Set(h.timers.keys());
    stream.emit('status', {job_id: first.job_id, status: 'done'});
    const [id, deadline] = [...h.timers].find(([key]) => !oldTimers.has(key));
    assert.equal(deadline.delay, 2500);
    stream.emit('status', {job_id: first.job_id, status: 'done'});
    stream.emit('chunk', {seq: 1, stream: 'stdout', text: done.output});
    assert.equal(h.timers.get(id), deadline);
    assert.equal([...h.timers.keys()].filter(key => !oldTimers.has(key)).length, 1);
    assert.equal(h.el('cw-diff').querySelector('[data-cw-revert]'), null);
    assert.equal(h.el('cw-target').disabled, true);
    assert.equal(stream.closed, false);

    queued = done;
    const before = h.calls.length;
    if (sendsDone) {
      stream.emit('done', done);
      assert.equal(h.timers.has(id), false);
    } else {
      h.timers.delete(id);
      deadline.fn();
    }
    assert.equal(stream.closed, true);
    await settle();
    const refreshed = h.calls.slice(before).map(call => call.url);
    assert.equal(refreshed.includes(FIRST), !sendsDone);
    assert.ok(refreshed.includes(FIRST + '/diff'));
    assert.ok(refreshed.includes(LIST));
    assert.match(h.el('cw-jobs').textContent, /已完成/);
    assert.match(h.el('cw-usage').textContent, /34 Token/);
    assert.equal(h.el('cw-terminal').textContent, done.output);
    assert.equal(h.el('cw-diff').querySelector('[data-cw-revert]').disabled, false);
    assert.equal(h.el('cw-target').disabled, false);
    h.el('cw-target').value = 'claude_code';
    await h.el('cw-target').emit('change');
    assert.equal(h.el('cw-handoff-submit').disabled, false);
    h.api.close();
    assert.equal(h.timers.size, 0);
  });
}

test('切换任务也取消待返回的派发回执，保留指令并提示确认队列', async () => {
  const launching = deferred();
  const h = harness((url, call) => {
    if (url === JOBS && call.method === 'POST') return launching.promise;
    if (url === LIST) return jobList(first, second);
    if (url === SECOND) return jobDetail({...second, output: '第二个任务'});
  });
  await h.api.open();
  await settle();
  h.el('cw-task').value = '派发测试';
  const sending = h.el('cw-launch').emit('submit');
  const post = h.calls.at(-1);
  assert.equal(post.method, 'POST');
  await byData(h.el('cw-jobs'), 'cw-job', 'second').emit('click');
  assert.ok(post.signal.aborted);
  launching.resolve(jobDetail({...first, job_id: 'late'}));
  await sending;
  await settle();
  assert.equal(h.el('cw-task').value, '派发测试');
  assert.equal(h.el('cw-terminal').textContent, '第二个任务');
  assert.match(h.el('cw-launch-note').textContent, /刷新队列确认派发结果/);
  h.api.close();
});

test('按文件过滤及快速切换，只有终态可撤销的文件经确认才发送精确路径', async () => {
  const staleFilter = deferred(), committing = deferred();
  const done = {...first, status: 'done', output: '输出', git_receipt: {is_git_repo: true, branch: 'main'}};
  let diff = [tracked, untracked], holdFilter = true;
  const h = harness((url, call) => {
    if (url === LIST) return jobList(done);
    if (url === FIRST) return jobDetail(done);
    if (url === FIRST + '/diff') return response(receipt(diff));
    if (url.startsWith(FIRST + '/diff?path=')) {
      const path = decodeURIComponent(url.split('path=')[1]);
      if (path === tracked.path && holdFilter) return staleFilter.promise;
      return response(receipt(diff.filter(file => file.path === path)));
    }
    if (url === FIRST + '/revert' && call.method === 'POST') return committing.promise;
  });
  await h.api.open();
  await settle();
  const fileList = h.el('cw-files'), viewer = h.el('cw-diff');
  assert.equal(fileList.querySelectorAll('ul').length, 1);
  assert.equal(fileList.querySelector('img'), null);
  assert.equal(viewer.querySelectorAll('[data-cw-revert]').length, 1);
  const filter = byData(fileList, 'cw-file', tracked.path).emit('click');
  await byData(fileList, 'cw-file', untracked.path).emit('click');
  staleFilter.resolve(response(receipt([{...tracked, diff_text: '过时的差异'}])));
  await filter;
  assert.match(viewer.textContent, /\+new/);
  assert.doesNotMatch(viewer.textContent, /过时的差异|-old/);
  assert.equal(viewer.querySelector('[data-cw-revert]'), null);
  assert.ok(h.calls.some(call => call.url === FIRST + '/diff?path=src%2Fa%20%26%20%23.py'));
  holdFilter = false;
  await byData(fileList, 'cw-file', tracked.path).emit('click');
  const button = viewer.querySelector('[data-cw-revert]');
  await button.emit('click');
  assert.ok(h.confirms[0].includes(tracked.path));
  assert.ok(!h.calls.some(call => call.url.endsWith('/revert')));
  h.window.confirm = () => true;
  const reverting = button.emit('click');
  assert.equal(button.disabled, true);
  await button.emit('click');
  const posts = h.calls.filter(call => call.url.endsWith('/revert'));
  assert.equal(posts.length, 1);
  assert.deepEqual(posts[0].body, {paths: [tracked.path]});
  diff = [untracked];
  committing.resolve(response({status: 'ok', reverted: [tracked.path],
    job: {...done, git_receipt: {is_git_repo: true, branch: 'reviewed'}}}));
  await reverting;
  assert.match(h.el('cw-revert-note').textContent, /已撤销.*a & #.py/);
  assert.equal(viewer.querySelector('[data-cw-revert]'), null);
  assert.equal(byData(fileList, 'cw-file', tracked.path), undefined);
  assert.equal(h.el('cw-all-files').hidden, true);
  assert.match(h.el('cw-receipt').textContent, /Git · main/);
  h.api.close();
});

test('切换任务保留原撤销请求和锁，切回后按新回执刷新当前差异', async () => {
  const pendingRevert = deferred();
  const done = {...first, status: 'done', output: '原任务输出'};
  const nextFile = {...tracked, path: 'src/remaining.py'};
  let updated = false;
  const h = harness(url => {
    if (url === LIST) return jobList(done, second);
    if (url === FIRST) return jobDetail(done);
    if (url === SECOND) return jobDetail(second);
    if (url === FIRST + '/diff') return response(updated
      ? {...receipt([nextFile]), branch: 'reviewed'} : receipt([tracked, nextFile]));
    if (url === SECOND + '/diff') return response(receipt([tracked]));
    if (url === FIRST + '/revert') return pendingRevert.promise;
  });
  await h.api.open();
  await settle();
  const diff = h.el('cw-diff');
  const switchJob = id => byData(h.el('cw-jobs'), 'cw-job', id).emit('click');
  let confirmations = 0;
  h.window.confirm = () => { confirmations++; return true; };
  const reverting = byData(diff, 'cw-revert', tracked.path).emit('click');
  const post = h.calls.at(-1);
  assert.equal(post.url, FIRST + '/revert');
  assert.equal(post.method, 'POST');

  await switchJob(second.job_id);
  await settle();
  assert.equal(post.signal.aborted, false);
  assert.equal(byData(diff, 'cw-revert', tracked.path).disabled, false);
  await switchJob(first.job_id);
  await settle();
  assert.equal(post.signal.aborted, false);
  assert.match(h.el('cw-revert-note').textContent, /正在撤销/);
  for (const button of diff.querySelectorAll('[data-cw-revert]')) {
    assert.equal(button.disabled, true);
    // 直接调用处理器，确保程序入口也拒绝重复写入。
    await button.events.click[0]();
  }
  assert.equal(confirmations, 1);
  assert.equal(h.calls.filter(call => call.url.endsWith('/revert')).length, 1);

  const before = h.calls.length;
  updated = true;
  pendingRevert.resolve(response({status: 'ok', reverted: [tracked.path],
    job: {...done, output: '更新后的任务回执', git_receipt: {is_git_repo: true, branch: 'reviewed'}}}));
  await reverting;
  assert.ok(h.calls.slice(before).some(call => call.url === FIRST + '/diff'));
  assert.match(h.el('cw-receipt').textContent, /Git · reviewed/);
  assert.match(h.el('cw-revert-note').textContent, /已撤销/);
  assert.equal(h.el('cw-terminal').textContent, '更新后的任务回执');
  assert.equal(byData(diff, 'cw-revert', tracked.path), undefined);
  assert.equal(byData(diff, 'cw-revert', nextFile.path).disabled, false);
  h.api.close();
  assert.equal(h.timers.size, 0);
});

test('SUT 始终锁定原 Agent 和模型，交接回执选中并监听新任务', async () => {
  const locked = {...first, status: 'failed', role: 'sut', model: 'frozen', allow_write: false};
  const next = {...locked, job_id: 'next', status: 'running'};
  let jobs = [locked];
  const h = harness(url => {
    if (url === LIST) return jobList(...jobs);
    if (url === FIRST) return jobDetail(locked);
    if (url === FIRST + '/handoff') { jobs = [next, locked]; return jobDetail(next); }
  });
  await h.api.open();
  await settle();
  assert.match(h.el('cw-sut').textContent, /SUT 锁定/);
  assert.equal(h.el('cw-sut').hidden, false);
  const target = h.el('cw-target');
  assert.equal(target.disabled, true);
  assert.deepEqual(target.children.map(node => node.value), ['codex_cli']);
  target.value = 'claude_code';
  h.el('cw-instruction').value = '沿用实验配置';
  await h.el('cw-handoff').emit('submit');
  await settle();
  const handoff = h.calls.find(call => call.url === FIRST + '/handoff');
  assert.deepEqual(handoff.body, {target_agent: 'codex_cli', extra_instruction: '沿用实验配置', model: 'frozen'});
  assert.equal(h.streams[0].url, JOBS + '/next/stream?after_seq=0');
  assert.equal(h.el('cw-handoff-submit').disabled, true);
  h.api.close();
  assert.ok(h.streams[0].closed);
});

test('运行中即使返回 revertible 也不显示撤销，普通任务结束后可交给另一 Agent', async () => {
  const h = harness(url => {
    if (url === LIST) return jobList(first);
    if (url === FIRST + '/diff') return response(receipt([tracked]));
    if (url === FIRST + '/handoff') return jobDetail({...second, status: 'running'});
  });
  await h.api.open();
  await settle();
  assert.equal(h.el('cw-diff').querySelector('[data-cw-revert]'), null);
  assert.equal(h.el('cw-handoff-submit').disabled, true);
  h.streams[0].emit('done', {...first, status: 'done'});
  await settle();
  assert.ok(h.el('cw-diff').querySelector('[data-cw-revert]'));
  h.el('cw-target').value = 'claude_code';
  await h.el('cw-target').emit('change');
  await h.el('cw-handoff').emit('submit');
  await settle();
  const handoff = h.calls.find(call => call.url === FIRST + '/handoff');
  assert.deepEqual(handoff.body, {target_agent: 'claude_code', extra_instruction: ''});
  assert.equal(h.streams[1].url, SECOND + '/stream?after_seq=0');
  h.api.close();
});
