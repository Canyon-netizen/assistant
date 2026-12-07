// 运行生产文献架客户端；DOM 集合按 NodeList 语义，不提供 Array.find。
import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import {readFileSync} from 'node:fs';
import {Element,walk} from './helpers/workflow-dom.mjs';

import { ensureUtilInContext } from './helpers/load-util.mjs';
const source=readFileSync(process.env.PROJECT_PAPERS_SOURCE||new URL('../js/project-papers.js',import.meta.url),'utf8');
const matrixSource=readFileSync(new URL('../js/paper-matrix.js',import.meta.url),'utf8');
const meetingSource=readFileSync(new URL('../js/group-meeting.js',import.meta.url),'utf8');
const auditSource=readFileSync(new URL('../js/latex-audit.js',import.meta.url),'utf8');
const workbench=readFileSync(new URL('../js/research-projects.js',import.meta.url),'utf8');
const index=readFileSync(new URL('../index.html',import.meta.url),'utf8');
const PID='a'.repeat(32),OTHER='b'.repeat(32),PAPER='10.1101/a/b';
const project=id=>({id,title:'课题 '+id[0],objective:'实际目标',stage:'literature',status:'active',revision:1,tasks:[]});
const item=(pid=PID,key=PAPER)=>({project_id:pid,paper_id:key,title_at_add:'入架原题',title:'入架原题',note:'相关性备注',reading_status:'unread',state:'active',paper_state:'available',paper_reason:''});
const shelf=(pid=PID,items=[])=>({project_id:pid,revision:1,project_status:'active',items,total_saved:items.length,library_state:'ok',library_reason:''});
const response=(data,status=200)=>({ok:status<300,status,json:async()=>structuredClone(data)});
const deferred=()=>{let resolve;let reject;const promise=new Promise((a,b)=>{resolve=a;reject=b;});return{promise,resolve,reject};};
const settle=async()=>{for(let i=0;i<12;i++)await new Promise(r=>setImmediate(r));};
const nodeList=items=>({length:items.length,item:i=>items[i]??null,forEach:f=>items.forEach(f),[Symbol.iterator]:()=>items[Symbol.iterator]()});
// 只在本进程忠实装置中绑定所有节点；不开启产品没有的集合方法。
const rawAll=Element.prototype.querySelectorAll;
Element.prototype.querySelectorAll=function(selector){return nodeList(rawAll.call(this,selector));};
Element.prototype.querySelector=function(selector){return Array.from(this.querySelectorAll(selector))[0]||null;};

async function harness(initial=[item()],override=()=>null,full=false,withMatrix=false,timers={setTimeout,clearTimeout}) {
  const doc=new Element('document'),container=new Element();container.id=full?'proactive-list':'rp-papers';doc.appendChild(container);
  doc.getElementById=id=>[doc,...walk(doc)].find(x=>x.id===id)||null;
  const data=new Map([[PID,shelf(PID,initial)],[OTHER,shelf(OTHER,[])]]);
  const projects=new Map([[PID,project(PID)],[OTHER,project(OTHER)]]);
  const receipts=new Map(),calls=[],changes=[],opens=[],panels=[],clipboard=[];
  let sequence=0;
  const window={ProjectPlans:{remember(){},mount(){}},Papers:{openPanel:async()=>panels.push(true),openPaper:async key=>opens.push(key)},addEventListener(){}};
  const ctx=ensureUtilInContext(vm.createContext({window,document:doc,console,AbortController,...timers,Date,
    URL, navigator:{clipboard:{writeText:async text=>clipboard.push(text)}},
    crypto:{randomUUID:()=>String(++sequence).padStart(32,'0')},
    fetch:async(url,options={})=>{
      const method=options.method||'GET',body=options.body?JSON.parse(options.body):null;calls.push({url,method,body});
      const custom=await override(url,method,body,{data,projects,receipts,signal:options.signal});if(custom)return custom;
      if(url.includes('/papers/search?'))return response({status:'ok',project_id:url.split('/')[3],degraded:false,db_exists:true,metadata_zh_search:'available',papers:[{id:PAPER,title:'库中标题'}],total:1,match:'exact'});
      if(url.includes('/papers')){
        const pid=url.split('/')[3],s=data.get(pid);
        if(url.includes('/requests/')){const saved=receipts.get(url.split('/').at(-1));return saved?response({status:'ok',receipt:{...saved,replayed:true}}):response({detail:'暂无回执'},404);}
        if(method==='POST'){
          if(body.revision!==s.revision)return response({detail:'项目版本已变化'},409);
          let row=s.items.find(x=>x.paper_id===body.paper_id),changed=true;
          if(body.action==='add'){if(row)changed=false;else s.items.push(item(pid,body.paper_id));}
          if(body.action==='edit')Object.assign(row,{note:body.note,reading_status:body.reading_status});
          if(body.action==='remove')row.state='removed';
          if(body.action==='restore')row.state='active';
          if(changed)s.revision++;
          const receipt={request_id:body.request_id,project_id:pid,paper_id:body.paper_id,action:body.action,project_revision:s.revision,changed,replayed:false};
          receipts.set(body.request_id,receipt);projects.get(pid).revision=s.revision;return response({status:'ok',receipt});
        }
        return response({status:'ok',shelf:s});
      }
      if(url.endsWith('?include_archived=true'))return response({status:'ok',projects:[...projects.values()]});
      if(url.startsWith('/api/proactive'))return response({status:'ok',tasks:[]});
      if(url.startsWith('/api/research-projects/'))return response({status:'ok',project:projects.get(url.split('/')[3])});
      throw Error('unexpected '+url);
    }}));
  if (withMatrix) {
    doc.createElement = tag => new Element(tag);
    doc.createTextNode = text => {
      const node = new Element('#text');
      node.textContent = text;
      return node;
    };
    Object.defineProperty(Element.prototype, 'options', {
      get() { return this.children; }, configurable: true,
    });
    Element.prototype.append = function (...nodes) {
      for (const node of nodes) this.appendChild(node);
    };
    Element.prototype.replaceChildren = function (...nodes) {
      this.textContent = '';
      this.append(...nodes);
    };
    Object.defineProperty(Element.prototype, 'firstElementChild', {
      get() { return this.children[0] || null; }, configurable: true,
    });
    vm.runInContext(matrixSource, ctx);
    vm.runInContext(meetingSource, ctx);
    vm.runInContext(auditSource, ctx);
  }
  vm.runInContext(source,ctx);
  if(full){vm.runInContext(workbench,ctx);await window.ProjectWorkbench.refresh(container);await settle();}
  else {await window.ProjectPapers.mount(container,project(PID),async c=>changes.push(c));await settle();}
  const host=()=>doc.getElementById('rp-papers');
  const all=selector=>Array.from(host().querySelectorAll(selector));
  const action=async(a,key)=>{
    const button=all('[data-pp-action]').find(x=>x.dataset.ppAction===a&&(!key||x.dataset.paper===key));
    assert.ok(button,'action '+a);await button.emit('click');await settle();
  };
  const edit=async(note='新备注',status='reading')=>{
    await action('edit',PAPER);all('[data-pp-note]')[0].value=note;all('[data-pp-reading]')[0].value=status;
    await all('[data-pp-note]')[0].emit('input');await all('[data-pp-reading]')[0].emit('change');
  };
  const mount=async(pid)=>{window.ProjectPapers.remember();host().remove();const next=new Element();next.id='rp-papers';doc.appendChild(next);await window.ProjectPapers.mount(next,projects.get(pid),async c=>changes.push(c));await settle();};
  const search=async q=>{host().querySelector('#pp-query').value=q;await host().querySelector('#pp-search-form').emit('submit');await settle();};
  return {doc,window,container,host,all,action,edit,mount,search,data,projects,calls,changes,opens,panels,receipts,clipboard};
}

