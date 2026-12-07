// 真执行客户端 run，验证输入类型、无效输入不提交，及动态控件输出。
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
import { ensureUtilInContext } from './helpers/load-util.mjs';
const source = fs.readFileSync(new URL('../js/workflow-client.js', import.meta.url), 'utf8');

function harness(inputs = [], status = 200, detail = null) {
  const elements = {};
  const element = () => ({ style: {}, classList: { add() {}, remove() {}, toggle() {} },
    children: [], innerHTML: '', textContent: '', appendChild(node) { this.children.push(node); },
    querySelector() { return null; }, querySelectorAll() { return []; }, remove() {} });
  for (const id of ['wf-runner-probe', 'wf-log-probe']) elements[id] = element();
  const bar = element(), text = element(), card = element();
  card.querySelector = selector => selector === '.wf-progress-fill' ? bar
    : selector === '.wf-progress-text' ? text : null;
  card.querySelectorAll = selector => selector === '.wf-param-input' ? inputs : [];
  const calls = [];
  const context = ensureUtilInContext(vm.createContext({ window: {}, console, Date, Math,
    CSS: { escape: x => x }, setTimeout() {}, clearTimeout() {}, setInterval() {}, clearInterval() {},
    document: { addEventListener() {}, getElementById: id => elements[id],
      querySelector: () => card, querySelectorAll: () => [], createElement: element },
    fetch: async (url, options) => { calls.push({url, body: JSON.parse(options.body)});
      return {ok: status < 400, status, json: async () => detail || {status:'ok',
        result:{status:'ok', steps:[], elapsed_ms:1}}}; }
  }));
  vm.runInContext(source, context);
  return {api:context.window.WorkflowClient, calls, text, log:elements['wf-log-probe']};
}
const input = (name, type, value) => ({dataset:{pname:name, ptype:type}, value});

test('真实请求保留前导零和版本后缀，数字文本字段不按内容猜类型', async () => {
  for (const id of ['0704.0001', '0704.0001v2', '000123', 'hep-th/9901001']) {
    const h = harness([input('arxiv_id','string',id), input('max_chars','integer','8000')]);
    await h.api.run('probe');
    assert.equal(h.calls[0].body.params.arxiv_id, id);
    assert.equal(h.calls[0].body.params.max_chars, 8000);
  }
});
test('真实请求把开关、路径列表和对象送成原生 JSON 值', async () => {
  const h = harness([input('dry_run','boolean','false'), input('pdf_paths','array','["a,b.pdf","中文.pdf"]'),
    input('config','object','{"seed":0}'), input('weight','number','1e-2')]);
  await h.api.run('probe');
  assert.deepEqual(h.calls[0].body.params, {dry_run:false, pdf_paths:['a,b.pdf','中文.pdf'], config:{seed:0}, weight:0.01});
});
for (const [type, value] of [['integer',''], ['integer','1.5'], ['integer','9007199254740993'],
  ['number','Infinity'], ['boolean','maybe'], ['array','a.pdf,b.pdf'], ['array','{}'], ['object','[]']]) {
  test(`无效 ${type} 输入 ${JSON.stringify(value)} 不提交且报出字段`, async () => {
    const h = harness([input('bad_field',type,value)]);
    await h.api.run('probe');
    assert.equal(h.calls.length, 0);
    assert.match(h.text.textContent, /bad_field/);
    assert.match(h.text.textContent, /参数/);
  });
}
test('后端逐字段校验错误保留具体原因，不能显示 object Object', async () => {
  const h = harness([], 422, {detail:{message:'工作流参数无效', errors:{limit:'需要整数'}}});
  await h.api.run('probe');
  assert.match(h.text.textContent, /limit.*需要整数/);
  assert.doesNotMatch(h.text.textContent, /object Object/);
});
test('生产控件为布尔选择、整数输入和可编辑路径数组，默认值不变形', () => {
  const h = harness();
  assert.match(h.api.parameterControlHtml({name:'dry_run',type:'boolean',default:true}), /<select/);
  assert.match(h.api.parameterControlHtml({name:'limit',type:'integer',default:8}), /step="1"/);
  assert.match(h.api.parameterControlHtml({name:'paths',type:'array',default:['a,b.pdf']}), /<textarea/);
  assert.match(h.api.parameterControlHtml({name:'id',type:'string',default:'0704.0001'}), /value="0704.0001"/);
  assert.match(h.api.parameterControlHtml({name:'flag',type:'boolean'}), /value="" selected/);
  const html = h.api.parameterControlHtml({name:'path',type:'array',default:['</textarea><script>']});
  assert.doesNotMatch(html, /<script>/);
  assert.match(html, /&lt;/);
});
