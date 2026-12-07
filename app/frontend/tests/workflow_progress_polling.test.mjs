/**
 * app/frontend/tests/workflow_progress_polling.test.mjs
 *   —— 工作流**进行中状态轮询**（2026-10-07 新增）
 *
 * ## 为什么有这个
 *
 * `POST /api/workflows/{name}/run` 是**阻塞**的，而实测耗时：
 *     repro_bench 默认配置（dry_run）     27.1s
 *     benchmark_runner 真跑一格（20 题）  ≈ 600s
 *
 * ⇒ 前端在等整个响应时没有任何东西可看。这条空白先是长出了
 *   写死的假百分比（10/25/45%，已于 8e96c82 删掉），
 *   本轮把它换成真通道：后端 0.6s 就回 run_id，之后轮询引擎
 *   每跑完一步真实发布的状态。
 *
 * ## 这个文件守的三条，全部是「不能再说谎」的边界
 *
 *  ① **轮询期间不许出现 100%。** 后端说「在跑」但不知道跑到哪，
 *     给百分比就等于编。终态才允许收成满条。
 *  ② **「查不到」与「没终态」都不是「失败」。** 查状态失败可能是
 *     后端正忙；查不到可能是进程重启过。把「看不到」说成「没了」
 *     是同一族谎报。
 *  ③ **轮询自己不能写文案。** 走位条每秒写同一个 textContent，
 *     两个写者会互相覆盖、用户看到的状态在闪。
 *
 * 运行: node app/frontend/tests/workflow_progress_polling.test.mjs
 */
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import { ensureUtilInContext } from './helpers/load-util.mjs';
const DIR = path.dirname(fileURLToPath(import.meta.url));
const JS = path.join(DIR, '..', 'js', 'workflow-client.js');
const SRC = fs.readFileSync(JS, 'utf8');

// ───────────────────── 工具：剥注释 + 抽函数体 ─────────────────────
//
// ⚠⚠⚠ **必须先剥注释**，否则判据会去扫注释里的文本。
//   本文件第一版没剥，于是 `超时那支…不动宽度` 那条恒红：
//   `_setProgress` 的第一次出现位置在我自己写的一句注释里
//   「(2026-10-07 修：这一支原来调 `_setProgress(..., 100, …)`)」。
//   ⇒ 「函数体里没调过」与「函数体里**注释说**调过」被混为一谈。
//   **同一个洞本会话在三处判据上踩过**（改写 chat 那条、数 _stopIndeterminate、
//   数 cmCancelEdit），所以这里做成公用工具而不是每条判据各剥一次。
//
// ⚠ 抽函数体只按**花括号配平**，不能用 indexOf 到下一个 `}` ——
//   嵌套的 `if (...) { ... }` 会让抽取提前结束，
//   于是「函数体里没写这句话」会被误判成「真写了」。

function stripComments(src) {
  let out = '', inStr = null, esc = false, inLine = false, inBlock = false;
  for (let i = 0; i < src.length; i++) {
    const c = src[i], n = src[i + 1];
    if (inLine) { if (c === '\n') { inLine = false; out += c; } continue; }
    if (inBlock) {
      if (c === '*' && n === '/') { inBlock = false; i++; }
      else if (c === '\n') out += '\n';
      continue;
    }
    if (inStr) {
      out += c;
      if (esc) esc = false;
      else if (c === '\\') esc = true;
      else if (c === inStr) inStr = null;
      continue;
    }
    if (c === '"' || c === "'" || c === '`') { inStr = c; out += c; continue; }
    if (c === '/' && n === '/') { inLine = true; i++; continue; }
    if (c === '/' && n === '*') { inBlock = true; i++; continue; }
    out += c;
  }
  return out;
}

/** 抽函数体，**并且已经剥掉注释** —— 下面所有判据都该用这个。 */
function funcBody(name) {
  const i = SRC.indexOf('function ' + name);
  assert.ok(i >= 0, `源码里找不到 ${name}`);
  const open = SRC.indexOf('{', i);
  let depth = 0, inStr = null, esc = false;
  for (let k = open; k < SRC.length; k++) {
    const c = SRC[k];
    if (esc) { esc = false; continue; }
    if (c === '\\') { esc = true; continue; }
    if (inStr) { if (c === inStr) inStr = null; continue; }
    if (c === '"' || c === "'" || c === '`') { inStr = c; continue; }
    if (c === '{') depth++;
    else if (c === '}') { depth--; if (depth === 0) return stripComments(SRC.slice(open + 1, k)); }
  }
  throw new Error(`${name} 的花括号没配平`);
}

// ═════════════ ① 通道本身必须真的接上 ═════════════

