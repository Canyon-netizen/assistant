/**
 * 研究思路前端接线判据（2026-10-18）。
 * 只验「课题背景真的进了请求」「候选能转计划草稿」「入口可达」；
 * 不启动浏览器、不评价模型生成质量。
 */
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import test from 'node:test';
import assert from 'node:assert';

const HERE = dirname(fileURLToPath(import.meta.url));
const CLIENT = readFileSync(join(HERE, '..', 'js/designer-client.js'), 'utf8');
const PROJECTS = readFileSync(join(HERE, '..', 'js/research-projects.js'), 'utf8');
const PLANS = readFileSync(join(HERE, '..', 'js/project-plans.js'), 'utf8');

function cutFn(src, sig) {
  const start = src.indexOf(sig);
  assert.ok(start > 0, '找不到 ' + sig);
  let i = src.indexOf('{', start), depth = 0, end = i;
  for (; i < src.length; i++) {
    if (src[i] === '{') depth++;
    else if (src[i] === '}') { depth--; if (depth === 0) { end = i + 1; break; } }
  }
  assert.ok(end > start, sig + ' 括号不配平');
  return src.slice(start, end);
}

function stripComments(src) {
  return src
    .replace(/\/\*[\s\S]*?\*\//g, ' ')
    .replace(/(^|[^:'"\\])\/\/[^\n]*/g, '$1');
}

test('setMode 接受课题背景并只在激活时保留', () => {
  const fn = cutFn(CLIENT, 'setMode(on, context)');
  assert.ok(fn.includes('this.context = this.active ? (context || null) : null'),
    'setMode 没有保存/清理课题背景');
  assert.ok(/context: null/.test(CLIENT), 'Designer 没有 context 状态');
});

test('生成请求带上 project_id 与已确认文献材料 proof', () => {
  const fn = cutFn(CLIENT, 'async run(prompt)');
  assert.ok(fn.includes('body.project_id = ctx.projectId'), '请求没有 project_id');
  assert.ok(fn.includes('window.ProjectPapers.proof(ctx.literature, ctx.projectId)'),
    '文献材料没有用 proof 快照发送');
  assert.ok(fn.includes('body.literature'), '请求没有 literature');
});

test('结果面板显示课题背景与 stale 警告', () => {
  const fn = cutFn(CLIENT, '_renderProposals(data)');
  assert.ok(fn.includes('ds-background'), '没有显示课题背景行');
  assert.ok(fn.includes('data.background.project.title'), '背景没有显示课题标题');
  assert.ok(fn.includes('data.stale') && fn.includes('背景已变化'),
    '背景变化时没有警告');
});

test('候选卡片只在已保存+有课题背景+未过期时提供「存为计划草稿」', () => {
  const fn = cutFn(CLIENT, '_renderCard(p, data)');
  assert.ok(fn.includes('const canPlan = saved && planProject && !data.stale'),
    '转计划按钮的门控不完整');
  assert.ok(fn.includes('dc-plan'), '没有「存为计划草稿」按钮');
  assert.ok(fn.includes('/to-plan'), '没有调用转计划端点');
  assert.ok(fn.includes('project_id: planProject') && fn.includes('proposal_id: p.id'),
    '转计划请求缺少课题或候选身份');
});

test('转计划成功只说「草稿、未执行」，不声称已执行', () => {
  const fn = cutFn(CLIENT, '_renderCard(p, data)');
  assert.ok(fn.includes('未执行'), '成功文案没有说明未执行');
  assert.ok(/plan.id/.test(fn), '没有校验服务返回的计划 id');
});

test('课题工作台有「用课题背景生成方案」入口并接上 Designer', () => {
  assert.ok(/id="rp-design"/.test(PROJECTS), '课题工作台没有入口按钮');
  const fn = cutFn(PROJECTS, "if(id==='rp-design'&&detail)");
  assert.ok(fn.includes('Designer.setMode(true'), '入口没有调用 Designer.setMode');
  assert.ok(fn.includes('projectId:detail.id'), '没有传课题 id');
  assert.ok(fn.includes('ProjectPlans.currentLiterature'), '没有取已确认的文献材料');
});

test('ProjectPlans 暴露 currentLiterature，且返回副本', () => {
  assert.ok(/window\.ProjectPlans=\{[^}]*currentLiterature/.test(PLANS),
    'ProjectPlans 没有导出 currentLiterature');
  const fn = cutFn(PLANS, 'function currentLiterature(pid)');
  assert.ok(fn.includes('structuredClone'), '返回的是可变引用，调用方能改计划区状态');
});
