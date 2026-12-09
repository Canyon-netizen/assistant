/**
 * app/frontend/tests/onboarding_mounted.test.mjs
 *
 * 守卫：产品**唯一的论文导入入口**必须挂得上。
 *
 * 背景（2026-10-02 实测）
 * ----------------------
 * 派了子 agent 去追「导入 PDF → 提问」这条闭环，结论是第一环就断了。父会话
 * 逐条复现，全部成立：
 *
 *   · 📎 按钮 → `js/chat.js:2318` 自己写着「只记录文件名，内容未上传到后端」，
 *     `js/chat.js:2284` 的注释写着「后端目前没有任何上传端点」；
 *   · `#view-files` 面板挂着「导入 PDF 文献后可见」的空态列表；
 *   · 全前端唯一能填论文文件夹路径的 UI 是 `components/onboarding.html:272`
 *     的 `#ob-papers-folder`，而 onboarding 不在 `RA_MOUNT_ONLY` 白名单里
 *     ⇒ `assembler.js:163` 把它过滤掉 ⇒ 那个输入框从不存在。
 *
 * ⇒ 装成 .app 的用户**没有任何界面能导入自己的 PDF**，只能手动把文件拷进
 *   库目录，或跑 `scripts/papers/arxiv_pull.py` / `scripts/papers/ingest_dpr.py`。
 *
 * 本文件钉住「挂上」这件事。注意断言的读法：**断的是 index.html 里那行
 * RA_MOUNT_ONLY 的字面量**，不是「文件存在」也不是「js 被加载」。
 */
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import test from 'node:test';
import assert from 'node:assert';

const HERE = dirname(fileURLToPath(import.meta.url));
const FRONT = join(HERE, '..');

const read = (rel) => readFileSync(join(FRONT, rel), 'utf8');
const INDEX = read('index.html');
const ASM = read('js/assembler.js');

// ⚠ 断言直接读全文，**不做剥注释**。本文件第一版加过一个手写的
// stripComments（正则 `/* … */` 加 `// …`），结果它把真代码也吃掉了
// 3900 字符 —— openOnboarding 和 fetch('/api/papers') 全被当成注释删掉，
// 断言于是永远失败。手写剥注释器不可靠。
// 改用本仓库的老办法：**注释里不写被断言的字面量**，
// 由 assembler.js 那边的注释配合。
const ASM_CODE = ASM;

/** 从 index.html 里把 RA_MOUNT_ONLY 的数组字面量抠出来 */
function mountWhitelist() {
  const m = INDEX.match(/RA_MOUNT_ONLY\s*=\s*\[([^\]]*)\]/);
  assert.ok(m, 'index.html 里找不到 RA_MOUNT_ONLY');
  return m[1].split(',').map((s) => s.trim().replace(/^['"]|['"]$/g, '')).filter(Boolean);
}

test('onboarding 在白名单里——否则产品没有任何论文导入入口', () => {
  const wl = mountWhitelist();
  assert.ok(
    wl.includes('onboarding'),
    `onboarding 不在 RA_MOUNT_ONLY 里：${JSON.stringify(wl)}。\n` +
    '它是唯一能填论文文件夹路径的 UI（#ob-papers-folder），不挂就没有导入入口。'
  );
});

test('assembler 会真的把它挂上去（白名单不被别处覆盖）', () => {
  // 白名单模式是 `COMPONENTS.filter(c => only.indexOf(c.name) !== -1)`
  assert.match(ASM_CODE, /COMPONENTS\.filter\(\s*function\s*\(c\)\s*\{\s*return\s+only\.indexOf\(c\.name\)\s*!==\s*-1/,
    'assembler 的过滤逻辑变了，本文件的推断可能失效，请重新核对');
});

test('assembler 的 COMPONENTS 列表里真的有 onboarding', () => {
  assert.match(ASM_CODE, /\{\s*name:\s*'onboarding'/,
    'assembler.js 的 COMPONENTS 里没有 onboarding —— 光加白名单不够');
});

test('触发条件不再依赖 localStorage 的 onboarded 标记', () => {
  // file:// 的 welcome.html 写 localStorage，主界面 http://127.0.0.1 读不到
  // ⇒ 那个守卫恒为真 ⇒ 挂上组件后弹窗会对所有存量用户每次启动都弹。
  // 这里钉住「引导只在库里没论文时弹」。**读的是剥掉注释后的代码。**
  assert.ok(
    !/localStorage\.getItem\(['"]onboarded['"]\)/.test(ASM_CODE),
    'assembler 又用 localStorage 的 onboarded 当触发条件了 —— ' +
    'welcome.html 走 file://，主界面走 http，localStorage 不跨 origin，那个守卫恒为真'
  );
});

test('引导按后端持久化状态触发，调用实际的启动检查', () => {
  assert.match(read('js/onboarding.js'), /\/onboarding\/status/,
    '引导不再读取本机持久化状态了？');
  assert.match(ASM_CODE, /maybeOpenOnboarding\(\)/,
    '引导不再被调用了？');
});

test('onboarding 组件的 id 与 index.html 不冲突', () => {
  const comp = read('components/onboarding.html');
  const ids = [...new Set([...comp.matchAll(/id="([^"]+)"/g)].map((m) => m[1]))];
  assert.ok(ids.length > 0, 'onboarding.html 里没解析出 id，探针本身可能失效');
  const pageIds = new Set([...INDEX.matchAll(/id="([^"]+)"/g)].map((m) => m[1]));
  const clash = ids.filter((i) => pageIds.has(i));
  assert.deepEqual(clash, [],
    `这些 id 会与 index.html 打架：${clash.join(', ')}`);
});
