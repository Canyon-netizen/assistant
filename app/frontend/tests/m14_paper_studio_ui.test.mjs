import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import {Element} from './helpers/workflow-dom.mjs';

import { ensureUtilInContext } from './helpers/load-util.mjs';
const API = '/api/paper-studio/manuscripts';
const PROJECT = 'pr-1';
const FIRST = API + '/ms_one';
const SECOND = API + '/ms_two';
const DISCLOSURE = '/api/paper-studio/llm-disclosure';
const XSS = '<img src=x onerror="alert(1)">';
const SECTIONS = ['abstract', 'introduction', 'related_work', 'method', 'experiments', 'limitations', 'rebuttal'];
const source = readFileSync(new URL('../js/paper-studio.js', import.meta.url), 'utf8');
const settle = () => new Promise(resolve => setImmediate(resolve));
const ok = data => ({status: 200, ok: true, json: async () => structuredClone(data)});
const conflict = () => ({status: 409, ok: false, json: async () => ({detail: '手稿版本已更新'})});
const preview = (mode = 'safe', revision = 1) => ok({
  mode, revision, filename_stem: 'paper', main_tex: '\\section{Method}' + XSS, references_bib: XSS,
});
const localDisclosure = {provider: 'ollama', model: 'reviewer-local', is_remote: false, available: true,
  relay_may_escalate_remote: false, disclosure_id: 'local-disclosure'};
const deferred = () => {
  let resolve;
  const promise = new Promise(done => { resolve = done; });
  return {promise, resolve};
};

Object.defineProperty(Element.prototype, 'isConnected', {
  get() { return this.tag === 'document' || !!this.parentNode?.isConnected; },
});
Element.prototype.focus = function () {
  let root = this;
  while (root.parentNode) root = root.parentNode;
  root.activeElement = this;
};
Element.prototype.showModal = function () { this.open = true; };
Element.prototype.close = function () { this.open = false; };
Element.prototype.setSelectionRange = function (start, end) { this.selectionRange = [start, end]; };

function row(id = 'ms_one', change = {}) {
  return {
    id, title: id === 'ms_one' ? XSS : '第二篇', venue: 'CVPR', project_id: PROJECT,
    revision: 1, undo_stack: [], bibtex: '@misc{old, title={Example}}',
    sections: Object.fromEntries(SECTIONS.map(section => [section, {
      abstract: 'Initial text.', method: 'Paper method.\nTODO ' + XSS, experiments: 'Acc: 95%',
    }[section] || ''])), ...change,
  };
}

function resultAudit() {
  return {
    citations: {
      defined_keys: ['old'], missing_keys: ['unknown'], duplicate_keys: ['old'],
      missing_occurrences: [{section: 'limitations', line: 1, keys: ['unknown'], snippet: String.raw`\cite{unknown}`}],
    },
    placeholders: [{section: 'method', line: 2, marker: 'TODO', snippet: 'TODO ' + XSS}],
    numerical_consistency: [{metric: 'Accuracy', occurrences: [{section: 'experiments', value: '95%', snippet: 'Acc: 95%'}]}],
    unsupported_claims: [{section: 'abstract', phrase: 'SOTA', snippet: XSS}],
    section_summary: {method: {word_count: 7, issue_count: 2}, bibtex: {word_count: 4, issue_count: 1}},
  };
}

const review = {
  target_excerpt: 'Initial text.', proposed_replacement: 'Revised ' + XSS, reason: XSS,
  diff_text: '--- a/abstract.tex\n+++ b/abstract.tex\n@@ -1 +1 @@\n-Initial text.\n+Revised ' + XSS + '\n',
};

