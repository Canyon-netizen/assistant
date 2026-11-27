#!/usr/bin/env node
// app/frontend/tests/embed_backend_probe.test.mjs
//
// 被测对象：app/frontend/js/model-manager.js 里的 `mmCheckEmbedBackend()`
//          **真函数**（按花括号配平切出来用 new Function 跑）
//
// ## 为什么这块要有判据
//
// 「语义检索为什么搜不到」这件事此前**在界面上完全不可见**：
// 库里 0 个向量 → 检索静默退化成纯 FTS → 用户看到的是「库里在、能搜、
// 有结果」，一个字的解释都没有。而真机上真实的原因有**四种**，
// 且它们的处方**互相矛盾**：
//
//   ok            → 可用（但必须补一句「向量还是空的」，否则被读成已修好）
//   unavailable   → 去起服务
//   unknown_model → 去 pull 模型
//   load_failed   → ⚠ **不是模型太大**
//
// 最后那一条最难：真机实测那句 "out of memory / 4096 bytes" 是
// **GPU 拿不到时的伪装**（`MTLCreateSystemDefaultDevice()` 返回 NULL，
// 连 4096 字节都分不出来）。前端一旦把它概括成「模型太大」，
// 用户就会去换更小的模型、调 num_ctx —— 全部无效，真因一次也没被说中。
//
// ⇒ 本判据钉住：失败时**原样透传**后端的 `error` 与 `fix`，不自己翻译。
//
// 运行：node app/frontend/tests/embed_backend_probe.test.mjs
// 退出码：0 = 全过；1 = 有用例失败；2 = 加载不了被测文件

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const HERE = dirname(fileURLToPath(import.meta.url));
const MM_JS = join(HERE, '..', 'js', 'model-manager.js');
const MM_HTML = join(HERE, '..', 'components', 'model-manager.html');

let SRC, HTML;
try {
  SRC = readFileSync(MM_JS, 'utf8');
  HTML = readFileSync(MM_HTML, 'utf8');
} catch (e) {
  console.error('加载被测文件失败：', e.message);
  process.exit(2);
}

function cut(sig) {
  const start = SRC.indexOf(sig);
  assert.ok(start >= 0, `model-manager.js 里找不到 ${sig}`);
  let i = SRC.indexOf('{', start), depth = 0, end = -1;
  for (; i < SRC.length; i++) {
    if (SRC[i] === '{') depth++;
    else if (SRC[i] === '}') { depth--; if (depth === 0) { end = i + 1; break; } }
  }
  assert.ok(end > start, `${sig} 的花括号没配平 —— 切取失败`);
  const body = SRC.slice(start, end);
  assert.ok(body.length > 120, `切到的 ${sig} 只有 ${body.length} 字符，多半切错了`);
  return body;
}

function makeEl() {
  return { textContent: '', className: '', style: {}, disabled: false,
           addEventListener() {} };
}

/** 起一个 mmCheckEmbedBackend，让 fetch 返回给定的载荷。 */
function boot(payload, { fail = null } = {}) {
  const els = {};
  for (const id of ['mm-embed-check', 'mm-embed-result']) els[id] = makeEl();
  const doc = { getElementById: (id) => els[id] || null };

  const fetchStub = () => {
    if (fail) return Promise.reject(new Error(fail));
    return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(payload) });
  };

  const factory = new Function(
    'document', 'fetch',
    `${cut('async function mmCheckEmbedBackend()')}
     return mmCheckEmbedBackend;`,
  );
  const fn = factory(doc, fetchStub);
  return { els, run: fn };
}

// ⚠ 这两条原话**逐字来自真机实测**，不是从文档抄的。
const REAL_GPU_ERR =
  '{"error":"llama-server process has terminated: exit status 1: '
  + 'ggml_backend_metal_buffer_type_alloc_buffer: failed to allocate Metal '
  + 'buffer of 4096 bytes (out of memory) error loading model"}';

// ══════════════════════════════════════════════════════════
// 1. ok：必须说清「后端可用」，也必须说清「向量还是空的」
// ══════════════════════════════════════════════════════════

test('ok 说清后端与维度', async () => {
  const b = boot({ state: 'ok', backend: 'ollama', dim: 1024 });
  await b.run();
  assert.match(b.els['mm-embed-result'].textContent, /可用/);
  assert.match(b.els['mm-embed-result'].textContent, /1024/);
  assert.equal(b.els['mm-embed-result'].className, 'ok');
});

test('ok 时仍要说「向量是空的」——否则被读成已修好', async () => {
  // ⚠ 这一条是「跑通了」与「能用」的区别。探针 ok 只说明后端活着，
  //   库里 46881 个块的向量仍然是 0 —— 少说这一句，用户会以为语义检索好了。
  const b = boot({
    state: 'ok', backend: 'ollama', dim: 1024,
    note: '这条只是证明后端可用；库里的向量仍然是空的，要回填',
  });
  await b.run();
  assert.match(b.els['mm-embed-result'].textContent, /回填|向量.*空/,
    '探针 ok 之后必须说清向量还是空的：' + b.els['mm-embed-result'].textContent);
});

