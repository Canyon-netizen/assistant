#!/usr/bin/env node
// app/frontend/tests/md_render.test.mjs
//
// 被测对象:app/frontend/js/chat.js 里的 md()（手写正则 markdown 渲染器）。
//
// 为什么不能直接 import chat.js:
//   md() 定义在 chat.js 的 IIFE 内部,**没有任何导出**;而 chat.js 整体依赖
//   document / fetch / hljs 等浏览器 API,node 里 import 就炸。
//   所以这里做的是"源码提取"——从 chat.js 文本里把函数定义抠出来,拼成一段
//   可 eval 的代码在纯函数沙箱里加载。这仍然是**测真实实现**,不是复刻一份。
//   抠不出来就硬失败(退出码 2),绝不退化成"假测试"。
//
// 运行:
//   node app/frontend/tests/md_render.test.mjs              # 全部用例
//   node app/frontend/tests/md_render.test.mjs --regression # 只跑回归组
//
// 退出码:0 = 目标组全过;1 = 有用例失败;2 = 无法加载被测函数(环境/源码问题)。
//
// 用例分两类:
//   kind='new'        → 父会话正在给 md() 加的新能力(表格/有序列表/嵌套列表/
//                       分隔线/链接)。改 md() 之前跑,预期是失败的。
//   kind='regression' → md() 现有能力(代码块/行内代码/粗斜体/标题/引用/
//                       引用角标/XSS 防护/thinking 块)。**任何时候都必须全过**,
//                       失败 = 红线回归。

import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import { UTIL_JS } from './helpers/load-util.mjs';

const HERE = dirname(fileURLToPath(import.meta.url));
// MD_SRC 可以指到别处的 chat.js，用来验证用例本身有效：
//   git show HEAD:app/frontend/js/chat.js > /tmp/old.js
//   MD_SRC=/tmp/old.js node app/frontend/tests/md_render.test.mjs
const CHAT_JS = process.env.MD_SRC || join(HERE, '..', 'js', 'chat.js');

// ============================================================
// 1. 源码扫描器：从 chat.js 文本里提取函数定义
// ============================================================

/** 跳过字符串字面量（含转义）。返回结束引号之后的位置。 */
function skipString(src, i, quote) {
  let j = i + 1;
  while (j < src.length) {
    if (src[j] === '\\') { j += 2; continue; }
    if (src[j] === quote) return j + 1;
    j++;
  }
  return src.length; // 未闭合
}

function skipLineComment(src, i) {
  const nl = src.indexOf('\n', i);
  return nl === -1 ? src.length : nl + 1;
}

function skipBlockComment(src, i) {
  const end = src.indexOf('*/', i + 2);
  return end === -1 ? src.length : end + 2;
}

/** 跳过正则字面量。找不到合法结尾就返回 i（调用方按除号处理）。 */
function skipRegex(src, i) {
  let j = i + 1;
  let inClass = false;
  while (j < src.length) {
    const c = src[j];
    if (c === '\\') { j += 2; continue; }
    if (c === '\n') return i; // 换行 → 说明这不是正则
    if (inClass) { if (c === ']') inClass = false; j++; continue; }
    if (c === '[') { inClass = true; j++; continue; }
    if (c === '/') { j++; while (j < src.length && /[a-z]/.test(src[j])) j++; return j; }
    j++;
  }
  return i;
}

const REGEX_OK_PREV = new Set(['(', ',', '=', ':', '[', '!', '&', '|', '?', '{', '}', ';', '+', '-', '*', '%', '^', '~', '<', '>', '\n', '']);
const REGEX_OK_WORD = /^(return|typeof|instanceof|in|of|new|delete|void|case|do|else|yield|await)$/;

/** 从 open（'{' 或 '('）开始做括号配对，跳过字符串/注释/正则。-1 = 不配对。 */
function matchBracket(src, open, lo, hi) {
  let depth = 0, i = open, prev = '';
  while (i < src.length) {
    const c = src[i];
    if (c === '/' && src[i + 1] === '/') { i = skipLineComment(src, i); continue; }
    if (c === '/' && src[i + 1] === '*') { i = skipBlockComment(src, i); continue; }
    if (c === '"' || c === "'" || c === '`') { i = skipString(src, i, c); prev = c; continue; }
    if (c === '/' && (REGEX_OK_PREV.has(prev) || REGEX_OK_WORD.test(prev))) {
      const j = skipRegex(src, i);
      if (j > i) { i = j; prev = '/'; continue; }
    }
    if (c === lo) depth++;
    else if (c === hi) { depth--; if (depth === 0) return i; }
    if (!/\s/.test(c)) prev = c;
    i++;
  }
  return -1;
}