function harness(answer = () => undefined) {
  const document = new Element('document');
  document.innerHTML = '<head></head><body><button id="trigger">打开</button></body>';
  document.head = document.querySelector('head');
  document.body = document.querySelector('body');
  document.getElementById = id => document.querySelector('#' + id);
  const downloads = [], blobs = [], revocations = [];
  document.createElement = tag => {
    const el = new Element(tag);
    if (tag === 'a') el.click = () => downloads.push({href: el.href, name: el.download});
    return el;
  };
  document.getElementById('trigger').focus();
  const calls = [], timers = new Map(), confirms = [];
  const window = {confirm: message => {
    confirms.push(message);
    return window.acceptDiscard;
  }, acceptDiscard: false};
  const context = ensureUtilInContext(vm.createContext({
    window, document, AbortController,
    URL: {
      createObjectURL: blob => {
        blobs.push(blob);
        return 'blob:paper-studio/' + blobs.length;
      },
      revokeObjectURL: href => revocations.push(href),
    },
    setTimeout: fn => {
      const id = Symbol();
      timers.set(id, fn);
      return id;
    },
    clearTimeout: id => timers.delete(id),
    fetch: async (url, init) => {
      const call = {url, method: init.method, body: init.body && JSON.parse(init.body), signal: init.signal};
      calls.push(call);
      const result = await answer(call);
      if (result !== undefined) return result;
      if (url === '/api/research-projects') return ok({projects: [{id: PROJECT, title: XSS}, {id: 'pr-2', title: '第二课题'}]});
      if (url === DISCLOSURE) return ok({llm_disclosure: localDisclosure});
      if (url === API || url === API + '?project_id=' + PROJECT) return ok({manuscripts: [row(), row('ms_two')]});
      if (url === API + '?project_id=pr-2') return ok({manuscripts: []});
      if (url === FIRST || url === SECOND) return ok({manuscript: row(url === FIRST ? 'ms_one' : 'ms_two')});
      if (url.endsWith('/audit')) return ok({audit: resultAudit()});
      throw new Error('Unexpected request: ' + url);
    },
  }));
  vm.runInContext(source, context);
  const api = window.PaperStudio;
  const el = id => document.getElementById('ps-' + id);
  return {
    api, calls, confirms, document, el, window, downloads, blobs, revocations,
    async open(options = {projectId: PROJECT, projectTitle: '预设课题'}) {
      api.open(options);
      await settle();
    },
    section(key) { return el('tree').querySelectorAll('[data-section]').find(item => item.dataset.section === key); },
    async tick() {
      for (const [id, fn] of [...timers]) {
        if (timers.delete(id)) void fn();
      }
      await settle();
    },
  };
}

