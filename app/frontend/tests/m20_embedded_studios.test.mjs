import assert from 'node:assert/strict';
import test from 'node:test';
import {harness, html, settle, studios} from './helpers/studio-shell.mjs';

function mounted(h, studio) {
  const {rootId, id, title, navId} = studio;
  const root = h.el(rootId);
  const host = h.el('view-studio');
  assert.ok(root, rootId);
  assert.equal(root.tag, 'section');
  assert.equal(root.parentNode.id, 'studio-canvas-stack');
  assert.equal(root.parentNode.parentNode, host);
  assert.equal(root.hidden, false);
  assert.equal(host.classList.contains('hidden'), false);
  assert.equal(root.classList.contains('ra-studio-embedded'), true);
  assert.equal(root.dataset.studioEmbedded, 'true');
  assert.equal(root.dataset.studioId, id);
  assert.equal(root.hasAttribute('open'), false);
  assert.equal(root.hasAttribute('aria-modal'), false);
  assert.equal(root.getAttribute('role'), 'region');
  assert.equal(h.document.body.dataset.activeView, 'studio:' + id);
  // 宿主仍保留三个项目工作台的旧入口 ID，活动态只标记真实存在的侧栏按钮。
  const hostNavId = ['paper', 'figure', 'code'].includes(id) ? 'nav-studio-' + id : navId;
  assert.deepEqual({...h.window.StudioHost.current()}, {id, title, navId: hostNavId});
  assert.equal(h.window.StudioHost.isMounted(root), true);
  assert.deepEqual(h.document.querySelectorAll('.activity-btn.active').map(button => button.id), navId ? [navId] : []);
  assert.deepEqual(h.document.querySelectorAll('[aria-current="page"]').map(button => button.id), navId ? [navId] : []);
  return root;
}

function restored(h, view, kept = 0) {
  assert.equal(h.document.body.dataset.activeView, view);
  assert.equal(h.el('view-studio').classList.contains('hidden'), true);
  assert.equal(h.el('studio-canvas-stack').children.length, kept);
  assert.equal(h.el('studio-keepalive-bar').hidden, kept === 0);
  assert.equal(h.window.StudioHost.current(), null);
  assert.deepEqual(h.document.querySelectorAll('.shell-studio-btn.active'), []);
}

function suspended(h, studio, root) {
  assert.equal(h.el(studio.rootId), root);
  assert.equal(root.isConnected, true);
  assert.equal(root.hidden, true);
  assert.equal(root.dataset.studioSuspended, 'true');
  assert.equal(h.window.StudioHost.isKept(studio.id), true);
  assert.equal(h.window.StudioHost.isMounted(root), false);
}

