#!/usr/bin/env node
/**
 * app/frontend/tests/chat_zh_bridge_renders.test.mjs
 *
 * 被测对象：`chat.js` 的 `renderLocalSearchStatus` —— 中→英桥接那一支
 *           在界面上**真的画出来**了吗。
 *
 * ## 为什么必须**执行**，不能只读源码（2026-10-06 实测）
 *
 * 判据第一版是「`payload.zh_bridge` 这个字符串在不在 chat.js 里」。
 * 变异台 M3 把那一行改成 `if (false && payload.zh_bridge) {`
 * —— **字符串照样在，判据全绿**。
 *
 * 而 `false && …` 正是「代码在、但永远不执行」的**最小复现**。
 * 读源码的判据天生看不见这一类失效：它在守「有没有写」，
 * 不是「跑不跑得到」。
 *
 * ⇒ 这里照 `bridge_delivery_renders_ok.test.mjs` 的做法：把函数切出来、
 *   真构造 DOM、**真调用**，看 host 里到底多了什么。
 *
 * ## 变异台会打到的两条
 *
 *   M3 恒假条件   ⇒ 本文件 `test_桥接角标真的画进host` 红
 *   M5 告警色     ⇒ 本文件 `test_不用告警色渲染` 红
 *
 * ⚠ 这两条在只读源码的判据下**都是绿的**。
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const HERE = dirname(fileURLToPath(import.meta.url));
const SRC = readFileSync(join(HERE, '..', 'js', 'chat.js'), 'utf8');

function cutFn(sig) {
  const start = SRC.indexOf(sig);
  assert.ok(start > 0, `chat.js 里找不到 ${sig}`);
  let i = SRC.indexOf('{', start), depth = 0, end = i;
  for (; i < SRC.length; i++) {
    if (SRC[i] === '{') depth++;
    else if (SRC[i] === '}') { depth--; if (depth === 0) { end = i + 1; break; } }
  }
  return SRC.slice(start, end);
}

// ── 最小 DOM：renderLocalSearchStatus 只需要 createElement + appendChild ──
function mkEl() {
  return {
    className: '', innerHTML: '', _kids: [],
    appendChild(c) { this._kids.push(c); return c; },
    get textContent() {
      return this._kids.map(k => k.textContent).join('|');
    },
  };
}
const _document = { createElement: () => mkEl() };
const _escapeHtml = (s) => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;')
  .replace(/>/g, '&gt;').replace(/"/g, '&quot;');

// ⚠ 这两个是**模块级**依赖（与 workflow-client.js 那份同一族），
//   不注入就 ReferenceError —— 表现是「所有用例一起红」，
//   那是装置失配，不是产品坏了。
const renderLocalSearchStatus = new Function(
  'document', 'escapeHtml', 'currentAiMsg',
  'return ' + cutFn('function renderLocalSearchStatus')
)(_document, _escapeHtml, null);

function render(payload) {
  const host = mkEl();
  // 第三个参数显式传 host，避开模块级 currentAiMsg
  new Function('renderLocalSearchStatus', 'host', 'payload',
    'renderLocalSearchStatus(payload, host)')(renderLocalSearchStatus, host, payload);
  return host;
}

const OK = 'ok';

test('桥接角标真的画进host', () => {
  const host = render({ state: OK, count: 4, zh_bridge: '数据泄漏' });
  assert.ok(host._kids.length > 0,
    'payload 带了 zh_bridge，host 里却什么都没画 —— 那一支没执行'
    + '（恒假条件 / 早退之后 / 位置错了，三者都长这样）');
  const html = host._kids.map(k => k.innerHTML).join('');
  assert.match(html, /已按英文检索/,
    `画出来了但文案不对：${html.slice(0, 120)}`);
  assert.match(html, /数据泄漏/,
    `角标没带上被改写的词：${html.slice(0, 160)}`);
});

test('不用告警色渲染_桥接不是故障', () => {
  const host = render({ state: OK, count: 4, zh_bridge: '早停' });
  for (const box of host._kids) {
    assert.ok(!/local-status-broken/.test(box.className),
      `桥接角标带了 local-status-broken（className=${box.className}）——`
      + ' 那是「库坏了」的告警色。原查询保留、中文支路照发，'
      + '英文只是多发了一条，渲染成红色会让用户以为检索失败。');
  }
});

test('没有桥接时不画任何角标', () => {
  const host = render({ state: OK, count: 4 });
  assert.equal(host._kids.length, 0,
    `没桥接却画了 ${host._kids.length} 个框 —— `
    + '那会让界面在每次普通提问后都挂一条「已按英文检索」');
});

test('英文查询不会被说成已按英文检索', () => {
  // 后端对英文查询不给 zh_bridge；这里钉住「空值必须不渲染」
  for (const v of [undefined, null, '']) {
    const host = render({ state: OK, count: 4, zh_bridge: v });
    assert.equal(host._kids.length, 0,
      `zh_bridge=${JSON.stringify(v)} 时仍画了角标`);
  }
});

test('桥接与其它降级标记可以并存', () => {
  // diffuse + 桥接同时发生：两个框都要画，不能互相吞掉
  const host = render({
    state: OK, count: 4, zh_bridge: '数据泄漏',
    diffuse: true, reason: '本次查询的词在库里过于常见',
  });
  const html = host._kids.map(k => k.innerHTML).join('');
  assert.match(html, /已按英文检索/, '桥接角标被 diffuse 吞掉了');
  assert.match(html, /没有筛选力/, 'diffuse 角标被桥接吞掉了');
});
