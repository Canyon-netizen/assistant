import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import {Element} from './helpers/workflow-dom.mjs';

import { ensureUtilInContext } from './helpers/load-util.mjs';
const API = '/api/paper-studio/figures';
const source = readFileSync(new URL('../js/paper-figure-studio.js', import.meta.url), 'utf8');
const LATEX = String.raw`\begin{figure}[t]\includegraphics{fig_test.pdf}\end{figure}`;
const XSS = '<img src=x onerror="alert(1)">';
const SVG = '<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>';
const response = (data, status = 200) => ({status, ok: status < 400, json: async () => structuredClone(data)});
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
Element.prototype.removeAttribute = function (name) { delete this[name]; };
Element.prototype.select = function () { this.selection = [0, this.value.length]; };

const block = {severity: 'block', code: 'SMALL_N_BAR_FORBIDDEN', message: '小样本均值柱会掩盖数据。' + XSS,
  fix: '改用散点条带图。' + XSS};
const warn = {severity: 'warn', code: 'DUAL_Y_AXIS_WARN', message: '双 Y 轴风险。', fix: '拆为上下子图。'};

function advice(call) {
  const training = call.body.goal === 'trend_over_steps';
  return {
    profile: {row_count: training ? 16 : 15, column_count: training ? 3 : 2, columns: {
      Method: {value_kind: 'category'}, [XSS]: {value_kind: 'number', skewness: 1.25},
      ...(training ? {step: {value_kind: 'number'}} : {}),
    }},
    width_in: 3.25, min_group_n: 5, recommended_chart: training ? 'line_band' : 'strip_dot',
    recommendation_reason: '保留实测点。',
    recommended_columns: {x_col: training ? 'step' : 'Method', y_col: XSS,
      group_col: training ? 'Method' : null, error_col: null},
    alternatives: [{chart: 'box_strip', reason: XSS}, {chart: 'bar_horizontal', reason: '改用零基线。'}],
    pitfalls: [...(call.body.requested_chart === 'bar_horizontal' ? [block] : []), ...(call.body.dual_y ? [warn] : [])],
  };
}

function figure(call) {
  return {figure_id: 'fig_test', svg: SVG, latex_snippet: LATEX, pitfalls: call.body.dual_y ? [warn] : [],
    download_urls: Object.fromEntries(['pdf', 'svg', 'py'].map(ext => [ext, API + '/fig_test.' + ext])),
    computed_stats: {takeaway: XSS}};
}

function harness(answer = () => undefined, {clipboard = true} = {}) {
  const document = new Element('document');
  document.innerHTML = '<head></head><body><button id="trigger">工具栏入口</button></body>';
  document.head = document.querySelector('head');
  document.body = document.querySelector('body');
  document.getElementById = id => document.querySelector('#' + id);
  document.createElement = tag => new Element(tag);
  const trigger = document.getElementById('trigger');
  trigger.focus();
  const calls = [], blobs = [], revoked = [], copied = [];
  const window = {};
  vm.runInContext(source, ensureUtilInContext(vm.createContext({
    window, document, AbortController, Blob,
    navigator: clipboard ? {clipboard: {writeText: async value => { copied.push(value); }}} : {},
    URL: {
      createObjectURL: blob => {
        blobs.push(blob);
        return 'blob:figure-preview/' + blobs.length;
      },
      revokeObjectURL: url => revoked.push(url),
    },
    fetch: async (url, options) => {
      const call = {url, body: JSON.parse(options.body), signal: options.signal, options};
      calls.push(call);
      const result = await answer(call);
      if (result !== undefined) return result;
      if (url === API + '/advise') return response(advice(call));
      if (url === API + '/render') {
        if (call.body.chart === 'bar_horizontal') return response({error: '请调整图型。', pitfalls: [block]}, 422);
        return response(figure(call));
      }
      throw new Error('Unexpected request ' + url);
    },
  })));
  const api = window.PaperFigureStudio;
  const el = id => document.getElementById('pfs-' + id);
  return {api, calls, blobs, revoked, copied, document, trigger, el,
    dialog: () => document.getElementById('ra-paper-figure-studio')};
}