test('文献架将前十篇在架论文送入矩阵，显示证据与历史，导出时保留纯文本', async () => {
  const injected = '<img src=x onerror=alert(1)>';
  const papers = Array.from({length: 11}, (_, index) => item(PID, 'paper-' + index));
  const dimensions = ['method', 'results'];
  const found = {
    status: 'found', evidence_verified: true, section: 'Method', chunk_ids: [42],
    summary: injected, quote: 'The encoder has two layers.',
  };
  const absent = {
    status: 'not_mentioned', evidence_verified: true, section: '', chunk_ids: [],
    summary: '原文未提及', quote: '',
  };
  const matrix = {
    matrix_id: 'm'.repeat(32), project_id: PID, title: injected,
    dimensions, dimension_labels: {method: '方法架构', results: '结果'},
    papers: [{
      paper_id: 'paper-0', title: injected, reading_depth: 'body',
      coverage: {sampled_chunks: 1, total_chunks: 1, truncated: false},
      cells: {method: found, results: absent}, source_chunks: {42: {text: found.quote}},
    }],
    paper_ids: papers.map(paper => paper.paper_id).slice(0, 10),
    stats: {verified_cells: 1, unverified_cells: 0, not_mentioned_cells: 1},
    mode: 'llm', markdown: '# 矩阵 Markdown', created_at: '2026-11-28T00:00:00Z',
    synthesis: [], synthesis_note: '',
  };
  const endpoint = '/api/papers/compare-matrix';
  let saved = false;
  const h = await harness([...papers, {...item(PID, 'removed'), state: 'removed'}], (url, method) => {
    if (url.startsWith(endpoint + '?')) return response({items: saved ? [matrix] : []});
    if (url === endpoint && method === 'POST') {
      saved = true;
      return response(matrix);
    }
    if (url === endpoint + '/' + matrix.matrix_id) return response(matrix);
    if (url.endsWith('/export?format=latex')) return {ok: true, text: async () => 'LaTeX 输出'};
    return null;
  }, false, true);
  assert.ok(index.includes('<script src="/static/js/paper-matrix.js" defer></script>'));
  const panel = h.host().querySelector('#pp-matrix');
  const action = text => Array.from(panel.querySelectorAll('button')).find(node => node.textContent === text);
  assert.equal(action('生成对比矩阵').disabled, true);
  await action('全选前 10 篇').emit('click');
  await action('生成对比矩阵').emit('click');
  await settle();
  const post = h.calls.find(call => call.url === endpoint && call.method === 'POST');
  assert.deepEqual(post.body, {paper_ids: matrix.paper_ids, project_id: PID, use_llm: true});
  assert.ok(panel.textContent.includes(injected));
  assert.equal(panel.querySelectorAll('img').length, 0);
  const badge = panel.querySelector('.pm-verified');
  assert.match(badge.textContent, /摘录已核验 · §Method · #42/);
  assert.match(badge.parentElement.textContent, /查看原文块 #42.*The encoder has two layers/);
  assert.match(panel.querySelector('.pm-absent').textContent, /未提及/);
  await action('复制 Markdown').emit('click');
  await action('复制 LaTeX').emit('click');
  assert.deepEqual(h.clipboard, [matrix.markdown, 'LaTeX 输出']);
  assert.match(panel.querySelector('a').href, /\/export\?format=csv$/);
  const history = panel.querySelector('select');
  history.value = matrix.matrix_id;
  await history.emit('change');
  await settle();
  assert.ok(h.calls.some(call => call.url === endpoint + '/' + matrix.matrix_id));
  await h.action('refresh');
  assert.equal(h.host().querySelector('#pp-matrix'), panel);
  assert.ok(panel.querySelector('.pm-verified'));
});

const matrixAPI = '/api/papers/compare-matrix';
const matrixJobs = matrixAPI + '/jobs';
const jobReceipt = {
  job_id: 'j'.repeat(32), project_id: PID, status: 'running', phase: 'queued',
  completed: 0, total: 2, current_paper_id: '', current_title: '', elapsed_s: 0,
};
const jobPath = matrixJobs + '/' + jobReceipt.job_id;
const jobPapers = [item(PID, 'paper-1'), item(PID, 'paper-2')];
const savedMatrix = {
  matrix_id: 'm'.repeat(32), project_id: PID, title: '已保存的实验矩阵',
  paper_ids: jobPapers.map(paper => paper.paper_id), papers: [], dimensions: [], dimension_labels: {},
  stats: {verified_cells: 0, unverified_cells: 0, not_mentioned_cells: 0},
  mode: 'llm', markdown: '# 对比矩阵', created_at: '2026-11-28T00:00:00Z',
  synthesis: ['【判断】请核对比较条件。'], synthesis_note: '',
};
const matrixPanel = h => h.host().querySelector('#pp-matrix');
const matrixButton = (h, text) =>
  Array.from(matrixPanel(h).querySelectorAll('button')).find(node => node.textContent === text);

test('矩阵历史显示深度与预览标签，协作条可带矩阵去红队、计划与课题对话', async () => {
  const matrix = {...savedMatrix, synthesis: ['洞察甲', '洞察乙', '洞察丙', '洞察丁']};
  const preview = {...matrix, matrix_id: 'preview', mode: 'extractive_preview', title: '最新预览'};
  const h = await harness(jobPapers, url => {
    if (url.startsWith(matrixJobs + '?')) return response({items: []});
    if (url.startsWith(matrixAPI + '?')) return response({items: [
      {...preview, has_synthesis: false, synthesis_count: 0},
      {...matrix, has_synthesis: true, synthesis_count: 4},
    ]});
    if (url === matrixAPI + '/' + matrix.matrix_id) return response(matrix);
    return null;
  }, false, true);
  const history = matrixPanel(h).querySelector('select');
  assert.match(history.options[1].textContent, /· 仅预览$/);
  assert.match(history.options[2].textContent, /· 深度分析\(4条洞察\)$/);
  history.value = matrix.matrix_id;
  await history.emit('change');
  await settle();
  assert.match(matrixPanel(h).querySelector('.pm-ai-bridge').textContent, /AI 后续协作/);
  const draft = matrixButton(h, '🛡️ 送空白去红队审计');
  await draft.emit('click');
  assert.match(matrixPanel(h).textContent, /构思工作台暂未就绪/);
  const opened = [], drafts = [], plans = [], chat = [];
  h.window.ResearchShell = {open: name => opened.push(name)};
  h.window.IdeationWorkbench = {draftFromMatrix: (...args) => drafts.push(args)};
  h.window.ProjectWorkbench = {openSection: (...args) => plans.push(args)};
  h.window.ProjectChat = {start: (...args) => chat.push(args)};
  await draft.emit('click');
  await matrixButton(h, '📋 打开课题行动计划').emit('click');
  await matrixButton(h, '💬 带此矩阵追问 AI').emit('click');
  assert.deepEqual(opened, ['ideation']);
  assert.deepEqual(drafts, [[PID, matrix]]);
  assert.deepEqual(plans, [[PID, 'plans']]);
  assert.equal(chat[0][0].id, PID);
  assert.equal(chat[0][1], null);
  assert.match(chat[0][2], /已保存的实验矩阵.*1\. 洞察甲.*2\. 洞察乙.*3\. 洞察丙/s);
  assert.doesNotMatch(chat[0][2], /洞察丁/);
});

test('矩阵协作兼容旧版计划页签，等待普通会话创建后才写入追问', async () => {
  const h = await harness(jobPapers, url => {
    if (url.startsWith(matrixJobs + '?')) return response({items: []});
    if (url.startsWith(matrixAPI + '?')) return response({items: [savedMatrix]});
    if (url === matrixAPI + '/' + savedMatrix.matrix_id) return response(savedMatrix);
    return null;
  }, false, true);
  const history = matrixPanel(h).querySelector('select');
  history.value = savedMatrix.matrix_id;
  await history.emit('change');
  await settle();
  const tab = h.doc.createElement('button');
  tab.id = 'rp-tab-plans';
  let clicks = 0;
  tab.click = () => { clicks++; };
  const input = h.doc.createElement('textarea');
  input.id = 'user-input';
  h.doc.append(tab, input);
  input.value = '原课题草稿';
  const messages = [];
  const pending = deferred();
  const chat = h.window.Chat = {
    currentSessionId: '原课题',
    toast: message => messages.push(message),
    async createNewSession() {
      await pending.promise;
      chat.currentSessionId = '新普通会话';
      return chat.currentSessionId;
    },
  };
  await matrixButton(h, '📋 打开课题行动计划').emit('click');
  const opened = matrixButton(h, '💬 带此矩阵追问 AI').emit('click');
  assert.equal(clicks, 1);
  assert.equal(input.value, '原课题草稿');
  assert.equal(chat.currentSessionId, '原课题');
  pending.resolve();
  await opened;
  assert.equal(chat.currentSessionId, '新普通会话');
  assert.match(input.value, /已保存的实验矩阵.*请核对比较条件/s);
  assert.match(messages[0], /已带入矩阵追问/);
});

test('归档矩阵追问使用普通会话，流式输出或创建失败时保留原输入', async () => {
  const h = await harness(jobPapers, url => {
    if (url.startsWith(matrixJobs + '?')) return response({items: []});
    if (url.startsWith(matrixAPI + '?')) return response({items: [savedMatrix]});
    if (url === matrixAPI + '/' + savedMatrix.matrix_id) return response(savedMatrix);
    return null;
  }, false, true);
  h.projects.get(PID).status = 'archived';
  const history = matrixPanel(h).querySelector('select');
  history.value = savedMatrix.matrix_id;
  await history.emit('change');
  await settle();
  const input = h.doc.createElement('textarea');
  input.id = 'user-input';
  input.value = '原课题草稿';
  h.doc.append(input);
  let projectStarts = 0, ordinaryStarts = 0;
  h.window.ProjectChat = {start: () => { projectStarts++; }};
  const chat = h.window.Chat = {
    isStreaming: true, currentSessionId: '原课题',
    async createNewSession() { ordinaryStarts++; },
  };
  const discuss = matrixButton(h, '💬 带此矩阵追问 AI');
  await discuss.emit('click');
  assert.match(matrixPanel(h).textContent, /请先停止当前生成/);
  assert.equal(ordinaryStarts, 0);
  assert.equal(input.value, '原课题草稿');
  chat.isStreaming = false;
  await discuss.emit('click');
  assert.match(matrixPanel(h).textContent, /未能确认已打开新普通会话/);
  assert.equal(ordinaryStarts, 1);
  assert.equal(input.value, '原课题草稿');
  chat.createNewSession = async () => {
    chat.currentSessionId = '新普通会话';
    return chat.currentSessionId;
  };
  await discuss.emit('click');
  assert.equal(projectStarts, 0);
  assert.match(input.value, /已保存的实验矩阵.*请核对比较条件/s);
});

function matrixClock() {
  const pending = new Map();
  function fire(delay) {
    const timers = [...pending].filter(([, timer]) => timer.delay === delay);
    assert.equal(timers.length, 1, '该延时只应有一个待执行定时器');
    const [[id, {callback}]] = timers;
    pending.delete(id);
    return callback();
  }
  return {
    timers: {
      setTimeout(callback, delay) {
        const handle = Symbol();
        pending.set(handle, {callback, delay});
        return handle;
      },
      clearTimeout(handle) {
        pending.delete(handle);
      },
    },
    get size() { return [...pending.values()].filter(timer => timer.delay === 1500).length; },
    get requests() { return [...pending.values()].filter(timer => timer.delay === 15000).length; },
    fire,
    async poll() {
      await fire(1500);
      await settle();
    },
  };
}

test('矩阵提交后按 1.5 秒轮询进度和综合，完成时显示结果并刷新历史', async () => {
  const clock = matrixClock();
  const title = '<img src=x onerror=alert(1)>';
  const states = [
    response({detail: '暂时离线'}, 503),
    response({...jobReceipt, phase: 'extracting', completed: 1, current_paper_id: 'paper-2',
      current_title: title, elapsed_s: 42.1}),
    response({...jobReceipt, phase: 'synthesizing', completed: 2, elapsed_s: 45}),
    response({...jobReceipt, status: 'done', matrix_id: savedMatrix.matrix_id, matrix: savedMatrix}),
  ];
  const h = await harness(jobPapers, (url, method) => {
    if (url.startsWith(matrixJobs + '?')) return response({items: []});
    if (url === matrixJobs && method === 'POST') return response(jobReceipt, 202);
    if (url === jobPath) return states.shift();
    if (url.startsWith(matrixAPI + '?')) return response({items: states.length ? [] : [savedMatrix]});
    return null;
  }, false, true, clock.timers);
  await matrixButton(h, '全选前 10 篇').emit('click');
  await matrixButton(h, '生成对比矩阵').emit('click');
  assert.deepEqual(h.calls.find(call => call.url === matrixJobs).body, {
    project_id: PID, paper_ids: savedMatrix.paper_ids, use_llm: true,
  });
  assert.equal(h.calls.some(call => call.url === matrixAPI && call.method === 'POST'), false);
  assert.equal(matrixButton(h, '取消生成').disabled, false);
  const bar = matrixPanel(h).querySelector('progress');
  assert.equal(bar.max, 2);
  assert.equal(bar.value, 0);
  await clock.poll();
  assert.match(matrixPanel(h).textContent, /矩阵进度读取失败：暂时离线/);
  await clock.poll();
  assert.equal(bar.value, 1);
  assert.match(matrixPanel(h).textContent, /正在抽取 1\/2 篇.*已用时 42s/);
  assert.ok(matrixPanel(h).textContent.includes(title));
  assert.equal(matrixPanel(h).querySelectorAll('img').length, 0);
  await clock.poll();
  assert.equal(bar.value, 2);
  assert.match(matrixPanel(h).textContent, /正在生成跨篇横向洞察/);
  await clock.poll();
  assert.equal(clock.size, 0);
  assert.equal(matrixPanel(h).querySelector('.pm-progress').hidden, true);
  assert.match(matrixPanel(h).querySelector('.pm-result').textContent, /已保存的实验矩阵.*核对比较条件/);
  assert.equal(matrixPanel(h).querySelector('select').value, savedMatrix.matrix_id);
  assert.equal(h.calls.filter(call => call.url.startsWith(matrixAPI + '?')).length, 2);
});

test('首次打开课题接管后台矩阵，切换课题后可继续取消', async () => {
  const clock = matrixClock();
  const active = {...jobReceipt, phase: 'extracting', completed: 1, elapsed_s: 24};
  const h = await harness(jobPapers, (url, method) => {
    if (url.startsWith(matrixJobs + '?')) return response({items: url.includes(PID) ? [active] : []});
    if (url.startsWith(matrixAPI + '?')) return response({items: []});
    if (url === jobPath + '/cancel' && method === 'POST') return response({...active, status: 'cancelled'});
    return null;
  }, false, true, clock.timers);
  assert.ok(h.calls.some(call => call.url === matrixJobs + '?project_id=' + PID + '&active_only=true'));
  assert.equal(matrixPanel(h).querySelector('progress').value, 1);
  await h.mount(OTHER);
  assert.equal(matrixPanel(h).querySelector('.pm-progress').hidden, true);
  assert.equal(clock.size, 0);
  await h.mount(PID);
  assert.equal(matrixPanel(h).querySelector('.pm-progress').hidden, false);
  assert.equal(clock.size, 1);
  await matrixButton(h, '取消生成').emit('click');
  assert.match(matrixPanel(h).textContent, /已取消矩阵生成/);
  assert.equal(matrixPanel(h).querySelector('.pm-progress').hidden, true);
  assert.equal(clock.size, 0);
});

test('切换课题中止旧进度请求，迟到回执无法重开轮询', async () => {
  const clock = matrixClock();
  const late = deferred();
  let oldSignal;
  const h = await harness(jobPapers, (url, method, body, {signal}) => {
    if (url.startsWith(matrixJobs + '?')) return response({items: url.includes(PID) ? [jobReceipt] : []});
    if (url.startsWith(matrixAPI + '?')) return response({items: []});
    if (url === jobPath) {
      oldSignal = signal;
      return late.promise;
    }
    return null;
  }, false, true, clock.timers);

  const inFlight = clock.fire(1500);
  assert.equal(clock.requests, 1);
  await h.mount(OTHER);
  assert.equal(oldSignal.aborted, true);
  late.resolve(response({...jobReceipt, phase: 'extracting', completed: 1}));
  await inFlight;
  assert.equal(clock.size, 0);
  assert.equal(clock.requests, 0);
  assert.equal(matrixPanel(h).querySelector('.pm-progress').hidden, true);
  await h.mount(PID);
  assert.equal(clock.size, 1);
  await h.mount(PID);
  assert.equal(clock.size, 1);
});

function waitForAbort(signal) {
  return new Promise((_, reject) => {
    signal.addEventListener('abort', () => reject(signal.reason), {once: true});
  });
}

test('进度请求超时，连续五次失败后释放生成按钮并支持手动重试', async () => {
  const clock = matrixClock();
  let polls = 0;
  const h = await harness(jobPapers, (url, method, body, {signal}) => {
    if (url.startsWith(matrixJobs + '?')) return response({items: []});
    if (url.startsWith(matrixAPI + '?')) return response({items: []});
    if (url === matrixJobs && method === 'POST') return response(jobReceipt, 202);
    if (url === jobPath) {
      polls++;
      if (polls === 1) return waitForAbort(signal);
      if (polls === 5 || polls === 11) return response({...jobReceipt, phase: 'extracting', completed: 1});
      throw new Error('网络离线');
    }
    return null;
  }, false, true, clock.timers);
  await matrixButton(h, '全选前 10 篇').emit('click');
  await matrixButton(h, '生成对比矩阵').emit('click');
  const inFlight = clock.fire(1500);
  clock.fire(15000);
  await inFlight;
  assert.match(matrixPanel(h).textContent, /矩阵任务请求超时/);
  for (let i = 0; i < 4; i++) await clock.poll();
  assert.equal(matrixPanel(h).querySelector('progress').value, 1);
  const retry = matrixButton(h, '重试读取进度');
  assert.equal(retry.hidden, true);
  for (let i = 0; i < 5; i++) await clock.poll();
  assert.equal(polls, 10);
  assert.equal(clock.size, 0);
  assert.equal(clock.requests, 0);
  assert.match(matrixPanel(h).textContent, /已暂停轮询，可手动重试或刷新课题/);
  assert.equal(matrixButton(h, '生成对比矩阵').disabled, false);
  assert.equal(retry.hidden, false);
  await retry.emit('click');
  assert.equal(polls, 11);
  assert.equal(clock.size, 1);
  assert.equal(retry.hidden, true);
});

test('取消请求超时后解锁取消按钮并恢复进度轮询', async () => {
  const clock = matrixClock();
  let cancels = 0;
  const h = await harness(jobPapers, (url, method, body, {signal}) => {
    if (url.startsWith(matrixJobs + '?')) return response({items: [jobReceipt]});
    if (url.startsWith(matrixAPI + '?')) return response({items: []});
    if (url === jobPath + '/cancel') {
      if (++cancels === 1) return waitForAbort(signal);
      return response({...jobReceipt, status: 'cancelled'});
    }
    return null;
  }, false, true, clock.timers);
  const cancel = matrixButton(h, '取消生成');
  const inFlight = cancel.emit('click');
  assert.equal(cancel.disabled, true);
  assert.equal(clock.size, 0);
  clock.fire(15000);
  await inFlight;
  assert.equal(cancel.disabled, false);
  assert.equal(clock.size, 1);
  assert.match(matrixPanel(h).textContent, /取消矩阵生成失败.*超时/);
  await cancel.emit('click');
  assert.equal(clock.size, 0);
  assert.match(matrixPanel(h).textContent, /已取消矩阵生成/);
});

for (const [failure, detail] of [[404, 'Not Found'], [404, ''], [405, '接口不可用'], [null, null]]) {
  test(failure ? `旧版矩阵任务接口返回 ${failure}（${detail || '空详情'}）时回退同步入口` : '原文预览直接使用同步矩阵入口', async () => {
    const h = await harness(jobPapers, (url, method) => {
      if (url.startsWith(matrixJobs + '?') || url.startsWith(matrixAPI + '?')) return response({items: []});
      if (url === matrixJobs && method === 'POST') return response({detail}, failure);
      if (url === matrixAPI && method === 'POST') return response(savedMatrix);
      return null;
    }, false, true);
    if (!failure) {
      const preview = matrixPanel(h).querySelector('.pm-actions').querySelector('input');
      preview.checked = true;
      await preview.emit('change');
    }
    await matrixButton(h, '全选前 10 篇').emit('click');
    await matrixButton(h, '生成对比矩阵').emit('click');
    const posts = h.calls.filter(call => call.method === 'POST' && call.url.startsWith(matrixAPI));
    assert.deepEqual(posts.map(call => call.url), failure ? [matrixJobs, matrixAPI] : [matrixAPI]);
    assert.equal(posts.at(-1).body.use_llm, Boolean(failure));
    assert.match(matrixPanel(h).textContent, /对比矩阵已生成并保存/);
  });
}

for (const detail of ['论文不在本机库中', '科研项目不存在']) {
  test(`矩阵任务业务 404 保留任务入口并显示${detail}`, async () => {
    const clock = matrixClock();
    let attempts = 0;
    const h = await harness(jobPapers, (url, method) => {
      if (url.startsWith(matrixJobs + '?') || url.startsWith(matrixAPI + '?')) return response({items: []});
      if (url === matrixJobs && method === 'POST') {
        return ++attempts === 1 ? response({detail}, 404) : response(jobReceipt, 202);
      }
      return null;
    }, false, true, clock.timers);
    await matrixButton(h, '全选前 10 篇').emit('click');
    const generate = matrixButton(h, '生成对比矩阵');
    await generate.emit('click');
    assert.match(matrixPanel(h).textContent, new RegExp(detail));
    assert.equal(generate.disabled, false);
    await generate.emit('click');
    assert.deepEqual(h.calls.filter(call => call.method === 'POST').map(call => call.url), [matrixJobs, matrixJobs]);
    assert.equal(clock.size, 1);
    assert.equal(matrixPanel(h).querySelector('.pm-progress').hidden, false);
  });
}

test('组会按钮使用文献架勾选或组会标记，显示证据并复制两个导出', async () => {
  const attack = '<img src=x onerror=alert(1)>';
  const packet = {
    packet_id: 'c'.repeat(32), project_id: PID, title: '组会讲稿',
    time_plan: {total_minutes: 25},
    verification_scope: {paper_count: 1, window: '本机快照', sources: ['论文库'], gaps: []},
    papers: [{
      title: attack, paper_id: PAPER, reading_depth: 'body', coverage: {truncated: false},
      why_present: '讨论图编码器的实验设计', packet_time_plan: {背景: 4, 方法: 7, 实验: 7, 讨论: 5},
      time_plan: {背景: 4, 方法: 7, 实验: 8, 讨论: 6},
      problem_and_method: [],
      key_results: [{text: '【作者】Accuracy was 91.5%.', section: 'Results', chunk_id: 18}],
      discussion_questions: ['【建议】是否补独立测试？'],
      project_relevance: '未配置课题方向', url: 'https://example.org/paper', notes: [],
    }],
    markdown: '# 讲稿', slides: '# 大纲',
  };
  const endpoint = '/api/group-meeting/packet';
  const h = await harness([item()], url => {
    if (url === endpoint) return response(packet);
    if (url.includes('/compare-matrix?')) return response({items: []});
    return null;
  }, false, true);
  assert.ok(index.includes('/static/js/group-meeting.js'));
  const entry = h.all('[data-pp-select]')[0];
  entry.checked = true;
  await entry.emit('change');
  const panel = h.host().querySelector('#pp-meeting');
  const action = text => Array.from(panel.querySelectorAll('button')).find(node => node.textContent === text);
  await action('生成组会汇报包').emit('click');
  assert.deepEqual(h.calls.filter(call => call.url === endpoint)[0].body,
    {project_id: PID, use_llm: true, paper_ids: [PAPER]});
  assert.match(panel.textContent, /25 分钟.*91.5%.*块 #18.*【建议】/);
  assert.ok(panel.textContent.includes(attack));
  assert.equal(panel.querySelectorAll('img').length, 0);
  await action('复制 Markdown 讲稿').emit('click');
  await action('复制幻灯片大纲').emit('click');
  assert.deepEqual(h.clipboard, [packet.markdown, packet.slides]);
  const selector = panel.querySelector('select');
  selector.value = 'feedback';
  await selector.emit('change');
  await action('生成组会汇报包').emit('click');
  assert.deepEqual(h.calls.filter(call => call.url === endpoint)[1].body,
    {project_id: PID, use_llm: true, limit: 8});
});

test('组会 PPT 发送模板与论文，显示质检，并用最新版本连续修订', async () => {
  const endpoint = '/api/group-meeting/pptx';
  const ids = ['d'.repeat(32), 'e'.repeat(32), 'f'.repeat(32)];
  const fakeTitle = '<img src=x onerror=alert(1)>';
  const qa = (passed) => ({
    passed, overlaps: passed ? [] : [{slide: 2}, {slide: 2}], dense_slides: passed ? [] : [{slide: 3}],
    out_of_bounds: [], leftover_placeholders: [],
  });
  const deck = (step, passed = true) => ({
    deck_id: ids[step], parent_deck_id: step ? ids[step - 1] : null, project_id: PID,
    title: fakeTitle, revision: step + 1, slide_count: 4, output_path: '/tmp/' + ids[step] + '.pptx',
    slides_summary: [{page: 1, title: '封面', section: null}, {page: 2, title: '提纲', section: 'agenda'},
      {page: 3, title: '方法', section: 'papers'}, {page: 4, title: '2.3 实验结果', section: 'progress'}],
    deck_plan: {}, qa_report: qa(passed),
  });
  const h = await harness([item()], (url, _method, body) => {
    if (url === endpoint + '/generate') return response({deck: deck(0, false)});
    if (url === endpoint + '/' + ids[0] + '/revise') return response({deck: deck(1)});
    if (url === endpoint + '/' + ids[1] + '/revise') {
      return body.instructions === '重试成功' ? response({deck: deck(2)}) : response({detail: '本机模型不可用'}, 422);
    }
    if (url.includes('/compare-matrix?')) return response({items: []});
    return null;
  }, false, true);
  const selected = h.all('[data-pp-select]')[0];
  selected.checked = true;
  await selected.emit('change');
  const panel = h.host().querySelector('#pp-meeting');
  const input = label => Array.from(walk(panel)).find(el => el['aria-label'] === label);
  const action = text => Array.from(panel.querySelectorAll('button')).find(el => el.textContent === text);
  input('本机 PPTX 模板路径').value = '/tmp/实验室.pptx';
  input('汇报人姓名').value = '方同学';
  input('PPT 定制要求').value = '用精简学术风';
  const progress = input('二、实验进展内容（选填，动机/框架/实验结果/TODO）');
  const progressPath = input('或本地进展文件路径（.md/.txt，可用 .json）');
  progress.value = '实验结果：延迟 14.25 ms';
  progressPath.value = '/tmp/progress.md';
  Array.from(panel.querySelectorAll('input')).find(el => el.type === 'checkbox').checked = false;
  await action('按模板生成 PPT').emit('click');
  assert.match(panel.textContent, /实验进展内容与本机文件路径请选择一种/);
  assert.equal(h.calls.filter(call => call.url === endpoint + '/generate').length, 0);
  progressPath.value = '';
  await action('按模板生成 PPT').emit('click');
  assert.deepEqual(h.calls.find(call => call.url === endpoint + '/generate').body, {
    template_path: '/tmp/实验室.pptx', project_id: PID, presenter: '方同学',
    instructions: '用精简学术风', progress: '实验结果：延迟 14.25 ms', paper_ids: [PAPER], use_llm: false,
  });
  progress.value = '';
  progressPath.value = '/tmp/progress.md';
  await action('按模板生成 PPT').emit('click');
  const fileRequest = h.calls.filter(call => call.url === endpoint + '/generate').at(-1).body;
  assert.equal(fileRequest.progress_path, '/tmp/progress.md');
  assert.equal(fileRequest.progress, undefined);
  assert.match(panel.textContent, /4 页 · 排版质检告警 · 重叠（第 2 页）、密度（第 3 页）/);
  assert.match(panel.textContent, /第 3 页 · 方法/);
  assert.deepEqual(Array.from(panel.querySelectorAll('h5'), element => element.textContent),
    ['汇报提纲', '一、论文阅读', '二、进展汇报']);
  assert.match(panel.textContent, /第 4 页 · 2.3 实验结果/);
  assert.ok(panel.textContent.includes(fakeTitle));
  assert.equal(panel.querySelectorAll('img').length, 0);
  assert.equal(panel.querySelector('a').href, endpoint + '/' + ids[0] + '/download');
  const changes = input('按要求修改这版 PPT');
  changes.value = '2.3 实验结果改为：延迟 13.2 ms';
  await action('生成修改版').emit('click');
  assert.deepEqual(h.calls.find(call => call.url === endpoint + '/' + ids[0] + '/revise').body,
    {instructions: '2.3 实验结果改为：延迟 13.2 ms', use_llm: false});
  assert.match(panel.textContent, /第 2 版 · 4 页 · 排版质检通过/);
  changes.value = '试改标题';
  await action('生成修改版').emit('click');
  assert.match(panel.textContent, /修改失败 · 本机模型不可用/);
  assert.equal(panel.querySelector('a').href, endpoint + '/' + ids[1] + '/download');
  assert.equal(changes.value, '试改标题');
  changes.value = '重试成功';
  await action('生成修改版').emit('click');
  assert.equal(panel.querySelector('a').href, endpoint + '/' + ids[2] + '/download');
});

test('草稿核查工作台支持粘贴与本地路径，显示冲突证据并复制报告', async () => {
  const markup = '<img src=x onerror=alert(1)>';
  const report = {
    title: '引用报告', markdown: '# 核查报告',
    summary: {citations: 1, cited_keys: 1, bib_entries: 1,
      bib_status_counts: {verified: 1}, claim_verdict_counts: {contradicted: 1}},
    verification_scope: {chunks_per_citation: 5, inputs: {gaps: []}},
    references: [{cite_key: 'key', bib_status: 'verified', metadata_issues: [], bib: {title: markup}}],
    citations: [{cite_key: 'key', line: 14, section: '稿件章节', chunk_section: 'Results',
      claim_verdict: 'contradicted', bib_status: 'verified', sentence: markup, reason: '按原文修正百分比。',
      paper_id: PAPER, chunk_id: 4, quote: 'Accuracy was 91.5%.', quote_verified: true},
      {cite_key: 'key', claim_verdict: 'unverified', bib_status: 'verified', sentence: '摘要段',
        paper_id: PAPER, chunk_id: null, quote: 'Abstract only.'}],
    uncited_bib_keys: [],
  };
  const endpoint = '/api/latex/citation-audit';
  const h = await harness([], url => {
    if (url === endpoint) return response(report);
    if (url.includes('/compare-matrix?')) return response({items: []});
    return null;
  }, false, true);
  assert.ok(index.includes('/static/js/latex-audit.js') && index.includes('id="latex-audit-workbench"'));
  const host = new Element();
  h.doc.appendChild(host);
  h.window.LatexAudit.mount(host);
  const form = host.querySelector('form');
  const fields = Array.from(form.querySelectorAll('textarea'));
  const paths = Array.from(form.querySelectorAll('input'));
  fields[0].value = 'draft content';
  fields[1].value = 'bib content';
  paths[2].checked = false;
  await form.emit('submit');
  assert.deepEqual(h.calls.filter(call => call.url === endpoint)[0].body, {
    tex_content: 'draft content', bib_content: 'bib content', use_llm: false,
  });
  assert.equal(host.querySelector('.pm-critical').textContent, '冲突');
  assert.match(host.textContent, /块 #4/);
  assert.doesNotMatch(host.textContent, /块 #null/);
  assert.match(host.textContent, /稿件章节.*按原文修正百分比.*Results · 块 #4.*91.5%/);
  assert.ok(host.textContent.includes(markup));
  assert.equal(host.querySelectorAll('img').length, 0);
  const copy = Array.from(host.querySelectorAll('button')).find(node => node.textContent === '复制 Markdown 审计报告');
  await copy.emit('click');
  assert.deepEqual(h.clipboard, [report.markdown]);
  fields[0].value = '';
  fields[1].value = '';
  paths[0].value = '/tmp/draft.tex';
  paths[1].value = '/tmp/references.bib';
  await form.emit('submit');
  assert.deepEqual(h.calls.filter(call => call.url === endpoint)[1].body, {
    tex_path: '/tmp/draft.tex', bib_path: '/tmp/references.bib', use_llm: false,
  });
});

test('实际课题工作台挂载脚本、文献入口与生产 GET，备注提交不触发项目目标保存',async()=>{
  assert.ok(index.includes('/static/js/project-papers.js'));
  assert.ok(index.includes('/static/css/project-papers.css'));
  const h=await harness([],()=>null,true);
  const select=Array.from(h.container.querySelectorAll('[data-rp-action]')).find(x=>x.dataset.pid===PID);
  await select.emit('click');await settle();
  assert.ok(h.host());assert.ok(h.calls.some(x=>x.url.includes(PID+'/papers')));
  await h.search('推理');assert.equal(h.calls.some(x=>x.method==='PATCH'),false);
  await h.action('add',PAPER);await settle();assert.equal(h.data.get(PID).items.length,1);
  assert.ok(h.container.textContent.includes('课题文献架'));
});

test('同课题新挂载读到新版后，旧清单迟到不能覆盖新版',async()=>{
  const slow=deferred();let delay=false;
  const h=await harness([item()],async url=>{
    if(url.includes(PID+'/papers?')&&delay){delay=false;await slow.promise;return response({status:'ok',shelf:shelf(PID,[{...item(),note:'旧版本备注'}])});}
  });
  delay=true;const old=h.action('refresh');await settle();
  h.data.get(PID).revision=2;h.data.get(PID).items[0].note='当前新版本备注';
  await h.mount(PID);slow.resolve();await old;
  assert.match(h.host().textContent,/当前新版本备注/);assert.equal(h.host().textContent.includes('旧版本备注'),false);
});

test('已确认文献变更只更新目标草稿的已知版本，未保存研究目标仍保留',async()=>{
  const h=await harness([],()=>null,true);
  await Array.from(h.container.querySelectorAll('[data-rp-action]')).find(x=>x.dataset.pid===PID).emit('click');await settle();
  h.doc.getElementById('rp-objective').value='尚未提交的目标草稿';
  await h.doc.getElementById('rp-objective').emit('input');
  await h.search('相关论文');await h.action('add',PAPER);await settle();
  assert.equal(h.doc.getElementById('rp-objective').value,'尚未提交的目标草稿');
  await h.doc.getElementById('rp-form').emit('submit');await settle();
  const patch=h.calls.find(x=>x.method==='PATCH');
  assert.equal(patch.body.revision,2);assert.equal(patch.body.objective,'尚未提交的目标草稿');
});

test('查询尚无回执仍保留原请求，重试不因输入变动更换正文',async()=>{
  let first=true;
  const h=await harness([item()],(url,method)=>{
    if(method==='POST'&&first){first=false;throw Error('响应未知');}
  });
  await h.edit('固定正文');await h.action('save',PAPER);await h.action('receipt');
  assert.match(h.host().textContent,/暂无回执/);
  assert.equal(h.all('[data-pp-note]')[0].disabled,true);
  h.all('[data-pp-note]')[0].value='后来的输入';await h.action('retry');
  const posts=h.calls.filter(x=>x.method==='POST');assert.deepEqual(posts[0].body,posts[1].body);
  assert.equal(h.data.get(PID).items[0].note,'固定正文');
});

test('先前课题详情迟到不开放新课题操作或写入先前备注',async()=>{
  const slow=deferred();let delay=false;
  const h=await harness([item()],async url=>{
    if(url.includes(PID+'/papers?')&&delay){delay=false;await slow.promise;return response({status:'ok',shelf:shelf(PID,[{...item(),note:'旧请求才有的备注'}])});}
  });
  delay=true;const old=h.action('refresh');await settle();await h.mount(OTHER);
  slow.resolve();await old;
  assert.equal(h.host().textContent.includes('旧请求才有的备注'),false);
  assert.equal(h.host().textContent.includes('保存备注与状态'),false);
  assert.equal(h.calls.some(x=>x.method==='POST'),false);
});

test('实际本机库检索保留斜杠 ID，入架、手动状态、打开与软移出恢复沿原 ID',async()=>{
  const h=await harness([]);await h.search('固定预算');
  assert.ok(h.calls.some(x=>x.url==='/api/research-projects/'+PID+'/papers/search?q='+encodeURIComponent('固定预算')+'&offset=0'));
  await h.action('add',PAPER);assert.equal(h.data.get(PID).items.length,1);
  await h.edit('仅读摘要，继续核对正文','read');await h.action('save',PAPER);
  const post=h.calls.filter(x=>x.method==='POST').at(-1);
  assert.equal(post.body.paper_id,PAPER);assert.equal(post.body.note,'仅读摘要，继续核对正文');assert.equal(post.body.reading_status,'read');
  assert.match(h.host().textContent,/已阅读（手动标记）/);
  await h.action('open',PAPER);assert.deepEqual(h.opens,[PAPER]);assert.equal(h.panels.length,1);
  await h.action('remove',PAPER);assert.equal(h.all('[data-pp-action]').some(x=>x.dataset.ppAction==='open'),false);
  // 检索结果仍知道移出身份，恢复保留原备注，不发送新增请求覆盖。
  await h.search('固定预算');await h.action('restore',PAPER);
  assert.equal(h.data.get(PID).items[0].note,'仅读摘要，继续核对正文');
  assert.ok(h.calls.some(x=>x.body?.action==='restore'));
});

test('原响应丢失锁住原正文，回执确认清除未知状态；重复尝试同一请求',async()=>{
  let fail=true;
  const h=await harness([item()],(url,method,body,{data,receipts})=>{
    if(method==='POST'&&fail){fail=false;const s=data.get(PID);s.revision++;Object.assign(s.items[0],{note:body.note,reading_status:body.reading_status});
      receipts.set(body.request_id,{request_id:body.request_id,project_id:PID,paper_id:PAPER,action:body.action,project_revision:s.revision,changed:true,replayed:false});
      throw Error('响应丢失');}
  });
  await h.edit('原请求正文');await h.action('save',PAPER);
  assert.match(h.host().textContent,/尚未确认/);
  assert.equal(h.all('[data-pp-note]')[0].disabled,true);
  h.all('[data-pp-note]')[0].value='篡改未知正文';
  await h.action('receipt');assert.equal(h.all('[data-pp-note]').length,0);
  assert.equal(h.data.get(PID).items[0].note,'原请求正文');
  assert.equal(h.calls.filter(x=>x.method==='POST').length,1);
  assert.ok(h.calls.some(x=>x.url.includes('/requests/')));
});

test('未知未写入时重试正文与请求号相同，重开同课题在途结束后按钮恢复',async()=>{
  const slow=deferred();let fail=true,delay=false;
  const h=await harness([item()],async(url,method)=>{
    if(method==='POST'&&fail){fail=false;throw Error('未收到响应');}
    if(method==='POST'&&delay){delay=false;await slow.promise;}
  });
  await h.edit('固定原正文');await h.action('save',PAPER);delay=true;
  const retry=h.action('retry');await settle();await h.mount(PID);slow.resolve();await retry;
  const posts=h.calls.filter(x=>x.method==='POST');assert.equal(posts.length,2);assert.deepEqual(posts[0].body,posts[1].body);
  assert.equal(h.all('[data-pp-action]').find(x=>x.dataset.ppAction==='edit').disabled,false);
  assert.equal(h.data.get(PID).items[0].note,'固定原正文');
  assert.match(h.host().textContent,/固定原正文/);
});

test('旧版本拒绝保留草稿，重读后仍用旧编辑版本，取消才载入最新备注',async()=>{
  const h=await harness([item()]);await h.edit('尚未提交的研究备注');
  h.data.get(PID).revision=2;h.data.get(PID).items[0].note='另一窗口的新备注';
  await h.action('save',PAPER);assert.match(h.host().textContent,/保存未确认/);assert.equal(h.host().textContent.includes('文献已保存'),false);
  assert.equal(h.all('[data-pp-note]')[0].value,'尚未提交的研究备注');
  await h.action('refresh');await h.action('save',PAPER);
  const posts=h.calls.filter(x=>x.method==='POST');assert.equal(posts.at(-1).body.revision,1);
  await h.action('cancel',PAPER);assert.match(h.host().textContent,/另一窗口的新备注/);
});

test('迟到课题清单或检索不替换新课题，原草稿在切换后保留',async()=>{
  const slow=deferred();let delay=false;
  const h=await harness([item()],async(url)=>{
    if(url.includes('/papers/search?')&&delay){delay=false;await slow.promise;return response({status:'ok',project_id:PID,papers:[{id:'old-result',title:'旧课题检索'}],total:1});}
  });
  await h.edit('原课题草稿');delay=true;const searching=h.search('A 范围');await settle();await h.mount(OTHER);
  slow.resolve();await searching;assert.equal(h.host().textContent.includes('旧课题检索'),false);assert.equal(h.host().textContent.includes('原课题草稿'),false);
  await h.mount(PID);assert.equal(h.all('[data-pp-note]')[0].value,'原课题草稿');
  assert.equal(h.calls.some(x=>x.method==='POST'),false);
});

test('另一课题或错论文回执不宣布成功、不清空原草稿',async()=>{
  const h=await harness([item()],(url,method,body)=>method==='POST'?response({status:'ok',receipt:{request_id:body.request_id,project_id:OTHER,paper_id:PAPER,action:'edit',project_revision:2,changed:true,replayed:false}}):null);
  await h.edit('当前课题原稿');await h.action('save',PAPER);
  assert.match(h.host().textContent,/回执与原课题或请求不一致/);
  assert.equal(h.all('[data-pp-note]')[0].value,'当前课题原稿');assert.equal(h.changes.length,0);
  assert.ok(h.all('[data-pp-action]').find(x=>x.dataset.ppAction==='retry'));
});

test('实际缺失、标题变化与不可用分别展示，归档禁写且原记录仍可查看',async()=>{
  const rows=[{...item(),paper_state:'missing',title:null,note:'保留的缺失引用'},{...item(PID,'changed'),paper_state:'changed',title:'当前变更题目'}, {...item(PID,'unavailable'),paper_state:'unavailable',title:null}];
  const h=await harness(rows);assert.match(h.host().textContent,/原论文已不存在/);assert.match(h.host().textContent,/标题已变化/);assert.match(h.host().textContent,/原论文库不可读/);
  assert.equal(h.all('[data-pp-action]').filter(x=>x.dataset.ppAction==='open').length,1);
  h.data.get(PID).project_status='archived';await h.action('refresh');
  assert.equal(h.all('[data-pp-action]').find(x=>x.dataset.ppAction==='edit').disabled,true);
  assert.match(h.host().textContent,/保留的缺失引用/);
});

test('首次列表或检索降级不是空文献，损坏列表禁写，用户文字安全展示',async()=>{
  let fail=true,degrade=false;
  const h=await harness([],url=>{
    if(url.includes('/papers?')&&!url.includes('/papers/search?')&&fail)return response({detail:'库不可读'},503);
    if(url.includes('/papers/search?')&&degrade)return response({status:'ok',project_id:PID,degraded:true,degraded_reason:'原库不可用',papers:[],total:0});
  });
  assert.match(h.host().textContent,/尚未确认/);assert.equal(h.host().textContent.includes('当前范围尚无文献'),false);
  fail=false;h.data.get(PID).items=[{...item(),note:'<script>run()</script>',title:'<img onerror=bad()>',title_at_add:'<img onerror=bad()>'}];
  await h.action('refresh');assert.equal(walk(h.doc).some(x=>['script','img'].includes(x.tag)),false);
  degrade=true;await h.search('test');assert.match(h.host().textContent,/检索失败：原库不可用/);assert.equal(h.host().textContent.includes('本次标题/摘要没有命中'),false);
  h.data.get(PID).project_id=OTHER;await h.action('refresh');assert.match(h.host().textContent,/身份不一致/);
  assert.equal(h.all('[data-pp-action]').find(x=>x.dataset.ppAction==='edit').disabled,true);
});

test('已确认写入后的读取错误仍说明已保存，不要求用新正文重试保存',async()=>{
  const h=await harness([item()]);await h.edit('实际已保存');
  const container=h.host();container.remove();const next=new Element();next.id='rp-papers';h.doc.appendChild(next);
  await h.window.ProjectPapers.mount(next,project(PID),async()=>{throw Error('刷新失败');});await settle();
  await h.action('save',PAPER);assert.match(h.host().textContent,/文献已保存；后续读取失败/);
  assert.equal(h.all('[data-pp-action]').some(x=>x.dataset.ppAction==='retry'),false);
});

test('标题摘要检索分页沿当前课题，中文元数据降级清楚展示',async()=>{
  const h=await harness([],url=>{
    if(url.includes('/papers/search?')){
      const offset=Number(new URL(url,'http://local').searchParams.get('offset'));
      return response({status:'ok',project_id:PID,metadata_zh_search:'unavailable',total:23,
        papers:[{id:'page/'+offset,title:'原标题 '+offset}]});
    }
  });
  await h.search('片段');
  assert.match(h.host().textContent,/标题\/摘要原文片段匹配：23 条/);
  assert.match(h.host().textContent,/中文元数据检索不可用/);
  await h.action('next');
  assert.ok(h.calls.some(x=>x.url.endsWith('/papers/search?q='+encodeURIComponent('片段')+'&offset=20')));
  assert.match(h.host().textContent,/原标题 20/);
  await h.action('previous');assert.match(h.host().textContent,/原标题 0/);
});

test('检索响应属于另一课题时不显示或提供入架按钮',async()=>{
  const h=await harness([],url=>url.includes('/papers/search?')?response({status:'ok',project_id:OTHER,
    metadata_zh_search:'available',papers:[{id:PAPER,title:'错课题检索'}],total:1}):null);
  await h.search('片段');
  assert.match(h.host().textContent,/检索失败：论文检索结果无法判读/);
  assert.equal(h.host().textContent.includes('错课题检索'),false);
  assert.equal(h.all('[data-pp-action]').some(x=>x.dataset.ppAction==='add'),false);
});

const discoverySource=readFileSync(new URL('../js/research-discovery.js',import.meta.url),'utf8');

function discoveryHarness(respond) {
  const doc=new Element('document'),host=new Element();
  host.id='research-discovery-workbench';
  doc.appendChild(host);
  doc.getElementById=id=>[doc,...walk(doc)].find(node=>node.id===id)||null;
  doc.createElement=tag=>new Element(tag);
  const calls=[],copies=[],refreshes=[],opened=[];
  const window={
    ProjectWorkbench:{refreshList:async()=>refreshes.push(true),open:async id=>opened.push(id)},
  };
  vm.runInContext(discoverySource, ensureUtilInContext(vm.createContext({
    document:doc, window, URL, navigator:{clipboard:{writeText:async text=>copies.push(text)}},
    fetch:async(url,options)=>{
      calls.push([url, JSON.parse(options.body)]);
      return respond(url);
    },
  })));
  const byId=id=>doc.getElementById('discovery-'+id);
  const actions=()=>walk(host).filter(node=>node.dataset.discoveryAction);
  return {host,window,calls,copies,refreshes,opened,byId,actions};
}

test('课题工作台拓文显示外部及本机证据，所选方向和论文一键建课题', async () => {
  assert.match(index, /id="research-discovery-workbench"/);
  assert.match(index, /<script src="\/static\/js\/research-discovery.js" defer><\/script>/);
  const unsafe='<img src=x onerror=alert(1)>';
  const item={title:unsafe, evidence_id:'P1', url:'javascript:alert(1)', relation:'cited_by',
    relevance_score:86,relevance_reasons:['直接引用种子论文'],in_library:true};
  const direction={title:'高效图检索',description:'等预算控制',why_now:'有可复跑基线',entry_hypothesis:'收益来自路由',
    key_baselines:[item],lanes:[{query_en:'sparse graph retrieval',requirement:'有消融'}]};
  const h=discoveryHarness(url=>response(url.endsWith('/seed-expand') ? {
    expansion_id:PID,title:'种子论文',landscape_summary:'图检索脉络',landscape_evidence:[item],
    related_papers:[item,{...item,evidence_id:'P2',title:'外部候选',url:'https://arxiv.org/abs/2501.00001'}],
    research_gaps:[{gap:'机制增益未核对',rationale:'做对照',evidence:[item]}],
    candidate_directions:[direction,{...direction,title:'第二个切口'}],markdown:'# 拓文',
  } : {project:{title:'已保存课题',id:PID},direction_status:'active',added_papers:['p1'],skipped_papers:[]}));
  h.byId('seed-kind').value='paper_id';
  h.byId('seed-input').value=PAPER;
  await h.byId('seed-form').emit('submit');
  assert.deepEqual(h.calls[0],['/api/discovery/seed-expand',{paper_id:PAPER,auto_ingest:false,fetch_fulltext:false,use_llm:true}]);
  assert.match(h.host.textContent,/86\/100.*本机库/);
  assert.ok(h.host.textContent.includes(unsafe));
  assert.equal(walk(h.host).filter(node=>node.tag==='img'||node.href?.startsWith('javascript:')).length,0);
  const picks=walk(h.byId('seed-result')).filter(node=>node['aria-label']?.includes('加入课题'));
  picks[1].checked=false;
  h.byId('seed-activate').checked=true;
  await h.actions().filter(node=>node.dataset.discoveryAction==='build')[1].emit('click');
  assert.deepEqual(h.calls[1],[`/api/discovery/seed-expansions/${PID}/build-project`,{
    direction_index:1,paper_ids:['P1'],auto_ingest_missing:false,activate_direction:true,
  }]);
  assert.match(h.host.textContent,/已保存课题.*方向已激活/);
  assert.equal(h.refreshes.length,1);
  await walk(h.host).find(node=>node.textContent==='打开课题').emit('click');
  assert.deepEqual(h.opened,[PID]);
});

test('Idea 红队入口显示证据、Kill-Test、调整方案及 Markdown，绿灯才能建课题', async () => {
  let verdict='pivot';
  const h=discoveryHarness(url=>response(url.endsWith('/idea-validate') ? {
    validation_id:PID,verdict,verdict_summary:'先核对路由',queries:['sparse graph routing'],
    closest_prior_art:[{title:'Graph routing',source_url:'https://example.org/route',overlap_level:'high',
      overlap_basis:'标题/摘要',what_already_done:'稀疏路由',delta_from_idea:'固定预算'}],
    hidden_assumptions:[{assumption:'步骤可复跑',red_team_challenge:'能访问数据吗',evidence_clue:'查许可证'}],
    feasibility_audit:Object.fromEntries(['novelty','technical_soundness','data_and_baselines','compute_and_engineering']
      .map(key=>[key,{score:1,score_type:'证据就绪度',reason:'写明审计依据'}])),
    kill_test:{duration_estimate:'一天',minimal_steps:['只切换机制'],kill_criterion:'算力超限'},
    pivot_variants:verdict==='pivot'?[{title:'换为等预算对照',description:'保留数据',benefit:'易复跑'}]:[],
    markdown:'# 红队报告',
  } : {project:{title:'新课题',id:PID},direction_status:'draft',added_papers:['p1'],skipped_papers:[]}));
  h.byId('idea-input').value='验证图检索';
  h.byId('idea-compute').value='单卡 4090';
  h.byId('idea-online').checked=false;
  await h.byId('idea-form').emit('submit');
  assert.deepEqual(h.calls[0],['/api/discovery/idea-validate',{
    idea:'验证图检索',compute_budget:'单卡 4090',target_venue:'',constraints:'',online_search:false,use_llm:true,
  }]);
  assert.match(h.host.textContent,/黄灯.*Graph routing.*能访问数据吗.*Kill-Test.*算力超限.*换为等预算对照/);
  assert.equal(h.actions().find(node=>node.dataset.discoveryAction==='build'),undefined);
  await h.actions().find(node=>node.dataset.discoveryAction==='copy').emit('click');
  assert.deepEqual(h.copies,['# 红队报告']);
  verdict='go';
  await h.byId('idea-form').emit('submit');
  await h.actions().find(node=>node.dataset.discoveryAction==='build').emit('click');
  assert.deepEqual(h.calls.at(-1),[`/api/discovery/idea-validations/${PID}/build-project`,{auto_ingest_missing:true}]);
  assert.match(h.host.textContent,/新课题.*方向已保存为草稿/);
});
