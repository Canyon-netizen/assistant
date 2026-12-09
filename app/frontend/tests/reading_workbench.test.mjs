import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';
import {Element, walk} from './helpers/workflow-dom.mjs';

import { ensureUtilInContext } from './helpers/load-util.mjs';
const js = new URL('../js/reading-workbench.js', import.meta.url);
const css = new URL('../css/reading-workbench.css', import.meta.url);
const source = readFileSync(js, 'utf8');
const paperNotesSource = readFileSync(new URL('../js/paper-notes.js', import.meta.url), 'utf8');
const PROJECT = 'a'.repeat(32);
const SECOND_PROJECT = 'b'.repeat(32);
const REQUEST_ID = 'a1111111-b222-4333-8444-c55555555555';
const SHELF = '/api/research-projects/' + PROJECT + '/papers';
const PAPER = 'hep-th/a +1';
const PATH = '/api/papers/hep-th/a%20%2B1';
const BLOG = 'blog:2';
const BLOG_PATH = '/api/papers/blog%3A2';
const NOTES = '/api/memory/notes';
const INJECTED = '<img src=x onerror=alert(1)>';
const METHOD = '实验 & Setup';
const NOTE_QUERY = NOTES + '?paper_id=' + encodeURIComponent(PAPER) + '&project=' + PROJECT;

const response = (data, status = 200) => ({ok: status < 300, status, json: async () => structuredClone(data)});
const ok = data => response({status: 'ok', ...data});
const deferred = () => {
  let resolve;
  const promise = new Promise(r => { resolve = r; });
  return {promise, resolve};
};

