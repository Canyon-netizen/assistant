// 执行真实个人记忆页面脚本：增改删、开关失败、XSS 与消息状态。
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const source = fs.readFileSync(process.env.PERSONAL_MEMORY_CLIENT_SOURCE || new URL('../js/personal-memory.js', import.meta.url), 'utf8');
const chat = fs.readFileSync(new URL('../js/chat.js', import.meta.url), 'utf8');
const component = fs.readFileSync(new URL('../components/personal-memory.html', import.meta.url), 'utf8');
const settings = fs.readFileSync(new URL('../components/settings.html', import.meta.url), 'utf8');
const assembler = fs.readFileSync(new URL('../js/assembler.js', import.meta.url), 'utf8');
const index = fs.readFileSync(process.env.PERSONAL_MEMORY_INDEX_SOURCE || new URL('../index.html', import.meta.url), 'utf8');
const response = (body, status = 200) => ({ ok: status < 400, json: async () => body });
const walk = node => [node, ...node.children.flatMap(walk)];
class Element {
  constructor(tag = 'div') { this.tag = tag; this.children = []; this.events = {}; this.dataset = {}; this.value = ''; this.textContent = ''; this.className = ''; }
  append(...nodes) { this.children.push(...nodes); }
  appendChild(node) { this.append(node); return node; }
  replaceChildren(...nodes) { this.children = nodes; }
  setAttribute(key, value) { this[key] = value; }
  addEventListener(name, fn) { this.events[name] = fn; }
  querySelectorAll(selector) { return walk(this).filter(n => selector === 'button' && n.tag === 'button'); }
  querySelector(selector) { return walk(this).find(n => selector === '.personal-memory-status' && n.className === 'personal-memory-status'); }
  focus() { this.focused = true; }
  async click() { if (!this.disabled && this.events.click) await this.events.click({ target: this }); }
}
async function settle() { for (let i = 0; i < 6; i++) await new Promise(resolve => setImmediate(resolve)); }
async function harness(handler) {
  const elements = Object.fromEntries(['card', 'enabled', 'key', 'value', 'save', 'cancel', 'refresh', 'notice', 'list'].map(id => [id, new Element()]));
  const calls = []; const document = { getElementById: id => elements[id.replace('personal-memory-', '')],
    createElement: tag => new Element(tag), addEventListener() {} };
  const context = { window: {}, document, AbortController, clearTimeout, setTimeout, fetch: async (url, options) => {
    calls.push({ url, options }); return handler(url, options);
  } };
  vm.runInNewContext(source, context); await settle();
  return { elements, calls, api: context.window.PersonalMemory };
}
function store() {
  let enabled = false, items = [];
  return (url, options) => {
    const body = options.body && JSON.parse(options.body);
    if (url.endsWith('/settings')) enabled = body.enabled;
    if (url.endsWith('/facts')) {
      items = items.filter(item => item.key !== body.key);
      if (options.method === 'PUT') items.push({ key: body.key, value: body.value });
    }
    return response({ status: 'ok', enabled, items, count: items.length });
  };
}

test('保存实际字段，再修改同名内容、删除；成功前不清空输入', async () => {
  const { elements: e, calls } = await harness(store());
  assert.equal(e.enabled.checked, false); assert.equal(e.save.disabled, false);
  e.key.value = '研究方向'; e.value.value = '<script>个人文本</script>';
  await e.save.click(); await settle();
  assert.deepEqual(JSON.parse(calls[1].options.body), { key: '研究方向', value: '<script>个人文本</script>' });
  assert.equal(e.key.value, ''); assert.equal(e.value.value, '');
  assert.equal(e.list.children[0].children[1].textContent, '<script>个人文本</script>');
  const edit = e.list.querySelectorAll('button')[0]; await edit.click();
  assert.equal(e.key.value, '研究方向'); assert.equal(e.key.disabled, true);
  e.value.value = '新的方向'; await e.save.click(); await settle();
  assert.equal(e.list.children.length, 1); assert.equal(e.list.children[0].children[1].textContent, '新的方向');
  const remove = e.list.querySelectorAll('button')[1]; await remove.click(); await settle();
  assert.equal(calls.at(-1).options.method, 'DELETE'); assert.equal(e.list.children.length, 0);
  assert.match(e.notice.textContent, /已保存 0 条/);
});

test('保存失败保留编辑输入和旧列表，开关失败恢复已确认状态', async () => {
  let failure = false;
  const storage = store();
  const { elements: e } = await harness((url, options) => failure ? response({ detail: '磁盘不可写' }, 503) : storage(url, options));
  e.key.value = '旧'; e.value.value = '已保存'; await e.save.click(); await settle();
  failure = true; e.key.value = '新'; e.value.value = '尚未保存';
  await e.save.click(); await settle();
  assert.equal(e.value.value, '尚未保存'); assert.equal(e.key.value, '新');
  assert.equal(e.list.children[0].children[0].textContent, '旧'); assert.match(e.notice.textContent, /磁盘不可写/);
  e.enabled.checked = true; await e.enabled.events.change(); await settle();
  assert.equal(e.enabled.checked, false); assert.equal(e.enabled.disabled, false);
});

test('读取失败显示故障，不把失败当空库或允许保存', async () => {
  const { elements: e, calls } = await harness(() => response({ detail: '存储不可读' }, 503));
  assert.equal(e.save.disabled, true); assert.equal(e.enabled.disabled, true);
  assert.match(e.notice.textContent, /存储不可读/); assert.doesNotMatch(e.notice.textContent, /已保存 0/);
  assert.equal(calls.length, 1); assert.equal(e.refresh.disabled, false);
});

