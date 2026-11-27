#!/usr/bin/env node
// app/frontend/tests/wf_params.test.mjs
//
// 被测对象：app/frontend/js/chat.js 的 renderWorkflowRouting
//        （对话里那张「🧩 已编排工作流」提示卡）
//
// 为什么单独钉：2026-09-30 实测确认 `decision.params` 早就在后端算好了、
// 也随 SSE 的 workflow_routing 事件推到了前端，而 renderWorkflowRouting
// **只渲染 name / reason / confidence** —— params 直接被丢掉了。
//
// 后果不是"少个功能"，是**不可控**：用户看到系统替他决定了检索 8 篇、
// 选了哪个模板，却看不见也改不了，跑完才发现参数不对，代价已经付了。
//
// 同一个道理也要求：**参数来源必须显示**。模型填的和默认值兜的，
// 在结果里长得一模一样，用户分不清就无从判断该不该信。
//
// 另外守 CSS：.wf-param-* 这一族 class 必须真的存在于 cursor.css
//（.wf-route-* 那族当初在 CSS 里一条都没有，卡片一直是裸 HTML）。
//
// 运行：node app/frontend/tests/wf_params.test.mjs
// 退出码：0 = 全过；1 = 有用例失败；2 = 加载不了被测文件。

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const HERE = dirname(fileURLToPath(import.meta.url));
const CHAT_JS = join(HERE, '..', 'js', 'chat.js');
const CSS = join(HERE, '..', 'css', 'cursor.css');

let SRC, CSS_SRC;
try {
  SRC = readFileSync(CHAT_JS, 'utf8');
  CSS_SRC = readFileSync(CSS, 'utf8');
} catch (e) {
  console.error('加载被测文件失败：', e.message);
  process.exit(2);
}

/** 切出 renderWorkflowRouting 整个函数（按大括号配平） */
function routingFn() {
  return cutFn('function renderWorkflowRouting');
}

/** 切出 renderWorkflowParams 整个函数 —— 真实现，不 stub */
function paramsFn() {
  return cutFn('function renderWorkflowParams');
}

/** 按函数名切源码（按大括号配平，能正确跳过字符串里的括号） */
function cutFn(sig) {
  const start = SRC.indexOf(sig);
  assert.ok(start > 0, '找不到 ' + sig);
  let i = SRC.indexOf('{', start);
  let depth = 0, end = i;
  for (; i < SRC.length; i++) {
    if (SRC[i] === '{') depth++;
    else if (SRC[i] === '}') { depth--; if (depth === 0) { end = i + 1; break; } }
  }
  assert.ok(end > start, sig + ' 括号不配平');
  return SRC.slice(start, end);
}

/**
 * 渲染成 HTML 字符串。宿主 API 与**同文件的另一个函数**都真接进来 ——
 * 刻意不 stub renderWorkflowParams：stub 掉就等于没测它，
 * 而它恰好是本次改动的主体。
 */
function render(payload) {
  // 注入清单必须与 renderWorkflowRouting 实际引用的名字一致。
  // 少注一个就 ReferenceError，表现为「所有用例一起红」，
  // 很容易误判成渲染逻辑坏了 —— 2026-10-01 实际踩过。
  const makeRouting = new Function(
    'escapeHtml', 'currentAiMsg', 'document', 'WF_PARAM_SOURCE',
    'renderWorkflowParams', 'API', 'confirmWorkflowPlan', 'renderWorkflowResult',
    '_wfPending', 'collectWorkflowOverrides',
    'return ' + routingFn());
  const makeParams = new Function('escapeHtml', 'WF_PARAM_SOURCE', 'return ' + paramsFn());

  const escaped = s => String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');

  const LBL = { model: '模型填写', default: '默认值', user: '你改的', missing: '未提供' };
  const realParamsFn = makeParams(escaped, LBL);

  const created = [];
  const documentStub = {
    createElement: () => {
      // 2026-10-01 补 setAttribute/getAttribute：真实 Element 有，
      // 桩里没有，于是 renderWorkflowRouting 打 data-plan-id 标记那一步
      // 直接 TypeError，凡是带 plan_id 的用例全红 —— 是桩不完整，
      // 不是渲染逻辑坏了。属性存真值并能读回，桩才和浏览器一致。
      const attrs = {};
      const el = { innerHTML: '', className: '', children: [], attrs,
        setAttribute(k, v) { attrs[k] = String(v); },
        getAttribute(k) { return Object.prototype.hasOwnProperty.call(attrs, k) ? attrs[k] : null; },
        hasAttribute(k) { return Object.prototype.hasOwnProperty.call(attrs, k); },
        insertBefore(child) { this.children.push(child); },
        appendChild() {},
        querySelector: () => null,
        addEventListener() {},
        set disabled(v) {}, set textContent(v) {} };
      created.push(el);
      return el;
    },
  };
  const hostStub = { firstChild: null,
    querySelector: () => null, insertBefore() {} };

  const fn = makeRouting(
    escaped, hostStub, documentStub, LBL, realParamsFn,
    { confirm: '/api/workflows/confirm' },
    async () => ({ status: 'ok' }),
    () => {},
    new Map(),
    () => ({}));
  fn(payload);
  return created.map(e => e.innerHTML).join('\n');
}