function harness({override, active = true, helpers = true} = {}) {
  // 补充工作台用到的 DOM 方法，沿用仓库的事件冒泡和 HTML 装置。
  class ReadingElement extends Element {
    static enhance(node) {
      node.classList.contains = name => node.className.split(' ').includes(name);
      node.classList.toggle = (name, force = !node.classList.contains(name)) => {
        if (force) node.classList.add(name);
        else node.classList.remove(name);
        return force;
      };
    }
    closest(selector) {
      return selector.split(',').map(part => super.closest(part.trim())).find(Boolean) || null;
    }
    getAttribute(name) { return this[name] ?? null; }
    removeAttribute(name) { delete this[name]; }
    focus() { document.activeElement = this; }
    set innerHTML(html) {
      super.innerHTML = html;
      for (const child of walk(this)) {
        Object.setPrototypeOf(child, ReadingElement.prototype);
        ReadingElement.enhance(child);
      }
    }
    get innerHTML() { return super.innerHTML; }
    constructor(tag) {
      super(tag);
      ReadingElement.enhance(this);
    }
  }
  const document = new ReadingElement('document');
  document.getElementById = id => walk(document).find(item => item.id === id) || null;
  document.createElement = tag => new ReadingElement(tag);
  document.createTextNode = text => {
    const result = new ReadingElement('#text');
    result.textContent = text;
    return result;
  };
  const panel = new ReadingElement();
  panel.id = 'view-reading';
  document.appendChild(panel);
  const host = new ReadingElement();
  host.id = 'reading-workbench';
  panel.appendChild(host);
  const papers = {
    [PAPER]: {id: PAPER, title: 'Paper Alpha', title_zh: '实验论文', authors: ['Agata Ruiz'],
      year: 2025, venue: 'ICML', source: 'arxiv', has_fulltext: true, abstract: '摘要正文',
      vector: {vectors: 9}, url: 'https://example.test/paper?x=1&y=2'},
    [BLOG]: {id: BLOG, title: 'Lab Blog', authors: ['Mina Lo'], year: 2026, source: 'blog',
      abstract: '博客摘要', url: 'javascript:alert(1)'},
    read: {id: 'read', title: 'Older paper', authors: ['Old Author'], year: 2001, source: 'arxiv'}
  };
  const projects = [
    {id: PROJECT, title: '实验课题', status: active ? 'active' : 'archived', revision: 3},
    {id: SECOND_PROJECT, title: '第二课题', status: active ? 'active' : 'archived', revision: 1}
  ];
  const shelf = {project_id: PROJECT, revision: 3, project_status: 'active', items: [
    {paper_id: 'read', title_at_add: 'Earlier title', state: 'active', reading_status: 'read', note: '早期材料'},
    {paper_id: PAPER, title_at_add: 'Added Alpha', state: 'active', reading_status: 'reading', note: '需复现实验'},
    {paper_id: BLOG, title_at_add: 'Removed item', state: 'removed', reading_status: 'unread', note: ''}
  ]};
  const record = {
    version: 1, title: papers[PAPER].title, state: 'partial', model: 'local-model', created_at: '2026-11-28',
    scope_note: '基于本次提供的摘录', reason: '一条引句未核验',
    coverage: {source_kind: 'fulltext', selected_chars: 100, corpus_chars: 700,
      sections_included: ['Introduction'], sections_omitted: ['Appendix']},
    digest: {tldr: '新生成的一句话', problem: '研究问题内容', method: '实现方法',
      findings: [{claim: '核验发现', quote: 'A sufficiently long quote', verified: true, section: METHOD},
        {claim: INJECTED, verified: false, verify_reason: '没有逐字命中'}],
      contributions: ['贡献内容'], limitations: ['局限内容'], reusable: ['复用建议'],
      open_questions: ['开放问题内容'], reading_note: '模型阅读提示'}
  };
  let digest = null;
  const notes = [{text: '已有摘录', section: 'Introduction', ts: 1720000000}];
  const calls = [], chat = [], opened = [], toasts = [], clipboard = [], noteRenders = [];
  const window = {
    Chat: {setPaperScope: (...args) => chat.push(args), setActivity: name => chat.push(name),
      toast: text => toasts.push(text)},
    Papers: {openPaper: id => opened.push(id)}
  };
  const context = ensureUtilInContext(vm.createContext({
    document, window, URL, console, crypto: {randomUUID: () => REQUEST_ID},
    navigator: {clipboard: {writeText: async text => clipboard.push(text)}},
    fetch: async (url, options = {}) => {
      const call = {url, method: options.method || 'GET', body: options.body ? JSON.parse(options.body) : null};
      calls.push(call);
      const custom = override?.(call, {shelf, papers, notes, record});
      if (custom) return custom;
      if (url === '/api/research-projects') return ok({projects});
      if (url === '/api/papers?limit=40') return ok({papers: [papers[PAPER], papers[BLOG]]});
      if (url === SHELF) return ok({shelf});
      if (url === '/api/research-projects/' + SECOND_PROJECT + '/papers') {
        return ok({shelf: {project_id: SECOND_PROJECT, revision: 1, items: []}});
      }
      if (url === SHELF + '/changes') {
        const {body} = call;
        if (body.revision !== shelf.revision) return response({detail: '版本冲突'}, 409);
        assert.equal(body.action, 'edit');
        const item = shelf.items.find(row => row.paper_id === body.paper_id);
        assert.equal(body.note, item.note);
        item.reading_status = body.reading_status;
        return ok({receipt: {request_id: body.request_id, project_id: PROJECT, paper_id: body.paper_id,
          action: body.action, project_revision: ++shelf.revision, changed: true, replayed: false}});
      }
      if (url === PATH) return ok(papers[PAPER]); // 当前库详情直接返回字段。
      if (url === BLOG_PATH) return ok({paper: papers[BLOG]});
      if (url === '/api/papers/read') return ok({paper: papers.read});
      if (url === '/api/paper-notes/hep-th/a%20%2B1') {
        return ok({notes: [
          {kind: 'four-part', content: JSON.stringify({motivation: '已有四段速览', method: INJECTED}),
            provenance: {version: 'q1'}, older_versions: 2},
          {kind: 'deep', content: '## 方法章节\n精读内容 ' + INJECTED, provenance: {version: 'd1'}}
        ]});
      }
      if (url.startsWith('/api/paper-notes/')) return ok({notes: []});
      if (url === PATH + '/digest/export') return {ok: true, text: async () => '# 保存的 Markdown'};
      if (url === PATH + '/digest') {
        if (call.method === 'POST') {
          digest = record;
          return ok({record, saved: true});
        }
        return ok({record: digest, stale: false, reason: ''});
      }
      if (url.endsWith('/digest')) return ok({record: null});
      if (url.startsWith(PATH + '/fulltext')) {
        const section = new URL(url, 'https://local.test').searchParams.get('section');
        return ok({text: section ? INJECTED + '\nTesting TESTING' : '全文内容',
          sections: ['Introduction', METHOD], chars: 19, total_chars: 35, section,
          truncated: Boolean(section), source: 'dpr_txt'});
      }
      if (url === NOTES && call.method === 'POST') {
        notes.push({text: Array.from(call.body.text).slice(0, 3).join(''), section: call.body.section, ts: 1720000001});
        return ok({truncated: true, stored_chars: 3, total_chars: Array.from(call.body.text).length, limit: 3});
      }
      if (url.startsWith(NOTES + '?paper_id=')) return ok({notes, count: notes.length});
      throw Error('未预期的请求 ' + call.method + ' ' + url);
    }
  }));
  if (helpers) {
    vm.runInContext(paperNotesSource, context);
    for (const key of ['deepHtml', 'quickHtml']) {
      const original = window.PaperNotes[key];
      window.PaperNotes[key] = (...args) => {
        noteRenders.push({key, args});
        return original(...args);
      };
    }
  }
  vm.runInContext(source, context);
  const query = selector => host.querySelector(selector);
  const action = (name, value) => {
    const button = host.querySelectorAll('[data-rw-action]').find(item =>
      item.dataset.rwAction === name && (value === undefined || item.dataset.rwValue === value));
    assert.ok(button, '缺少操作 ' + name + ' ' + (value ?? ''));
    return button.emit('click');
  };
  const input = (selector, value) => {
    const field = query(selector);
    assert.ok(field, '缺少输入框 ' + selector);
    field.value = value;
    return field.emit('input');
  };
  return {window, host, query, action, input, calls, chat, opened, toasts, clipboard, noteRenders,
    api: window.ReadingWorkbench, rows: () => host.querySelectorAll('.rw-item'),
    tab: name => query('#rw-tab-' + name).emit('click')};
}

