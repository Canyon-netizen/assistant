#!/usr/bin/env node
// app/frontend/tests/section_scope.test.mjs
//
// 被测对象：小节作用域在前端的三处接线
//   ① 作用域状态带小节  ② 请求体真的下发 section  ③ 两个新横幅
//
// 为什么这三条都要判：
//   · ①只存不用 = 状态写了没消费（载荷算对了、没投递的同形）
//   · ②「消费者写好了不代表字段通电」——本项目吃了七次的那个坑
//   · ③后端加了状态值而前端没跟上 ⇒ 那句话「不算谎报但没用」
//
// ⚠⚠ 判据里最要紧的一条是「不许拿注释当接线」：
//   本文件对 chat.js 的两处检查都**先剥掉注释**再找语句。
//   不剥的话，在注释里写一句「body.section = ...」就能让判据变绿 ——
//   而产品里那个赋值根本不存在。这不是假想：本仓库的
//   test_paper_scope_qa.py docstring 就记着「grep 会匹配到注释，
//   而那段注释里就写着这个词」。
//
// 运行：node app/frontend/tests/section_scope.test.mjs

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const HERE = dirname(fileURLToPath(import.meta.url));
const CHAT_JS = join(HERE, '..', 'js', 'chat.js');
const PAPERS_JS = join(HERE, '..', 'js', 'papers.js');
const INDEX_HTML = join(HERE, '..', 'index.html');
const SRC = readFileSync(CHAT_JS, 'utf8');
const PSRC = readFileSync(PAPERS_JS, 'utf8');
const HTML = readFileSync(INDEX_HTML, 'utf8');

/**
 * 剥掉块注释与**整行**行注释。
 *
 * ⚠ 故意不剥「代码后面的行尾注释」：那需要完整的状态机
 *   （字符串里到处是 `http://`、模板串里还有 `${}`），而一份会
 *   误伤字符串的粗剥器比不剥更危险 —— 它会制造**假红**。
 *   整行注释 + 块注释已经覆盖了「这个符号只出现在注释里」这个
 *   我们真正要防的失效。
 */