// ══════════════════════════════════════════════════════════
// 2. GPU 失败：最贵的一次误导
// ══════════════════════════════════════════════════════════

test('GPU 失败原样透传「不是模型太大」，且不概括成模型太大', async () => {
  const b = boot({
    state: 'load_failed', backend: 'ollama', gpu_failure: true,
    error: REAL_GPU_ERR,
    fix: '这是 **GPU 分配失败，不是模型太大**。换小模型/调上下文都没用。',
  });
  await b.run();
  const t = b.els['mm-embed-result'].textContent;
  assert.match(t, /GPU/, '没点破是 GPU 问题：' + t);
  // ⚠ 第一版写的是 `doesNotMatch(t, /模型太大(?!.*不是)/)` ——
  //   而处方原文就是「不是模型太大」，负向前瞻拦不住它自己
  //   ⇒ 判据当场判红，是**判据的错**，不是代码的错。
  //   改成精确断言：「模型太大」每次出现，前面紧邻的必须是「不是」。
  for (const m of t.matchAll(/模型太大/g)) {
    const before = t.slice(Math.max(0, m.index - 3), m.index);
    assert.match(before, /不是$/,
      `「模型太大」在这里是在**下结论**，而不是在否掉它：…${before}模型太大`);
  }
  assert.match(t, /Metal/, '后端原话没被透传：' + t);
});

test('gpu_failure 时用醒目色（bad），别混进普通 warn', async () => {
  const b = boot({ state: 'load_failed', gpu_failure: true, error: REAL_GPU_ERR, fix: 'x' });
  await b.run();
  assert.equal(b.els['mm-embed-result'].className, 'bad',
    'GPU 崩溃与「没起服务」在界面上必须长得不一样');
});

test('普通失败用 warn，与 GPU 失败分开', async () => {
  const b = boot({ state: 'unavailable', error: 'Connection refused',
                   fix: '先起服务' });
  await b.run();
  assert.equal(b.els['mm-embed-result'].className, 'warn');
});

// ══════════════════════════════════════════════════════════
// 3. 其余状态：四态互不相同，且处方来自后端
// ══════════════════════════════════════════════════════════

test('四种状态说出四句不同的话', async () => {
  const states = [
    { state: 'ok', backend: 'ollama', dim: 1024 },
    { state: 'unavailable', error: '连不上', fix: '先起服务' },
    { state: 'unknown_model', error: '模型不在 ollama 里', fix: 'ollama pull bge-m3' },
    { state: 'load_failed', backend: 'ollama', gpu_failure: true,
      error: REAL_GPU_ERR, fix: '不是模型太大' },
  ];
  const texts = [];
  for (const s of states) {
    const b = boot(s);
    await b.run();
    texts.push(b.els['mm-embed-result'].textContent);
  }
  assert.equal(new Set(texts).size, 4,
    `四种状态说成了 ${new Set(texts).size} 句：\n` + texts.join('\n---\n'));
});

test('处方原样来自后端（前端不自己编）', async () => {
  const b = boot({ state: 'unknown_model', error: '模型不在',
                   fix: 'ollama pull bge-m3' });
  await b.run();
  assert.match(b.els['mm-embed-result'].textContent, /ollama pull bge-m3/);
});

// ══════════════════════════════════════════════════════════
// 4. 请求本身失败：不许渲染成「后端坏了」
// ══════════════════════════════════════════════════════════

test('探针请求失败要说「请求失败」，不许说成后端不可用', async () => {
  const b = boot(null, { fail: '连接被拒' });
  await b.run();
  const t = b.els['mm-embed-result'].textContent;
  assert.match(t, /请求失败/,
    '探针请求挂掉与后端不可用是两件事，不许混：' + t);
  assert.equal(b.els['mm-embed-result'].className, 'bad');
});

test('跑完之后按钮恢复可点', async () => {
  const b = boot({ state: 'ok', dim: 1024 });
  await b.run();
  assert.equal(b.els['mm-embed-check'].disabled, false,
    '跑完不复位 ⇒ 用户只能点一次');
});

// ══════════════════════════════════════════════════════════
// 5. HTML：按钮确实存在且接对了函数
// ══════════════════════════════════════════════════════════

test('组件 HTML 里有「测试嵌入后端」按钮且接对了函数', () => {
  assert.match(HTML, /id="mm-embed-check"/, 'model-manager.html 里没有这个按钮');
  assert.match(HTML, /onclick="mmCheckEmbedBackend\(\)"/, '按钮没接上函数');
  assert.match(HTML, /id="mm-embed-result"/, '没有结果展示位');
});

test('探针刻意不在每次都跑的健康面板里', () => {
  // ⚠ 真 embed 一条要加载 1.1GB 模型（十几秒）。
  //   塞进 run_all() ⇒ 每次打开健康面板都付这个代价。
  assert.doesNotMatch(SRC, /embed_backend_check/, '探针不该混进自动刷新路径');
  assert.match(SRC, /fetch\('\/api\/llm\/embed\/health'\)/, '没打新的探针端点');
});