const ITEM = (key, label, value, source) =>
  ({ key, label, value, source, editable: true });

// ────────── params 必须被渲染出来 ──────────

test('参数被渲染：不再只画 name/reason/confidence', () => {
  const html = render({
    use_workflow: true, name: 'literature_map', confidence: 0.86,
    reason: '要扫描一个方向',
    params: { topic: 'retrieval augmented generation', max_results: 15 },
    items: [
      ITEM('topic', '研究方向', 'retrieval augmented generation', 'model'),
      ITEM('max_results', '每路取几篇', 15, 'model'),
    ],
  });
  assert.ok(html.includes('retrieval augmented generation'),
    '参数取值必须出现在卡上');
  assert.ok(html.includes('15'), '数值参数也必须显示');
});

test('参数来源必须标出来：模型填的与默认值要能区分', () => {
  const html = render({
    use_workflow: true, name: 'literature_map', confidence: 0.86,
    items: [
      ITEM('topic', '研究方向', 'RAG', 'model'),
      ITEM('workdir', '输出目录', 'workspace/papers', 'default'),
    ],
  });
  assert.ok(/模型|model/i.test(html), '模型填的要有标记');
  assert.ok(/默认|default/i.test(html), '默认值要有标记');
});

test('没有 params 时不渲染参数区（不留空壳）', () => {
  const html = render({
    use_workflow: true, name: 'daily_paper_digest', confidence: 0.7,
    reason: 'x', params: {},
  });
  assert.ok(!/wf-param-row/.test(html),
    '无参数时不该渲染出空的参数区');
});

// ────────── 未编排时不能画参数 ──────────

test('没走编排且没有计划时不渲染参数区', () => {
  const html = render({
    use_workflow: false, confidence: 0.1,
    fallback: '模型判断不需要编排',
  });
  assert.ok(!/wf-param-row/.test(html),
    '没编排却画参数 = 误导用户');
});

test('低置信度挂起时即使 use_workflow=false 也要显示计划', () => {
  // 2026-10-01 行为变更：route() 判准不放行时 use_workflow 是 false，
  // 但模型选对了模板、参数都在。这时候**必须**把计划摆出来让用户确认 ——
  // 否则挂起机制是死代码（实测 confidence=0.3 时 needs_confirmation
  // 恒为 False，点了也不执行）。
  const html = render({
    use_workflow: false, name: null, confidence: 0.3,
    awaiting_confirm: true, plan_id: 'abc123',
    fallback: '置信度 0.30 低于阈值 0.60',
    items: [ITEM('topic', '研究方向', 'RAG', 'model')],
  });
  assert.ok(/wf-param-row/.test(html), '挂起时必须显示计划参数');
  assert.ok(/wf-param-input/.test(html), '挂起时参数要可改');
  assert.ok(/wf-confirm-btn/.test(html), '挂起时必须有确认按钮');
});

