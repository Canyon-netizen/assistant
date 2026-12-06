import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';
import {Element} from './helpers/workflow-dom.mjs';

const script = readFileSync(new URL('../js/conversation-map.js', import.meta.url), 'utf8');
const taskId = 'a'.repeat(32);
const taskPath = '/api/proactive/task-reminders/' + taskId + '/conversations';
const chatPath = '/api/chat/sessions';
const original = {
  id: 'prior-1', title: '实验讨论',
  messages: [
    {role: 'user', content: '基线评估需要核对训练预算吗？'},
    {role: 'assistant', content: '先记录每个基线的训练预算。'},
    {role: 'user', content: '如何整理投稿审稿意见？'},
    {role: 'assistant', content: '按审稿人和证据分类。'},
    {role: 'user', content: '基线评估如何记录训练预算？'},
  ],
};

function fixture() {
  const root = new Element('body');
  const calls = [], jumps = [];
  let active = original.id, linked = false;
  const document = {
    body: root,
    createElement(tag) {
      const element = new Element(tag);
      element.showModal = () => { element.open = true; };
      element.close = () => { element.open = false; void element.emit('close'); };
      return element;
    },
  };
  const window = {
    setActivity() {},
    Chat: {
      currentSession: () => active,
      loadSession: async id => { active = id; return true; },
      jumpToMessage: index => jumps.push(index),
    },
  };
  const fetch = async (path, options) => {
    calls.push([path, options.method, options.body && JSON.parse(options.body)]);
    let result;
    if (path === chatPath + '/' + original.id) result = {status: 'ok', session: original};
    else if (path.startsWith(chatPath + '?')) result = {sessions: [original]};
    else if (path === taskPath + '/' + original.id && options.method === 'PUT') {
      linked = true;
      result = {status: 'ok'};
    } else if (path === taskPath && options.method === 'POST') {
      result = {status: 'ok', session: {id: 'task-chat-1'}};
    } else if (path.startsWith(taskPath + '?')) {
      result = {status: 'ok', task_id: taskId, title: '核对实验', sessions: linked ? [original] : [], next_offset: null};
    } else assert.fail('unexpected request: ' + path);
    return {ok: true, json: async () => structuredClone(result)};
  };
  vm.runInNewContext(script, {window, document, fetch, AbortController, crypto: {randomUUID: () => 'b'.repeat(32)}});
  const dialog = () => root.querySelector('dialog');
  async function click(action) {
    const button = dialog().querySelectorAll('[data-cm-action]').find(node => node.dataset.cmAction === action);
    assert.ok(button, action);
    await button.emit('click');
  }
  return {map: window.ConversationMap, dialog, click, calls, jumps, active: () => active};
}

test('每轮问答作为节点，公共主题归组，保留时间顺序和原始消息定位', async () => {
  const h = fixture();
  await h.map.openSession();
  const nodes = () => h.dialog().querySelectorAll('[data-cm-turn]');
  assert.deepEqual(nodes().map(node => node.dataset.cmTurn), ['1', '3', '2']);
  assert.match(h.dialog().textContent, /单次提及/);
  assert.match(h.dialog().textContent, /待回应/);
  assert.match(h.dialog().querySelector('.cm-detail').textContent, /先记录每个基线的训练预算/);
  await h.click('time');
  assert.deepEqual(nodes().map(node => node.dataset.cmTurn), ['1', '2', '3']);
  await h.click('jump');
  assert.deepEqual(h.jumps, [0]);
});

test('任务脑图可关联原有对话和新建独立关联对话', async () => {
  const h = fixture();
  await h.map.openTask(taskId);
  assert.match(h.dialog().textContent, /暂无关联对话/);
  await h.click('choose');
  await h.click('link');
  assert.ok(h.calls.some(([path, method]) => path === taskPath + '/' + original.id && method === 'PUT'));
  assert.match(h.dialog().textContent, /基线评估需要核对训练预算/);
  await h.click('new');
  assert.deepEqual(h.calls.find(([path, method]) => path === taskPath && method === 'POST')[2], {request_id: 'b'.repeat(32)});
  assert.equal(h.active(), 'task-chat-1');
});
