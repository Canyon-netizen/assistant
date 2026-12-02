#!/usr/bin/env node
// app/frontend/tests/model_pill_state.test.mjs
//
// 被测对象：app/frontend/js/chat.js 里的 **refreshHealth() 真函数**（不是副本）
//
// 背景（2026-10-04 实测，本机 ollama 未运行、无任何 LLM 环境变量）
// ------------------------------------------------------------------
// `#config-pill-model` 那一格原来写的是：
//
//     if (pillModel && llmData.model) { pillModel.textContent = `● ${…}`; … }
//
// 条件不成立就**什么都不做**，而 index.html 里它的初始文本是 `● 加载中`。
// ⇒ 没有模型名时它**永远**停在「加载中」。
//
// 而 `llm_model` 的默认值就是空串（core/config.py:14，`"llm_model": ""`），
// 覆盖来源是 `LLM_MODEL` 环境变量 ⇒ **全新安装的默认状态就是「永远加载中」**，
// 不是边角情况。而且它和紧邻的**配置面板**自相矛盾：面板对空值写的是
// `（未配置）`（renderConfigPanel），点开这个 pill 看到的是「加载中」。
//
// 「没配置」与「还在加载」是两件事，把前者渲染成后者 =
// 「把『不知道』说成『还在进行』」。这正是本项目反复治的那族。
//
// 为什么这四个状态都要钉
// ----------------------
// ① 有模型名 + 连得上   → 显示模型名
// ② 有模型名 + 连不上   → `model` 由后端**无条件**返回
//                        （llm.py::_build_all_result 里 `"model": llm_model`，
//                        不看 `active`）⇒ 有名字**不等于**能用。
//                        这一格不区分，就是第二个「后端一起来就绿」的假绿灯。
// ③ 没配置模型         → 默认安装就是这一格
// ④ 探测请求本身失败   → 状态栏那条 catch 一直有，pill 原来没有
//
// ## 为什么切真函数而不是抄一段逻辑
//
// 「判据只测纯函数 = 没测投递」是本项目的既有教训。所以这里**不**新写一个
// 纯函数去测，而是把 `chat.js` 里那段 `async function refreshHealth()`
// **原样切出来**（按花括号配平）用 `new Function` 跑起来。
// 投递（它到底有没有写 #config-pill-model）因此是被验到的，不是被假定的。
// 它对外部的依赖只有 `el` / `fetch` / `_cfgModel` 三样（实测确认），
// 都能用 stub 顶。
//
// 运行：node app/frontend/tests/model_pill_state.test.mjs
// 退出码：0 = 全过；1 = 有用例失败；2 = 加载不了被测文件。

import { test } from 'node:test';
import { runInNewContext } from 'node:vm';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const HERE = dirname(fileURLToPath(import.meta.url));
const CHAT_JS = join(HERE, '..', 'js', 'chat.js');
const INDEX_HTML = join(HERE, '..', 'index.html');

let SRC, HTML;
try {
  SRC = readFileSync(CHAT_JS, 'utf8');
  HTML = readFileSync(INDEX_HTML, 'utf8');
} catch (e) {
  console.error('加载被测文件失败：', e.message);
  process.exit(2);
}

// ── 切出 refreshHealth 的真函数体（按花括号配平）────────────────
function refreshHealthSource() {
  const start = SRC.indexOf('async function refreshHealth() {');
  assert.ok(start >= 0, 'chat.js 里找不到 async function refreshHealth() {');
  let i = SRC.indexOf('{', start), depth = 0, end = -1;
  for (; i < SRC.length; i++) {
    if (SRC[i] === '{') depth++;
    else if (SRC[i] === '}') { depth--; if (depth === 0) { end = i + 1; break; } }
  }
  assert.ok(end > start, 'refreshHealth 的花括号没配平 —— 切取失败');
  const body = SRC.slice(start, end);
  // ⚠ 守卫自己：确认切到的是**函数**，不是后面那个一行转发
  //   （`async function refreshHealth() { return Chat.refreshHealth(); }`
  //    在文件末尾也有同名声明，取错了整条判据会空转）
  assert.ok(body.length > 200, `切到的 refreshHealth 只有 ${body.length} 字符，多半切错了声明`);
  assert.ok(body.includes("/api/llm/status"), "切到的不是 refreshHealth 本体");
  return body;
}

