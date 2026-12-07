#!/usr/bin/env node
// app/frontend/tests/throughput_ui.test.mjs
//
// 被测对象：app/frontend/js/model-manager.js 里的
//          `mmCheckThroughput()` / `_mmRenderThroughput()` **真函数**
//          （按花括号配平切出来用 new Function 跑，跑在可观察的假 DOM 上）
//
// ## 为什么这块要有判据
//
// 「为什么这台机器跑得慢」此前在界面上是**不可见**的，而且已经有一个
// 端点在报数：`/api/llm/benchmark` 的 `tokens_per_s`。
// 那个数把**模型加载时间**算进了分母 —— 冷启动下能差一个数量级，
// 而字段名叫 tok/s。⇒ 上一轮已改走 ollama 原生的
// `eval_count/eval_duration`（官方公式），load/prefill/decode 三段天然分开。
//
// ## 本判据钉住的三条
//
//  ① **「读不到」不许被渲染成有值。** 后端 `unknown` 里的四项
//     （KV cache 量化 / Flash Attention / 默认上下文 / 并行槽位）
//     全在 serve 启动时由环境变量定，API 一个都不返回。
//     若前端把它们填成默认值（`OLLAMA_KV_CACHE_TYPE` 默认 f16），
//     界面上就会出现「KV cache=f16 已生效」—— 假绿灯，且用户会照着
//     去调一个根本没开的开关。
//  ② **有值 ≠ 可信。** `insufficient_sample` 下 decode_tps 是个真数，
//     但样本太少 ⇒ 必须标为不可信，不能当成「慢」来给处方。
//  ③ 失败状态之间**不能共用文案**：连不上（去起服务）与
//     嵌入模型（换个生成模型）的处方完全相反。
//
// 运行：node app/frontend/tests/throughput_ui.test.mjs
// 退出码：0 = 全过；1 = 有用例失败；2 = 加载不了被测文件

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import { getUtilExports } from './helpers/load-util.mjs';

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

/** 按花括号配平切出一个函数（连同它引用的辅助函数）。 */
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
  assert.ok(body.length > 80, `切到的 ${sig} 只有 ${body.length} 字符，多半切错了`);
  return body;
}

function makeEl() {
  return { value: '', textContent: '', innerHTML: '', className: '',
           style: {}, disabled: false, addEventListener() {} };
}

/** 起一个真实的 mmCheckThroughput，让 fetch 返回给定载荷。 */
function boot(payload, { fail = null, model = 'qwen3:4b' } = {}) {
  const ids = ['mm-throughput-check', 'mm-throughput-result',
               'mm-throughput-model', 'mm-throughput-box'];
  const els = {};
  ids.forEach(id => { els[id] = makeEl(); });
  els['mm-throughput-model'].value = model;
  const doc = { getElementById: (id) => els[id] || null };

  const calls = [];
  const fetchStub = (url) => {
    calls.push(url);
    if (fail) return Promise.reject(new Error(fail));
    const body = (typeof payload === 'function') ? payload(url) : payload;
    return Promise.resolve({ ok: true, status: 200,
                             json: () => Promise.resolve(body) });
  };

  const { escapeHtml } = getUtilExports();
  const factory = new Function(
    'document', 'fetch', 'encodeURIComponent', 'escapeHtml',
    `${cut('function _mmFmtNum(')}
     ${cut('function _pct(')}
     ${cut('function _mmRenderThroughput(')}
     ${cut('async function mmCheckThroughput()')}
     return { run: mmCheckThroughput, render: _mmRenderThroughput };`,
  );
  const api = factory(doc, fetchStub, encodeURIComponent, escapeHtml);
  return { els, calls, run: api.run, render: api.render };
}

