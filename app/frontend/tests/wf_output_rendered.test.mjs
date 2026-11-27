/**
 * app/frontend/tests/wf_output_rendered.test.mjs
 *
 * 守卫：工作流面板必须真的把 `output_path` 渲染出来。
 *
 * 背景（2026-10-02 实测）
 * ----------------------
 * 引擎一直在序列化 `steps[].output_path`（workflows/engine.py:90-99），
 * 也一直把产出写成 .md 落在 `data_root()/workflow_runs/` 下。
 * 而 `js/workflow-client.js` 全文 **`output_path` 出现 0 次** ——
 * 跑一次 `paper_deep_read`，用户只看到一串步骤状态，
 * 真正的 breakdown.md 躺在磁盘上，界面零入口。
 * 本仓库实测有 99 份这样的产出。
 *
 * ⚠ Python 侧那个测试（tests/app/test_workflow_output_endpoint.py）只覆盖
 * 后端端点，**碰不到这里**。前端接线没写测试时，后端全绿也说明不了
 * 用户能看见东西 —— 这正是当初漏掉的原因。
 */
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import test from 'node:test';
import assert from 'node:assert';

const HERE = dirname(fileURLToPath(import.meta.url));
const FRONT = join(HERE, '..');
const CLIENT = readFileSync(join(FRONT, 'js/workflow-client.js'), 'utf8');
const CSS = readFileSync(join(FRONT, 'css/cursor.css'), 'utf8');

test('面板读 steps[].output_path', () => {
  assert.match(CLIENT, /s\.output_path/,
    'workflow-client.js 不再读 output_path 了 —— 用户又看不到产出了');
});

test('产出是懒加载的：点了才去拉', () => {
  // 产出可能很长（DPR 全文 txt 可达 600KB），一次性塞进日志面板会撑爆
  assert.match(CLIENT, /\/api\/workflows\/output\?path=/,
    '面板没有去拉产出的端点');
  assert.match(CLIENT, /btn\.addEventListener\('click'/,
    '产出应当点开才加载，不是渲染时就拉');
});

test('读不出来要如实说，不假装是空文件', () => {
  assert.match(CLIENT, /读不出来/,
    '产出读取失败时必须告诉用户原因，不能显示成空白');
  assert.match(CLIENT, /产出是空文件/,
    '真的读到空内容也要说清是空文件，而不是让用户以为是加载失败');
});

test('_appendLog 返回新建的那一行', () => {
  // 产出按钮要挂在**这一步后面**，不返回元素就只能退化到日志末尾挂、顺序乱
  const fn = CLIENT.match(/function _appendLog[\s\S]*?\n  \}/);
  assert.ok(fn, '找不到 _appendLog');
  assert.match(fn[0], /return line/,
    '_appendLog 必须 return line，产出按钮才能插在这一步后面');
});

test('产出的样式存在且默认收起', () => {
  for (const cls of ['.wf-out', '.wf-out-btn', '.wf-out-body', '.wf-out-body.hidden']) {
    assert.ok(CSS.includes(cls), `cursor.css 里缺样式：${cls}`);
  }
  assert.match(CSS, /\.wf-out-body\s*\{[^}]*max-height/, '长产出必须限高 + 可滚动');
});
