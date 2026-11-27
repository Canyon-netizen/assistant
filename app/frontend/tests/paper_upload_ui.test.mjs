/**
 * 单篇/多文件 PDF 上传前端接线判据（2026-10-18）。
 * 只验入口、请求形态、撞库确认与逐文件报告；不启动浏览器。
 */
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import test from 'node:test';
import assert from 'node:assert';

const HERE = dirname(fileURLToPath(import.meta.url));
const PAPERS = readFileSync(join(HERE, '..', 'js/papers.js'), 'utf8');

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

test('导入面板有文件选择与上传按钮', () => {
  assert.ok(/id="papers-upload-file"/.test(PAPERS), '没有文件选择输入');
  assert.ok(/accept="\.pdf,application\/pdf"/.test(PAPERS), '没有限制 pdf');
  assert.ok(/multiple/.test(PAPERS), '不能一次选多个文件');
  assert.ok(/id="papers-upload-start"/.test(PAPERS) && /data-act="upload-start"/.test(PAPERS),
    '没有上传按钮或没有 data-act');
});

test('点击分发真的调用 startUpload', () => {
  const code = stripComments(PAPERS);
  assert.ok(/a === 'upload-start'\s*\)\s*\{\s*startUpload\(\)/.test(code),
    '按钮没有接到 startUpload');
  assert.ok(/function startUpload\(/.test(PAPERS), 'startUpload 没有定义');
});

test('上传用原始字节 POST，带 filename 与 force', () => {
  const fn = cutFn(PAPERS, 'function uploadOne(file, force)');
  assert.ok(fn.includes("'/api/papers/import?filename='"), '没有调用上传端点');
  assert.ok(fn.includes('encodeURIComponent(file.name)'), 'filename 没有编码');
  assert.ok(fn.includes("'&force=1'"), '没有 force 分支');
  assert.ok(fn.includes('body: file'), '没有把 File 作为原始 body');
  assert.ok(/method:\s*'POST'/.test(fn), '不是 POST');
  assert.ok(/timeoutMs:\s*180000/.test(fn), '上传超时没有放宽');
});

test('撞库先确认，再 force 重试；取消则跳过', () => {
  const fn = cutFn(PAPERS, 'async function uploadFiles(list)');
  assert.ok(fn.includes("data.status === 'duplicate'"), '没有处理撞库响应');
  assert.ok(fn.includes('window.confirm'), '撞库时没有让用户确认');
  assert.ok(fn.includes('uploadOne(file, true)'), '确认后没有 force 重试');
  assert.ok(/skip\+\+/.test(fn), '取消后没有计入跳过');
});

test('逐文件独立报告，单篇失败不中断整批', () => {
  const fn = cutFn(PAPERS, 'async function uploadFiles(list)');
  assert.ok(/for \(var i = 0; i < list.length; i\+\+\)/.test(fn), '没有逐文件循环');
  assert.ok(fn.includes('continue;'), '单篇超限/跳过没有继续下一个');
  assert.ok(fn.includes('ok +') && fn.includes('fail'), '结果没有成功/失败计数');
  assert.ok(fn.includes("data.status === 'ok'"), '没有成功分支');
  assert.ok(fn.includes('data.embedded'), '没有如实报告是否生成向量');
});

test('客户端也守 50MB，不把超大文件发给后端', () => {
  const fn = cutFn(PAPERS, 'async function uploadFiles(list)');
  assert.ok(fn.includes('UPLOAD_MAX_BYTES'), '没有本地大小检查');
  assert.ok(/file\.size > UPLOAD_MAX_BYTES/.test(fn), '没有比较文件大小');
});

test('支持拖拽，且拖拽区在重建后被重新接线一次', () => {
  const fn = cutFn(PAPERS, 'function wireUploadDrop()');
  assert.ok(fn.includes("addEventListener('dragover'"), '没有 dragover');
  assert.ok(fn.includes("addEventListener('drop'"), '没有 drop');
  assert.ok(fn.includes('uploadFiles(files)'), 'drop 后没有上传');
  assert.ok(PAPERS.includes('mountShell(); wireUploadDrop();'),
    '壳重建后没有重新接线（拖拽会失效）');
});
