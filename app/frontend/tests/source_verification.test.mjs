// 加载整个实际模块；模拟原生 DOM 和 HTTP，不复刻核查逻辑。
import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import { readFileSync } from 'node:fs';
const source = readFileSync(new URL('../js/source-verification.js', import.meta.url), 'utf8');

class Element {
  constructor(tag) { this.tagName = tag; this.children = []; this.listeners = {}; this.style = {}; this.textContent = ''; }
  appendChild(child) { this.children.push(child); child.parent = this; return child; }
  replaceChildren() { this.children = []; }
  setAttribute(key, value) { this[key] = value; }
  addEventListener(name, callback) { this.listeners[name] = callback; }
  querySelector(selector) { return this.children.find(c => '.' + c.className === selector) || null; }
  remove() { this.parent.children = this.parent.children.filter(c => c !== this); }
  click() { return this.listeners.click?.(); }
}
function setup(handler = async () => ({ status: 'ok', report: null })) {
  const calls = [], downloads = [];
  const document = { createElement: tag => new Element(tag), body: new Element('body') };
  const originalCreate = document.createElement;
  document.createElement = tag => {
    const element = originalCreate(tag);
    if (tag === 'a') element.click = () => downloads.push(element.download);
    return element;
  };
  const context = vm.createContext({ window: {}, document, URL: class extends URL { static createObjectURL() { return 'blob:test'; } static revokeObjectURL() {} },
    fetch: async (url, options) => {
      const body = JSON.parse(options.body); calls.push({ url, body });
      const data = await handler(url, body);
      return { ok: !data.errorHTTP, json: async () => data, blob: async () => ({ text: 'report' }) };
    } });
  vm.runInContext(source, context);
  const message = { role: 'assistant', content: '结论 [7]。', ts: 'now', message_id: 'original', sources: [{ n: 7, snippet: 'Actual quote text.' }] };
  const host = new Element('div');
  const panel = context.window.SourceVerification.mount(host, { sessionId: 'original-session', index: 3, message });
  return { calls, downloads, message, panel, host, context };
}
function report(extra = {}) {
  return { report_id: 'r1', created_at: 'now', scope: '元数据一致不认证研究结论', matched: 1, needs_review: 1, unknown: 1,
    coverage: { included: 3, omitted_numbers: 2, omitted_characters: 8, invalid_markers: 1, uncited_sources: 5, max_sources: 16 },
    entries: [{ n: 7, status: 'matched', reason: '仅记录比较', saved_source: { title_en: '<b>Study</b>', paper_id: 'p7' },
      checks: [{ kind: 'doi', identifier: '10.1234/example', status: 'matched', reason: '<img onerror=bad()>',
        record: { provider: 'Crossref', title: '<script>bad()</script>', record_url: 'https://api.crossref.org/works/10.1234%2Fexample' },
        authors_comparison: { status: 'not_checked', reported: ['Alice'] }, year_comparison: { status: 'same', expected: 2024, reported: 2024 } }] }], ...extra };
}
const flush = () => new Promise(resolve => setImmediate(resolve));
function allText(node) { return node.textContent + node.children.map(allText).join('\n'); }
function nodes(node, tag) { return (node.tagName === tag ? [node] : []).concat(...node.children.map(c => nodes(c, tag))); }

test('挂载不联网，展开只读取已保存报告，按钮说明隐私边界', async () => {
  const s = setup(); assert.equal(s.calls.length, 0);
  assert.match(allText(s.panel), /仅发送公开标识或网址/); assert.match(allText(s.panel), /不调用模型/);
  s.panel.open = true; s.panel.listeners.toggle(); await flush();
  assert.match(s.calls[0].url, /source-verification\/status$/);
  assert.equal(s.calls.length, 1);
});