/** 真实后端形状的响应（字段名逐字对应 app/backend/installer.py 的 measured）。 */
const OK_RESP = {
  status: 'ok', state: 'ok', model: 'qwen3:4b',
  measured: {
    decode_tps: 12.5, prefill_tps: 210.3, eval_count: 128,
    prompt_eval_count: 24, decode_duration_s: 10.24, prefill_duration_s: 0.114,
    load_duration_s: 3.1, total_duration_s: 13.5,
    time_split_pct: { load: 23.0, prefill: 0.8, decode: 75.9, overhead: 0.3 },
    quantization_level: 'Q4_K_M', parameter_size: '4.0B',
    model_file_size_gb: 2.5, declared_context_length: 40960,
    warm: true,
    advice: [{ title: '测试建议', why: '理由', how: '做法' }],
  },
  unknown: [
    { key: 'kv_cache_type', label: 'KV cache 量化', env: 'OLLAMA_KV_CACHE_TYPE',
      default: 'f16', why: 'serve 启动时的环境变量，API 不返回' },
    { key: 'flash_attention', label: 'Flash Attention',
      env: 'OLLAMA_FLASH_ATTENTION', default: 'auto', why: '同上' },
  ],
  error: null,
};

const box = b => b.els['mm-throughput-box'].innerHTML;
const line = b => b.els['mm-throughput-result'];

// ══════════════════════════════════════════════════════════
// 1. 「读不到」不许被渲染成有值（本判据最要紧的一组）
// ══════════════════════════════════════════════════════════

test('unknown 项只给环境变量名，绝不把默认值当实测值显示', async () => {
  const b = boot(OK_RESP);
  await b.run();
  const h = box(b);
  assert.ok(h.includes('OLLAMA_KV_CACHE_TYPE'), '应显示环境变量名');
  // ⚠ 后端给了 default 字段（给人参考），前端**不许**把它渲染成「当前是 X」
  assert.ok(!/f16/.test(h), '页面出现 f16 ⇒ 把「读不到」渲染成了具体值（假绿灯）');
  assert.ok(!/已生效|当前是 f16|KV cache *[:：] *f16/.test(h),
    '出现了「已生效」式断言');
});

test('unknown 块说清「读不到 ≠ 没有」', async () => {
  const b = boot(OK_RESP);
  await b.run();
  const h = box(b);
  assert.match(h, /读不到/, '应显式说明这一块读不到');
  assert.match(h, /不是「没有」/, '必须把「读不到」与「没有」分开');
});

test('unknown 每项都要说清为什么读不到', async () => {
  const b = boot(OK_RESP);
  await b.run();
  const h = box(b);
  assert.ok(h.includes('Flash Attention'), '第二项也在');
  assert.ok((h.match(/serve 启动时/g) || []).length >= 1, '应给出原因');
});

test('HTML 注释里也写明「读不到 ≠ 没有」', () => {
  assert.match(HTML, /读不到/, 'model-manager.html 应说明这一层语义');
});

test('实测里明明有的值不能被塞进 unknown 块', async () => {
  const b = boot(OK_RESP);
  await b.run();
  const h = box(b);
  // 量化格式是**读得到**的（/api/show），所以它必须出现在实测区
  assert.ok(h.includes('Q4_K_M'), '读得到的量化格式应显示');
});

// ══════════════════════════════════════════════════════════
// 2. 有值 ≠ 可信
// ══════════════════════════════════════════════════════════

test('insufficient_sample 标为样本太少，不把数当结论报', async () => {
  const b = boot({
    ...OK_RESP, state: 'insufficient_sample',
    measured: { ...OK_RESP.measured, eval_count: 3, decode_tps: 1.5, advice: [] },
  });
  await b.run();
  assert.match(line(b).textContent, /样本太少/, '应说明样本太少');
  assert.equal(line(b).className, 'warn', '应为 warn 而非 ok');
  assert.doesNotMatch(line(b).textContent, /tok\/s/,
    '不可信时不该把那个数当结论报出来');
});

test('ok 态才报 tok/s 结论', async () => {
  const b = boot(OK_RESP);
  await b.run();
  assert.match(line(b).textContent, /tok\/s/);
  assert.equal(line(b).className, 'ok');
});

// ══════════════════════════════════════════════════════════
// 3. 失败状态不能共用文案（处方完全相反）
// ══════════════════════════════════════════════════════════

test('not_chat_model 透传后端原话与处方', async () => {
  const b = boot({
    status: 'ok', state: 'not_chat_model', model: 'bge-m3',
    measured: { decode_tps: null }, unknown: OK_RESP.unknown,
    error: '"bge-m3" does not support chat',
    fix: 'bge-m3 是嵌入模型，量不了 decode 吞吐。',
  });
  await b.run();
  assert.match(line(b).textContent, /嵌入模型/);
  assert.match(line(b).textContent, /does not support chat/, '应显示后端原话');
  assert.equal(line(b).className, 'bad');
});