test('加载活动课题与在架文献，默认选中在读论文，支持作者、备注和博客筛选', async () => {
  const h = harness();
  await h.api.mount(h.host);
  assert.equal(h.query('#rw-project-select').children.length, 2);
  assert.equal(h.query('#rw-project-select').value, PROJECT);
  assert.equal(h.rows().length, 2);
  assert.equal(h.rows().find(item => item['aria-current'] === 'true').dataset.rwValue, PAPER);
  assert.match(h.rows()[1].textContent, /实验论文.*阅读中.*2025.*有全文.*需复现实验/);
  const calls = h.calls.length;
  await h.api.mount(h.host);
  assert.equal(h.calls.length, calls);
  await h.input('#rw-search', 'old author');
  assert.deepEqual(h.rows().map(item => item.dataset.rwValue), ['read']);
  await h.input('#rw-search', '复现');
  assert.deepEqual(h.rows().map(item => item.dataset.rwValue), [PAPER]);
  await h.input('#rw-search', '');
  await h.action('filter', 'read');
  assert.deepEqual(h.rows().map(item => item.dataset.rwValue), ['read']);
  await h.action('mode', 'library');
  assert.equal(h.query('#rw-project-select').parentElement.hidden, true);
  assert.equal(h.rows().length, 2);
  await h.action('filter', 'blog');
  assert.match(h.rows()[0].textContent, /Lab Blog.*科研博客/);
  assert.equal(h.rows().length, 1);
  await h.input('#rw-search', 'mina lo');
  await h.action('paper', BLOG);
  await h.api.refresh();
  assert.equal(h.rows()[0]['aria-current'], 'true');
  assert.match(h.query('.rw-header').textContent, /Lab Blog/);
});

test('加载四段速览与精读，生成并复制已保存的结构化解读', async () => {
  const h = harness();
  await h.api.openPaper(PAPER);
  const panel = () => h.query('.rw-panel');
  assert.match(panel().textContent, /课题文献架备注.*需复现实验.*已有四段速览.*精读内容/);
  assert.ok(panel().textContent.includes(INJECTED));
  assert.equal(panel().querySelectorAll('img').length, 0);
  assert.ok(h.noteRenders.some(call => call.key === 'quickHtml' && call.args[0].motivation === '已有四段速览'
    && call.args[1].version === 'q1' && call.args[2].olderVersions === 2));
  assert.ok(h.noteRenders.some(call => call.key === 'deepHtml' && call.args[0].startsWith('## 方法章节')));
  assert.match(panel().textContent, /生成 AI 结构化速览解读/);
  assert.ok(h.calls.some(call => call.url === PATH + '/digest' && call.method === 'GET'));
  await h.action('generate');
  assert.ok(h.calls.some(call => call.url === PATH + '/digest' && call.method === 'POST'));
  assert.match(panel().textContent, /新生成的一句话.*引句逐字命中.*引句未核验.*局限内容.*重新生成解读/);
  assert.match(panel().textContent, /解读来源：本机正文 · 选取 100 \/ 700 字符/);
  await h.action('copy-digest');
  assert.deepEqual(h.clipboard, ['# 保存的 Markdown']);
});