const skipWs = (src, i) => { while (i < src.length && /\s/.test(src[i])) i++; return i; };
const isIdentChar = (c) => !!c && /[\w$]/.test(c);

/** 从常量初始值起点扫到语句末尾（深度 0 的 `;` 或换行）。找不到返回 -1。 */
function endOfStatement(src, i) {
  let depth = 0, j = i, prev = '';
  while (j < src.length) {
    const c = src[j];
    if (c === '/' && src[j + 1] === '/') { j = skipLineComment(src, j); continue; }
    if (c === '/' && src[j + 1] === '*') { j = skipBlockComment(src, j); continue; }
    if (c === '"' || c === "'" || c === '`') { j = skipString(src, j, c); prev = c; continue; }
    if (c === '/' && (REGEX_OK_PREV.has(prev) || REGEX_OK_WORD.test(prev))) {
      const k = skipRegex(src, j);
      if (k > j) { j = k; prev = '/'; continue; }
    }
    if (c === '(' || c === '[' || c === '{') depth++;
    else if (c === ')' || c === ']' || c === '}') { if (depth === 0) return -1; depth--; }
    else if (depth === 0 && c === ';') return j;
    else if (depth === 0 && c === '\n') return j - 1;
    if (!/\s/.test(c)) prev = c;
    j++;
  }
  return -1;
}

/**
 * 扫描出所有函数定义。支持两种形态:
 *   function NAME(...) { ... }          → 语句，函数声明
 *   const NAME = function (...) { ... }  /  const NAME = (...) => { ... }
 * 同名只保留第一次出现，避免在 eval 作用域里产生重复声明语法错误。
 */
