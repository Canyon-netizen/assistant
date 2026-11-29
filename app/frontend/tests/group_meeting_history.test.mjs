import {readFileSync} from 'node:fs';
import vm from 'node:vm';
import test from 'node:test';
import assert from 'node:assert/strict';
import {Element} from './helpers/workflow-dom.mjs';

const source = readFileSync(new URL('../js/group-meeting.js', import.meta.url), 'utf8');
const projectId = 'project & A';
const packets = '/api/group-meeting/packets';
const decks = '/api/group-meeting/pptx';
const query = '?project_id=project%20%26%20A&limit=20';
const generatedPacketPath = '/api/group-meeting/packet';
const generatedDeckPath = decks + '/generate';
const packetId = 'packet #1';
const deckId = 'deck #1';
const packetPath = packets + '/packet%20%231';
const deckPath = decks + '/deck%20%231';
const createdAt = '2026-11-28T10:30:00+00:00';
const packet = (id = packetId, title = '已保存的阅读汇报') => ({
  packet_id: id, project_id: projectId, title, created_at: createdAt, paper_ids: ['paper-1'],
  markdown: '# 汇报讲稿', slides: '# 幻灯片大纲',
  time_plan: {total_minutes: 10},
  verification_scope: {paper_count: 1, window: '所选论文', sources: ['摘要'], gaps: []},
  papers: [{
    title: '历史论文卡片', paper_id: 'paper-1', coverage: {}, reading_depth: 'abstract_only',
    packet_time_plan: {阅读: 8}, time_plan: {阅读: 8}, problem_and_method: [], key_results: [],
    discussion_questions: [], notes: []
  }]
});
const deck = (id = deckId, revision = 1, parent = null) => ({
  deck_id: id, revision, parent_deck_id: parent, project_id: projectId,
  title: '实验组会', slide_count: 1, created_at: createdAt, output_path: '/tmp/' + id + '.pptx',
  slides_summary: [{page: 1, title: '实验进展', section: 'progress'}],
  deck_plan: {instruction_note: '指定版式'}, qa_report: {
    passed: true, overlaps: [], out_of_bounds: [], dense_slides: [], leftover_placeholders: []
  }
});
const packetEntry = ({packet_id, project_id, title, paper_ids, created_at}) =>
  ({packet_id, project_id, title, paper_ids, created_at});
const deckEntry = ({deck_id, project_id, title, revision, slide_count, created_at}) =>
  ({deck_id, project_id, title, revision, slide_count, created_at});
const ok = data => ({ok: true, status: 200, json: async () => structuredClone(data)});
const tick = () => new Promise(resolve => setImmediate(resolve));

class MeetingElement extends Element {
  get options() { return this.children; }
  get value() { return this.selectedValue; }
  set value(value) {
    this.selectedValue = this.tag === 'select' && !this.options.some(option => option.value === value) ? '' : value;
  }
  append(...items) { items.forEach(item => this.appendChild(item)); }
  replaceChildren(...items) {
    for (const item of [...this.children]) item.remove();
    this.append(...items);
  }
}

function mount(handler) {
  const root = new MeetingElement();
  const calls = [], copied = [];
  const document = {
    createElement: tag => new MeetingElement(tag),
    createTextNode: text => Object.assign(new MeetingElement('#text'), {textContent: text})
  };
  const fetch = async (path, {method = 'GET', body} = {}) => {
    const call = {path, method, body: body ? JSON.parse(body) : undefined};
    calls.push(call);
    const response = await handler(call);
    assert.ok(response, '测试未提供响应 ' + path);
    return response;
  };
  const window = {PaperMatrix: {copyText: async text => copied.push(text)}};
  vm.runInNewContext(source, {window, document, fetch, URL});
  window.GroupMeeting.mount(root, projectId, ['paper-1']);
  return {
    root, calls, copied,
    history: kind => root.querySelectorAll('[data-gm-history]').find(el => el.dataset.gmHistory === kind),
    button: text => root.querySelectorAll('button').find(el => el.textContent === text),
    field: label => root.querySelectorAll('input, textarea').find(el => el['aria-label'] === label),
  };
}

async function selectItem(select, id) {
  assert.equal(select.disabled, false);
  select.value = id;
  assert.equal(select.value, id);
  await select.emit('change');
}

test('挂载读取当前课题的两份历史，按后端倒序显示摘要', async () => {
  const h = mount(({path}) => {
    if (path === packets + query) return ok({items: [packetEntry(packet()), packetEntry({
      ...packet('old-packet', '上次汇报'), created_at: '2026-11-27T10:30:00+00:00'
    })]});
    if (path === decks + query) return ok({items: [deckEntry(deck('deck-2', 2, deckId)), deckEntry({
      ...deck(), created_at: '2026-11-27T10:30:00+00:00'
    })]});
  });
  await tick();
  assert.deepEqual(h.calls.map(call => [call.method, call.path]), [
    ['GET', packets + query], ['GET', decks + query]
  ]);
  const packetSelect = h.history('packets');
  assert.deepEqual(packetSelect.options.map(option => option.value), ['', packetId, 'old-packet']);
  assert.match(packetSelect.options[1].textContent, /2026.*1 篇 · 已保存的阅读汇报/);
  const deckSelect = h.history('pptx');
  assert.deepEqual(deckSelect.options.map(option => option.value), ['', 'deck-2', deckId]);
  assert.match(deckSelect.options[1].textContent, /^v2 · 实验组会 · 1 页 · .*2026/);
  assert.match(deckSelect.options[2].textContent, /^v1 ·/);
});