// ── mini DOM ──────────────────────────────────────────────────
function makeEl(id) {
  return {
    id, textContent: '', innerHTML: '', hidden: false, className: '',
    title: '', style: {}, dataset: {},
    addEventListener() {},
  };
}

/**
 * @param {object} opts
 *   llmData  —— /api/llm/status 的返回体
 *   failLlm  —— 让 /api/llm/status 这个请求**抛**（模拟后端刚重启）
 */
function boot({ llmData, failLlm = false, httpError = false } = {}) {
  const els = {};
  for (const id of ['status-uptime', 'status-dot', 'status-llm',
                    'status-provider', 'status-model', 'config-pill-model']) {
    els[id] = makeEl(id);
  }
  const doc = { getElementById: (id) => els[id] || null };
  const el = (id) => doc.getElementById(id);

  const fetchStub = (url) => {
    if (String(url).includes('/api/llm/status')) {
      if (failLlm) return Promise.reject(new Error('连接失败'));
      return Promise.resolve({ ok: !httpError, json: () => Promise.resolve(llmData) });
    }
    if (String(url).includes('/health')) {
      return Promise.resolve({ ok: true, json: () => Promise.resolve({ uptime_s: 42 }) });
    }
    return Promise.resolve({ json: () => Promise.resolve({}) });
  };

  // ⚠ `_cfgModel` 在被测函数里是**裸赋值**。切出来的片段必须自己声明它，
  //   否则 `new Function` 的非严格作用域会往 globalThis 上挂一个全局。
  //   声明之后还能顺手断言「面板看到的那个模型名」到底是什么。
  const f = new Function('el', 'fetch', 'window', 'document',
    `let _cfgModel = '';
     let _cfgStateVersion = 0;
     let _healthProbeSeq = 0;
     ${refreshHealthSource()}
     return { refreshHealth, cfgModel: () => _cfgModel };`);
  const runtimeWindow = {};
  runInNewContext(readFileSync(join(HERE,'..','js','llm-runtime.js'),'utf8'), { window: runtimeWindow });
  const api = f(el, fetchStub, runtimeWindow, doc);
  return { els, run: api.refreshHealth, cfgModel: api.cfgModel };
}

function generation(state, model='current-model') {
  return { model, configured_provider:'openai', active: state === 'ok' ? 'openai' : null,
    runtime: { status:state, configured:true, model, provider:'openai', evidence:'generation',
      checked_at:1700000000, age_seconds:2, ttl_seconds:90,
      reason: state === 'ok' ? '最近收到有效回复' : '最近生成失败' } };
}

// ============================================================
// 1. HTML 侧：初始文本必须是「加载中」，且这正是问题的一半
// ============================================================
test('#config-pill-model 的初始文本是「加载中」——问题的一半在 HTML 里', () => {
  assert.match(HTML, /id="config-pill-model"[^>]*>● 加载中</,
    '初始文本不是「● 加载中」—— 若已改，本文件的前提要重新评估');
});

test('配置面板对「没配模型」写的是「（未配置）」，与 pill 的终态口径一致', () => {
  // 面板那一侧一直是对的；守它是为了防止将来把两边改出口径不一致
  assert.match(SRC, /_cfgModel \|\| '（未配置）'/,
    "renderConfigPanel 不再用「（未配置）」—— pill 与面板的措辞口径要一起改");
});

// ============================================================
// 2. 四个终态
// ============================================================
test('① 有模型名且连得上 → 显示模型名', async () => {
  const { els, run } = boot({
    llmData: generation('ok', 'qwen3:8b'),
  });
  await run();
  assert.equal(els['config-pill-model'].textContent, '● qwen3:8b');
  assert.match(els['config-pill-model'].title, /最近收到有效回复/);
  assert.equal(els['status-llm'].textContent, '最近回复成功');
});