function scanDefs(src) {
  const defs = [];            // { name, code }
  const seen = new Map();     // name -> 'fn' | 'const'
  let i = 0, prev = '';

  const take = (name, code) => {
    if (seen.has(name)) return true; // 已收录 → 跳过重复
    seen.set(name, 'fn');
    defs.push({ name, code });
    return true;
  };

  while (i < src.length) {
    const c = src[i];
    if (c === '/' && src[i + 1] === '/') { i = skipLineComment(src, i); continue; }
    if (c === '/' && src[i + 1] === '*') { i = skipBlockComment(src, i); continue; }
    if (c === '"' || c === "'" || c === '`') { i = skipString(src, i, c); prev = c; continue; }
    if (c === '/') {
      if (REGEX_OK_PREV.has(prev) || REGEX_OK_WORD.test(prev)) {
        const j = skipRegex(src, i);
        if (j > i) { i = j; prev = '/'; continue; }
      }
      prev = '/'; i++; continue;
    }

    // const/let/var NAME = ...
    if (c === 'c' || c === 'l' || c === 'v') {
      const m = /^(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*/.exec(src.slice(i));
      if (m && !isIdentChar(src[i - 1]) && !seen.has(m[1])) {
        const j = i + m[0].length;
        // 形态 A: = function (...) { }
        if (src.startsWith('function', j) && !isIdentChar(src[j - 1])) {
          const p = src.indexOf('(', j);
          const pEnd = p === -1 ? -1 : matchBracket(src, p, '(', ')');
          const b = pEnd === -1 ? -1 : skipWs(src, pEnd + 1);
          if (b !== -1 && src[b] === '{') {
            const bEnd = matchBracket(src, b, '{', '}');
            if (bEnd !== -1) {
              seen.set(m[1], 'const');
              defs.push({ name: m[1], code: src.slice(i, bEnd + 1) });
              i = bEnd + 1; prev = '}'; continue;
            }
          }
        }
        // 形态 B: = (...) => { }
        if (src[j] === '(') {
          const pEnd = matchBracket(src, j, '(', ')');
          if (pEnd !== -1) {
            const a = skipWs(src, pEnd + 1);
            if (src[a] === '=' && src[a + 1] === '>') {
              const b = skipWs(src, a + 2);
              if (src[b] === '{') {
                const bEnd = matchBracket(src, b, '{', '}');
                if (bEnd !== -1) {
                  seen.set(m[1], 'const');
                  defs.push({ name: m[1], code: src.slice(i, bEnd + 1) });
                  i = bEnd + 1; prev = '}'; continue;
                }
              }
            }
          }
        }
        // 形态 C: = 任意简单字面量（正则 / 字符串 / 数组 / 对象…）——md() 的辅助常量
        if (src[j] !== '(' && !src.startsWith('function', j)) {
          const end = endOfStatement(src, j);
          if (end !== -1) {
            seen.set(m[1], 'const');
            defs.push({ name: m[1], code: src.slice(i, end + 1) });
            i = end + 1; prev = ';'; continue;
          }
        }
      }
    }

    // function NAME(...) { ... }（注意带上可能存在的 async 前缀，否则 await 会语法错）
    if (src.startsWith('function', i) && !isIdentChar(src[i - 1]) && !isIdentChar(src[i + 8])) {
      let fnStart = i;
      for (let k = i - 1; k >= 0 && /\s/.test(src[k]); k--) {
        if (src.slice(k - 4, k) === 'async' && !isIdentChar(src[k - 5])) { fnStart = k - 4; break; }
      }
      let j = i + 8;
      while (j < src.length && /\s/.test(src[j])) j++;
      if (src[j] === '*') { while (j < src.length && /\s/.test(src[j])) j++; }
      const m = /^[A-Za-z_$][\w$]*/.exec(src.slice(j));
      if (m && !seen.has(m[0])) {
        const p = src.indexOf('(', j + m[0].length);
        if (p !== -1) {
          const pEnd = matchBracket(src, p, '(', ')');
          const b = pEnd === -1 ? -1 : skipWs(src, pEnd + 1);
          if (b !== -1 && src[b] === '{') {
            const bEnd = matchBracket(src, b, '{', '}');
            if (bEnd !== -1) { take(m[0], src.slice(fnStart, bEnd + 1)); i = bEnd + 1; prev = '}'; continue; }
          }
        }
      }
    }

    if (!/\s/.test(c)) prev = c;
    i++;
  }
  return defs;
}

/** 最小沙箱：md() 本身不碰 DOM，但提取到的相邻函数可能引用这些全局。 */
function makeStub(name) {
  return new Proxy(function () {}, {
    get(_t, prop) {
      if (prop === Symbol.toPrimitive || prop === 'toString') return () => `[stub ${name}]`;
      if (prop === Symbol.iterator) return undefined;
      if (prop === 'then') return undefined; // 别让 await/Promise 语义误判
      return makeStub(`${name}.${String(prop)}`);
    },
    set() { return true; },
    apply() { return makeStub(`${name}()`); },
    has() { return true; },
  });
}

const JS_KEYWORDS = new Set(['if', 'else', 'for', 'while', 'do', 'return', 'function', 'const', 'let',
  'var', 'new', 'typeof', 'instanceof', 'in', 'of', 'this', 'null', 'true', 'false', 'void',
  'delete', 'switch', 'case', 'break', 'continue', 'try', 'catch', 'finally', 'throw', 'class',
  'extends', 'super', 'yield', 'await', 'async', 'get', 'set', 'static', 'import', 'export', 'default']);

/** 收集一段代码里出现的标识符（粗粒度：宁可多拉，不要漏拉）。 */
function identifiersIn(code) {
  const out = new Set();
  for (const m of code.match(/[A-Za-z_$][\w$]*/g) || []) {
    if (!JS_KEYWORDS.has(m)) out.add(m);
  }
  return out;
}

function loadMd() {
  const src = readFileSync(CHAT_JS, 'utf8');
  const all = [...scanDefs(UTIL_JS), ...scanDefs(src)];

  // 逐个做语法体检：像 `function f(){ await x }`（原本是 async 的，抠出来丢了 async）
  // 这种抠坏了的片段直接丢掉，不要让一颗老鼠屎坏掉整个 eval 作用域。
  const defs = all.filter((d) => {
    try { new Function(d.code + '\n;'); return true; } catch { return false; }
  });
  const dropped = all.length - defs.length;

  const byName = new Map(defs.map((d) => [d.name, d]));
  for (const req of ['md', 'escapeHtml']) {
    if (!byName.has(req)) {
      throw new Error(
        `无法在 node 中加载被测函数:chat.js 里没扫到可用的 \`${req}\`。\n` +
        `  扫到 ${all.length} 个定义（语法体检通过 ${defs.length} 个，丢弃 ${dropped} 个）。\n` +
        `  md() 可能被重命名/换了写法,或者源码结构变了 —— 这是加载器要跟着改的信号,不要绕过。`
      );
    }
  }

  // 只把 md() 真正引用到的定义拉进 eval 作用域（依赖闭包）。
  const need = new Set(['md', 'escapeHtml']);
  for (let changed = true; changed;) {
    changed = false;
    for (const n of [...need]) {
      const d = byName.get(n);
      if (!d) continue;
      for (const id of identifiersIn(d.code)) {
        if (byName.has(id) && !need.has(id)) { need.add(id); changed = true; }
      }
    }
  }
  const missing = ['md', 'escapeHtml', ...need]
    .flatMap((n) => (byName.get(n) ? [] : [n]));
  if (missing.length) {
    throw new Error(`无法在 node 中加载被测函数:缺少定义 ${missing.join(', ')}`);
  }

  const body = [...need].map((n) => byName.get(n).code).join('\n\n');
  const globals = ['document', 'window', 'fetch', 'hljs', 'localStorage', 'sessionStorage',
    'navigator', 'setTimeout', 'clearTimeout', 'setInterval', 'clearInterval', 'console', 'EventSource'];
  const factory = new Function(...globals, `${body}\n;return md;`);
  return { md: factory(...globals.map(makeStub)), count: need.size, scanned: all.length, dropped, src };
}

// ============================================================
// 2. 迷你断言框架
// ============================================================

const cases = [];
const test = (group, kind, name, run) => cases.push({ group, kind, name, run });

const clip = (s, n = 240) => {
  const v = String(s == null ? '' : s).replace(/\n/g, '\\n');
  return v.length > n ? v.slice(0, n) + `…(共 ${v.length} 字符)` : v;
};

class Fail extends Error {}
function ok(cond, msg) { if (!cond) throw new Fail(msg); }
function has(out, needle, why) {
  ok(out.includes(needle), `${why}\n    期望包含: ${clip(needle)}\n    实际输出: ${clip(out)}`);
}
function hasRe(out, re, why) {
  ok(re.test(out), `${why}\n    期望匹配: ${re}\n    实际输出: ${clip(out)}`);
}
function lacks(out, needle, why) {
  ok(!out.includes(needle), `${why}\n    期望不包含: ${clip(needle)}\n    实际输出: ${clip(out)}`);
}
function lacksRe(out, re, why) {
  ok(!re.test(out), `${why}\n    期望不匹配: ${re}\n    实际输出: ${clip(out)}`);
}
const openTags = (s, tag) => (s.match(new RegExp(`<${tag}(?:\\s[^>]*)?>`, 'g')) || []).length;
const closeTags = (s, tag) => (s.match(new RegExp(`</${tag}>`, 'g')) || []).length;
/** 「不能产生残缺 HTML」= 开闭标签必须配平 */
function balanced(out, tags, why) {
  for (const t of tags) {
    const o = openTags(out, t), c = closeTags(out, t);
    ok(o === c, `${why}:<${t}> 开 ${o} 个 / 闭 ${c} 个，HTML 残缺\n    实际输出: ${clip(out)}`);
  }
}
const tdBodies = (out) => [...out.matchAll(/<td[^>]*>([\s\S]*?)<\/td>/g)].map((m) => m[1]);

// ============================================================
// 3. 用例
// ============================================================

// ---------- 表格（核心新增能力）----------

test('表格', 'new', '标准 GFM 表格 → table/thead/th/tbody/td', () => {
  const out = md([
    '| 指标 | 说明 |',
    '| --- | --- |',
    '| 准确率 | 92% |',
    '| 召回率 | 88% |',
  ].join('\n'));
  for (const t of ['table', 'thead', 'tbody', 'th', 'td']) has(out, `<${t}`, `缺少 <${t}>`);
  has(out, '</thead>', 'thead 未闭合');
  has(out, '</tbody>', 'tbody 未闭合');
  balanced(out, ['table', 'thead', 'tbody', 'tr', 'th', 'td'], '表格 HTML');
  ok(openTags(out, 'th') >= 2, `表头应有 2 个 <th>，实际 ${openTags(out, 'th')}\n    实际输出: ${clip(out)}`);
  has(out, '准确率', '表头文字丢失');
  has(out, '92%', '单元格内容丢失');
  lacks(out, '---', '分隔行 |---|---| 被当正文吐出来了');
});

test('表格', 'new', '对齐标记 :--- / ---: / :---: 不吞表格', () => {
  const out = md([
    '| 左 | 中 | 右 |',
    '| :--- | :---: | ---: |',
    '| a | b | c |',
  ].join('\n'));
  has(out, '<table', '表格被吞掉了');
  ok(openTags(out, 'th') >= 3, `表头应有 3 个 <th>，实际 ${openTags(out, 'th')}\n    实际输出: ${clip(out)}`);
  ok(openTags(out, 'td') >= 3, `应有数据单元格，实际 ${openTags(out, 'td')}\n    实际输出: ${clip(out)}`);
  for (const s of ['左', '中', '右', 'a', 'b', 'c']) has(out, s, `内容 ${s} 丢失`);
  lacks(out, ':---', '对齐分隔行残留');
  lacks(out, '---:', '对齐分隔行残留');
  balanced(out, ['table', 'thead', 'tbody', 'tr', 'th', 'td'], '对齐表格 HTML');
});

test('表格', 'new', '单元格内含行内代码 → <code>', () => {
  const out = md([
    '| 语法 | 说明 |',
    '| --- | --- |',
    '| `md(text)` | 渲染入口 |',
  ].join('\n'));
  has(out, '<table', '表格被吞掉了');
  const cells = tdBodies(out);
  ok(cells.some((c) => c.includes('<code>')),
    `单元格内没有 <code>\n    单元格: ${JSON.stringify(cells)}\n    实际输出: ${clip(out)}`);
  ok(cells.some((c) => c.includes('md(text)')),
    `单元格内代码文字丢失\n    单元格: ${JSON.stringify(cells)}`);
});

test('表格', 'new', '单元格内含粗体 → <strong>', () => {
  const out = md([
    '| 项 | 权重 |',
    '| --- | --- |',
    '| 检索 | **高** |',
  ].join('\n'));
  has(out, '<table', '表格被吞掉了');
  const cells = tdBodies(out);
  ok(cells.some((c) => c.includes('<strong>') && c.includes('高')),
    `单元格内没有 <strong>高</strong>\n    单元格: ${JSON.stringify(cells)}\n    实际输出: ${clip(out)}`);
});

test('表格', 'new', '★ 代码块内的 |---| 不能被当成表格', () => {
  const out = md([
    '```markdown',
    '| 指标 | 说明 |',
    '| --- | --- |',
    '| a | b |',
    '```',
  ].join('\n'));
  lacks(out, '<table', '代码块里的表头行被当表格解析了');
  lacks(out, '<td', '代码块里的数据行被当表格解析了');
  has(out, '<pre><code', '代码块没了');
  has(out, '| --- | --- |', '代码块内容被破坏');
  has(out, '| 指标 | 说明 |', '代码块内容被破坏');
  has(out, '| a | b |', '代码块内容被破坏');
  has(out, '</code></pre>', '代码块未闭合');
});

test('表格', 'new', '表格前后的普通段落不被吞', () => {
  const out = md(['前置段落', '', '| A | B |', '| --- | --- |', '| 1 | 2 |', '', '后置段落'].join('\n'));
  has(out, '<table', '表格被吞掉了');
  balanced(out, ['table', 'thead', 'tbody', 'tr', 'th', 'td'], '表格 HTML');
  has(out, '前置段落', '前段落丢失');
  has(out, '后置段落', '后段落丢失');
  const p = out.indexOf('前置段落'), t = out.indexOf('<table'), q = out.indexOf('后置段落');
  ok(p < t, '前置段落被吞进表格里了');
  ok(out.indexOf('</table>') < q, '后置段落被吞进表格里了');
  hasRe(out, /<p[^>]*>[\s\S]*前置段落[\s\S]*<\/p>/, '前段落没有 <p> 包裹');
  hasRe(out, /<p[^>]*>[\s\S]*后置段落[\s\S]*<\/p>/, '后段落没有 <p> 包裹');
});

test('表格', 'new', '列数不齐（少列/多列）不崩、HTML 不残缺', () => {
  let out;
  ok(true, '');
  out = md([
    '| a | b | c |',
    '| --- | --- | --- |',
    '| 1 | 2 |',
    '| 1 | 2 | 3 | 4 |',
  ].join('\n'));
  has(out, '<table', '表格被吞掉了');
  ok(openTags(out, 'tr') >= 3, `应有表头+2 行共 3 个 <tr>，实际 ${openTags(out, 'tr')}\n    实际输出: ${clip(out)}`);
  balanced(out, ['table', 'thead', 'tbody', 'tr', 'th', 'td'], '列数不齐的表格 HTML');
  for (const cell of tdBodies(out)) {
    ok(!cell.includes('|'), `单元格残留了裸竖线: ${clip(cell)}\n    实际输出: ${clip(out)}`);
  }
});

// ---------- 其余新增能力 ----------

test('新增', 'new', '有序列表 1. / 2. / 3. → <ol><li>', () => {
  const out = md(['1. 第一步', '2. 第二步', '3. 第三步'].join('\n'));
  has(out, '<ol', '没有 <ol>');
  ok(openTags(out, 'li') >= 3, `应有 3 个 <li>，实际 ${openTags(out, 'li')}\n    实际输出: ${clip(out)}`);
  for (const s of ['第一步', '第二步', '第三步']) has(out, s, `条目 ${s} 丢失`);
  balanced(out, ['ol', 'li'], '有序列表 HTML');
});

test('新增', 'new', '嵌套列表（- 下缩进 2 空格的 -）', () => {
  const out = md(['- 外层', '  - 内层', '  - 内层二'].join('\n'));
  has(out, '<ul', '没有 <ul>');
  ok(openTags(out, 'ul') >= 2, `嵌套应产生 2 个 <ul>，实际 ${openTags(out, 'ul')}\n    实际输出: ${clip(out)}`);
  balanced(out, ['ul', 'li'], '嵌套列表 HTML');
  hasRe(out, /<li[^>]*>(?:(?!<\/li>)[\s\S])*<ul[\s\S]*<\/ul>(?:(?!<\/li>)[\s\S])*<\/li>/,
    '内层 <ul> 没有嵌在外层 <li> 里（是并列而非嵌套）');
  has(out, '内层', '内层条目丢失');
});

test('新增', 'new', '分隔线 --- → <hr>', () => {
  const out = md(['上文', '', '---', '', '下文'].join('\n'));
  has(out, '<hr', '没有 <hr>');
  has(out, '上文', '上文丢失');
  has(out, '下文', '下文丢失');
});

test('新增', 'new', '分隔线 *** → <hr>', () => {
  const out = md(['上文', '', '***', '', '下文'].join('\n'));
  has(out, '<hr', '没有 <hr>');
  has(out, '上文', '上文丢失');
  has(out, '下文', '下文丢失');
});

test('新增', 'new', '链接 [文字](https://example.com) → <a href>', () => {
  const out = md('见 [示例站](https://example.com) 了解更多。');
  hasRe(out, /<a[^>]*href="https:\/\/example\.com"[^>]*>/, '没有生成带 href 的 <a>');
  has(out, '示例站', '链接文字丢失');
});

// ---------- 回归（现有能力，任何时候都必须全过）----------

test('回归', 'regression', 'fenced 代码块 + 语言标签 + .code-block', () => {
  const out = md('```python\nprint(1)\n```');
  has(out, 'class="code-block"', '.code-block 容器丢失');
  has(out, 'class="code-lang"', '语言标签丢失');
  has(out, '>python<', '语言标签内容错误');
  has(out, 'class="hljs language-python"', 'hljs class 丢失');
  has(out, 'print(1)', '代码内容丢失');
  has(out, '</code></pre>', '代码块未闭合');
});

test('回归', 'regression', '行内代码', () => {
  has(md('调用 `md(text)` 渲染'), '<code>md(text)</code>', '行内代码丢失');
  has(md('比较 `a < b` 表达式'), '<code>a &lt; b</code>', '行内代码转义错误');
});

test('回归', 'regression', '粗体 / 斜体', () => {
  has(md('这是**粗体**文本'), '<strong>粗体</strong>', '粗体丢失');
  has(md('这是*斜体*文本'), '<em>斜体</em>', '斜体丢失');
});

test('回归', 'regression', '标题 h1 / h2 / h3', () => {
  has(md('# 标题一'), '<h1>标题一</h1>', 'h1 丢失');
  has(md('## 标题二'), '<h2>标题二</h2>', 'h2 丢失');
  has(md('### 标题三'), '<h3>标题三</h3>', 'h3 丢失');
});

test('回归', 'regression', '引用 blockquote', () => {
  has(md('> 引用内容'), '<blockquote>引用内容</blockquote>', 'blockquote 丢失');
});

// ⚠⚠ 2026-10-03 契约变更：引用角标改为**显式开启**（`md(text, {citations:true})`）。
//
// 之前 `[n]` → 角标是无条件替换，而 md() 被通用地挂在 window.md 上，
// 论文全文面板和技能结果块都用它渲染。于是论文正文里
// `As shown in [3]` 这种**参考文献标准写法**被渲成可点的引用角标，
// 点开弹窗写「要么模型自己编了引用」—— **模型根本没参与**。
// 技能块更糟：它拿同屏上一条聊天气泡的 sources，弹出毫不相干的论文。
//
// 这条判据现在断**两个方向**（原来只断开启侧，等于没守住关闭侧）：
test('回归', 'regression', '引用角标 [1] → .citation（显式开启时）', () => {
  const out = md('见 [1] 与 [2] 两处', { citations: true });
  ok(openTags(out, 'a') >= 2, `应有 2 个引用链接，实际 ${openTags(out, 'a')}\n    实际输出: ${clip(out)}`);
  has(out, 'class="citation"', '.citation class 丢失');
  has(out, 'href="#ref-1"', 'ref-1 链接丢失');
  has(out, 'href="#ref-2"', 'ref-2 链接丢失');
  has(out, '[1]', '角标文字丢失');
});

test('回归', 'regression', '不开启时 [n] 必须保持普通文字（论文全文的参考文献写法）', () => {
  // 论文正文 `As shown in [3]` 走的就是默认路径。
  // 若这里被渲成角标，点开就会弹「模型自己编了引用」——
  // 而模型根本没参与，界面在替论文文本背书说谎。
  //
  // ⚠ 每条只断言**它自己那个**编号：早先写成「三条输入每条都断言
  //   [1][2][3][12] 全在」，那是判据自己写错 —— `As shown in [3]`
  //   本来就不含 `[1]`，于是判据永远红，且红的理由与被测行为无关。
  const CASES = [
    ['As shown in [3]', '[3]'],
    ['引用 [1] 与 [2]', '[1]'],
    ['扩散模型 [12] 的效果', '[12]'],
  ];
  for (const [src, keep] of CASES) {
    const out = md(src);
    has(out, keep, `方括号编号被吃掉: ${clip(out)}`);
    ok(openTags(out, 'a') === 0,
      `不该出现任何链接，实际 ${openTags(out, 'a')}\n    输入: ${src}\n    实际输出: ${clip(out)}`);
    ok(!/class="citation"/.test(out),
      `不该被渲成引用角标\n    输入: ${src}\n    实际输出: ${clip(out)}`);
  }
  // 显式开启时同一段文字**仍然**要变角标（两侧都守住）
  const on = md('As shown in [3]', { citations: true });
  has(on, 'class="citation"', '显式开启后角标没生效');
});

// 注意只测 <thinking>…</thinking>（chat.js 注释与实现里写明的既有契约）。
// <think>…</think> 短标签是后来才加的行为，不属于回归基线，不在这里断言。
test('回归', 'regression', '<thinking> 折叠块', () => {
  const out = md('<thinking>\n先分析一下\n</thinking>\n最终答案');
  has(out, 'class="thinking-block"', 'thinking 块丢失');
  has(out, '<summary>', 'summary 丢失');
  has(out, 'class="thinking-content"', 'thinking-content 丢失');
});

// 2026-09-30 补：原来只认 <thinking>，而 MiniMax / Qwen 行内吐的是 <think>
// （少个 ing）→ 正则永不命中，思考以字面量糊在正文里。现在两种都认。
test('新能力', 'new', '<think> 短标签也折叠（原来完全不生效）', () => {
  const out = md('<think>\n先分析一下\n</think>\n最终答案');
  has(out, 'class="thinking-block"', '<think> 块没被折叠');
  has(out, 'class="thinking-content"', 'thinking-content 丢失');
  has(out, '先分析一下', '思考内容丢了');
  lacks(out, '&lt;think&gt;', '思考标签漏成了字面量 —— 说明正则没命中');
  has(out, '最终答案', '正文丢了');
});

// 两种标签混排时不能交叉配对（`<think>A<thinking>` 被当成一对会吞掉正文）
test('新能力', 'new', '两种标签混排不交叉配对', () => {
  const out = md('<think>AAA</think>正文BBB');
  has(out, 'AAA', '思考内容丢失');
  has(out, '正文BBB', '正文丢失');
  lacks(out, '&lt;think&gt;', '思考标签漏成字面量');
});

test('回归', 'regression', 'XSS：<script> 与 "><img onerror=x> 必须转义', () => {
  const a = md('<script>alert(1)</script>');
  lacksRe(a, /<\s*script/i, '输出了未转义的 <script>');
  has(a, '&lt;script&gt;', '未做 HTML 转义');
  has(a, 'alert(1)', '正文内容丢失');

  // 注意:escapeHtml 只转义 & < > " ' ,所以 "onerror=" 这个子串必然还会出现在
  // 转义后的文本里。真正要断言的是"没有未转义的标签/事件属性",而不是
  // "字符串 onerror= 消失"——后者是个会永远失败的自欺断言。
  const b = md('"><img onerror=x>');
  lacksRe(b, /<\s*img/i, '输出了未转义的 <img>');
  has(b, '&quot;&gt;&lt;img onerror=x&gt;', '属性注入未被转义');
  lacksRe(b.replace(/&lt;img onerror=x&gt;/g, ''), /on[a-z]+\s*=/i,
    '转义文本之外还残留了事件属性');

  lacksRe(md('x" onmouseover="alert(1)'), /onmouseover="alert/, '属性被注入到标签里');
});

// ============================================================
// 4. 跑
// ============================================================

let md;
try {
  const r = loadMd();
  md = r.md;
  console.log(`已从 ${CHAT_JS} 提取并加载 md()（扫描 ${r.scanned} 个定义，`
    + `丢弃 ${r.dropped} 个抠坏的，实际注入 ${r.count} 个）\n`);
} catch (e) {
  console.error('加载失败：' + e.message);
  if (process.env.MD_DEBUG) console.error(e.stack);
  process.exit(2);
}

const onlyRegression = process.argv.includes('--regression');
const run = cases.filter((c) => (onlyRegression ? c.kind === 'regression' : true));

let pass = 0, failNew = 0, failReg = 0;
let lastGroup = null;

for (const c of run) {
  if (c.group !== lastGroup) { console.log(`── ${c.group} ──`); lastGroup = c.group; }
  try {
    c.run();
    pass++;
    console.log(`  ✓ ${c.name}`);
  } catch (e) {
    const reg = c.kind === 'regression';
    if (reg) failReg++; else failNew++;
    console.log(`  ✗ ${c.name}  [${reg ? '回归失败（红线）' : '功能未实现'}]`);
    console.log(`      ${e.message.split('\n').join('\n      ')}`);
    if (!(e instanceof Fail)) console.log(`      非断言异常: ${e && e.stack}`);
  }
}

const newTotal = run.filter((c) => c.kind === 'new').length;
const regTotal = run.filter((c) => c.kind === 'regression').length;
console.log(`\n通过 ${pass} / ${run.length}`);
console.log(`  新增能力 : ${newTotal - failNew} 通过 / ${newTotal}`
  + (failNew ? `（失败 ${failNew} = md() 未实现或实现有误）` : '（全通过）'));
console.log(`  回归能力 : ${regTotal - failReg} 通过 / ${regTotal}` + (failReg ? `  ← 红线！${failReg} 个回归失败` : '  ✅ 全过'));

process.exit(failNew + failReg > 0 ? 1 : 0);