test('没有 plan_id 就不画确认按钮', () => {
  // 画个点不动的确认按钮比不画更糟：用户会以为功能坏了。
  const html = render({
    use_workflow: true, name: 'x', confidence: 0.3,
    awaiting_confirm: true, items: [ITEM('a', 'A', 'v', 'model')],
  });
  assert.ok(!/wf-confirm-btn/.test(html), '缺 plan_id 时不该画确认按钮');
});

test('未走编排时仍要显示原因（老行为不能退化）', () => {
  const html = render({
    use_workflow: false, confidence: 0.1, fallback: '置信度 0.20 低于阈值',
  });
  assert.ok(html.includes('0.20'), '不编排的原因必须可见');
});

// ────────── 幻觉模板名要露出来 ──────────

test('模型编的模板名必须显示，不能静默吞掉', () => {
  const html = render({
    use_workflow: false, confidence: 0.9,
    hallucinated_name: 'citation-verification-v2',
    fallback: '模型指定的模板不存在',
  });
  assert.ok(html.includes('citation-verification-v2'),
    '幻觉出来的名字是排查「模型为什么没干活」的唯一线索');
});

// ────────── 转义：参数内容不可信 ──────────

test('参数值里的 HTML 必须转义', () => {
  const html = render({
    use_workflow: true, name: 'lit_map', confidence: 0.9,
    items: [ITEM('topic', '方向', '<img src=x onerror=alert(1)>', 'model')],
  });
  assert.ok(!html.includes('<img'), '参数值不能被当成 HTML 注入');
  assert.ok(html.includes('&lt;img') || html.includes('&amp;lt;'),
    '尖括号必须被转义');
});

test('参数 key 也要转义', () => {
  const html = render({
    use_workflow: true, name: 'lit_map', confidence: 0.9,
    items: [ITEM('<b>k</b>', '标签', 'v', 'model')],
  });
  assert.ok(!html.includes('<b>k</b>'), 'key 同样不可信，必须转义');
});

// ────────── 低置信度要提示确认 ──────────

test('awaiting_confirm 时要提示用户确认', () => {
  const html = render({
    use_workflow: true, name: 'lit_map', confidence: 0.3,
    awaiting_confirm: true, plan_id: 'p1',
    items: [ITEM('topic', '方向', 'x', 'model')],
  });
  assert.ok(/确认/.test(html), '挂起时必须提示确认后再执行');
});

test('非挂起状态只显示不提供编辑', () => {
  const html = render({
    use_workflow: true, name: 'lit_map', confidence: 0.9,
    items: [ITEM('topic', '方向', 'RAG', 'model')],
  });
  assert.ok(/wf-param-value/.test(html), '正常路径显示取值');
  assert.ok(!/wf-param-input/.test(html), '不需要确认时不该给输入框');
  assert.ok(!/wf-confirm-btn/.test(html), '不需要确认时不该有按钮');
});

test('editable 时用 input 并带上原值', () => {
  const html = render({
    use_workflow: true, name: 'lit_map', confidence: 0.3,
    awaiting_confirm: true, plan_id: 'p1',
    items: [ITEM('topic', '方向', 'RAG', 'model')],
  });
  assert.ok(/data-original="RAG"/.test(html), '要带原值用于判断是否改过');
  assert.ok(/data-key="topic"/.test(html), '要带参数名用于回传');
});

// ────────── CSS 必须真的存在 ──────────

test('.wf-param 相关 class 必须在 cursor.css 里存在', () => {
  for (const cls of ['.wf-param-list', '.wf-param-row', '.wf-param-label',
    '.wf-param-value', '.wf-param-src']) {
    assert.ok(CSS_SRC.includes(cls),
      `cursor.css 缺 ${cls} —— 参数区会退化成裸文字`);
  }
});

test('来源标记要用主题变量，不能写死颜色', () => {
  // 项目有浅色 + 深色两套主题，写死颜色会让深色模式下看不清
  const m = CSS_SRC.match(/\.wf-param-src[^}]*}/g) || [];
  assert.ok(m.length > 0, '找不到 .wf-param-src 规则');
  const rule = m.join('\n');
  assert.ok(/var\(--/.test(rule),
    '来源标记颜色应走主题变量而不是硬编码: %s', rule);
});

if (process.env.RUN_ALL !== '1') {
  // node --test 会自动收集；直接执行时也能跑
}