test('未完成保存期间禁止第二次操作，响应确认后才清空', async () => {
  let resolveSave; let count = 0;
  const { elements: e } = await harness(() => ++count === 1 ? response({ status: 'ok', enabled: false, items: [], count: 0 }) : new Promise(resolve => { resolveSave = resolve; }));
  e.key.value = '方向'; e.value.value = '待确认';
  e.save.click(); await settle();
  assert.equal(e.save.disabled, true); assert.equal(e.value.value, '待确认');
  await e.save.click(); assert.equal(count, 2);
  resolveSave(response({ status: 'ok', enabled: false, items: [{ key: '方向', value: '待确认' }], count: 1 })); await settle();
  assert.equal(e.save.disabled, false); assert.equal(e.value.value, '');
});

test('本轮与历史提示去重，区分关闭、空、故障和有界纳入', async () => {
  const { api } = await harness(store()); const host = new Element();
  api.mountStatus(host, { state: 'used', used_count: 2, omitted_count: 3 });
  assert.match(host.children[0].textContent, /已带入 2 条.*3 条超出容量/);
  api.mountStatus(host, { state: 'unavailable', used_count: 0, notice: '<script>不得执行</script>' });
  assert.equal(host.children.length, 1); assert.match(host.children[0].textContent, /读取失败.*未使用/);
  assert.doesNotMatch(host.children[0].textContent, /script/);
  api.mountStatus(host, { state: 'disabled', used_count: 0 }); assert.match(host.children[0].textContent, /未启用/);
  api.mountStatus(host, { state: 'empty', used_count: 0 }); assert.match(host.children[0].textContent, /尚无记录/);
  api.mountStatus(host, { state: 'omitted', used_count: 0 }); assert.match(host.children[0].textContent, /本轮未使用/);
});

test('自动记录开关支持联动禁用、失败回滚与新 DOM 开关', async () => {
  const elements = Object.fromEntries(
    ['card', 'enabled', 'auto-record', 'key', 'value', 'save', 'cancel', 'refresh', 'notice', 'list']
      .map(id => [id, new Element()]),
  );
  let fail = false;
  let state = { enabled: true, auto_record: true, items: [], count: 0 };
  const calls = [];
  const context = {
    window: {},
    document: { getElementById: id => elements[id.replace('personal-memory-', '')], createElement: tag => new Element(tag), addEventListener() {} },
    AbortController, clearTimeout, setTimeout,
    fetch: async (url, options = {}) => {
      calls.push({ url, options });
      if (fail) return response({ detail: '写入失败' }, 503);
      if (url.endsWith('/settings') && options.body) {
        const body = JSON.parse(options.body);
        if (typeof body.enabled === 'boolean') state.enabled = body.enabled;
        if (typeof body.auto_record === 'boolean') state.auto_record = body.auto_record;
      }
      return response({ status: 'ok', ...state });
    },
  };
  vm.runInNewContext(source, context);
  await settle();
  assert.equal(elements.enabled.checked, true);
  assert.equal(elements['auto-record'].checked, true);
  assert.equal(elements['auto-record'].disabled, false);

  elements['auto-record'].checked = false;
  await elements['auto-record'].events.change();
  await settle();
  assert.deepEqual(JSON.parse(calls.at(-1).options.body), { auto_record: false });
  assert.equal(elements['auto-record'].checked, false);

  fail = true;
  elements['auto-record'].checked = true;
  await elements['auto-record'].events.change();
  await settle();
  assert.equal(elements['auto-record'].checked, false);

  fail = false;
  elements.enabled.checked = false;
  await elements.enabled.events.change();
  await settle();
  assert.equal(elements['auto-record'].disabled, true);
  assert.match(component, /id="personal-memory-auto-record"/);
});

test('产品实际入口装配设置页，聊天 SSE 和历史接入同一状态渲染', () => {
  assert.match(settings, /data-tab="memory"/); assert.match(settings, /id="tab-memory"/);
  assert.match(assembler, /personal-memory\.html', target: '#tab-memory'/);
  const mountOnly = index.match(/window\.RA_MOUNT_ONLY\s*=\s*(\[[^;]+\])/);
  assert.ok(mountOnly, '实际首页必须声明组件白名单');
  const context = {}; vm.runInNewContext('list = ' + mountOnly[1], context);
  assert.ok(context.list.includes('personal-memory'), '只注册装配项而未在实际首页启用，会造成空白设置页');
  assert.match(component, /src="\/static\/js\/personal-memory\.js"/);
  assert.match(component, /云端模型也会收到这些背景/);
  assert.match(chat, /PersonalMemory\.mountStatus\(node, m\.personal_memory\)/);
  assert.match(chat, /msg\.type === 'personal_memory'[\s\S]*?PersonalMemory\.mountStatus\(currentAiMsg, msg\)/);
});

test('真实装配器消费实际首页白名单时，确实尝试加载个人记忆组件', async () => {
  const context = { window: {}, console: { log() {}, warn() {} }, AbortController, setTimeout, clearTimeout,
    document: { readyState: 'loading', addEventListener() {}, querySelectorAll: () => [], querySelector: () => ({}) } };
  const requested = []; context.fetch = async url => { requested.push(url); return { ok: false, status: 404 }; };
  const mountScript = index.match(/window\.RA_MOUNT_ONLY\s*=\s*\[[^;]+\];/)[0];
  vm.runInNewContext(mountScript, context); vm.runInNewContext(assembler, context);
  await context.window.RAAssembler.mountAll();
  assert.ok(requested.includes('/static/components/personal-memory.html'), '必须实际穿过白名单过滤和串行加载循环');
});