test('完整报告展示实际比较范围和截断，官方 HTML 只作为文本', async () => {
  const s = setup(async () => ({ status: 'ok', report: report() }));
  await s.panel.children[2].click();
  assert.match(allText(s.panel), /未处理 2 个编号、8 个尾部字符/); assert.match(allText(s.panel), /无效角标 1/);
  assert.match(allText(s.panel), /年份：一致/); assert.match(allText(s.panel), /作者：缺字段，未比较/);
  assert.match(allText(s.panel), /<script>bad/); assert.match(allText(s.panel), /不认证研究结论/);
  function noHTML(node) { assert.equal(node.innerHTML, undefined); node.children.forEach(noHTML); } noHTML(s.panel);
  const links = nodes(s.panel, 'a'); assert.equal(links.length, 1); assert.equal(links[0].rel, 'noopener noreferrer');
});

for (const url of ['javascript:alert(1)', 'https://evil.test/', 'https://user:pass@api.crossref.org/', 'http://api.crossref.org/']) {
  test('旧报告任意链接不能成为活动链接 '+url, async () => {
    const r = report(); r.entries[0].checks[0].record.record_url = url;
    const s = setup(async () => ({status:'ok',report:r})); await s.panel.children[2].click();
    assert.equal(nodes(s.panel,'a').length, 0);
  });
}

test('运行保存和下载始终绑定自身回复及报告 ID', async () => {
  const s = setup(async () => ({ status: 'ok', report: report() }));
  s.message.content = '另一个回复'; s.message.sources[0].n = 99;
  await s.panel.children[2].click(); assert.equal(s.calls[0].body.expected.content, '结论 [7]。');
  assert.equal(s.calls[0].body.expected.sources[0].n, 7);
  assert.equal(s.panel.children[3].hidden, false); await s.panel.children[3].click();
  assert.match(s.calls[1].url, /\/export$/); assert.equal(s.calls[1].body.report_id, 'r1');
  assert.deepEqual(s.downloads, ['source-verification.md']);
});

test('恢复报告不重新查官方记录，延迟旧报告不能覆盖新报告', async () => {
  let finish;
  const s = setup(url => url.endsWith('/status') ? new Promise(resolve => { finish = resolve; })
    : Promise.resolve({ status: 'ok', report: report({ reason:'新报告' }) }));
  s.panel.open = true; s.panel.listeners.toggle(); await flush();
  await s.panel.children[2].click(); finish({ status:'ok',report:report({reason:'旧报告'}) }); await flush();
  assert.match(allText(s.panel), /新报告/); assert.doesNotMatch(allText(s.panel), /旧报告/);
});

for (const status of ['storage_error','changed','busy']) {
  test('未保存报告不能下载 '+status, async () => {
    const s = setup(async () => ({ status, error:'未保存', ...(status==='storage_error' ? {report:report()} : {}) }));
    await s.panel.children[2].click(); assert.equal(s.panel.children[3].hidden, true);
    assert.match(allText(s.panel), /未保存/);
  });
}

test('开始运行禁用按钮，错误和未知不会生成一致结论', async () => {
  let finish; const s = setup(() => new Promise(resolve => { finish=resolve; }));
  const pending=s.panel.children[2].click(); assert.equal(s.panel.children[2].disabled,true);
  finish({ status:'ok', report:report({matched:0,entries:[{n:7,status:'unknown',reason:'网络不可达',checks:[]}]}) });
  await pending; assert.equal(s.panel.children[2].disabled,false);
  assert.match(allText(s.panel), /核验未知/); assert.match(allText(s.panel), /网络不可达/);
  assert.doesNotMatch(allText(s.panel), /标识与题名一致/);
});

test('真实聊天挂载路径载入新组件', () => {
  const index=readFileSync(new URL('../index.html',import.meta.url),'utf8');
  const claim=readFileSync(new URL('../js/claim-review.js',import.meta.url),'utf8');
  const chat=readFileSync(new URL('../js/chat.js',import.meta.url),'utf8');
  assert.ok(index.indexOf('js/source-verification.js') < index.indexOf('js/claim-review.js'));
  assert.match(index,/css\/source-verification.css/);
  assert.match(claim,/window.SourceVerification.mount\(host, target\)/);
  assert.match(chat,/ClaimReview.mount/);
});
