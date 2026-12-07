// scripts/dev/wf_preview.mjs —— 用真 chat.js 渲染编排卡，产出可目视 HTML
//
// 为什么需要它：FilePanel 的点击在当前环境里点不动（对照实验证明连
// 「设置」这种已知可用的按钮也不响应），所以没法在真浏览器里点出编排卡。
// 这不是 UI 代码的问题，是环境问题。
//
// 于是换成能真正验证的回路：从 chat.js 切出**真函数**（不是重写一份），
// 喂进 compose 的真 payload，渲染成带真 CSS 的静态页面。
//
// 运行：node scripts/dev/wf_preview.mjs  ->  .runtime/wf_preview.html
import { readFileSync, writeFileSync, mkdirSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = join(dirname(fileURLToPath(import.meta.url)), '..');
const CHAT_JS = join(ROOT, 'app/frontend/js/chat.js');
const CSS = join(ROOT, 'app/frontend/css/cursor.css');
const OUT = join(ROOT, '.runtime/wf_preview.html');

/** 按函数名切源码（按大括号配平） */
function cutFn(src, sig) {
  const s = src.indexOf(sig);
  if (s < 0) throw new Error('找不到 ' + sig);
  let i = src.indexOf('{', s), depth = 0, end = i;
  for (; i < src.length; i++) {
    if (src[i] === '{') depth++;
    else if (src[i] === '}') { depth--; if (depth === 0) { end = i + 1; break; } }
  }
  return src.slice(s, end);
}

const SRC = readFileSync(CHAT_JS, 'utf8');
const escapeHtml = s => String(s == null ? '' : s)
  .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
  .replace(/"/g, '&quot;');
const WF_PARAM_SOURCE = { model: '模型填写', default: '默认值', user: '你改的', missing: '未提供' };

// stub 必须**先定义再注入**：renderWorkflowRouting 第一行是
// `if (!host) return`，传 null 会让函数静默返回，预览就是空页 ——
// 而且没有任何报错，很难看出是注入时机而不是渲染逻辑的问题。
const created = [];
const DOC = {
  createElement: () => {
    const el = { innerHTML: '', className: '', children: [],
      insertBefore(c) { this.children.push(c); },
      appendChild() {}, querySelector: () => null, addEventListener() {},
      set disabled(v) {}, set textContent(v) {} };
    created.push(el);
    return el;
  },
};
const HOST = { firstChild: null, querySelector: () => null, insertBefore() {} };

// eslint-disable-next-line no-new-func
const renderWorkflowParams = new Function(
  'escapeHtml', 'WF_PARAM_SOURCE', 'return ' + cutFn(SRC, 'function renderWorkflowParams')
)(escapeHtml, WF_PARAM_SOURCE);
// eslint-disable-next-line no-new-func
const renderWorkflowRouting = new Function(
  'escapeHtml', 'currentAiMsg', 'document', 'WF_PARAM_SOURCE', 'renderWorkflowParams',
  'API', 'confirmWorkflowPlan', 'renderWorkflowResult', '_wfPending',
  'collectWorkflowOverrides',
  'return ' + cutFn(SRC, 'function renderWorkflowRouting')
)(escapeHtml, HOST, DOC, WF_PARAM_SOURCE, renderWorkflowParams,
  { confirm: '/api/workflows/confirm' },
  async () => ({ status: 'ok' }), () => {}, new Map(), () => ({}));

// 真 payload（由 python 侧产出，避免这里再实现一遍 compose）
const payload = JSON.parse(readFileSync(join(ROOT, '.runtime/wf_payload.json'), 'utf8'));
renderWorkflowRouting(payload);
const body = created.map(e => e.innerHTML).join('\n');

const css = readFileSync(CSS, 'utf8');
mkdirSync(join(ROOT, '.runtime'), { recursive: true });
writeFileSync(OUT,
  `<!doctype html><meta charset="utf-8"><title>workflow 编排卡预览</title>
<style>${css}
body{background:#1e1e1e;padding:32px}
.wf-route-block{color:#e0e0e0}
</style><body><div style="max-width:720px;margin:0 auto">${body}</div></body>`,
  'utf8');

console.log('payload items: %d', payload.items.length);
console.log('含 wf-param-row : %s', body.includes('wf-param-row'));
console.log('含 模型填写      : %s', body.includes('模型填写'));
console.log('含 默认值        : %s', body.includes('默认值'));
console.log('预览已写: %s', OUT);
