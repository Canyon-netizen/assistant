// 验证课题工作台内嵌 MiniMax 推进面板：进度卡片、夜间简报直览、赛道筛选、全文阅读与索引同步。
import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import {readFileSync} from 'node:fs';
import {Element, walk} from './helpers/workflow-dom.mjs';

import { ensureUtilInContext } from './helpers/load-util.mjs';
const projectsSource = readFileSync(new URL('../js/research-projects.js', import.meta.url), 'utf8');
const minimaxSource = readFileSync(new URL('../js/project-minimax.js', import.meta.url), 'utf8');
const indexHtml = readFileSync(new URL('../index.html', import.meta.url), 'utf8');

const PID = 'a'.repeat(32);
const BRIEF_PATH = `nightly_ingests/2026-12-05_${PID}/06_nightly_exec_brief.md`;
const DOSSIER_PATH = `project_mega_dossiers/${PID}_12345678/01_objective_gap.md`;
const XSS = '<img src=x onerror=bad()>';

const response = (data, status = 200) => ({ok: status < 300, status, json: async () => structuredClone(data)});
const settle = async () => { for (let i = 0; i < 10; i++) await new Promise(r => setImmediate(r)); };

test('课题工作台加载 project-minimax.js 并在 MiniMax 推进页展示进度、简报、全文阅读与同步', async () => {
  assert.ok(indexHtml.includes('/static/js/project-minimax.js'));
  assert.ok(indexHtml.indexOf('/static/js/project-minimax.js') < indexHtml.indexOf('/static/js/research-projects.js'));

  const doc = new Element('document');
  const container = new Element();
  container.id = 'proactive-list';
  doc.appendChild(container);
  doc.getElementById = id => [doc, ...walk(doc)].find(n => n.id === id) || null;

  const calls = [];
  const project = {id: PID, title: '测试实验项目', objective: '研究目标', stage: 'experiment', status: 'active', revision: 1, tasks: []};
  const window = {setInterval: () => 1, clearInterval() {}, Chat: {toast() {}, setActivity() {}}, QuotaCommandCenter: {open() {}}};

  const ctx = ensureUtilInContext(vm.createContext({
    window, document: doc, console, AbortController, setTimeout, clearTimeout, Date, URLSearchParams,
    fetch: async (url, options = {}) => {
      calls.push({url, method: options.method || 'GET'});
      if (url.startsWith('/api/proactive/task-reminders')) return response({status: 'ok', tasks: []});
      if (url.endsWith('?include_archived=true')) return response({status: 'ok', projects: [project]});
      if (url === '/api/research-projects/' + PID) return response({status: 'ok', project});
      if (url.startsWith('/api/quota-knowledge/project-progress')) {
        return response({
          status: 'ok', indexed: true, last_sync_ts: 1796475701,
          projects: [{
            project_id: PID, title: project.title, papers_total: 71, deep_dive_count: 71, four_part_count: 71,
            mega_dossier_count: 840, nightly_brief_count: 18, latest_mtime_ns: 1796475701000000000,
            latest_exec_brief: {rel_path: BRIEF_PATH, title: '夜间执行简报', mtime_ns: 1796475701000000000, excerpt: '高优先级结论 ' + XSS},
            latest_scoop_alert: {rel_path: `nightly_ingests/2026-12-05_${PID}/01_scoop_alert.md`, title: '抢先预警', mtime_ns: 1796475701000000000, excerpt: '竞品提醒'},
          }],
        });
      }
      if (url.startsWith('/api/quota-knowledge/recent')) {
        const filtered = url.includes('track=project_mega_dossier');
        return response({
          status: 'ok', indexed: true, total: filtered ? 1 : 2,
          items: filtered
            ? [{rel_path: DOSSIER_PATH, track: 'project_mega_dossier', track_label: '课题 30 视角档案', title: '目标对齐', mtime_ns: 1796475701000000000, excerpt: '档案摘要'}]
            : [
                {rel_path: BRIEF_PATH, track: 'nightly_ingest', track_label: '夜间新论文简报', title: '夜间执行简报', mtime_ns: 1796475701000000000, excerpt: '简报摘要'},
                {rel_path: DOSSIER_PATH, track: 'project_mega_dossier', track_label: '课题 30 视角档案', title: '目标对齐', mtime_ns: 1796475701000000000, excerpt: '档案摘要'},
              ],
        });
      }
      if (url.startsWith('/api/quota-knowledge/doc')) {
        return response({status: 'ok', indexed: true, document: {rel_path: BRIEF_PATH, title: '夜间执行简报', body: '# 正文\n' + XSS}});
      }
      if (url === '/api/quota-knowledge/sync' && options.method === 'POST') {
        return response({status: 'ok', indexed: true, added: 5});
      }
      return response({detail: 'unexpected ' + url}, 404);
    },
  }));

  vm.runInContext(minimaxSource, ctx);
  vm.runInContext(projectsSource, ctx);
  await window.ProjectWorkbench.refresh(container);

  await container.querySelectorAll('[data-rp-action]').find(n => n.dataset.pid === PID).emit('click');
  await settle();

  const minimaxTab = container.querySelectorAll('[data-rp-section-link]').find(n => n.dataset.rpSectionLink === 'minimax');
  assert.ok(minimaxTab);
  await minimaxTab.emit('click');
  assert.ok(!doc.getElementById('rp-section-minimax').className.includes('hidden'));

  const panel = doc.getElementById('rp-minimax');
  assert.match(panel.textContent, /840 份/);
  assert.match(panel.textContent, /高优先级结论/);
  assert.equal(walk(panel).some(n => n.tag === 'img'), false);

  // 点击阅读简报正文
  const docBtn = panel.querySelectorAll('[data-pm-doc]').find(n => n.dataset.pmDoc === BRIEF_PATH);
  assert.ok(docBtn);
  await docBtn.emit('click');
  await settle();
  assert.match(doc.getElementById('rp-minimax-reader').textContent, /# 正文/);
  assert.equal(walk(doc.getElementById('rp-minimax-reader')).some(n => n.tag === 'img'), false);

  // 按赛道筛选
  const filter = doc.getElementById('pm-track-filter');
  filter.value = 'project_mega_dossier';
  await filter.emit('change');
  await settle();
  assert.ok(calls.some(c => c.url.includes('track=project_mega_dossier')));

  // 同步最新索引
  const syncBtn = panel.querySelectorAll('[data-pm-action]').find(n => n.dataset.pmAction === 'sync');
  await syncBtn.emit('click');
  await settle();
  assert.ok(calls.some(c => c.url === '/api/quota-knowledge/sync' && c.method === 'POST'));
});
