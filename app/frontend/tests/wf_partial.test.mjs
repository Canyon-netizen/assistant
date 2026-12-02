#!/usr/bin/env node
// app/frontend/tests/wf_partial.test.mjs
//
// 被测对象：app/frontend/js/chat.js 的 renderWorkflowResult
//        （对话里那张「🧩 工作流执行结果」卡）
//
// 为什么单独钉：2026-09-30 引擎开始区分三态之后，**部分成功这一步的
// status 仍然是 "ok"**，错误信息放在新增的 warning 字段里
// （engine.py 的 _classify_result：产出是真的，只是附带出了问题，
//   比如论文拿到了但 BibTeX 写盘失败）。
//
// 后果：如果前端只看 status，这一步会被画成 ✅ 绿 ——
// 跟这个 bug 当初"三步全绿但零产出"的表现一模一样，只是换了个成因。
// 所以这里守的是：**有 warning 一律按 partial 画**。
//
// 另外守 CSS：.wf-route-* / .wf-step-* 这一族 class 以前在 cursor.css
// 里一条都没有（卡片是裸 HTML 裸文字），2026-09-30 才补齐。
//
// 运行：node app/frontend/tests/wf_partial.test.mjs
// 退出码：0 = 全过；1 = 有用例失败；2 = 加载不了被测文件。

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const HERE = dirname(fileURLToPath(import.meta.url));
const CHAT_JS = join(HERE, '..', 'js', 'chat.js');
const CSS = join(HERE, '..', 'css', 'cursor.css');
const THEME_CSS = join(HERE, '..', 'theme.css');

let SRC, CSS_SRC, THEME_SRC;
try {
  SRC = readFileSync(CHAT_JS, 'utf8');
  CSS_SRC = readFileSync(CSS, 'utf8');
  THEME_SRC = readFileSync(THEME_CSS, 'utf8');
} catch (e) {
  console.error('加载被测文件失败：', e.message);
  process.exit(2);
}

/** 切出 renderWorkflowResult 整个函数（按大括号配平） */
function block() {
  const start = SRC.indexOf('function renderWorkflowResult');
  assert.ok(start > 0, '找不到 renderWorkflowResult');
  let i = SRC.indexOf('{', start);
  let depth = 0, end = i;
  for (; i < SRC.length; i++) {
    if (SRC[i] === '{') depth++;
    else if (SRC[i] === '}') { depth--; if (depth === 0) { end = i + 1; break; } }
  }
  assert.ok(end > start, 'renderWorkflowResult 括号不配平');
  return SRC.slice(start, end);
}

function render(payload) {
  const inserted = [];
  const host = {
    firstChild: null,
    querySelector: () => null,               // 一开始没有旧卡片
    insertBefore: (box) => { inserted.push(box); },
  };
  const doc = {
    createElement: () => ({ className: '', innerHTML: '', parentNode: null, querySelectorAll: () => [] }),
  };
  const esc = (s) => String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
  const f = new Function('currentAiMsg', 'document', 'escapeHtml',
    `${block()}\n return renderWorkflowResult;`);
  f(host, doc, esc)(payload);
  return inserted[0] ? inserted[0].innerHTML : '';
}

// ============================================================
// 1. 三态渲染
// ============================================================

test('全成功 → ✅ 绿', () => {
  const html = render({
    name: 'daily_paper_digest', status: 'ok',
    steps: [{ id: 'search', status: 'ok' }, { id: 'summarize', status: 'ok' }],
  });
  assert.match(html, /✅/, '应有成功图标');
  assert.match(html, /wf-step--ok/, '应是 ok 状态类');
  assert.doesNotMatch(html, /⚠️/, '不该有警告图标');
});

test('失败 → ❌ 红，并显示错误原文', () => {
  const html = render({
    name: 't', status: 'failed',
    steps: [{ id: 'search', status: 'failed', error: 'URLError: timed out' }],
  });
  assert.match(html, /❌/, '应有失败图标');
  assert.match(html, /wf-step--failed/, '应是 failed 状态类');
  assert.match(html, /URLError: timed out/, '错误原文要透出来');
});

test('★ 跳过 → ⏭ 灰', () => {
  const html = render({
    name: 't', status: 'partial',
    steps: [{ id: 'summarize', status: 'skipped', error: '依赖步骤失败' }],
  });
  assert.match(html, /wf-step--skipped/, '应是 skipped 状态类');
});