test('全文按需加载，章节参数按值编码，查找使用文本节点与 mark', async () => {
  const h = harness();
  await h.api.mount(h.host);
  assert.equal(h.calls.some(call => call.url.endsWith('/fulltext')), false);
  await h.tab('fulltext');
  assert.ok(h.calls.some(call => call.url === PATH + '/fulltext'));
  assert.equal(h.query('#rw-tab-fulltext')['aria-selected'], 'true');
  assert.equal(h.query('.rw-body').textContent, '全文内容');
  await h.action('section', METHOD);
  assert.ok(h.calls.some(call => call.url === PATH + '/fulltext?section=' + encodeURIComponent(METHOD)));
  assert.match(h.query('.rw-panel').textContent, /已截断.*19 \/ 35 字符/);
  await h.input('#rw-find', 'testing');
  assert.deepEqual(h.query('.rw-body').querySelectorAll('mark').map(mark => mark.textContent), ['Testing', 'TESTING']);
  assert.equal(h.query('.rw-body').textContent, INJECTED + '\nTesting TESTING');
  assert.equal(h.query('.rw-body').querySelectorAll('img').length, 0);
  assert.equal(h.query('.rw-find-status').textContent, '2 处匹配');
  await h.action('find-next');
  assert.equal(h.query('.rw-find-status').textContent, '1 / 2');
  assert.equal(h.query('.rw-match-current').textContent, 'Testing');
  await h.input('#rw-find', 'alert(1)');
  assert.equal(h.query('mark').textContent, 'alert(1)');
});

test('切换章节时迟到的正文响应不会覆盖新章节', async () => {
  const delayed = deferred();
  const h = harness({override: ({url}) => {
    if (url === PATH + '/fulltext?section=Introduction') return delayed.promise;
  }});
  await h.api.mount(h.host);
  await h.tab('fulltext');
  const first = h.action('section', 'Introduction');
  await h.action('section', METHOD);
  delayed.resolve(ok({text: '迟到的章节', sections: ['Introduction', METHOD], source: 'dpr_txt'}));
  await first;
  assert.match(h.query('.rw-body').textContent, /Testing/);
  assert.doesNotMatch(h.query('.rw-body').textContent, /迟到/);
});

test('生成失败时保留旧解读并显示服务返回的错误', async () => {
  const pending = deferred();
  const h = harness({override: ({url, method}, {record}) => {
    if (url === PATH + '/digest') {
      return method === 'POST' ? pending.promise : ok({record, stale: true, reason: '正文已更新'});
    }
  }});
  await h.api.mount(h.host);
  const generating = h.action('generate');
  assert.match(h.query('.rw-panel').textContent, /正在生成解读/);
  pending.resolve(response({status: 'error', error: '本地模型不可用'}));
  await generating;
  assert.match(h.query('.rw-panel').textContent, /旧解读.*新生成的一句话.*解读生成未确认：本地模型不可用/);
});

test('摘录按课题读取，保存后刷新列表，截断后保留未保存字符', async () => {
  const h = harness();
  await h.api.openPaper(PAPER, {tab: 'fulltext', section: METHOD});
  await h.tab('notes');
  assert.equal(h.query('#rw-note-section').value, METHOD);
  assert.match(h.query('.rw-saved-notes').textContent, /Introduction.*已有摘录/);
  assert.ok(h.query('time').datetime);
  await h.input('#rw-note-text', '甲😀乙丙丁');
  await h.query('.rw-note-form').emit('submit');
  assert.deepEqual(h.calls.find(call => call.url === NOTES && call.method === 'POST').body, {
    project: PROJECT, text: '甲😀乙丙丁', paper_id: PAPER, section: METHOD, source: 'reading_workbench'
  });
  assert.equal(h.calls.filter(call => call.url === NOTE_QUERY).length, 2);
  assert.match(h.query('.rw-saved-notes').textContent, /实验 & Setup.*甲😀乙/);
  assert.match(h.query('.rw-note-form').textContent, /仅保存 3 \/ 5 字符/);
  assert.equal(h.query('#rw-note-text').value, '丙丁');
});

test('科研对话与论文库动作按所选资料传参，科研对话缺失时提示', async () => {
  const h = harness();
  await h.api.mount(h.host);
  await h.action('chat');
  await h.action('library-open');
  assert.deepEqual(h.chat, [[PAPER, 'Paper Alpha'], 'chat']);
  assert.deepEqual(h.opened, [PAPER]);
  delete h.window.Chat.setActivity;
  await h.action('chat');
  assert.deepEqual(h.toasts, ['科研对话暂不可用。']);
});