test('选择已保存汇报包会渲染论文卡片并可复制两种讲稿', async () => {
  const saved = packet();
  const h = mount(({path}) => {
    if (path === packets + query) return ok({items: [packetEntry(saved)]});
    if (path === decks + query) return ok({items: []});
    if (path === packetPath) return ok(saved);
  });
  await tick();
  await selectItem(h.history('packets'), packetId);
  assert.equal(h.calls.at(-1).path, packetPath);
  assert.equal(h.history('packets').value, packetId);
  assert.match(h.root.textContent, /已载入。/);
  assert.match(h.root.textContent, /已保存的阅读汇报10 分钟 · 1 篇.*历史论文卡片/s);
  await h.button('复制 Markdown 讲稿').emit('click');
  await h.button('复制幻灯片大纲').emit('click');
  assert.deepEqual(h.copied, [saved.markdown, saved.slides]);
});

test('选择历史 PPT 后可下载、复制路径和修改该版本，保存后刷新 PPT 历史', async () => {
  const saved = deck();
  const revised = deck('deck-2', 2, saved.deck_id);
  let deckHistory = [deckEntry(saved)];
  const h = mount(({path}) => {
    if (path === packets + query) return ok({items: []});
    if (path === decks + query) return ok({items: deckHistory});
    if (path === deckPath) return ok(saved);
    if (path === deckPath + '/revise') {
      deckHistory = [deckEntry(revised), ...deckHistory];
      return ok({deck: revised, qa_report: revised.qa_report});
    }
  });
  await tick();
  await selectItem(h.history('pptx'), deckId);
  assert.equal(h.calls.at(-1).path, deckPath);
  const panel = h.root.querySelector('details');
  assert.equal(panel.open, true);
  assert.match(panel.textContent, /第 1 版 · 1 页 · 排版质检通过/);
  assert.equal(panel.querySelector('a').href, deckPath + '/download');
  await h.button('复制本机路径').emit('click');
  assert.deepEqual(h.copied, [saved.output_path]);
  const changes = h.field('按要求修改这版 PPT');
  assert.equal(changes.parentNode.parentNode.hidden, false);
  changes.value = '突出本周结果';
  await h.button('生成修改版').emit('click');
  await tick();
  assert.deepEqual(h.calls.at(-2), {path: deckPath + '/revise', method: 'POST', body: {
    instructions: '突出本周结果', use_llm: true
  }});
  assert.equal(h.calls.at(-1).path, decks + query);
  assert.equal(h.history('pptx').value, revised.deck_id);
  assert.equal(panel.querySelector('a').href, decks + '/deck-2/download');
});

test('历史为空或网络失败时仍可新建汇报包和 PPT，保存后刷新对应历史', async () => {
  let savedPacket, savedDeck;
  const h = mount(({path}) => {
    if (path === packets + query) return ok({items: savedPacket ? [packetEntry(savedPacket)] : []});
    if (path === decks + query) {
      if (!savedDeck) throw new Error('网络不可用');
      return ok({items: [deckEntry(savedDeck)]});
    }
    if (path === generatedPacketPath) {
      savedPacket = packet('new-packet', '新汇报包');
      return ok(savedPacket);
    }
    if (path === generatedDeckPath) {
      savedDeck = deck('new-deck');
      return ok({deck: savedDeck, qa_report: savedDeck.qa_report});
    }
  });
  await tick();
  assert.equal(h.history('packets').options[0].textContent, '暂无历史汇报包');
  assert.match(h.history('pptx').options[0].textContent, /暂不可用/);
  assert.equal(h.history('packets').disabled, true);
  assert.equal(h.history('pptx').disabled, true);
  await h.button('生成组会汇报包').emit('click');
  await tick();
  assert.match(h.root.textContent, /汇报包已保存。.*新汇报包/s);
  assert.equal(h.history('packets').value, 'new-packet');
  assert.equal(h.history('packets').disabled, false);
  h.field('本机 PPTX 模板路径').value = '/tmp/template.pptx';
  await h.button('按模板生成 PPT').emit('click');
  await tick();
  assert.match(h.root.textContent, /PPT 已保存。/);
  assert.equal(h.history('pptx').value, 'new-deck');
  assert.deepEqual(h.calls.slice(2).map(call => [call.method, call.path]), [
    ['POST', generatedPacketPath], ['GET', packets + query],
    ['POST', generatedDeckPath], ['GET', decks + query]
  ]);
});

test('生成期间返回的旧汇报历史详情不会替换新汇报', async () => {
  let finishHistory;
  const oldDetail = new Promise(resolve => { finishHistory = resolve; });
  const old = packet();
  const newer = packet('new-packet', '刚生成的汇报');
  const h = mount(({path}) => {
    if (path === packets + query) return ok({items: [packetEntry(old), packetEntry(newer)]});
    if (path === decks + query) return ok({items: []});
    if (path === packetPath) return oldDetail;
    if (path === generatedPacketPath) return ok(newer);
  });
  await tick();
  const loading = selectItem(h.history('packets'), packetId);
  await h.button('生成组会汇报包').emit('click');
  finishHistory(ok(old));
  await loading;
  assert.equal(h.history('packets').value, newer.packet_id);
  assert.equal(h.root.querySelector('h4').textContent, newer.title);
});
