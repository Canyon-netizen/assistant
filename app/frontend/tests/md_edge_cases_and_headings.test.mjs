import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createContext, runInContext } from 'node:vm';
import { Element } from './helpers/workflow-dom.mjs';
import { ensureUtilInContext } from './helpers/load-util.mjs';
import { loadMd } from './md_escaped_star_truth.test.mjs';

const md = loadMd();
const read = rel => readFileSync(new URL(rel, import.meta.url), 'utf8');

test('unclosed ** inside truncated list item never bleeds across lines/headings or flips bold parity', () => {
  const brokenPayload = [
    '- [ ] **P1｜分割泄漏与',
    '',
    '#### Paper 1｜米制建筑重建与契约编辑',
    '',
    '- **目标**　从街景与航拍恢复同一栋建筑的可执行程序。',
    '- **假设**　在同模型、同输入、同引擎调用预算下，参数求解改善尺度与切角误差。',
    '',
    '#### Mem2Bldg-Loc｜用三维假设验证候选',
    '',
    '- **目标**　在固定候选池内，用带 `@observed`／`@inferred` 标注的可执行建筑假设辅助消歧。',
    '- **下一步**　冻结记忆退化、可见性掩码与防泄漏协议，先验证重排。',
  ].join('\n');

  const html = md(brokenPayload, { citations: true });
  assert.match(html, /<h4>Paper 1｜米制建筑重建与契约编辑<\/h4>/);
  assert.match(html, /<h4>Mem2Bldg-Loc｜用三维假设验证候选<\/h4>/);
  assert.doesNotMatch(html, /####/);

  assert.match(html, /<li><strong>目标<\/strong>　从街景/);
  assert.match(html, /<li><strong>假设<\/strong>　在同模型/);
  assert.match(html, /<li><strong>下一步<\/strong>　冻结记忆退化/);
  assert.doesNotMatch(html, /下一步\*\*/);
  assert.doesNotMatch(html, /<strong>[^<]*从街景/);

  const openStrong = (html.match(/<strong>/g) || []).length;
  const closeStrong = (html.match(/<\/strong>/g) || []).length;
  assert.equal(openStrong, closeStrong, '<strong> tags must be balanced');
  assert.equal((html.match(/<li\b/g) || []).length, (html.match(/<\/li>/g) || []).length);
});

test('supports h1-h6 headings (preserving trailing C#), bold-italic, strikethrough, CRLF fences, and task lists', () => {
  const input = [
    '#### 四级标题\r\n##### 五级标题\r\n###### 六级标题\r\n### Learning C#\r\n\r\n',
    '***粗斜体*** 与 ~~删除线~~\r\n\r\n',
    '- [ ] 待办事项\r\n- [x] 已完成事项\r\n\r\n',
    '```c++\r\nint x = 1;\r\n```',
  ].join('');

  const html = md(input);
  assert.match(html, /<h4>四级标题<\/h4>/);
  assert.match(html, /<h5>五级标题<\/h5>/);
  assert.match(html, /<h6>六级标题<\/h6>/);
  assert.match(html, /<h3>Learning C#<\/h3>/);
  assert.match(html, /<strong><em>粗斜体<\/em><\/strong>/);
  assert.match(html, /<del>删除线<\/del>/);
  assert.match(html, /<li class="md-task-item"><span class="md-task-box" aria-hidden="true">☐<\/span>待办事项<\/li>/);
  assert.match(html, /<li class="md-task-item"><span class="md-task-box is-checked" aria-hidden="true">☑<\/span>已完成事项<\/li>/);
  assert.match(html, /class="hljs language-c\+\+"/);
});

test('DshInspector renders h4 headings, tables, blockquotes, and task lists safely with XSS escaping', () => {
  const document = new Element('document');
  document.readyState = 'complete';
  document.createElement = tag => new Element(tag);
  document.getElementById = id => document.querySelector('#' + id);
  document.innerHTML = '<html><body><aside id="workspace-overview"><div class="wo-header"></div></aside></body></html>';
  document.body = document.querySelector('body');

  const context = createContext({
    window: { WorkspaceOverview: { toggle() {} } },
    document,
    URLSearchParams,
    AbortController,
    setTimeout,
    clearTimeout,
    fetch: async () => ({ ok: true, json: async () => ({ items: [] }) }),
  });
  context.window = context;
  ensureUtilInContext(context);
  runInContext(read('../js/dsh-inspector.js'), context, { filename: 'dsh-inspector.js' });

  const sample = [
    '#### 四级小节',
    '',
    '> 引用内容 `<script>alert(1)</script>`',
    '',
    '| 列1 | 列2 |',
    '| --- | --- |',
    '| **加粗** | ~~旧值~~ |',
    '',
    '- [x] 完成检查',
  ].join('\n');

  context.DshInspector.openPreview({ title: '测试', body: sample });
  const pane = document.getElementById('dsh-pane-deliverables');
  const bodyNode = pane.querySelector('.dsh-doc-body');
  assert.ok(bodyNode);
  assert.equal(bodyNode.querySelector('.dsh-doc-h')?.tag, 'h6');
  assert.equal(bodyNode.querySelector('.dsh-doc-h')?.textContent, '四级小节');
  assert.ok(bodyNode.querySelector('.dsh-doc-quote'));
  assert.equal(bodyNode.querySelector('script'), null);
  assert.ok(bodyNode.querySelector('.dsh-doc-table'));
  assert.equal(bodyNode.querySelector('strong')?.textContent, '加粗');
  assert.equal(bodyNode.querySelector('del')?.textContent, '旧值');
  assert.ok(bodyNode.querySelector('.md-task-item'));
});