// ============================================================
// 2. 核心：warning 必须压过 status="ok"
// ============================================================

test('★ status=ok 但带 warning → 画成 ⚠ partial，不能是 ✅ 绿', () => {
  const html = render({
    name: 't', status: 'partial',
    steps: [{
      id: 'search', status: 'ok',
      warning: 'cannot write papers.bib: Read-only file system',
    }],
  });
  assert.match(html, /⚠️/, '部分成功要用警告图标');
  assert.match(html, /wf-step--partial/, '应是 partial 状态类');
  assert.doesNotMatch(html, /wf-step--ok/, '**绝不能**画成 ok —— 那就是原 bug');
  assert.doesNotMatch(html, /✅/, '**绝不能**出现成功图标');
  assert.match(html, /Read-only file system/, 'warning 原文要透出来');
});

test('warning 与 error 同时存在时按 partial 画，文本取 error', () => {
  const html = render({
    name: 't', status: 'failed',
    steps: [{ id: 's', status: 'failed', error: '主错误', warning: '次要警告' }],
  });
  assert.match(html, /wf-step--failed/, '有 error 时按 failed 画');
  assert.match(html, /主错误/, 'error 优先展示');
});

test('warning 为空字符串按没有处理（空串 falsy）', () => {
  const html = render({
    name: 't', status: 'ok',
    steps: [{ id: 'search', status: 'ok', warning: '' }],
  });
  assert.match(html, /wf-step--ok/, '空 warning 不该改成 partial');
  assert.doesNotMatch(html, /⚠️/, '空 warning 不该出警告图标');
});

test('三态混合时逐条各自判定', () => {
  const html = render({
    name: 't', status: 'partial',
    steps: [
      { id: 'a', status: 'ok' },
      { id: 'b', status: 'ok', warning: '写盘失败' },
      { id: 'c', status: 'failed', error: '网络超时' },
    ],
  });
  assert.match(html, /wf-step--ok/, 'a 应是 ok');
  assert.match(html, /wf-step--partial/, 'b 应是 partial');
  assert.match(html, /wf-step--failed/, 'c 应是 failed');
});

test('head 上显示后端给的真实整体状态', () => {
  const html = render({ name: 'daily_paper_digest', status: 'partial',
    steps: [{ id: 'a', status: 'ok' }] });
  assert.match(html, /daily_paper_digest/);
  assert.match(html, /wf-route-head[^]*?部分完成/, 'head 应显示真实的部分完成状态');
  assert.doesNotMatch(html, /执行完成/);
});

// ============================================================
// 3. 防御
// ============================================================

test('steps 缺失或为空时什么都不渲染', () => {
  assert.equal(render({ name: 't', status: 'ok' }), '');
  assert.equal(render({ name: 't', status: 'ok', steps: [] }), '');
});

test('步骤里的尖括号被转义（XSS 基本防线）', () => {
  const html = render({
    name: 't', status: 'failed',
    steps: [{ id: '<img src=x onerror=alert(1)>', status: 'failed', error: '<b>bold</b>' }],
  });
  assert.doesNotMatch(html, /<img src=x/, '未转义的 HTML 会被注入');
  assert.match(html, /&lt;img/, '应转义成实体');
  assert.match(html, /&lt;b&gt;/, 'error 也要转义');
});

// ============================================================
// 4. CSS 存在性（这族 class 以前一条都没有）
// ============================================================

test('CSS 里补齐了 wf-route-* / wf-step-* 这一族', () => {
  for (const sel of ['.wf-route-block', '.wf-route-head', '.wf-step-list',
    '.wf-step--failed', '.wf-step--partial', '.wf-step-err']) {
    assert.ok(CSS_SRC.includes(sel), `CSS 缺 ${sel}`);
  }
});

test('状态色用主题变量而不是硬编码色值（项目有浅色+深色两套）', () => {
  for (const sel of ['.wf-step--failed', '.wf-step--partial']) {
    const i = CSS_SRC.indexOf(sel);
    assert.ok(i > 0, `CSS 缺 ${sel}`);
    const body = CSS_SRC.slice(i, CSS_SRC.indexOf('}', i));
    assert.match(body, /var\(--/, `${sel} 必须用 var(--*) 主题变量`);
  }
  // 唯一真源 theme.css 里确实定义了这两个变量
  assert.match(THEME_SRC, /--error:/, 'theme.css 应已定义 --error');
  assert.match(THEME_SRC, /--warning:/, 'theme.css 应已定义 --warning');
});
