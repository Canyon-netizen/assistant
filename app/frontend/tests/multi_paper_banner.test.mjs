#!/usr/bin/env node
// app/frontend/tests/multi_paper_banner.test.mjs
//
// 被测对象：chat.js 的 renderLocalSearchStatus —— 多篇作用域的两个横幅
//
// 为什么必须真执行：这两个横幅挂在 `state === 'ok'` 的早退**之前**，
// 而那是一个 if/if/if/return 的链条。源码正则验不了
// 「新分支排在 early return 之前」—— 那正是本项目吃过七次的坑
// （载荷算对了、没投递）。真执行一次就知道产物里有没有它。
//
// 运行：node app/frontend/tests/multi_paper_banner.test.mjs

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const HERE = dirname(fileURLToPath(import.meta.url));
const SRC = readFileSync(join(HERE, '..', 'js', 'chat.js'), 'utf8');

function cutFn(s, sig) {
  const start = s.indexOf(sig);
  assert.ok(start > 0, '找不到 ' + sig);
  let i = s.indexOf('{', start);
  let depth = 0, end = i;
  for (; i < s.length; i++) {
    if (s[i] === '{') depth++;
    else if (s[i] === '}') { depth--; if (depth === 0) { end = i + 1; break; } }
  }
  return s.slice(start, end);
}

const FN = cutFn(SRC, 'function renderLocalSearchStatus');

function render(payload) {
  const escaped = s => String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
  const host = { appended: [], appendChild(c) { this.appended.push(c); } };
  const doc = { createElement: () => ({ innerHTML: '', className: '' }) };
  new Function('escapeHtml', 'document', 'currentAiMsg', 'return ' + FN)(
    escaped, doc, host)(payload);
  return {
    html: host.appended.map(c => c.innerHTML).join('\n---\n'),
    classes: host.appended.map(c => c.className),
    count: host.appended.length,
  };
}

const A = '2608.00133v1';
const B = '2607.17560v1';

test('★ 多篇作用域：state=ok 也必须渲染横幅', () => {
  // ⚠ 这是本文件最要紧的一条：`state === 'ok'` 那一支末尾是 `return`。
  //   横幅排在那之前才渲染得出来；排之后就是一段永远不执行的死代码
  //   —— 而载荷在 chat.py 里算得**完全正确**。
  const r = render({
    state: 'ok', count: 4, scope_papers: [A, B],
    scope_papers_hit: [A, B],
  });
  assert.ok(r.count >= 1, '一个横幅都没渲染 —— 载荷对、没投递');
  assert.ok(r.html.includes(A) && r.html.includes(B),
    '横幅里没有点名的那几篇：' + r.html);
  assert.ok(r.html.includes('2 篇'), '没说清限定的范围：' + r.html);
});

test('横幅措辞必须让用户知道「范围被系统改了」', () => {
  const r = render({ state: 'ok', count: 2, scope_papers: [A, B] });
  assert.ok(/只在你点的|按你点/.test(r.html),
    '措辞没说这是按用户点的 id 收窄的 —— 用户会与「全库按相关度」分不清：'
    + r.html);
});

test('单篇时不渲染多篇横幅', () => {
  // 一篇 = 普通单篇作用域，那条已有横幅负责；两个都说会互相干扰
  const r = render({ state: 'ok', count: 2, scope_papers: [A] });
  assert.ok(!r.html.includes('2 篇'), '单篇也报多篇：' + r.html);
});

test('没命中的那篇必须说清给的是它的开篇', () => {
  const r = render({
    state: 'ok', count: 2,
    scope_papers: [A, B], scope_papers_hit: [A],
    scope_papers_missed: [B], scope_papers_padded: [B],
  });
  assert.ok(r.html.includes(B), '没提到没命中的那一篇：' + r.html);
  assert.ok(/没找到对应段落/.test(r.html), r.html);
  assert.ok(/开篇/.test(r.html),
    '没说清补的是开篇 ⇒ 用户以为看到的就是那一篇的内容：' + r.html);
});

test('多篇横幅不进告警色', () => {
  // 库里一切正常 —— 范围是按用户点的 id 收窄的，不是库坏了
  const r = render({ state: 'ok', count: 2, scope_papers: [A, B] });
  assert.ok(!r.classes.some(c => String(c).includes('local-status-broken')),
    '染成告警色 —— 会让用户去查自己的论文库：' + JSON.stringify(r.classes));
});

test('库里没有的 id：单独一条横幅，且不染告警色', () => {
  const r = render({ state: 'ok', count: 1, scope_papers_unknown: ['9999.99999'] });
  assert.ok(r.count >= 1);
  assert.ok(r.html.includes('9999.99999'), '没报出认不出的 id：' + r.html);
  assert.ok(!r.classes.some(c => String(c).includes('local-status-broken')),
    '染成告警色 —— 库是好的，错的只是那个 id');
});

test('认不出的 id 必须给出下一步', () => {
  const r = render({ state: 'ok', count: 1, scope_papers_unknown: ['9999.99999'] });
  assert.ok(/导入|去掉/.test(r.html),
    '只说「不在库里」不给下一步 —— 用户不知道怎么继续：' + r.html);
});

test('负控：普通 ok 状态不渲染任何一条', () => {
  const r = render({ state: 'ok', count: 4, query: 'x' });
  assert.equal(r.count, 0,
    '没设多篇作用域却渲染了横幅：' + r.html);
});