test('unavailable 与 not_chat_model 文案不同', async () => {
  const a = boot({ status: 'ok', state: 'unavailable', measured: {},
                   unknown: [], error: '连不上 127.0.0.1:1', fix: '先起服务' });
  await a.run();
  const b = boot({ status: 'ok', state: 'not_chat_model', measured: {},
                   unknown: [], error: 'does not support chat', fix: '是嵌入模型' });
  await b.run();
  assert.notEqual(line(a).textContent, line(b).textContent,
    '两种处方完全相反，文案必须不同');
});

// ══════════════════════════════════════════════════════════
// 4. 三段时间必须分开显示
// ══════════════════════════════════════════════════════════

test('时间去向三段分开显示', async () => {
  const b = boot(OK_RESP);
  await b.run();
  const h = box(b);
  assert.ok(/生成/.test(h) && /读入/.test(h) && /加载/.test(h));
  assert.ok(/75\.9%/.test(h), '应显示 decode 实际占比');
});

test('prefill 与 decode 速度分行，不合并成一个 tok/s', async () => {
  const b = boot(OK_RESP);
  await b.run();
  const h = box(b);
  assert.ok(/12\.50 tok\/s/.test(h), 'decode 速度');
  assert.ok(/210\.30 tok\/s/.test(h), 'prefill 速度');
});

test('缺值渲染成「—」而不是 0', async () => {
  const b = boot({
    ...OK_RESP,
    measured: { ...OK_RESP.measured, prefill_tps: null,
                quantization_level: null, parameter_size: null, advice: [] },
  });
  await b.run();
  const h = box(b);
  assert.doesNotMatch(h, /0\.00 tok\/s/, '缺失值不能渲染成 0.00');
  assert.match(h, /读不到/, '缺失项应说读不到');
});

// ⚠⚠ 这一组是 M3 变异逼出来的：**「没测到」的那一行必须仍在**。
//   原来 prefill 缺失时写的是 `if (prefill_tps != null) rows.push(...)`
//   ⇒ 整行消失 ⇒ 「没测到」与「压根没这一项」在界面上**长得一样**。
//   缺的那项必须「在，但明说缺」。
test('prefill 没测到时那一行仍然出现，只是写着「没测到」', async () => {
  const b = boot({
    ...OK_RESP,
    measured: { ...OK_RESP.measured, prefill_tps: null, advice: [] },
  });
  await b.run();
  const h = box(b);
  assert.match(h, /读入速度（prefill）/, '这一行整个消失了 ⇒ 与「没这一项」分不开');
  assert.match(h, /—（这次没测到）/, '应明说没测到');
});

test('缺值的那几行一个都不能少', async () => {
  const b = boot({
    ...OK_RESP,
    measured: { decode_tps: null, prefill_tps: null, eval_count: null,
                model_file_size_gb: null, declared_context_length: null,
                quantization_level: null, parameter_size: null,
                time_split_pct: { load: null, prefill: null, decode: null, overhead: null },
                advice: [] },
    unknown: [],
  });
  await b.run();
  const h = box(b);
  for (const label of ['生成速度（decode）', '读入速度（prefill）', '量化格式',
                       '参数量', '权重占用', '模型声明上下文', '本次样本',
                       '时间去向']) {
    assert.ok(h.includes(label), `${label} 这一行消失了`);
  }
  // ⚠ 全部缺值时**不能**出现任何 0
  assert.doesNotMatch(h, />0(\.\d+)?\s*(GB|token|tok\/s|%)/,
    '缺失值被渲染成了 0');
});

// ⚠ 这一组是**真打** /api/llm/throughput?model=bge-m3 之后补的：
//   实测响应里 warm=false + warm_error='HTTPError: HTTP Error 400: Bad Request'，
//   而 warm_error 当时**没有任何地方渲染** —— 后端辛辛苦苦给的诊断线索
//   被静默丢掉，用户只看到一句「量不了生成吞吐」，会以为是随机故障。
test('预热失败要显示出来（它是「不支持 chat」的先兆）', async () => {
  const b = boot({
    ...OK_RESP, state: 'not_chat_model',
    measured: { ...OK_RESP.measured, decode_tps: null, prefill_tps: null,
                warm: false, warm_error: 'HTTPError: HTTP Error 400: Bad Request',
                advice: [] },
  });
  await b.run();
  const h = box(b);
  assert.match(h, /预热/, '预热失败这一行消失了');
  assert.match(h, /失败/, '应说明预热失败');
  assert.match(h, /400/, '应带上后端的原话');
});

