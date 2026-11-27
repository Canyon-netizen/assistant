#!/usr/bin/env node
// app/frontend/tests/web_search_started.test.mjs
//
// 被测对象：app/frontend/js/chat.js 里 SSE 分发对 `web_search_started` 的处理
//
// 为什么钉（实测数据，不是推测）：
//   `start` 到第一条 delta 之间实测有 **10.9 秒**死等，而那段时间界面上
//   只有一个闪烁光标 —— 用户分不出是在等模型还是在等网络。
//   逐段拆开：论文检索 0.63s / LLM 首条增量 0.89s / **联网搜索 8.01s 后报错**
//   （arxiv 源对长中文查询会撞满 8 秒超时）。
//
//   ⇒ 后端在那个阻塞步骤**之前**先发 `web_search_started`。
//     这个文件钉住「前端真的处理了它」——
//     载荷算对了但从没被投递过，是本项目反复踩的同一族坑
//     （chat.py 里那句「载荷对、投递缺」说的就是这个）。
//
// ⚠ 这条是**源码形态**检查，不是真执行。
//   同目录 `web_search_skip.test.mjs` 能切出独立函数真渲染，
//   而这一段是内联在 SSE 分发链里的分支，切不出来 ——
//   所以这里只钉「分支在、且它把等待状态显示出来了」。
//   渲染效果的真实验证要看真机。
//
// ⚠ 查源码形态前**必须先剥注释**：本文件对应的实现里有一段注释
//   逐字写了 `web_search_started`，不剥会自己判自己绿。
//
// 运行：node app/frontend/tests/web_search_started.test.mjs

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const HERE = dirname(fileURLToPath(import.meta.url));
const CHAT_JS = join(HERE, '..', 'js', 'chat.js');

const RAW = readFileSync(CHAT_JS, 'utf8');
// 只剥**整行都是注释**的行；不做行内字符串/正则感知（那会多出一整层引号转义出错面）
const SRC = RAW.replace(/^[ \t]*\/\/[^\n]*$/gm, '');

function branchOf(eventType) {
  const start = SRC.indexOf(`msg.type === '${eventType}'`);
  assert.ok(start >= 0, `SSE 分发里没有 ${eventType} 的分支`);
  // ⚠ 原来这里截的是**固定 420 字符窗口**。那是个与代码结构无关的魔数，
  //   往 delta 分支里插十来行（比如 2026-10-06 加的「首字延迟实时提示」）
  //   就把 `contentEl.innerHTML` 顶出窗口，判据立刻报
  //   「delta 分支不再重写气泡」—— 而那句话明明还在，一行没删。
  //   ⇒ 红的不是产品，是这个魔数。改成扫到**下一个分支**为止。
  const next = SRC.indexOf("else if (msg.type ===", start + 1);
  const end = next > 0 ? next : Math.min(SRC.length, start + 4000);
  return SRC.slice(start, end);
}

test('web_search_started 必须被前端处理', () => {
  const b = branchOf('web_search_started');
  assert.match(
    b,
    /stream-stage/,
    '处理了事件却没渲染任何等待态 —— 那等于白加这个事件');
});

test('等待态必须真的写出一句人话', () => {
  const b = branchOf('web_search_started');
  const m = b.match(/streamStage\s*=\s*'([^']*)'/);
  assert.ok(m, '没有给 streamStage 赋一句说明');
  assert.ok(m[1].trim().length > 0, '等待态说明是空字符串，界面上还是什么都没有');
  // 说明里要说得清「在等什么」，而不是一个「加载中」
  assert.match(m[1], /联网|检索|搜索/, `说明没点明在等联网：${m[1]}`);
});

test('等待态不能被后来的 delta 永久留在正文里', () => {
  // delta 分支会把 contentEl 整个重写掉；这里钉住「确实会重写」，
  // 否则说明会粘在正式回答上方
  const b = branchOf('delta');
  assert.match(b, /contentEl\.innerHTML/, 'delta 分支不再重写气泡，等待态会残留');
});

test('负控：对照事件确实有分支（防本文件自己恒绿）', () => {
  // 如果下面这个都不成立，说明 branchOf 的匹配方式坏了
  assert.ok(branchOf('web_search_warning').length > 0);
  assert.throws(() => branchOf('根本不存在的事件类型'));
});