test('无顶栏入口页提供项目树，在 main 内声明工作台面板并按顺序加载宿主', () => {
  const main = html.match(/<main id="main">([\s\S]*?)<\/main>/)?.[1];
  assert.doesNotMatch(html, /\bid="tabbar"/);
  assert.match(html, /<div id="sidebar-projects-tree"[^>]*\brole="tree"/);
  assert.match(main, /<section id="view-studio" class="view-panel hidden" data-view-panel="studio" aria-label="专业工作台"><\/section>/);
  assert.match(html, /copilot-drawer\.js" defer><\/script>\s*<script src="\/static\/js\/studio-host\.js" defer><\/script>\s*<script src="\/static\/js\/code-workbench\.js" defer>/);
});

for (const studio of studios) {
  test(studio.title + '嵌入主画布，快捷键、重复打开和关闭均可用', async () => {
    const h = harness();
    h.document.body.classList.add('shell-nav-open');
    h.el('shell-nav-toggle').setAttribute('aria-expanded', 'true');
    await h.open(studio);
    const root = mounted(h, studio);
    assert.equal(h.el('view-home').classList.contains('hidden'), true);
    assert.equal(h.document.body.classList.contains('shell-nav-open'), false);
    assert.equal(h.el('shell-nav-toggle').getAttribute('aria-expanded'), 'false');

    await h.open(studio);
    assert.equal(mounted(h, studio), root);
    await root.emit('click', {clientX: -1, clientY: -1});
    h.key(root, 'Escape');
    assert.equal(mounted(h, studio), root);

    h.key(root, 'l', {metaKey: true});
    assert.equal(h.drawer.isOpen(), true);
    assert.equal(h.el('messages').parentNode.id, 'copilot-chat-slot');
    assert.equal(h.el('messages').classList.contains('hidden'), false);
    assert.equal(h.el('copilot-context-badge').textContent, '当前视图：' + studio.title);
    assert.deepEqual(h.el('copilot-quick-prompts').children.map(button => button.textContent), studio.prompts);
    h.key(h.el('input'), 'k', {metaKey: true});
    assert.equal(h.window.CommandPalette.isOpen(), true);
    assert.equal(h.drawer.isOpen(), true);
    assert.equal(mounted(h, studio), root);
    h.key(h.document.activeElement, 'Escape');
    assert.equal(h.window.CommandPalette.isOpen(), false);

    await h.click(studio.closeId);
    restored(h, 'home');
    assert.equal(h.el('view-home').classList.contains('hidden'), false);
    assert.equal(root.isConnected, false);
    assert.equal(h.window.StudioHost.isKept(studio.id), false);
  });
}

test('工作台依次切换时取消旧请求、轮询和 SSE，副驾驶同步更新', async () => {
  const runningJob = {job_id: 'job-1', agent: 'codex_cli', status: 'running', task: '验证任务'};
  let finishNodes;
  const nodes = new Promise(resolve => { finishNodes = resolve; });
  const h = harness({answer(path) {
    if (path === '/api/gpu-cluster/nodes') return nodes;
    if (path === '/api/cli-agents/jobs') return {status: 'ok', jobs: [runningJob], active_count: 1};
    if (path === '/api/cli-agents/jobs/job-1/diff') {
      return {status: 'ok', files: [{path: 'article.md', diff_text: '+draft line'}]};
    }
  }});
  const [gpu, paper, , code, superagent] = studios;
  const pending = h.open(gpu, {initialTab: 'logs'});
  const gpuRoot = mounted(h, gpu);
  assert.equal(h.el('gpu-tab-logs').getAttribute('aria-selected'), 'true');
  h.open(gpu, {initialTab: 'preflight'});
  assert.equal(h.el('gpu-tab-preflight').getAttribute('aria-selected'), 'true');
  assert.equal(mounted(h, gpu), gpuRoot);
  const nodeRequest = h.calls.find(call => call.url === '/api/gpu-cluster/nodes');
  assert.equal(nodeRequest.signal.aborted, false);
  h.drawer.open();

  await h.open(paper);
  const paperRoot = mounted(h, paper);
  assert.equal(nodeRequest.signal.aborted, true);
  suspended(h, gpu, gpuRoot);
  assert.equal(h.window.GpuClusterPanel.isOpen(), false);
  assert.equal(h.el('copilot-context-badge').textContent, '当前视图：论文精修');
  finishNodes({nodes: []});
  await pending;
  suspended(h, gpu, gpuRoot);

  await h.open(superagent);
  assert.equal(h.window.PaperStudio.isOpen(), false);
  suspended(h, paper, paperRoot);
  assert.equal(h.window.SuperAgentConsole.getState().open, true);
  assert.deepEqual([...h.intervals.values()].map(timer => timer.delay), [5000]);
  const agentRoot = mounted(h, superagent);

  await h.open(code);
  const codeRoot = mounted(h, code);
  suspended(h, superagent, agentRoot);
  assert.equal(h.window.SuperAgentConsole.getState().open, false);
  assert.equal(h.intervals.size, 0);
  const job = h.el('cw-jobs').querySelector('[data-cw-job="job-1"]');
  assert.ok(job, '代码工作台嵌入时仍应渲染已加载的任务');
  await job.emit('click');
  assert.equal(h.streams.length, 1);
  assert.equal(Boolean(h.streams[0].closed), false);
  await settle();
  const codePrompt = h.el('cw-task');
  codePrompt.value = '未提交的代码处理指令';
  h.streams[0].emit('chunk', {seq: 4, stream: 'stdout', text: '第一段输出'});
  const patch = h.el('cw-diff').querySelector('.cw-patch');
  assert.ok(patch);
  assert.match(h.el('cw-terminal').textContent, /第一段输出/);

  h.window.setActivity('chat');
  restored(h, 'chat', 4);
  suspended(h, code, codeRoot);
  assert.equal(h.streams[0].closed, true);
  assert.equal([...h.timeouts.values()].some(timer => timer.delay === 2500), false);
  assert.equal(h.window.CodeWorkbench.isOpen(), false);
  assert.equal(h.drawer.isOpen(), false);
  await h.open(code);
  assert.equal(mounted(h, code), codeRoot);
  assert.equal(h.el('cw-task'), codePrompt);
  assert.equal(codePrompt.value, '未提交的代码处理指令');
  assert.equal(h.el('cw-diff').querySelector('.cw-patch'), patch);
  assert.match(h.el('cw-terminal').textContent, /第一段输出/);
  assert.match(h.streams.at(-1).url, /after_seq=4$/);
  h.window.setActivity('chat');
  for (const studio of [gpu, paper, superagent, code]) h.window.StudioHost.closeStudio(studio.id);
  restored(h, 'chat');
  for (const root of [gpuRoot, paperRoot, agentRoot, codeRoot]) assert.equal(root.isConnected, false);
  assert.equal(h.document.querySelectorAll('#ra-studio-host-styles').length, 1);
});

test('GPU 在后台保留已提交的节点保存，回到同一节点表单后显示写入回执', async () => {
  const node = {alias: 'lab', label: '实验室', banned: false, ban_reason: '', notes: '', default_log_path: '', role_hint: ''};
  let finishSave;
  const saving = new Promise(resolve => { finishSave = resolve; });
  const h = harness({answer(path, options) {
    if (path === '/api/gpu-cluster/nodes') return options.method === 'PUT' ? saving : {nodes: [node]};
  }});
  const gpu = studios[0];
  await h.open(gpu);
  const root = mounted(h, gpu);
  const notes = h.el('gpu-notes');
  notes.value = '节点维护说明';
  await notes.emit('input');
  const write = h.el('gpu-node-form').emit('submit');
  const request = h.calls.find(call => call.method === 'PUT');
  assert.ok(request);
  h.window.setActivity('home');
  suspended(h, gpu, root);
  assert.equal(request.signal.aborted, false);
  finishSave({nodes: [{...node, notes: notes.value}]});
  await write;
  await h.open(gpu);
  assert.equal(h.el('gpu-notes'), notes);
  assert.equal(notes.value, '节点维护说明');
  assert.match(h.el('gpu-node-note').textContent, /已保存/);
});

test('导航去首页立即清理领域工作台的请求，关闭按钮可返回聊天和主动面板', async () => {
  let resolvePresets;
  const presets = new Promise(resolve => { resolvePresets = resolve; });
  const h = harness({answer: path => path === '/api/harness/presets' ? presets : undefined});
  h.window.setActivity('chat');
  const pending = h.open(studios[6]);
  const root = mounted(h, studios[6]);
  assert.equal(h.window.WorkspaceHarness.getState().studioOpen, true);
  const request = h.calls.find(call => call.url === '/api/harness/presets');
  h.window.setActivity('home');
  restored(h, 'home', 1);
  suspended(h, studios[6], root);
  assert.equal(request.signal.aborted, true);
  assert.equal(h.window.WorkspaceHarness.getState().studioOpen, false);
  resolvePresets({presets: []});
  await pending;
  h.window.StudioHost.closeStudio(studios[6].id);
  assert.equal(root.isConnected, false);

  h.window.setActivity('chat');
  await h.open(studios[1]);
  await h.click(studios[1].closeId);
  restored(h, 'chat');
  assert.equal(h.el('composer').classList.contains('hidden'), false);

  for (const [view, tab] of [['discovery', 'papers'], ['reports', 'daily'], ['tasks', 'tasks']]) {
    h.window.ResearchShell.open(view);
    await h.open(studios[7]);
    await h.click(studios[7].closeId);
    restored(h, view);
    assert.equal(h.el('view-proactive').classList.contains('hidden'), false);
    assert.equal(h.window.ProactiveClient.activeTab, tab);
  }
});

test('论文导出使用原生子模态，Escape 只关预览', async () => {
  const h = harness();
  h.open(studios[1]);
  await settle();
  const paper = mounted(h, studios[1]);
  await h.click('ps-export');
  const preview = h.el('ps-export-modal');
  assert.equal(paper.contains(preview), true);
  assert.equal(preview.tag, 'dialog');
  assert.equal(preview.shown, 1);
  assert.equal(preview.open, true);
  h.key(h.el('ps-export-close'), 'k', {metaKey: true});
  assert.equal(h.window.CommandPalette.isOpen(), false);
  h.key(h.el('ps-export-close'), 'Escape');
  assert.equal(preview.open, false);
  assert.equal(mounted(h, studios[1]), paper);
  await h.click('ps-export');
  h.window.setActivity('home');
  assert.equal(preview.open, false);
  suspended(h, studios[1], paper);
});

test('论文配图的 LaTeX 回填恢复原章节和未保存的文字', async () => {
  const figureApi = '/api/paper-studio/figures';
  const snippet = '\\includegraphics{figure.pdf}';
  const h = harness({answer(path) {
    if (path === figureApi + '/advise') return {
      profile: {row_count: 2, column_count: 2, columns: {x: {value_kind: 'number'}, y: {value_kind: 'number'}}},
      recommended_columns: {x_col: 'x', y_col: 'y'}, recommended_chart: 'line_band',
    };
    if (path === figureApi + '/render') return {
      svg: '<svg xmlns="http://www.w3.org/2000/svg"></svg>', latex_snippet: snippet, figure_id: 'sample',
      download_urls: Object.fromEntries(['pdf', 'svg', 'py'].map(ext => [ext, figureApi + '/sample.' + ext])),
    };
  }});
  h.open(studios[1]);
  await settle();
  const editor = h.el('ps-editor');
  editor.value = 'My unsaved abstract';
  await editor.emit('input');
  await h.click('ps-open-figure-studio');
  mounted(h, studios[2]);
  assert.equal(h.window.PaperStudio.isOpen(), false);
  h.el('pfs-data').value = 'x,y\n1,2\n2,4';
  await h.click('pfs-advise');
  await h.click('pfs-render');
  assert.equal(h.el('pfs-latex').value, snippet);
  await h.click('pfs-insert');
  await settle();
  mounted(h, studios[1]);
  assert.equal(h.el('ps-editor'), editor);
  assert.equal(h.el('ps-editor').value, 'My unsaved abstract\n\n' + snippet);
  assert.equal(h.el('ps-save').disabled, false);
  const figure = h.el(studios[2].rootId);
  suspended(h, studios[2], figure);
  h.window.PaperFigureStudio.open();
  assert.equal(mounted(h, studios[2]), figure);
  assert.equal(h.el('pfs-latex').value, snippet);
  assert.equal(h.el('pfs-data').value, 'x,y\n1,2\n2,4');
});

test('领域工作台在主画布中预览，离开后清理临时外观', async () => {
  const h = harness();
  await h.open(studios[6]);
  const root = mounted(h, studios[6]);
  const version = {version_id: 'preview', title: '领域模板',
    spec: {visual: {copilot_default_open: true}, nav_overrides: []}};
  assert.equal(h.window.WorkspaceHarness.previewVersionData(version), true);
  assert.equal(h.drawer.isOpen(), true);
  assert.equal(mounted(h, studios[6]), root);
  assert.equal(h.el('wh-cockpit').parentNode.id, 'wh-studio-preview');
  assert.equal(root.hasAttribute('open'), false);
  assert.equal(h.window.WorkspaceHarness.cancelPreview(), true);
  assert.equal(h.el('wh-preview-banner'), null);
  assert.equal(h.drawer.isOpen(), false);
  assert.equal(mounted(h, studios[6]), root);

  h.window.WorkspaceHarness.previewVersionData(version);
  const instruction = h.el('wh-instruction');
  instruction.value = '尚未提交的领域工作台草稿';
  h.window.setActivity('home');
  restored(h, 'home', 1);
  suspended(h, studios[6], root);
  assert.equal(h.window.WorkspaceHarness.getState().isPreviewing, false);
  assert.equal(h.el('wh-preview-banner'), null);
  await h.open(studios[6]);
  assert.equal(mounted(h, studios[6]), root);
  assert.equal(h.el('wh-instruction'), instruction);
  assert.equal(instruction.value, '尚未提交的领域工作台草稿');
});

test('没有 Chat 路由或 replaceChildren 的夹具也能嵌入并恢复', async () => {
  const h = harness({withActivity: false});
  h.el('view-studio').replaceChildren = undefined;
  h.el('view-studio').appendChild(h.document.createElement('p'));
  await h.open(studios[0]);
  mounted(h, studios[0]);
  assert.equal(h.el('view-home').classList.contains('hidden'), true);
  h.window.StudioHost.closeActive();
  restored(h, 'home');
  assert.equal(h.window.GpuClusterPanel.isOpen(), false);
  assert.equal(h.el('view-home').classList.contains('hidden'), false);
});

test('缺少主画布时所有工作台仍调用原生 showModal', async () => {
  const h = harness({embedded: false});
  assert.equal(h.window.StudioHost.canEmbed(), false);
  for (const studio of studios) {
    await h.open(studio);
    const root = h.el(studio.rootId);
    assert.ok(root, studio.rootId);
    assert.equal(root.tag, 'dialog');
    assert.equal(root.shown, 1);
    assert.equal(root.open, true);
    assert.equal(root.parentNode, h.document.body);
    assert.equal(h.window.StudioHost.current(), null);
    await h.click(studio.closeId);
    assert.equal(root.isConnected, false);
  }
  assert.equal(h.el('ra-studio-host-styles'), null);
});