test('示例数据剖析、经典禁忌、切换图型、SVG 安全预览、灰度和 LaTeX 导出', async () => {
  const h = harness();
  const inserted = [];
  h.api.open({trigger: h.trigger, manuscriptId: 'ms_a', section: 'experiments',
    initialCsv: XSS, onInsertLatex: (latex, context) => inserted.push([latex, {...context}])});
  const {el} = h;
  assert.equal(h.dialog().tag, 'dialog');
  assert.equal(h.dialog()['aria-labelledby'], 'pfs-heading');
  assert.equal(h.api.isOpen(), true);
  assert.equal(h.document.activeElement, el('close'));
  assert.equal(el('data').value, XSS);
  assert.equal(el('config').hidden, true);

  await el('example-ablation').emit('click');
  assert.match(el('data').value, /^Method,Accuracy\nBaseline/);
  assert.equal(el('goal').value, 'ablation');
  el('requested').value = 'bar_horizontal';
  await el('requested').emit('change');
  el('dual').checked = true;
  await el('dual').emit('change');
  await el('advise').emit('click');
  assert.equal(h.calls[0].url, API + '/advise');
  assert.equal(h.calls[0].body.requested_chart, 'bar_horizontal');
  assert.equal(h.calls[0].options.cache, 'no-store');
  assert.equal(h.calls[0].signal.aborted, false);
  assert.equal(el('analysis').hidden, false);
  assert.match(el('profile').textContent, /15 行.*2 列.*n = 5.*偏度/);
  assert.match(el('pitfalls').querySelector('.pfs-block').textContent, /阻断.*改用散点/);
  assert.match(el('pitfalls').querySelector('.pfs-warn').textContent, /警告.*上下子图/);
  assert.equal(el('pitfalls').querySelectorAll('img').length, 0);
  assert.equal(el('x').value, 'Method');
  assert.equal(el('y').value, XSS);
  assert.equal(el('y').querySelectorAll('img').length, 0);

  const [recommended, box, bar] = el('charts').children;
  assert.equal(recommended['aria-pressed'], 'true');
  await bar.emit('click');
  await el('render').emit('click');
  assert.equal(el('output').hidden, true);
  assert.match(el('status').textContent, /调整图型/);
  assert.equal(h.blobs.length, 0);
  await box.emit('click');
  assert.equal(box['aria-pressed'], 'true');
  assert.equal(el('reason').textContent, XSS);
  await el('render').emit('click');
  assert.equal(h.calls.at(-1).body.chart, 'box_strip');
  assert.equal(h.calls.at(-1).body.y_col, XSS);
  assert.equal(el('output').hidden, false);
  assert.equal(el('preview').tag, 'img');
  assert.equal(el('preview').src, 'blob:figure-preview/1');
  assert.equal(h.blobs[0].type, 'image/svg+xml');
  assert.equal(await h.blobs[0].text(), SVG);
  assert.equal(h.dialog().querySelectorAll('script').length, 0);
  assert.equal(h.dialog().querySelectorAll('svg').length, 0);
  assert.equal(el('takeaway').textContent, XSS);
  for (const ext of ['pdf', 'svg', 'py']) assert.equal(el(ext).href, API + '/fig_test.' + ext);

  el('gray').checked = true;
  await el('gray').emit('change');
  assert.equal(h.calls.at(-1).body.grayscale_preview, true);
  assert.equal(el('preview').src, 'blob:figure-preview/2');
  assert.deepEqual(h.revoked, ['blob:figure-preview/1']);
  await el('copy').emit('click');
  assert.deepEqual(h.copied, [LATEX]);
  assert.equal(el('latex').value, LATEX);
  await el('insert').emit('click');
  assert.deepEqual(inserted, [[LATEX, {manuscriptId: 'ms_a', section: 'experiments', figureId: 'fig_test'}]]);

  h.api.close();
  assert.equal(h.api.isOpen(), false);
  assert.equal(h.dialog(), null);
  assert.deepEqual(h.revoked, ['blob:figure-preview/1', 'blob:figure-preview/2']);
  assert.equal(h.document.activeElement, h.trigger);
});