test('② 有模型名但**连不上** → 名字照给，但要说清连不上', async () => {
  const { els, run } = boot({
    llmData: generation('error','qwen3:8b'),
  });
  await run();
  assert.equal(els['config-pill-model'].textContent, '● qwen3:8b');
  // ⚠ 有名字不等于能用（后端 `"model": llm_model` 不看 active）
  assert.match(els['config-pill-model'].title, /生成失败/,
    '模型名照给但不说明连不上 ⇒ 这是第二个「后端一起来就绿」的假绿灯');
});

test('③ **没配置模型**（全新安装的默认状态）→ 不许停在「加载中」', async () => {
  const { els, run } = boot({
    llmData: { active: null, model: '', ollama: { status: 'error' } },
  });
  await run();
  const t = els['config-pill-model'].textContent;
  assert.notEqual(t, '● 加载中',
    '没配模型时 pill 停在「加载中」⇒ 把「没配置」说成「还在进行」');
  assert.match(t, /未配置/);
});

test('④ 探测请求失败 → pill 也要落到终态，不能留在上一个状态', async () => {
  const { els, run } = boot({ failLlm: true });
  await run();
  const t = els['config-pill-model'].textContent;
  assert.notEqual(t, '● 加载中', '请求失败后 pill 停在「加载中」');
  assert.match(t, /探测失败/);
  // 状态栏那条 catch 一直是对的，顺手守住不被改坏
  assert.equal(els['status-llm'].textContent, '状态读取失败');
});

test('③ 的负控：真配了模型时**不许**显示「未配置」', async () => {
  const { els, run } = boot({
    llmData: generation('ok','gpt-4o-mini'),
  });
  await run();
  assert.ok(!/未配置/.test(els['config-pill-model'].textContent),
    '配了模型却显示「未配置」');
});

// ============================================================
// 3. 判据自己
// ============================================================
test('切到的是 refreshHealth 本体，不是文件末尾那个一行转发', () => {
  const body = refreshHealthSource();
  assert.ok(body.includes("/api/llm/status"));
  assert.ok(!body.includes('return Chat.refreshHealth()'),
    "切到的是一行转发 —— 整条判据会空转");
  assert.ok(body.includes('config-pill-model'),
    'refreshHealth 里根本没碰 #config-pill-model');
});

test('目录可达仍保持中性未知，不借 inactive Ollama 发安装建议', async () => {
  const data = {model:'cloud',configured_provider:'anthropic', active:null,
    ollama:{status:'ok', suggestion:'安装 Ollama'},
    runtime:{status:'unknown',configured:true,provider:'anthropic',model:'cloud',evidence:'directory',
      reason:'目录可达，生成未验证'}};
  const {els,run}=boot({llmData:data}); await run();
  assert.equal(els['status-llm'].textContent,'生成未验证');
  assert.equal(els['status-dot'].className,'status-dot');
  assert.equal(els['status-provider'].textContent,'provider: anthropic');
  assert.ok(!els['config-pill-model'].title.includes('安装 Ollama'));
});

test('新观测覆盖上一次失败的标题与颜色', async () => {
  const data = generation('error');
  const {els,run}=boot({llmData:data}); await run();
  assert.match(els['status-dot'].className,/is-error/);
  Object.assign(data,generation('ok')); await run();
  assert.match(els['status-dot'].className,/is-ok/);
  assert.ok(!els['status-llm'].title.includes('失败'));
});

test('过期观测、没有证据的 active、非法状态均不能变绿', async () => {
  for (const data of [generation('ok'), {active:'openai',model:'m'}, {runtime:{status:'ok',configured:true}}]) {
    if(data.runtime && data.runtime.evidence) data.runtime.age_seconds=90;
    const {els,run}=boot({llmData:data}); await run();
    assert.equal(els['status-llm'].textContent,'生成未验证');
    assert.ok(!els['status-dot'].className.includes('is-ok'));
  }
});

test('HTTP 503 即使带成功 JSON 也只报状态读取失败', async () => {
  const {els,run}=boot({llmData:generation('ok'),httpError:true}); await run();
  assert.equal(els['status-llm'].textContent,'状态读取失败');
  assert.ok(!els['status-dot'].className.includes('is-ok'));
});