test('必须有查 run 状态的端点', () => {
  assert.match(SRC, /status:\s*\(rid\)\s*=>/, '没有按 run_id 查状态的 API');
  assert.match(SRC, /\/api\/workflows\/runs\/\$\{encodeURIComponent\(rid\)\}/,
    '状态端点路径不对');
});

test('启动请求必须走异步模式并由前端生成 run_id', () => {
  // ⚠ run_id 必须**前端生成**：后端 async 模式 0.6s 就回 run_id，
  //   若等响应才知道，run 早就开始了 —— 而「等待期间」没有句柄可查，
  //   轮询通道就只覆盖了最后那一下。
  assert.match(SRC, /async:\s*1/, '请求没有走 async 模式');
  assert.match(SRC, /run_id:\s*_newRunId\(/,
    'run_id 不是前端生成后回传的 ⇒ 等待期间没有可查的句柄');
});

test('收到 accepted 后真实入口读取运行状态，终态前不显示完成', async () => {
  // 判断真实请求与界面结果，不依赖调用点是否仍内联在 _run 函数体。
  const node = () => ({style:{},classList:{add(){},remove(){}},children:[],textContent:'',
    appendChild(n){this.children.push(n);},querySelector(){return null;},insertAdjacentHTML(){}});
  const bar=node(),text=node(),runner=node(),log=node(),button=node();
  const card={querySelector:sel=>sel==='.wf-progress-fill'?bar:sel==='.wf-progress-text'?text:button,
    querySelectorAll:()=>[]};
  const calls=[]; let polls=0;
  const context=ensureUtilInContext(vm.createContext({window:{},Date,Math,console,CSS:{escape:x=>x},
    setInterval(){return 1;},clearInterval(){},clearTimeout(){},setTimeout(fn){queueMicrotask(fn);return 1;},
    document:{addEventListener(){},createElement:node,querySelector:()=>card,querySelectorAll:()=>[],
      getElementById:id=>id==='wf-runner-probe'?runner:id==='wf-log-probe'?log:null},
    fetch:async(url,options={})=>{
      calls.push(url);
      if(options.method==='POST')return {ok:true,json:async()=>({status:'accepted',run_id:'saved'})};
      assert.equal(url,'/api/workflows/runs/saved');
      assert.notEqual(bar.style.width,'100%','终态返回前不能画完成条');
      const status=++polls===1?'running':'partial';
      return {ok:true,json:async()=>({status,steps:[],elapsed_ms:12})};
    }}));
  vm.runInContext(SRC,context);
  await context.window.WorkflowClient.run('probe');
  assert.equal(polls,2);
  assert.deepEqual(calls,['/api/workflows/probe/run','/api/workflows/runs/saved','/api/workflows/runs/saved']);
  assert.equal(bar.style.width,'100%'); assert.match(text.textContent,/部分完成/);
});

test('轮询判据不许数 _pollRun 出现次数（定义处会补回计数）', () => {
  // 记录上一次踩过的坑：数出现次数区分不出「定义 / 调用点」，
  // 删掉唯一的调用点后定义体本身还会把计数补回来 ⇒ 实得绿。
  const 调用 = SRC.match(/_pollRun\(/g) || [];
  assert.ok(调用.length >= 2,
    `只出现 ${调用.length} 次：定义 1 + 调用至少 1，删掉调用点这条会红`);
});

// ═════════════ ② 轮询期间不许说百分比 ═════════════

test('⚠ 轮询循环体内不许出现 width=100%', () => {
  // 这是本文件最重要的一条。实测当时的写法是每轮 `bar.style.width='100%'`，
  // 而走位条早在进入轮询前就被停掉 ⇒ 整段轮询（可达 10~600s）
  // 是一条**静止的满条**。「还在跑」被画成「100%」——
  // **换了张脸的同一个假进度条**，而且比原来那个更难发现，
  // 因为它看起来像「后端很快就要跑完了」。
  const 体 = funcBody('_pollRun');
  assert.ok(!/style\.width\s*=\s*['"]100%/.test(体),
    '轮询体内把条设成了 100% —— 后端还在跑、我们并不知道它跑到哪，'
    + '给百分比就是编。终态才允许收成满条。');
});

test('只有终态分支才允许把条收成满条', () => {
  const 体 = funcBody('_pollRun');
  const 收满 = [...体.matchAll(/_setProgress\(\s*bar,\s*text,\s*100/g)].length;
  assert.equal(收满, 1,
    `轮询里有 ${收满} 处 _setProgress(...,100)。只允许终态那一处 —— `
    + '超时/查不到这两支是「还没拿到终态」，条画 100% 与文案自相矛盾。');
});

test('超时那支必须先停动画但不动宽度', () => {
  const 体 = funcBody('_pollRun');
  const 超时段 = 体.slice(0, 体.indexOf('await new Promise'));
  assert.match(超时段, /_stopIndeterminate\(\)/,
    '超时后没停走位条 ⇒ 定时器会一直活着往已收尾的进度条上写');
  assert.ok(!/_setProgress/.test(超时段),
    '超时分支不该调 _setProgress —— 它内部会把条设成 pct，'
    + '而「还没跑完」没有诚实的百分比可给');
});

test('未知状态不能被画成失败', () => {
  // 404/查不到 与 run 失败是两回事：前者可能是进程重启过。
  const 体 = funcBody('_pollRun');
  const 未知段 = 体.slice(体.indexOf("'unknown'"),
                           体.indexOf('const 步行'));
  assert.match(未知段, /reason/,
    '没有把后端给的 reason 说给用户 ⇒ 只剩一句「未知原因」');
  assert.ok(!/❌/.test(未知段),
    '「查不到这条运行」被画成了 ❌ —— 把「看不到」说成「没了」');
});

test('查状态失败要继续等而不是报失败', () => {
  const 体 = funcBody('_pollRun');
  const 段 = 体.slice(体.indexOf('catch (e)'), 体.indexOf("'unknown'"));
  assert.match(段, /continue/,
    '查状态失败之后没有继续等 —— 后端可能只是正忙，报失败是假绿灯');
  assert.ok(!/❌/.test(段),
    '查状态失败被画成了 ❌ —— 后端没死，是这次没查到');
});

// ═════════════ ③ 只有一个写者 ═════════════

test('轮询不许在稳态路径自己写文案（走位条每秒在写同一个字段）', () => {
  // 两个写者每秒互相覆盖一次，用户看到的状态在闪。
  //
  // ⚠ 只钉**稳态路径**（`_indetLiveStatus =` 到终态 `_setProgress` 之间）。
  //   超时与「查不到」两支是**故意**直接写文案的 ——
  //   它们都先调了 `_stopIndeterminate()`，走位条已经死了，
  //   此时轮询是文案的唯一写者，不写就什么都不显示。
  //   （第一版判据把这三处一律禁掉，把两处对的判成了错。）
  const 体 = funcBody('_pollRun');
  const 喂 = 体.indexOf('_indetLiveStatus =');
  const 终 = 体.indexOf('_setProgress(bar, text, 100');
  assert.ok(喂 >= 0 && 终 > 喂, `定位失败：喂=${喂} 终态=${终}`);
  assert.ok(!/text\.textContent\s*=/.test(体.slice(喂, 终)),
    '轮询稳态路径里写了 textContent —— 它该只喂 _indetLiveStatus，'
    + '由走位条每秒统一渲染一次');
});

test('两处直接写文案都必须在停掉走位条之后', () => {
  const 体 = funcBody('_pollRun');
  const 写点 = (体.match(/text\.textContent\s*=/g) || []).length;
  assert.equal(写点, 2,
    `轮询里有 ${写点} 处直接写文案，应当恰好 2 处`
    + '（超时、查不到）—— 多出来的会在走位条还活着时覆盖它');
  const 先停后写 = 体.match(/_stopIndeterminate\(\);\s*if \(text\)/g) || [];
  assert.equal(先停后写.length, 2,
    '直接写文案之前必须先 _stopIndeterminate() —— '
    + '走位条还活着的时候两个写者会互相覆盖');
});

test('停止器必须连不确定态类一起回收', () => {
  const 体 = funcBody('_stopIndeterminate');
  assert.match(体, /classList\.remove\(\s*['"]wf-progress-fill--indeterminate/,
    '停止器只停了定时器、没回收 class ⇒ 连跑两次时上一条的条纹'
    + '会套在下一条的进度条上');
});

// ═════════════ ④ 步状态必须真的画出来 ═════════════

test('五种步状态都要有对应图标', () => {
  // 少一种就有一个状态画成 `·` —— 用户看不出它是完成了还是没跑。
  const 段 = SRC.slice(SRC.indexOf('_步骤图标'), SRC.indexOf('};', SRC.indexOf('_步骤图标')));
  for (const k of ['pending', 'running', 'ok', 'skipped', 'failed']) {
    assert.match(段, new RegExp(k + ':'), `步状态 ${k} 没有图标`);
  }
});

test('每一步都要画出 id 与状态与耗时', () => {
  const 体 = funcBody('_pollRun');
  assert.match(体, /\$\{s\.id\}：\$\{s\.status\}/,
    '步列表里没有 id 与状态');
  assert.match(体, /s\.elapsed_ms/, '步列表里没有耗时');
  assert.match(体, /s\.error/, '步列表里没有错误文本 —— 失败步看不出为什么失败');
  assert.match(体, /s\.warning/, '步列表里没有警告文本');
});