function stripComments(s) {
  return s.replace(/\/\*[\s\S]*?\*\//g, '')
          .split('\n')
          .filter(l => !/^\s*\/\//.test(l))
          .join('\n');
}

const CODE = stripComments(SRC);
const PCODE = stripComments(PSRC);

/** 从源码里切出一个完整函数（括号配平），不靠正则猜边界。 */
function cutFn(s, sig) {
  const start = s.indexOf(sig);
  assert.ok(start > 0, '找不到 ' + sig);
  let i = s.indexOf('{', start);
  assert.ok(i > 0, sig + ' 没有函数体');
  let depth = 0, end = i;
  for (; i < s.length; i++) {
    if (s[i] === '{') depth++;
    else if (s[i] === '}') { depth--; if (depth === 0) { end = i + 1; break; } }
  }
  assert.ok(end > start, sig + ' 括号不配平');
  return s.slice(start, end);
}

// ── 装置：把作用域那一整块真跑起来 ────────────────────────────────
// 切的是 `let paperScope` 到 `renderPaperScopeBar` 结束的**连续源码**，
// 不是各函数分别拼 —— 分开拼就会丢掉它们之间的耦合（而耦合正是
// 「状态写了没人读」那种失效的藏身处）。

function makeScopeRig() {
  const from = CODE.indexOf('let paperScope = null;');
  assert.ok(from > 0, '找不到 paperScope 声明');
  const to = CODE.indexOf('function el(id)', from);
  assert.ok(to > from, '找不到 renderPaperScopeBar 的结尾锚点');
  const block = CODE.slice(from, to);

  const nodes = {};
  function el(id) {
    if (!nodes[id]) {
      nodes[id] = {
        id, textContent: '', innerHTML: '', className: '',
        _hidden: false,
        get classList() {
          const self = this;
          return {
            add(c) { if (c === 'hidden') self._hidden = true; },
            remove(c) { if (c === 'hidden') self._hidden = false; },
            toggle(c, on) { if (c === 'hidden') self._hidden = !!on; },
            contains(c) { return c === 'hidden' ? self._hidden : false; },
          };
        },
      };
    }
    return nodes[id];
  }
  const api = new Function('el', block + `
    return { setPaperScope, clearPaperScope, clearPaperSection,
             getPaperScope: () => paperScope,
             renderPaperScopeBar };`)(el);
  return { api, nodes, el };
}

// ── ① 作用域状态带小节 ────────────────────────────────────────────

test('setPaperScope 把小节名存进作用域状态', () => {
  const { api } = makeScopeRig();
  api.setPaperScope('2607.01525v1', '某论文', '2.1 Notation');
  const sc = api.getPaperScope();
  assert.equal(sc.id, '2607.01525v1');
  assert.equal(sc.section, '2.1 Notation',
    '小节没存进作用域 —— 后面请求体与横幅都拿不到它');
});

test('不传小节时 section 是空串而不是 undefined', () => {
  const { api } = makeScopeRig();
  api.setPaperScope('p1', 'T');
  assert.equal(api.getPaperScope().section, '',
    'undefined 会让 body.section = undefined 出现在请求体里');
});

test('没有 paper_id 时小节被丢弃', () => {
  const { api } = makeScopeRig();
  api.setPaperScope('', 'T', '2.1 Notation');
  assert.equal(api.getPaperScope(), null,
    '没有论文却带着小节 = 按小节名过滤全库');
});

test('clearPaperSection 只取消小节、保留论文作用域', () => {
  const { api } = makeScopeRig();
  api.setPaperScope('p1', 'T', '2.1 Notation');
  api.clearPaperSection();
  const sc = api.getPaperScope();
  assert.equal(sc.id, 'p1', '取消小节把整篇作用域也清了 —— 用户被迫重设');
  assert.equal(sc.section, '');
});

test('clearPaperScope 取消全部（两个 ✕ 必须是两件事）', () => {
  const { api } = makeScopeRig();
  api.setPaperScope('p1', 'T', '2.1 Notation');
  api.clearPaperScope();
  assert.equal(api.getPaperScope(), null);
});

test('clearPaperSection 在没有作用域时不会炸', () => {
  const { api } = makeScopeRig();
  api.clearPaperSection();          // 之前就炸过一次同类：哑失败
  assert.equal(api.getPaperScope(), null);
});

// ── ② 作用域条必须说出「你正在读的是哪一节」 ──────────────────────

test('作用域条文字里出现小节名', () => {
  const { api, nodes } = makeScopeRig();
  api.setPaperScope('p1', '某论文', '2.1 Notation');
  api.renderPaperScopeBar();
  const t = nodes['paper-scope-text'].textContent;
  assert.ok(t.includes('2.1 Notation'),
    `作用域条没说小节名，用户不知道自己的提问范围被收窄了：${t}`);
  assert.ok(t.includes('某论文'), '论文标题也必须在：' + t);
});

test('范围省略时先呈现小节，悬停提示随取消范围更新', () => {
  const { api, nodes } = makeScopeRig();
  const title = 'CLIMB: Confidence-Guided Complementary Evidence for Multimodal Retrieval-Augmented Generation';
  api.setPaperScope('p1', title, 'Method');
  const text = nodes['paper-scope-text'];
  assert.ok(text.textContent.indexOf('Method') < text.textContent.indexOf(title),
    '窄窗口省略论文标题后，仍须先显示当前小节');
  assert.equal(text.title, text.textContent);
  api.clearPaperSection();
  assert.equal(text.title, '正在问：' + title);
  assert.ok(!text.textContent.includes('Method'));
});

test('没有小节时作用域条不提小节', () => {
  const { api, nodes } = makeScopeRig();
  api.setPaperScope('p1', '某论文');
  api.renderPaperScopeBar();
  const t = nodes['paper-scope-text'].textContent;
  assert.ok(!t.includes('这一节'), '没有小节却说「这一节」：' + t);
});

test('「取消小节」按钮只在真有小节时出现', () => {
  const { api, nodes } = makeScopeRig();
  api.setPaperScope('p1', 'T');
  api.renderPaperScopeBar();
  assert.equal(nodes['paper-scope-section-clear'].classList.contains('hidden'),
    true, '没有小节却显示「取消小节」——点了什么也不会发生（哑按钮）');

  api.setPaperScope('p1', 'T', '2.1 Notation');
  api.renderPaperScopeBar();
  assert.equal(nodes['paper-scope-section-clear'].classList.contains('hidden'),
    false, '有小节却不给取消入口 —— 收窄成了单行道');
});

test('作用域条用 textContent 而不是 innerHTML（外部标题是 XSS 面）', () => {
  const seg = cutFn(CODE, 'function renderPaperScopeBar');
  assert.ok(/text\.textContent\s*=/.test(seg),
    '小节名来自库里/旧会话，走了 innerHTML 就是存储型 XSS 入口');
  assert.ok(!/text\.innerHTML\s*=/.test(seg), '作用域条不能用 innerHTML');
});

// ── ③ 请求体真的下发 section ─────────────────────────────────────

test('★ 请求体里真的赋值了 body.section（剥注释后仍能找到）', () => {
  // 这一条是「消费者写好了不代表字段通电」的正面对抗：
  // 不剥注释的话，注释里写一句就能骗过它。
  assert.ok(CODE.includes('body.section'),
    'chat.js 里没有 body.section 的赋值 —— 小节永远发不到后端');
  assert.ok(CODE.includes('body.paper_id'),
    '连 paper_id 都没下发了？那是更大的问题');
});

test('body.section 必须挂在 paper_id 那一支里', () => {
  const i = CODE.indexOf('body.paper_id');
  const j = CODE.indexOf('body.section');
  assert.ok(i > 0 && j > i,
    'body.section 必须与 body.paper_id 同一段发送逻辑里');
  // 中间不能有「关闭作用域」—— 否则 section 会在没有论文时被下发
  const between = CODE.slice(i, j);
  assert.ok(!/^\s*}/m.test(between.split('\n').slice(-1)[0] || ''),
    'body.section 落在作用域分支之外');
});

test('空小节不下发（发空串与不发的区别在日志里要看得见）', () => {
  const seg = cutFn(CODE, 'function clearPaperSection');
  assert.ok(seg.includes('section'), '实现变了');
  const assign = CODE.indexOf('body.section');
  const guard = CODE.lastIndexOf('if', assign);
  assert.ok(guard > 0 && guard < assign,
    'body.section 前面必须有一道「有值才发」的判断');
});

// ── ④ 两个新横幅 ─────────────────────────────────────────────────

function renderStatus(payload) {
  const fn = cutFn(CODE, 'function renderLocalSearchStatus');
  const escaped = s => String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
  const host = { appended: [], appendChild(c) { this.appended.push(c); } };
  const doc = { createElement: () => ({ innerHTML: '', className: '' }) };
  new Function('escapeHtml', 'document', 'currentAiMsg', 'return ' + fn)(
    escaped, doc, host)(payload);
  const first = host.appended[0];
  return { html: first ? first.innerHTML : '',
           cls: first ? first.className : '',
           count: host.appended.length };
}

test('小节级降级：state=ok 也必须渲染横幅', () => {
  const r = renderStatus({
    state: 'ok', count: 4, scoped: true, scoped_paper: 'p1',
    scoped_section: '2.1 Notation', scoped_section_fallback: true,
    reason: '在你正在读的「2.1 Notation」这一节里没找到与问题对应的段落，下面给的是**这一节**的开头。',
    hint: '想看整篇而不只是这一节，点「✕ 取消小节」。',
  });
  assert.equal(r.count, 1, '小节级降级一个横幅都没渲染 —— 载荷对、没投递');
  assert.ok(r.html.includes('2.1 Notation'), '横幅里没有小节名：' + r.html);
  assert.ok(r.html.includes('这一节'), '横幅没说清给的是这一节：' + r.html);
  assert.ok(!r.cls.includes('local-status-broken'),
    '小节级降级染成告警色 —— 会让用户去查自己的库，而库完全正常');
});

test('小节级降级与整篇降级不共用同一个分支', () => {
  // 反向控制：整篇降级不带 scoped_section_fallback 时，
  // 横幅里不许出现「这一节」—— 否则两个标记渲染成同一句话。
  const r = renderStatus({
    state: 'ok', count: 4, scoped: true, scoped_paper: 'p1',
    scoped_fallback: true,
    reason: '在这一篇里没找到与问题对应的段落，下面给的是该论文的开篇（标题/摘要/引言）。',
  });
  assert.ok(r.count === 1, '整篇降级要有横幅');
  assert.ok(!r.html.includes('这一节'),
    '整篇降级却说「这一节」—— 用户会以为整篇都被限定了：' + r.html);
});

test('section_missing：有专属文案，且不进告警色', () => {
  const r = renderStatus({
    state: 'section_missing', scoped: true, scoped_paper: 'p1',
    scoped_section: 'ZZZ',
    reason: '这一篇里没有「ZZZ」这一节',
    hint: '或点输入框上方的「✕ 取消小节」只问整篇。',
  });
  assert.equal(r.count, 1);
  assert.ok(r.html.includes('这一篇里没有'), r.html);
  assert.ok(!r.cls.includes('local-status-broken'),
    'section_missing 染成告警色 —— 论文和库都是好的，错的只是小节名');
});

test('section_missing 的文案不是兜底那句', () => {
  const r = renderStatus({ state: 'section_missing',
    reason: '这一篇里没有「ZZZ」这一节' });
  assert.ok(!r.html.includes('本地论文库检索未成功'),
    '落进兜底文案 = 后端加了状态而前端没跟上，那句话「不算谎报但没用」');
});

// ── ⑤ 全文面板那条入口 ───────────────────────────────────────────

test('「问这一篇」真的把当前小节传下去', () => {
  const seg = cutFn(PCODE, 'function askThisPaper');
  // ⚠ 不能用 `setPaperScope\([^)]*currentAskSection`：
  //   实参里就有 `String(pid)`，`[^)]*` 在第一个 `)` 处就断了 ——
  //   判据红的原因是自己写错，与产品无关。
  // ⇒ 改成「这一行里出现 currentAskSection」。
  const call = (seg.match(/setPaperScope\([^\n]*/) || [''])[0];
  assert.ok(call.includes('currentAskSection()'),
    `askThisPaper 没把当前小节交给 setPaperScope —— 用户点了小节，`
    + `检索范围却没跟着变（静默地与用户所点不符）。实参：${call}`);
  assert.ok(seg.includes('typeof C.setPaperScope'),
    '守卫被删了 —— chat.js 没加载时会静默失效');
});

test('当前小节只认后端返回过的那一个（不编造小节名）', () => {
  const seg = cutFn(PCODE, 'function currentAskSection');
  assert.ok(seg.includes('ftName'),
    '必须读 _lib.ftName —— 那是**我们自己发出去的那个请求**');
  assert.ok(!/currentSectionLabel/.test(seg),
    'currentSectionLabel 在老后端上会返回前端自造的占位名'
    + '（如「开头（元信息）」，论文里根本没有这一节）——'
    + '拿它当下发的小节名会让用户刚点开论文就被说「没有这一节」');
});

test('小节作用域不能变成单行道：界面上有独立取消入口', () => {
  assert.ok(HTML.includes('paper-scope-section-clear'),
    'index.html 里没有「取消小节」按钮');
  assert.ok(HTML.includes('clearPaperSection()'),
    '按钮没有接到 clearPaperSection —— 点了什么也不会发生');
  // 两个 ✕ 必须在同一根条上，且文案不同
  assert.ok(HTML.includes('✕ 取消小节') && HTML.includes('✕ 取消'),
    '两个取消入口的文案必须能区分，否则用户只能靠猜');
});

test('clearPaperSection 挂到了 window.Chat 上', () => {
  // ⚠ `Chat` 是 `const Chat = (() => { ... })()` 的返回值，
  //   **不是**一个对象字面量 ⇒ 不能 cutFn('const Chat = {')。
  //   第一版这么写，判据红在自己身上。
  // ⇒ 钉「导出清单里那一行」：它就在 `setPaperScope, clearPaperScope` 旁边。
  const i = CODE.indexOf('setPaperScope, clearPaperScope');
  assert.ok(i > 0, '没找到作用域导出那一行');
  const line = CODE.slice(i, CODE.indexOf('\n', i));
  assert.ok(line.includes('clearPaperSection'),
    'clearPaperSection 没导出到 Chat 对象 —— index.html 的 onclick 调不到它'
    + '（哑按钮）。那一行是：' + line);
});