test('模型状态文字仅写 textContent，载荷不生成 HTML', async () => {
  const data=generation('ok','<img src=x onerror=alert(1)>');
  const {els,run}=boot({llmData:data}); await run();
  assert.equal(els['config-pill-model'].textContent,'● '+data.model);
  assert.equal(els['config-pill-model'].innerHTML,'');
});

test('主页面在聊天脚本之前加载观测口径', () => {
  assert.ok(HTML.indexOf('/static/js/llm-runtime.js') < HTML.indexOf('/static/js/chat.js'));
  assert.ok(HTML.includes('/static/js/llm-runtime.js'));
});

function settingsBoot(response) {
  const nodes = {};
  function node() { return {value:'',dataset:{},className:'',hidden:false,textContent:'',children:[],
    classList:{contains(c){return String(this.className||'').split(/\s+/).includes(c);},add(){},remove(){},toggle(){}},
    appendChild(child){this.children.push(child);},querySelector(){return this.box;}}; }
  for (const id of ['settings-status-cli','settings-status-ollama','settings-status-cloud','settings-test-result','settings-llm-url',
    'settings-llm-key','settings-llm-model','settings-ollama-model']) {
    nodes[id]=node(); nodes[id].box=node();
  }
  nodes['settings-llm-url'].value='http://127.0.0.1:13579/v1';
  nodes['settings-llm-model'].value='cloud'; nodes['settings-llm-key'].value='fixture';
  nodes['settings-ollama-model'].value='local';
  let request;
  const env={window:{},console,document:{readyState:'loading',addEventListener(){},createElement:node,
    getElementById:id=>nodes[id],querySelector:()=>null},fetch:async(url,options)=>{
      request=JSON.parse(options.body);return {ok:true,json:async()=>response};}};
  const runtimeCode=readFileSync(join(HERE,'..','js','llm-runtime.js'),'utf8');
  const settingsCode=readFileSync(join(HERE,'..','js','settings.js'),'utf8');
  const api=runInNewContext(`${runtimeCode}\n${settingsCode}\n;({
    set(data,provider='openai'){_llmStatusCache=data;_llmProvider=provider;},
    render:renderLLMStatus, test:testCurrentLLMConfig,
    collect:()=>captured, capture(){showTestResult=(...args)=>captured.push(args);}
  });`,{...env,captured:[]});
  return {api,nodes,request:()=>request};
}

test('设置面板展示已保存配置的观测，目录可达不能写接口可用', () => {
  const {api,nodes}=settingsBoot({});
  api.set({configured_provider:'anthropic',model:'cloud',openai:{status:'ok',message:'目录可达'},
    runtime:{status:'unknown',configured:true,provider:'anthropic',model:'cloud',reason:'生成未验证'}},'anthropic');
  api.render();
  const text=nodes['settings-status-cloud'].box.children.map(c=>c.textContent).join(' ');
  assert.match(text,/已保存配置：生成未验证/);
  assert.match(text,/目录可达/);
  assert.ok(!text.includes('接口可用'));
  assert.equal(nodes['settings-status-cloud'].dataset.state,'warn');
  assert.equal(nodes['settings-status-ollama'].dataset.state,'pending');
});

for (const [directory,generation,label] of [['error','ok','ok'],['ok','error','error'],['ok','skip','warn']]) {
  test(`设置手动测试：目录 ${directory} / 生成 ${generation} → ${label}`,async()=>{
    const {api}=settingsBoot({status:directory,message:'目录结果',chat_path:{status:generation,message:'生成结果',url:'http://h/v1/chat/completions'}});
    api.set({},'openai'); api.capture(); await api.test();
    assert.equal(api.collect()[0][0],label);
  });
}

test('Ollama 手动测试使用已填写的自定义端点，不能硬拼默认端口', async () => {
  const {api,request}=settingsBoot({status:'ok',chat_path:{status:'ok'}});
  api.set({},'ollama');api.capture();await api.test();
  assert.equal(request().base_url,'http://127.0.0.1:13579/v1');
  assert.equal(request().model,'local');
});