test('快速切换资料时忽略旧详情、笔记和解读，并拒绝 javascript 链接', async () => {
  const detail = deferred(), notes = deferred(), digest = deferred();
  const h = harness({override: ({url}) => {
    if (url === PATH) return detail.promise;
    if (url === '/api/paper-notes/hep-th/a%20%2B1') return notes.promise;
    if (url === PATH + '/digest') return digest.promise;
  }});
  const opening = h.api.openPaper(PAPER);
  await h.api.openPaper(BLOG);
  assert.match(h.query('.rw-header').textContent, /Lab Blog/);
  assert.equal(h.query('.rw-header').querySelectorAll('a').length, 0);
  detail.resolve(ok({id: PAPER, title: '滞后的详情', url: 'https://example.test/old'}));
  notes.resolve(ok({notes: [{kind: 'deep', content: '滞后的笔记'}]}));
  digest.resolve(ok({record: {digest: {tldr: '滞后的解读'}}}));
  await opening;
  assert.doesNotMatch(h.host.textContent, /滞后的/);
  assert.equal(h.query('.rw-header').querySelectorAll('a').length, 0);
});

test('写阅读状态使用真实回执契约，409 重读课题版本并保留最新备注', async () => {
  let conflict = true;
  const h = harness({override: ({url, method}, {shelf}) => {
    if (url === SHELF + '/changes' && method === 'POST' && conflict) {
      conflict = false;
      shelf.revision = 4;
      shelf.items[1].note = '他处更新的备注';
      shelf.items[1].reading_status = 'unread';
      return response({detail: '版本冲突'}, 409);
    }
  }});
  await h.api.mount(h.host);
  const change = async () => {
    const select = h.query('#rw-status-select');
    select.value = 'read';
    await select.emit('change');
  };
  await change();
  assert.equal(h.query('#rw-status-select').value, 'unread');
  assert.match(h.query('.rw-status').textContent, /版本已变化/);
  assert.equal(h.calls.filter(call => call.method === 'POST').length, 1);
  await change();
  const posts = h.calls.filter(call => call.method === 'POST');
  assert.equal(posts[1].url, SHELF + '/changes');
  assert.deepEqual(posts[0].body, {request_id: REQUEST_ID.replaceAll('-', ''), revision: 3, action: 'edit',
    paper_id: PAPER, note: '需复现实验', reading_status: 'read'});
  assert.deepEqual(posts[1].body, {...posts[0].body, revision: 4, note: '他处更新的备注'});
  assert.equal(h.query('#rw-status-select').value, 'read');
  assert.match(h.query('.rw-status').textContent, /阅读状态已保存/);
});

test('没有活动课题时默认进入库队列，笔记和正文均有安全回退', async () => {
  const h = harness({active: false, helpers: false, override: ({url}) => {
    if (url === PATH + '/fulltext') return response({error: '这篇论文没有全文'}, 404);
  }});
  await h.api.mount(h.host);
  assert.equal(h.query('#rw-project-select').parentElement.hidden, true);
  assert.equal(h.rows().length, 2);
  assert.match(h.query('.rw-panel').textContent, /已有四段速览/);
  assert.equal(h.query('.rw-panel').querySelectorAll('img').length, 0);
  assert.equal(h.query('a').href, 'https://example.test/paper?x=1&y=2');
  await h.tab('fulltext');
  assert.match(h.query('.rw-panel').textContent, /以下显示摘要.*摘要正文/);
  await h.tab('notes');
  assert.ok(h.calls.some(call => call.url === NOTES + '?paper_id=' + encodeURIComponent(PAPER)));
});

test('源码和样式使用 LF，样式花括号成对且定义窄屏布局', () => {
  for (const url of [js, css, new URL(import.meta.url)]) {
    assert.equal(readFileSync(url).includes(13), false);
  }
  const stylesheet = readFileSync(css, 'utf8');
  let depth = 0;
  for (const [brace] of stylesheet.matchAll(/[{}]/g)) {
    depth += brace === '{' ? 1 : -1;
    assert.ok(depth >= 0, '右花括号缺少对应的左花括号');
  }
  assert.equal(depth, 0);
  assert.match(stylesheet, /grid-template-columns: minmax\(280px, 340px\) minmax\(0, 1fr\)/);
  assert.match(stylesheet, /@media \(max-width: 1024px\)/);
});