test('数据修改、二次渲染和关窗取消过期请求，尊重 IME Escape 并还原焦点', async () => {
  const first = deferred(), oldRender = deferred(), currentRender = deferred(), closing = deferred();
  let advised = 0, rendered = 0;
  const h = harness(call => {
    if (call.url.endsWith('/advise') && advised++ === 0) return first.promise;
    if (call.url.endsWith('/render')) return [oldRender, currentRender, closing][rendered++].promise;
  });
  h.api.open({initialCsv: 'x,y\n1,2'});
  const {el} = h;
  const firstClick = el('advise').emit('click');
  await el('example-training').emit('click');
  const request = h.calls[0];
  assert.equal(request.signal.aborted, true);
  assert.match(el('data').value, /step\tmethod\tvalidation_loss/);
  await el('advise').emit('click');
  assert.equal(h.calls[1].body.goal, 'trend_over_steps');
  assert.equal(el('x').value, 'step');
  assert.equal(el('insert').hidden, true);
  first.resolve(response(advice(request)));
  await firstClick;
  assert.equal(el('x').value, 'step');

  const oldClick = el('render').emit('click');
  el('gray').checked = true;
  const newClick = el('gray').emit('change');
  assert.equal(h.calls[2].signal.aborted, true);
  currentRender.resolve(response(figure(h.calls[3])));
  await newClick;
  oldRender.resolve(response({...figure(h.calls[2]), latex_snippet: 'stale'}));
  await oldClick;
  assert.equal(el('latex').value, LATEX);
  assert.equal(h.blobs.length, 1);

  const inFlight = el('render').emit('click');
  await el('data').emit('compositionstart');
  await el('data').emit('keydown', {key: 'Escape', isComposing: true});
  await h.dialog().emit('cancel');
  assert.equal(h.api.isOpen(), true);
  assert.equal(h.calls[4].signal.aborted, false);
  await el('data').emit('compositionend');
  await el('data').emit('keydown', {key: 'Escape', isComposing: true});
  assert.equal(h.api.isOpen(), true);
  await el('data').emit('keydown', {key: 'Escape', isComposing: false});
  assert.equal(h.api.isOpen(), false);
  assert.equal(h.calls[4].signal.aborted, true);
  assert.equal(h.document.activeElement, h.trigger);
  closing.resolve(response(figure(h.calls[4])));
  await inFlight;
  assert.equal(h.blobs.length, 1);
  assert.deepEqual(h.revoked, ['blob:figure-preview/1']);
});

test('拒绝非本机下载地址，剪贴板不可用时选中代码供手动复制', async () => {
  let hostile = true;
  const h = harness(call => {
    if (call.url.endsWith('/render') && hostile) {
      return response({...figure(call), download_urls: {pdf: 'javascript:alert(1)'}});
    }
  }, {clipboard: false});
  h.api.open({});
  const {el} = h;
  await el('advise').emit('click');
  assert.equal(h.document.activeElement, el('data'));
  assert.equal(h.calls.length, 0);
  await el('example-ablation').emit('click');
  await el('advise').emit('click');
  await el('render').emit('click');
  assert.match(el('status').textContent, /下载链接格式无效/);
  assert.equal(el('output').hidden, true);
  assert.equal(h.blobs.length, 0);
  hostile = false;
  await el('render').emit('click');
  await el('copy').emit('click');
  assert.deepEqual(el('latex').selection, [0, LATEX.length]);
  assert.equal(h.document.activeElement, el('latex'));
});

test('Unicode 图注显示 XeLaTeX 要求，复制保留编译指引并随预览更新', async () => {
  const commented = '% Unicode/CJK caption: compile with XeLaTeX + ctex.\n' + LATEX;
  const h = harness(call => {
    if (call.url.endsWith('/render') && call.body.title === '中文图注') {
      return response({...figure(call), latex_snippet: commented, computed_stats: {requires_xelatex: true}});
    }
  });
  h.api.open({initialCsv: 'Method,Score\nA,1'});
  const {el} = h;
  await el('advise').emit('click');
  el('title').value = '中文图注';
  await el('title').emit('input');
  await el('render').emit('click');
  assert.equal(el('latex-help').hidden, false);
  assert.match(el('latex-help').textContent, /XeLaTeX \+ ctex/);
  await el('copy').emit('click');
  assert.deepEqual(h.copied, [commented]);

  el('title').value = 'English caption';
  await el('title').emit('input');
  assert.equal(el('latex-help').hidden, true);
  await el('render').emit('click');
  assert.equal(el('latex-help').hidden, true);
  assert.equal(el('latex').value, LATEX);
});