test('渲染统一 Diff 时区分文件头、变更和 hunk，并转义 HTML', () => {
  const {api} = harness();
  const html = api.renderDiffHtml(review.diff_text + '+++ content\n--- content\n');
  assert.match(html, /ps-diff-context">--- a\/abstract\.tex/);
  assert.match(html, /ps-diff-context">\+\+\+ b\/abstract\.tex/);
  assert.match(html, /ps-diff-hunk">@@ -1 \+1 @@/);
  assert.match(html, /ps-diff-del">-Initial text\./);
  assert.match(html, /ps-diff-add">\+Revised &lt;img src=x onerror=&quot;alert\(1\)&quot;&gt;/);
  assert.match(html, /ps-diff-add">\+\+\+ content/);
  assert.match(html, /ps-diff-del">--- content/);
  assert.doesNotMatch(html, /<img/);
  assert.equal(api.renderDiffHtml(null), '');
});

test('从科研课题载入手稿，展示审计徽章和定位，Escape 尊重 IME 并恢复焦点', async () => {
  const h = harness();
  await h.open();
  const modal = h.document.getElementById('ra-paper-studio-modal');
  assert.equal(h.api.isOpen(), true);
  assert.equal(modal.role, 'dialog');
  assert.equal(modal['aria-modal'], 'true');
  assert.equal(h.document.activeElement, h.el('close'));
  assert.deepEqual(h.calls.filter(call => call.url.startsWith(API)).map(call => call.url), [
    API + '?project_id=' + PROJECT, FIRST, FIRST + '/audit',
  ]);
  assert.equal(h.el('project').value, PROJECT);
  assert.equal(h.el('manuscript-title').textContent, XSS);
  assert.equal(h.el('revision').textContent, 'v1');
  assert.equal(h.el('venue').textContent, 'CVPR');
  assert.equal(h.el('tree').children.length, 8);
  assert.match(h.el('count').textContent, /2 词 · 13 字符/);
  assert.equal(h.section('method').children[2].textContent, '2');
  assert.equal(h.section('method').children[2].hidden, false);

  const findings = h.el('findings').querySelectorAll('.ps-finding');
  await findings.find(item => item.textContent.includes('TODO')).emit('click');
  assert.equal(h.el('section-title').textContent, 'Method');
  assert.deepEqual(h.el('editor').selectionRange, [14, 19 + XSS.length]);
  assert.equal(h.el('findings').querySelectorAll('img').length, 0);
  await findings.find(item => item.textContent.includes('重复键')).emit('click');
  assert.equal(h.el('section-title').textContent, 'BibTeX');
  assert.equal(h.document.activeElement, h.el('editor'));

  await h.el('editor').emit('compositionstart');
  await h.el('editor').emit('keydown', {key: 'Escape', isComposing: true});
  assert.equal(h.api.isOpen(), true);
  await h.el('editor').emit('compositionend');
  await h.el('editor').emit('keydown', {key: 'Escape'});
  assert.equal(h.api.isOpen(), false);
  assert.equal(h.document.activeElement.id, 'trigger');
});

test('编辑多章节和 BibTeX 共用草稿，防止重复保存并更新审计', async () => {
  const put = deferred();
  const h = harness(call => call.method === 'PUT' ? put.promise : undefined);
  await h.open();
  const editor = h.el('editor');
  editor.value = '新的摘要 TODO';
  await editor.emit('input');
  assert.equal(h.el('dirty').textContent, '未保存');
  assert.match(h.el('count').textContent, /^5 词/);
  await h.section('method').emit('click');
  editor.value = 'New method';
  await editor.emit('input');
  await h.el('tab-bib').emit('click');
  const bib = '@article{new,title={New}}';
  h.el('bib-editor').value = bib;
  await h.el('bib-editor').emit('input');
  await h.section('bibtex').emit('click');
  assert.equal(editor.value, bib);
  assert.match(h.el('bib-keys').textContent, /已定义.*old/);
  await h.tick();
  const draft = h.calls.filter(call => call.url.endsWith('/audit')).at(-1);
  assert.equal(draft.body.sections.abstract, '新的摘要 TODO');
  assert.equal(draft.body.bibtex, bib);

  const saving = h.el('save').emit('click');
  await h.el('save').emit('click');
  assert.equal(h.el('editor').disabled, true);
  const saves = h.calls.filter(call => call.method === 'PUT');
  assert.equal(saves.length, 1);
  assert.deepEqual(saves[0].body, {
    sections: {abstract: '新的摘要 TODO', method: 'New method'}, bibtex: bib, expected_revision: 1,
  });
  put.resolve(ok({manuscript: row('ms_one', {revision: 2, bibtex: bib,
    sections: {...row().sections, ...saves[0].body.sections}})}));
  await saving;
  await settle();
  assert.equal(h.el('revision').textContent, 'v2');
  assert.equal(h.el('save').disabled, true);
  assert.equal(h.el('dirty').textContent, '已保存');
  assert.equal(h.calls.filter(call => call.url.endsWith('/audit')).length, 3);
});

test('保存遇到 409 时保留草稿，重新加载前征求是否舍弃', async () => {
  let afterConflict = false;
  const h = harness(call => {
    if (call.method === 'PUT') {
      afterConflict = true;
      return conflict();
    }
    if (call.url === FIRST && afterConflict) return ok({manuscript: row('ms_one', {
      revision: 5, sections: {...row().sections, abstract: 'External revision'},
    })});
  });
  await h.open();
  const editor = h.el('editor');
  editor.value = 'Unsaved draft';
  await editor.emit('input');
  await h.el('save').emit('click');
  assert.match(h.el('note').textContent, /版本已更新/);
  assert.equal(h.el('reload').hidden, false);
  assert.equal(editor.value, 'Unsaved draft');
  await h.el('reload').emit('click');
  assert.equal(h.confirms.length, 1);
  assert.equal(editor.value, 'Unsaved draft');
  h.window.acceptDiscard = true;
  await h.el('reload').emit('click');
  assert.equal(editor.value, 'External revision');
  assert.equal(h.el('revision').textContent, 'v5');
  assert.equal(h.el('reload').hidden, true);
});

test('关联课题新建、切换手稿并打开可下载的安全 LaTeX 预览', async () => {
  const created = row('ms_created', {title: 'A new manuscript', venue: 'NeurIPS'});
  const h = harness(call => {
    if (call.method === 'POST' && call.url === API) return ok({manuscript: created});
    if (call.url === SECOND + '/export?format=json&mode=safe') return preview();
  });
  await h.open();
  await h.el('new').emit('click');
  h.el('new-title').value = ' A new manuscript ';
  h.el('new-venue').value = 'NeurIPS';
  await h.el('create').emit('submit');
  assert.deepEqual(h.calls.find(call => call.url === API && call.method === 'POST').body, {
    title: 'A new manuscript', venue: 'NeurIPS', project_id: PROJECT,
  });
  assert.equal(h.el('manuscript').value, created.id);
  assert.equal(h.el('create').hidden, true);
  h.el('manuscript').value = 'ms_two';
  await h.el('manuscript').emit('change');
  await h.el('export').emit('click');
  assert.equal(h.el('export-modal').open, true);
  assert.equal(h.el('main-tex').querySelector('img'), null);
  assert.match(h.el('references-bib').textContent, /<img/);
  assert.equal(h.el('export-mode').value, 'safe');
  assert.match(h.el('export-mode').textContent, /原样导出 TeX\/BibTeX（仅限完全信任的手稿内容）/);
  assert.equal(h.el('zip').href, undefined);
  await h.el('export-close').emit('keydown', {key: 'Escape'});
  assert.equal(h.el('export-modal').open, false);
  assert.equal(h.api.isOpen(), true);
  assert.equal(h.document.activeElement, h.el('export'));

  h.el('project').value = 'pr-2';
  await h.el('project').emit('change');
  assert.equal(h.el('editor').disabled, true);
  assert.match(h.el('note').textContent, /暂无手稿/);
});

test('红队显示真实模式、支持忽略和原子采纳，并使用回执更新撤销与审计', async () => {
  const pending = deferred();
  const patched = row('ms_one', {revision: 2, sections: {...row().sections, abstract: review.proposed_replacement},
    undo_stack: [{section: 'abstract', previous_text: 'Initial text.'}]});
  const revisedAudit = resultAudit();
  revisedAudit.section_summary = {};
  const h = harness(call => {
    if (call.url.endsWith('/redteam')) return ok({mode: 'deterministic_fallback', revision: 1, section: 'abstract',
      critiques: [{...review, reason: '可忽略'}, review]});
    if (call.url.endsWith('/apply-diff')) return pending.promise;
    if (call.url.endsWith('/undo')) return ok({manuscript: row('ms_one', {revision: 3}), audit: resultAudit()});
  });
  await h.open();
  await h.el('tab-audit').emit('keydown', {key: 'ArrowRight'});
  assert.equal(h.el('panel-redteam').hidden, false);
  h.el('persona').value = 'strict_geometry';
  h.el('use-llm').checked = false;
  await h.el('redteam').emit('click');
  assert.deepEqual(h.calls.find(call => call.url.endsWith('/redteam')).body, {
    section: 'abstract', reviewer_persona: 'strict_geometry', use_llm: false, expected_revision: 1,
  });
  assert.equal(h.el('mode').textContent, '本地确定性规则');
  assert.equal(h.el('reviews').querySelector('img'), null);
  await h.el('reviews').querySelectorAll('button').find(item => item.textContent === '忽略').emit('click');
  assert.equal(h.el('reviews').children.length, 1);

  const applyButton = h.el('reviews').querySelector('button');
  const applying = applyButton.emit('click');
  await applyButton.emit('click');
  const writes = h.calls.filter(call => call.url.endsWith('/apply-diff'));
  assert.equal(writes.length, 1);
  assert.deepEqual(writes[0].body, {
    section: 'abstract', target_excerpt: review.target_excerpt, proposed_replacement: review.proposed_replacement,
    reason: review.reason, expected_revision: 1,
  });
  pending.resolve(ok({manuscript: patched, audit: revisedAudit}));
  await applying;
  assert.equal(h.el('editor').value, review.proposed_replacement);
  assert.equal(h.el('revision').textContent, 'v2');
  assert.equal(h.section('method').children[2].hidden, true);
  await h.el('undo').emit('click');
  assert.equal(h.calls.find(call => call.url.endsWith('/undo')).body.expected_revision, 2);
  assert.equal(h.el('editor').value, 'Initial text.');
  assert.equal(h.el('revision').textContent, 'v3');
  assert.equal(h.section('method').children[2].hidden, false);
  assert.equal(h.el('undo').disabled, true);
});

test('取消过期审计、章节批注和已关闭工作台的请求，忽略迟到结果', async () => {
  const oldAudit = deferred(), oldReview = deferred(), newReview = deferred();
  let audits = 0;
  const h = harness(call => {
    if (call.url.endsWith('/audit') && ++audits === 1) return oldAudit.promise;
    if (call.url.endsWith('/redteam')) return (call.body.section === 'abstract' ? oldReview : newReview).promise;
  });
  await h.open();
  const oldAuditCall = h.calls.find(call => call.url.endsWith('/audit'));
  await h.el('audit-refresh').emit('click');
  assert.equal(oldAuditCall.signal.aborted, true);
  oldAudit.resolve(ok({audit: {...resultAudit(), section_summary: {}}}));
  await settle();
  assert.equal(h.section('method').children[2].textContent, '2');

  await h.el('tab-redteam').emit('click');
  const reviewing = h.el('redteam').emit('click');
  await h.el('redteam').emit('click');
  assert.equal(h.calls.filter(call => call.url.endsWith('/redteam')).length, 1);
  await h.section('method').emit('click');
  const current = h.el('redteam').emit('click');
  const queued = h.calls.filter(call => call.url.endsWith('/redteam'));
  assert.equal(queued[0].signal.aborted, true);
  oldReview.resolve(ok({mode: 'llm', revision: 1, critiques: [review]}));
  await reviewing;
  assert.equal(h.el('mode').hidden, true);
  h.api.close();
  assert.equal(queued[1].signal.aborted, true);
  await h.open({projectId: 'pr-2'});
  newReview.resolve(ok({mode: 'llm', revision: 1, critiques: [review]}));
  await current;
  assert.equal(h.el('mode').hidden, true);
  assert.match(h.el('note').textContent, /暂无手稿/);
});

test('模型批注明确标记模型模式，发现过期版本时禁止采纳', async () => {
  let revision = 1;
  const h = harness(call => call.url.endsWith('/redteam')
    ? ok({mode: 'llm', revision, section: 'abstract', critiques: [review]}) : undefined);
  await h.open();
  await h.el('tab-redteam').emit('click');
  h.el('use-llm').checked = true;
  await h.el('use-llm').emit('change');
  await h.el('redteam').emit('click');
  assert.equal(h.el('mode').textContent, '模型生成');
  revision = 2;
  await h.el('redteam').emit('click');
  assert.equal(h.el('mode').hidden, true);
  assert.equal(h.el('reviews').children.length, 0);
  assert.equal(h.el('reload').hidden, false);
});

test('默认本地审阅，勾选模型后明确范围，远端主模型与接力须分别同意', async () => {
  const info = {...localDisclosure, is_remote: true, provider: XSS, model: 'reviewer-remote',
    relay_may_escalate_remote: true, relay_providers: ['backup'], disclosure_id: 'remote-disclosure'};
  const h = harness(call => {
    if (call.url === DISCLOSURE) return ok({llm_disclosure: info});
    if (call.url.endsWith('/redteam')) return ok({mode: call.body.use_llm ? 'llm' : 'deterministic_fallback',
      revision: 1, section: call.body.section, critiques: []});
  });
  const reviews = () => h.calls.filter(call => call.url.endsWith('/redteam'));
  await h.open();
  await h.el('tab-redteam').emit('click');
  assert.equal(h.el('use-llm').checked, false);
  assert.equal(h.el('disclosure').hidden, true);
  await h.el('redteam').emit('click');
  assert.equal(reviews()[0].body.use_llm, false);
  assert.equal(h.el('mode').textContent, '本地确定性规则');
  assert.equal(h.calls.some(call => call.url === DISCLOSURE), false);

  h.el('use-llm').checked = true;
  await h.el('use-llm').emit('change');
  assert.match(h.el('disclosure-note').textContent, /当前所选章节正文（Abstract）/);
  assert.match(h.el('disclosure-note').textContent, /reviewer-remote（远端）.*backup/);
  assert.equal(h.el('disclosure').querySelector('img'), null);
  assert.equal(h.el('remote-llm-label').hidden, false);
  assert.equal(h.el('remote-relay-label').hidden, false);
  await h.el('redteam').emit('click');
  assert.equal(reviews().length, 1);

  h.el('allow-remote-llm').checked = true;
  await h.el('allow-remote-llm').emit('change');
  await h.el('redteam').emit('click');
  assert.equal(reviews().length, 1);
  h.el('allow-remote-relay').checked = true;
  await h.el('allow-remote-relay').emit('change');
  await h.el('redteam').emit('click');
  assert.equal(reviews().length, 2);
  assert.deepEqual(reviews()[1].body, {section: 'abstract', reviewer_persona: 'benchmark_auditor',
    use_llm: true, expected_revision: 1, disclosure_id: info.disclosure_id,
    allow_remote_llm: true, allow_remote_relay: true});
  assert.equal(h.el('mode').textContent, '模型生成');
  assert.equal(h.el('allow-remote-llm').checked, false);
  assert.equal(h.el('allow-remote-relay').checked, false);
  assert.equal(h.el('redteam').disabled, true);
});

test('提供方变更时清除旧同意并重新展示远端告知', async () => {
  let reads = 0;
  const h = harness(call => {
    if (call.url === DISCLOSURE) return ok({llm_disclosure: {...localDisclosure,
      model: ++reads === 1 ? 'reviewer-old' : 'reviewer-new', is_remote: true,
      disclosure_id: 'config-' + reads}});
    if (call.url.endsWith('/redteam')) return {status: 412, ok: false,
      json: async () => ({detail: '模型配置已变更，请重新查看发送范围并确认'})};
  });
  await h.open();
  await h.el('tab-redteam').emit('click');
  h.el('use-llm').checked = true;
  await h.el('use-llm').emit('change');
  h.el('allow-remote-llm').checked = true;
  await h.el('allow-remote-llm').emit('change');
  await h.el('redteam').emit('click');
  await settle();
  assert.match(h.el('review-note').textContent, /模型配置已变更/);
  assert.match(h.el('disclosure-note').textContent, /reviewer-new/);
  assert.equal(h.el('allow-remote-llm').checked, false);
  assert.equal(h.el('redteam').disabled, true);
});

test('保存期间的关闭按钮、Escape 和外部关闭均等候同一写入回执', async () => {
  const put = deferred();
  const h = harness(call => call.method === 'PUT' ? put.promise : undefined);
  await h.open();
  const editor = h.el('editor');
  editor.value = 'Saved draft';
  await editor.emit('input');
  const saving = h.el('save').emit('click');
  const write = h.calls.find(call => call.method === 'PUT');
  await h.el('close').emit('click');
  await editor.emit('keydown', {key: 'Escape'});
  h.api.close();
  assert.equal(h.api.isOpen(), true);
  assert.equal(write.signal.aborted, false);
  assert.match(h.el('note').textContent, /正在写入，完成后将关闭/);
  assert.equal(h.confirms.length, 0);
  put.resolve(ok({manuscript: row('ms_one', {
    revision: 2, sections: {...row().sections, abstract: 'Saved draft'},
  })}));
  await saving;
  assert.equal(h.api.isOpen(), false);
  assert.equal(write.signal.aborted, false);
  assert.equal(h.document.activeElement.id, 'trigger');
});

test('尝试关闭时写入失败会保留手稿、草稿与冲突回执', async () => {
  const put = deferred();
  const h = harness(call => call.method === 'PUT' ? put.promise : undefined);
  await h.open();
  h.el('editor').value = 'Unsaved after conflict';
  await h.el('editor').emit('input');
  const saving = h.el('save').emit('click');
  h.api.close();
  put.resolve(conflict());
  await saving;
  assert.equal(h.api.isOpen(), true);
  assert.match(h.el('note').textContent, /版本已更新/);
  assert.equal(h.el('editor').value, 'Unsaved after conflict');
  assert.equal(h.el('reload').hidden, false);
});

test('删除传递当前手稿版本，409 后保留手稿，成功后移除', async () => {
  let revision = 1;
  const h = harness(call => {
    if (call.method === 'DELETE') {
      if (call.url === FIRST + '?expected_revision=1') {
        revision = 2;
        return conflict();
      }
      if (call.url === FIRST + '?expected_revision=2') return ok({deleted: 'ms_one'});
    }
    if (call.method === 'GET' && call.url === FIRST) return ok({manuscript: row('ms_one', {revision})});
  });
  await h.open();
  await h.el('delete').emit('click');
  assert.equal(h.calls.some(call => call.method === 'DELETE'), false);
  h.window.acceptDiscard = true;
  await h.el('delete').emit('click');
  assert.equal(h.el('manuscript').value, 'ms_one');
  assert.equal(h.el('delete').disabled, true);
  await h.el('reload').emit('click');
  await h.el('delete').emit('click');
  assert.equal(h.el('manuscript').value, '');
  assert.equal(h.el('manuscript').children.some(option => option.value === 'ms_one'), false);
  assert.match(h.el('note').textContent, /已删除/);
  assert.deepEqual(h.calls.filter(call => call.method === 'DELETE').map(call => call.url), [
    FIRST + '?expected_revision=1', FIRST + '?expected_revision=2',
  ]);
});

test('ZIP 绑定原样预览的版本与模式，冲突后刷新并用 Blob 下载', async () => {
  let revision = 3;
  const payload = new Blob(['test archive'], {type: 'application/zip'});
  const h = harness(call => {
    if (call.url === FIRST + '/export?format=json&mode=safe') return preview('safe', 1);
    if (call.url === FIRST + '/export?format=json&mode=raw') return preview('raw', revision);
    if (call.url === FIRST + '/export?format=zip&mode=raw&expected_revision=3') {
      revision = 4;
      return conflict();
    }
    if (call.url === FIRST + '/export?format=zip&mode=raw&expected_revision=4') {
      return {status: 200, ok: true, blob: async () => payload};
    }
  });
  await h.open();
  await h.el('export').emit('click');
  assert.equal(h.el('export-mode').value, 'safe');
  h.el('export-mode').value = 'raw';
  await h.el('export-mode').emit('change');
  assert.match(h.el('export-note').textContent, /v3/);
  await h.el('zip').emit('click');
  assert.match(h.el('export-note').textContent, /手稿已更新，请重新刷新预览后再下载/);
  assert.equal(h.el('zip').disabled, true);
  assert.deepEqual(h.downloads, []);

  await h.el('export-refresh').emit('click');
  assert.match(h.el('export-note').textContent, /v4/);
  await h.el('zip').emit('click');
  assert.deepEqual(h.blobs, [payload]);
  assert.deepEqual(h.downloads, [{href: 'blob:paper-studio/1', name: 'paper.zip'}]);
  await h.tick();
  assert.deepEqual(h.revocations, ['blob:paper-studio/1']);
  assert.deepEqual(h.calls.filter(call => call.url.includes('format=zip')).map(call => call.url), [
    FIRST + '/export?format=zip&mode=raw&expected_revision=3',
    FIRST + '/export?format=zip&mode=raw&expected_revision=4',
  ]);
});

test('主按钮悬停保留配对的前景色、背景色与边框色', async () => {
  const h = harness();
  await h.open();
  const css = h.document.getElementById('ra-ps-styles').textContent;
  const rule = css.match(/#ra-paper-studio-modal button\.ps-primary:hover:not\(:disabled\)\s*\{([^}]+)\}/);
  assert.ok(rule);
  assert.match(rule[1], /background:\s*var\(--fg\)/);
  assert.match(rule[1], /(?:^|;)\s*color:\s*var\(--bg\)/);
  assert.match(rule[1], /border-color:\s*var\(--fg\)/);
});