test('模型信息读不到时也要显示', async () => {
  const b = boot({
    ...OK_RESP,
    measured: { ...OK_RESP.measured,
                show_error: 'HTTPError: HTTP 500', advice: [] },
  });
  await b.run();
  assert.match(box(b), /模型信息/);
  assert.match(box(b), /读不到/);
});

test('预热成功时不多余显示预热行', async () => {
  const b = boot(OK_RESP);
  await b.run();
  assert.doesNotMatch(box(b), /预热/, '预热成功时不该出现该行');
});

test('时间为向缺值时仍显示该行并说清没拿到', async () => {
  const b = boot({
    ...OK_RESP,
    measured: { ...OK_RESP.measured,
                time_split_pct: { load: null, prefill: null, decode: null, overhead: null },
                advice: [] },
  });
  await b.run();
  const h = box(b);
  assert.match(h, /时间去向/);
  assert.match(h, /没拿到分段耗时/);
});

// ══════════════════════════════════════════════════════════
// 5. 请求参数与健壮性
// ══════════════════════════════════════════════════════════

test('模型名从输入框取并做 URL 编码', async () => {
  const b = boot(OK_RESP, { model: 'qwen3:8b' });
  await b.run();
  assert.equal(b.calls.length, 1);
  assert.ok(b.calls[0].includes('model=qwen3%3A8b'), '冒号应编码，实际：' + b.calls[0]);
});

test('没填模型名时不发请求', async () => {
  const b = boot(OK_RESP, { model: '   ' });
  await b.run();
  assert.equal(b.calls.length, 0, '空模型名不该发请求');
  assert.match(line(b).textContent, /先填/);
});

test('打的是新端点 /api/llm/throughput', () => {
  assert.match(SRC, /\/api\/llm\/throughput/, '没打新的吞吐体检端点');
});

test('后端返回 null 时不崩', async () => {
  const b = boot(null);
  await b.run();
  assert.match(line(b).textContent, /没返回内容/);
});

test('fetch 抛错时按钮恢复可用', async () => {
  const b = boot(OK_RESP, { fail: 'boom' });
  await b.run();
  assert.match(line(b).textContent, /boom/);
  assert.equal(b.els['mm-throughput-check'].disabled, false, '按钮应复位');
});

test('内容先转义再进 innerHTML', async () => {
  const b = boot({
    ...OK_RESP,
    measured: { ...OK_RESP.measured,
                quantization_level: '<img src=x onerror=alert(1)>', advice: [] },
  });
  await b.run();
  const h = box(b);
  assert.doesNotMatch(h, /<img src=x/, '未转义的标签进了 innerHTML');
  assert.match(h, /&lt;img/, '应转义为实体');
});

test('新一次测量会清掉上一次的结果', async () => {
  let n = 0;
  const b = boot(() => (++n === 1 ? OK_RESP : {
    ...OK_RESP, state: 'other', measured: { decode_tps: null },
    unknown: [], error: '炸了',
  }));
  await b.run();
  assert.match(box(b), /实测/);
  await b.run();
  assert.doesNotMatch(box(b), /Q4_K_M/, '上一次的残留没清掉，会误导');
});

// ══════════════════════════════════════════════════════════
// 6. HTML 接线
// ══════════════════════════════════════════════════════════

test('面板里有按钮、模型输入框与结果位，且接对了函数', () => {
  assert.match(HTML, /id="mm-throughput-check"/, '缺按钮');
  assert.match(HTML, /onclick="mmCheckThroughput\(\)"/, '按钮没接函数');
  assert.match(HTML, /id="mm-throughput-model"/, '缺模型名输入框');
  assert.match(HTML, /id="mm-throughput-box"/, '缺结果区');
});

test('体检刻意不进每次都跑的健康面板', () => {
  // ⚠ 真要生成几十个 token，冷启动还要加载几 GB 权重。
  //   塞进自动刷新路径 ⇒ 每次开面板都付这个代价。
  assert.doesNotMatch(SRC, /throughput_check\b/, '不该混进自动刷新路径');
});
