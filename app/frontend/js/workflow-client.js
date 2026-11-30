/* app/frontend/js/workflow-client.js — C7 工作流面板客户端

职责:
  - 列出内置 workflow 模板(GET /api/workflows)
  - 卡片展开:参数输入 + 执行按钮 + 实时进度/日志
  - 调 POST /api/workflows/{name}/run,前端把 step 状态画成进度条
  - 真实状态轮询、已完成步骤/验收/产物展示与持久化历史

注意:不依赖外部库,只 fetch + DOM 操作。
*/
(function () {
  'use strict';

  const API = {
    list: '/api/workflows',
    history: '/api/workflows/runs',
    generate: '/api/workflows/ai-generate',
    distill: '/api/workflows/ai-distill',
    detail: (n) => `/api/workflows/${encodeURIComponent(n)}`,
    run: (n) => `/api/workflows/${encodeURIComponent(n)}/run`,
    // 确认一份挂起的工作流计划（低置信度时自动路由会先挂起不执行）
    confirm: '/api/workflows/confirm',
    // ⚠⚠⚠ 2026-10-07 新增：查一条**进行中** run 的实时状态。
    //   没有它，前端在这个**阻塞**请求上只能干等
    //   （实测 repro_bench 27.1s、benchmark 真跑一格 ≈600s），
    //   而「不知道进度」正是 8e96c82 之前那版假进度条的成因。
    status: (rid) => `/api/workflows/runs/${encodeURIComponent(rid)}`,
    stop: (rid) => `/api/workflows/runs/${encodeURIComponent(rid)}/stop`,
    approval: (rid) => `/api/workflows/runs/${encodeURIComponent(rid)}/approval`,
    output: (path) => '/api/workflows/output?path=' + encodeURIComponent(path),
  };

  // =================================================================
  // 收尾汇总文案 —— **纯函数**（不碰 DOM、不读模块状态），且**必须导出**
  // =================================================================
  //
  // ## 为什么要抽出来
  // 这段原本内联在 `_run` 的收尾 `setTimeout` 里，而
  // `workflow_status.test.mjs` 用**同构函数复刻**了一份做断言 ——
  // 于是真实代码改了它**不会红**，测试测的是副本。
  // 同一个毛病本项目在 `papers.js::importDoneText` 上治过一次，
  // 那次是抽纯函数 + `node:vm` 真执行。
  //
  // ## 验收（`s.accept`）为什么必须单列
  // 引擎的语义（`workflows/engine.py`）：**验收未通过的步骤 `status` 仍是
  // `ok`** —— 它确实跑完了，只是没达标。而「执行失败」是「没跑成」，两者
  // 排查方向整个反过来。
  //
  // ⇒ 照原样计数，收尾就会写「⚠️ 部分完成 · 5 步成功」，而那 5 步里有 1 步
  // **没过验收**。那正是本项目在治的病：把「跑完了」说成「成功了」。
  //
  // ## 为什么 `isOk` 分支也要报验收
  // 后端现在把验收失败算成 `partial`，理论上 `ok` 的 run 不该有验收失败。
  // 但**前端不能假设后端永远对** —— 假设一旦破，前端就成了那个
  // 把故障渲染成肯定结论的地方（这项目吃过好几次）。
  /**
   * 后端的**错误信封** ⇒ 面板该显示什么；正常信封返回 null。
   *
   * ## 为什么必须是纯函数
   * 这段判定原来内联在 `run()` 的 `fetch` 之后，内联时判据只能
   * 去正则匹配源码 —— 而这段代码的错误**恰恰是「看起来对」**：
   * `data.result || {}` 永远不会抛错，只是把错误变成了一句自相矛盾的
   * 「❌ 失败 · 0 步出错 · 详见日志」。
   *
   * ## 判别式为什么用 `error` 键
   * 后端 `app/backend/workflows_api.py` 的两种信封**互斥**：
   *
   *     成功  {status, run_status, run_id, workflow, result, elapsed_ms, degraded}
   *     失败  {status, error, run_id}          ← 没有 result
   *
   * ⚠ 成功信封里也可能带 `degraded`（一个对象），但**不带 `error`**；
   *   「engine 不可用」那个降级信封才是 `status:'degraded'` + `error`。
   *   所以判据是「有没有 `error`」，不是「status 是不是 degraded」。
   *
   * @param {object} data 后端响应
   * @returns {?{text: string, log: string, cls: string, pct: number}}
   */
  function runErrorEnvelope(data) {
    if (!data || !data.error) return null;
    const why = String(data.error);
    const degraded = data.status === 'degraded';
    return {
      text: degraded ? `⚠️ 降级：${why}` : `❌ 失败：${why}`,
      // 降级 = 这次**根本没跑起来**，说成「失败 · 0 步出错」会把
      // 排查方向指向步骤，而真相是模板找不到 / engine 不可用。
      log: degraded
        ? `⚠️ 降级：${why}（这次没有跑起来，不是步骤出错）`
        : `❌ 失败：${why}`,
      cls: degraded ? 'warn' : 'err',
      pct: 100,
    };
  }

  function runSummaryText(steps, result) {
    const isUnverifiedStep = (step) => step.status === 'unverified' || (step.status === 'ok' && step.accept === 'unverified');
    const list = steps || [];
    const res = result || {};
    const finalStatus = res.status || 'unknown';
    const elapsed = res.elapsed_ms || 0;

    const okCount = list.filter((s) => s.status === 'ok').length;
    const failCount = list.filter((s) => s.status === 'failed').length;
    const skipCount = list.filter((s) => s.status === 'skipped').length;
    const accFailed = list.filter((s) => s.accept === 'failed');
    const accFailCount = accFailed.length;
    const unverified = list.filter(isUnverifiedStep);
    // 「跑完**且**达标」—— 不许把没达标的算成成功
    const verifiedCount = okCount - accFailCount - unverified.filter(s => s.status === 'ok').length;
    // 没声明验收 ≠ 验过通过。汇总里报一次，步骤行不刷屏。
    //
    // ⚠ 2026-10-03 修：原来写的是 `s.accept === 'not_declared'`。
    //   `accept` **整个字段缺失**的步骤（形状不对的后端、或旧载荷）
    //   既不等于 `passed` 也不等于 `not_declared` ⇒ 两边都不进
    //   ⇒ 它从验收账上**整个消失**：既没报「未通过」，也没报「未声明」。
    //   而用户读到的是「✅ 完成」—— 把「不知道验没验」说成「验过了」。
    //   ⚠ 但**不能**放宽成「不是 passed/failed 就都算未声明」：
    //   后端对 failed / skipped 的步骤发 `accept: null`，那属于
    //   `skipped_or_failed` 那一栏（「没轮到处验」），不是「没声明」。
    //   混进去会让汇总里的「未声明验收」虚高 —— 引擎把它们分成两栏
    //   就是为了不让「没验过」看起来像「验过没问题」。
    //   ⇒ 只补上真正无解的那一类：**跑成了**（ok）却整个没有 accept 字段。
    const accNoneCount = list.filter(
      (s) => s.accept === 'not_declared'
        || (s.accept == null && s.status === 'ok')).length;
    // 验收失败的步骤，其 warning 里已经含「验收未通过…」，不再重复计进 warn
    const warnCount = list.filter(
      (s) => (s.warning || s.status === 'warn') && s.accept !== 'failed' && !isUnverifiedStep(s)).length;

    const isOk = finalStatus === 'ok';
    const isPartial = finalStatus === 'partial';
    const pct = ['ok', 'partial', 'failed', 'interrupted'].includes(finalStatus) ? 100 : 0;
    const cls = isOk ? 'ok' : (isPartial || finalStatus === 'interrupted' ? 'warn' : 'err');

    const failNote = failCount ? ` / ${failCount} 步失败` : '';
    const accNote = accFailCount ? ` / ${accFailCount} 步未通过验收` : '';
    const accNoneNote = accNoneCount ? ` / ${accNoneCount} 步未声明验收` : '';
    const unverifiedNote = unverified.length ? ` / ${unverified.length} 步验收待核实` : '';
    const warnNote = warnCount ? ` / ${warnCount} 步有警告` : '';
    const skipNote = skipCount ? ` / ${skipCount} 步跳过` : '';

    let summary, logMsg;
    if (isOk) {
      // ⚠ 2026-10-03 修：`accNoneNote` 原来**只在 isPartial 分支用**。
      //   于是 `status==='ok'` 且有 `accept==='not_declared'` 的步骤时，
      //   界面是绿条 + 「✅ 完成 · N 步」+ 日志「🎉 工作流完成」——
      //   **一个字都不提没验过**。
      //   这不是假想：7 个模板里 `citation_audit`（5 步）和 `paper_ingest`
      //   （1 步）**零 `accept:` 声明**，跑完就是纯绿的「已验证通过」。
      //   后端 `result.acceptance.{declared,passed,not_declared}` 早就给了，
      //   前端一次都没读（`engine.py` 的 docstring 明写「沉默不等于通过」）。
      //   ⚠ 注意 accNote（未通过验收）和 accNoneNote（没声明验收）是两回事，
      //     后端把它们分成两个计数器就是为了不让「没验过」混进「验过没过」。
      summary = `✅ 完成 · ${verifiedCount} 步` + accNote + warnNote +
                accNoneNote + unverifiedNote + ` · ${elapsed} ms`;
      logMsg = `🎉 工作流完成 · 耗时 ${elapsed} ms` +
        (accFailCount
          ? `（⚠ ${accFailCount} 步未通过验收：${accFailed.map((s) => s.id).join('、')}）`
          : (accNoneCount
            ? `（ℹ 其中 ${accNoneCount} 步**没有声明验收条件**——`
              + '跑完了但没验过达标与否，模板没写 accept:）'
            : (warnCount ? `（其中 ${warnCount} 步有警告，详见日志）` : '')));
    } else if (isPartial) {
      summary = `⚠️ 部分完成 · ${verifiedCount} 步成功` + failNote + accNote +
                warnNote + skipNote + accNoneNote + unverifiedNote;
      logMsg = `⚠️ 工作流部分完成：有些步骤没跑成或没达标，但已完成的步骤结果仍然有效` +
                ` · 耗时 ${elapsed} ms` +
                (accFailCount
                  ? `（${accFailCount} 步跑完了但**没通过验收**：${accFailed.map((s) => s.id).join('、')}）`
                  : '');
    } else if (finalStatus === 'interrupted') {
      summary = (res.stop_reason === 'user' ? '⏹ 已按请求停止' : '⏹ 运行中断') + ' · 已保存的产物仍可查看';
      logMsg = res.stop_reason === 'user'
        ? '已停止后续步骤；停止前完成的步骤和产物已保留。'
        : (res.error || '应用退出时运行没有结束，本次没有自动重跑');
    } else {
      summary = `❌ 失败 · ${failCount} 步出错` + accNote + unverifiedNote;
      logMsg = `⛔ 工作流失败 · 详见日志`;
    }
    return {
      summary, logMsg, cls, pct,
      okCount, verifiedCount, failCount, skipCount, warnCount,
      accFailCount, accFailIds: accFailed.map((s) => s.id),
      accNoneCount,
    };
  }

  // =================================================================
  // 步骤行文案 —— **纯函数**（不碰 DOM），且**必须导出**
  // =================================================================
  //
  // ## 为什么要抽出来（2026-10-03）
  // 这段原本内联在 `_run` 的定时渲染里。副作用是：`tests/app/test_workflow_warning_visible.py`
  // 只能用**源码正则**守它，而本会话已经被正则锚点咬过两次
  // （文件里有两处 `const cls =`，`re.search` 拿错了那处 ⇒ 假红）。
  //
  // 正则守不住的形态很具体：把 `warned` 从三元里删掉、但把
  // `const warned = !!s.warning;` 留在原地，邻近匹配照样通过 ——
  // **邻近 ≠ 连线**（那条判据的注释里已经记了这个教训）。
  // 抽成纯函数后判据可以直接**喂输入、看输出**，这类变异立刻变红。
  //
  // ## 语义（`s.accept`）
  // 引擎的语义是：**验收未通过的步骤 `status` 仍是 `ok`** ——
  // 它确实跑完了，只是没达标。⇒ 状态标本身必须带出这个事实，
  // 否则界面上是「[OK] viz ⚠ 验收未通过…」—— **状态标说成功、
  // 旁边说没达标，自相矛盾**。
  function stepLineBlock(s) {
    const st = s || {};
    const status = st.status || 'unknown';
    const warned = !!st.warning;
    const accFailed = st.accept === 'failed';
    const unverified = status === 'unverified' || (status === 'ok' && st.accept === 'unverified');
    // ⚠⚠ 2026-10-04 补：**未声明验收**也必须与「验收通过」长得不一样。
    //
    //   引擎的纪律是「模板没写 accept = 没验过」，`runSummaryText` 早就把它
    //   算进 `accNoneCount` 并在汇总里报「N 步未声明验收」。
    //   而这一层（步骤行）**只认 accFailed**，于是：
    //
    //       accept: 'passed'         →  ✅ [OK] S      cls=ok
    //       accept: 'not_declared'   →  ✅ [OK] S      cls=ok    ← 逐字节相同
    //       accept 字段整个缺失      →  ✅ [OK] S      cls=ok    ← 逐字节相同
    //
    //   （node:vm 真执行 `stepLineBlock` 实测，同一个 id 下三行输出完全一致。
    //   第一版探针拿 `report` 和 `index` 两个不同 id 比，text 里 id 不同所以
    //   「不相等」——**那恰恰掩盖了问题**，用户看到的就是两个都绿的 ✅。）
    //
    //   ⇒ 汇总层披露了、步骤行不说 ⇒ 上下两层自相矛盾，
    //     而步骤行才是用户**逐条扫**的那一层。
    //
    // ⚠ 「accept 字段整个缺失」要和 `not_declared` 同等对待：
    //   `runSummaryText` 的 `accNoneCount` 已经把
    //   `s.accept == null && s.status === 'ok'` 也算进去了（形状不对的后端
    //   或旧载荷）。两层口径必须一致，否则汇总说 2 步、这里只标 1 步。
    //   ⚠ 但**不能**放宽成「不是 passed 就都算未声明」——
    //   failed / skipped 的步骤后端发 `accept: null`，那属于「没轮到处验」，
    //   混进来会让数字虚高（同 `runSummaryText` 里的同款理由）。
    const accNone = (st.accept === 'not_declared')
      || (st.accept == null && status === 'ok');
    // 有 warning 的步骤不能按干净的 ok 画（2026-10-02 修，见调用点历史注释）
    //
    // ⚠ 2026-10-03 实测出的真缺陷：`accFailed` 原本**只进了文字、没进这里**。
    //   之所以一直没暴露：引擎在验收失败时会同时挂一条 warning
    //   （`workflows/engine.py` 的 `_append_warning`），于是 `warned` 通常也
    //   成立、cls 恰好是 warn —— 让人以为样式已经处理过验收了。
    //   **前端不能假设后端永远对**（与 `runSummaryText` 里 `isOk` 分支
    //   也要报验收是同一条原则）：一旦那份 warning 丢了或被覆盖，
    //   界面立刻退回绿色，而那正是本项目治了好几轮的假绿灯。
    const cls = status === 'failed' ? 'err'
              : (warned || accFailed || accNone || unverified || status === 'warn' || status === 'skipped') ? 'warn'
              : status === 'ok' ? 'ok' : '';
    const attached = st.task_literature;
    const literature = attached ? (attached.state === 'saved' && st.bundle_path
      ? ` · 批准时文献材料已入包：${attached.papers} 篇、${attached.excerpts} 个索引文本选段（背景附件）`
      : ' · 文献材料已准备，材料包保存未确认') : '';
    const verification = accFailed ? '·未通过验收' : unverified ? '·验收待核实'
      : accNone ? '·未声明验收' : st.accept === 'passed' ? '·验收通过' : '';
    const text = `${unverified || status === 'warn' ? '⚠️' : _statusIcon(status)} [${status.toUpperCase()}${verification}] ${st.id}` +
      (st.error ? ` — ${st.error}` : '') +
      (warned ? ` ⚠ ${st.warning}` : '') +
      (st.accept_detail ? `（验收：${st.accept_detail}）` : '') + literature;
    return { text, cls, warned, accFailed, accNone };
  }

  let _templates = [];          // 缓存
  let _definitionStatus = null;
  let listRequestSeq = 0;
  let _editor = null;
  let _activeName = null;       // 当前展开的 workflow
  const _runningRequests = new Set();
  let _taskContext = null;
  let _taskDraftNotice = '';
  let _prefillContext = null;
  let _prefillRequest = 0;
  const _taskRunBodies = new Map(); // 未确认时保留原号与内容，重试由账本确认，不重开运行。
  const _drafts = new Map();     // 仅当前页面会话，不写本地存储
  const _literatureDrafts = new Map(); // 当前任务的报告附件选择；关联改变时清空
  const _valueDrafts = new Map(); // 节点值记录须在运行前显式勾选
  const _runnerNodes = new Map(); // 保留轮询与预览正在使用的真实节点
  const _flowchartRuns = new WeakMap();
  let _recentRuns = [];
  let recentRunsSeq = 0;
  let _authorPanel = null;
  let aiReqSeq = 0;
  let _searchTerm = '';
  let _view = null;
  let navToken = 0;
  let canvasStartup = null;
  let canvasStartupFailed = false;
  let canvasRunToken = 0;
  let canvasRun = null;
  const activeRunIds = new Map();
  const submittedCanvasRunIds = new Map();
  const canvasApprovalRequests = new Map();
  const canvasApprovalReceipts = new Map();
  let canvasApprovalSequence = 0;
  let _historyOffset = 0;
  let _historyName = '';
  let _historyStatus = '';
  let _historyRequest = 0;
  let _detailRequest = 0;
  const RUN_LABEL = { pending: '等待执行', running: '执行中', ok: '执行完成', partial: '部分完成', failed: '执行失败', interrupted: '运行中断' };

  function escapeHtml(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, c => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
    }[c]));
  }

  function el(id) { return document.getElementById(id); }

  const FLOW_NODE_TYPE = {skill:'🧪 插件', prompt:'✨ AI 推理', human:'🛑 人工拍板', agent:'🤖 代理', bridge:'📤 投递'};
  const FLOW_STATE = {
    pending:'待执行', running:'执行中', waiting:'等待拍板', ok:'完成',
    warn:'有待核实项', failed:'失败', skipped:'已跳过',
  };

  function renderFlowchartStripHtml(steps, runSteps = null) {
    const source = Array.isArray(steps) ? steps.filter(step => step && step.id != null) : [];
    if (!source.length) return '';
    const byId = new Map(source.map(step => [step.id, step]));
    const states = new Map((runSteps || []).map(step => [step.id, step]));
    const depths = new Map(), visiting = new Set();
    function depth(step) {
      if (depths.has(step.id)) return depths.get(step.id);
      if (visiting.has(step.id)) return -1;
      visiting.add(step.id);
      const level = Math.max(-1, ...(step.depends_on || []).filter(id => byId.has(id)).map(id => depth(byId.get(id)))) + 1;
      visiting.delete(step.id);
      depths.set(step.id, level);
      return level;
    }
    const layers = [];
    for (const step of source) (layers[depth(step)] ??= []).push(step);

    function node(step) {
      const live = states.get(step.id);
      const kind = step.type || (step.skill ? 'skill' : step.prompt ? 'prompt' : step.human_decision ? 'human' : '');
      const type = Object.hasOwn(FLOW_NODE_TYPE, kind) ? FLOW_NODE_TYPE[kind] : '';
      let state = live?.human_decision?.state === 'waiting' ? 'waiting' : live?.status;
      if (state === 'ok' && (live.warning || live.accept === 'failed')) state = 'warn';
      if (!Object.hasOwn(FLOW_STATE, state)) state = 'pending';
      const elapsed = state !== 'pending' && Number.isFinite(live?.elapsed_ms) && live.elapsed_ms >= 0
        ? ` · ${(live.elapsed_ms / 1000).toFixed(1)} 秒` : '';
      const label = step.label || step.title || step.id;
      const deps = step.depends_on || [];
      return `<article class="wf-flowchart-node${runSteps ? ' is-' + state : ''}" data-step="${escapeHtml(step.id)}">
        ${type ? `<span class="wf-flowchart-type">${type}</span>` : ''}
        <strong title="${escapeHtml(step.id)}">${escapeHtml(label)}</strong>
        ${step.skill && step.skill !== label ? `<small>${escapeHtml(step.skill)}</small>` : ''}
        ${deps.length ? `<small class="wf-flowchart-deps">← ${deps.map(escapeHtml).join(' · ')}</small>` : ''}
        ${runSteps ? `<small class="wf-flowchart-state">${FLOW_STATE[state]}${elapsed}</small>` : ''}
      </article>`;
    }
    return `<div class="wf-flowchart-strip" role="region" aria-label="工作流流程图" tabindex="0">${layers.map(layer =>
      `<div class="wf-flowchart-layer">${layer.map(node).join('')}</div>`
    ).join('<span class="wf-flowchart-arrow" aria-hidden="true">→</span>')}</div>`;
  }

  function updateFlowchart(log, run = null, templateSteps = null) {
    if (!log) return;
    const previous = _flowchartRuns.get(log);
    const steps = templateSteps || previous?.steps || [];
    const snapshot = run || (templateSteps ? null : previous?.run);
    _flowchartRuns.set(log, {steps, run: snapshot});
    const parent = log.closest?.('.wf-detail') || log.closest?.('#wf-history-detail');
    const host = parent?.querySelector('.wf-flowchart-host');
    if (!host) return;
    const runSteps = snapshot ? (snapshot.steps || []).map(step => {
      if (snapshot.approval?.state !== 'waiting' || step.id !== snapshot.approval.step_id) return step;
      const requested = snapshot.approval.requested_at;
      return {...step, status:'waiting', elapsed_ms:Number.isFinite(requested) ? Math.max(0, Date.now() - requested * 1000) : step.elapsed_ms};
    }) : [];
    const ids = new Set(steps.map(step => step.id));
    const displayed = [...steps, ...runSteps.filter(step => !ids.has(step.id))];
    const html = renderFlowchartStripHtml(displayed, runSteps);
    if (host.flowchartHtml === html) return;
    const previousStrip = host.querySelector('.wf-flowchart-strip');
    const scrollLeft = previousStrip?.scrollLeft ?? 0;
    const focused = previousStrip && document.activeElement === previousStrip;
    host.innerHTML = html;
    host.flowchartHtml = html;
    const strip = host.querySelector('.wf-flowchart-strip');
    if (strip) {
      if (focused) strip.focus({preventScroll:true});
      strip.scrollLeft = scrollLeft;
    }
  }

  const HUMAN_GATE_PLAYBOOKS = ['scoop_and_abc_design', 'preregister_experiment_gate'];
  const PERSONAL_PLAYBOOKS = [...HUMAN_GATE_PLAYBOOKS, 'metric_freeze_and_human_eval', 'workspace_handoff_pack'];
  const PLAYBOOK_MULTILINE_PARAMS = new Set([
    'our_idea', 'competitors_notes', 'method_summary', 'dataset_and_baselines',
    'proposed_metrics', 'challenge_question', 'split_boundary', 'notes',
  ]);

  function hasHumanGate(tpl) {
    return (tpl?.steps || []).some(s => s?.type === 'human')
      || Boolean(tpl?.has_human_gate) || HUMAN_GATE_PLAYBOOKS.includes(tpl?.name);
  }

  function isPersonalPlaybook(tpl) {
    return (tpl?.tags || []).includes('个人范式') || PERSONAL_PLAYBOOKS.includes(tpl?.name);
  }

  // ============ 入口:加载列表 ============
  async function refresh(retryCanvas = false) {
    const list = el('wf-list');
    if (!list) return false;
    if (!_view) {
      setView(el('view-workflows') && window.WorkflowGraph?.Editor ? 'canvas' : 'templates');
      retryCanvas = true;
    }
    _capturePanelState();
    if (_view === 'history') return loadHistory();
    if (canvasStartup) return canvasStartup.promise;
    const canvasReady = _editor?.hasLoadedDraft && !el('wf-definition-canvas').hidden;
    if (_view !== 'canvas' || canvasReady || editorBusy() || (_editor?.hasSourceDraft && !retryCanvas))
      return loadTemplateList(list);

    const startup = {
      token: ++navToken,
      controller: typeof AbortController === 'function' ? new AbortController() : null,
    };
    canvasStartup = startup;
    startup.promise = (async () => {
      try {
        const loaded = await loadTemplateList(list, startup);
        startup.templatesLoaded = loaded;
        if (startup.token === navToken) await ensureCanvas(loaded ? _templates : [], startup);
        return loaded;
      } finally {
        if (canvasStartup === startup) canvasStartup = null;
      }
    })();
    return startup.promise;
  }

  async function loadTemplateList(list, startup = null) {
    const seq = ++listRequestSeq;
    const isCurrent = () => seq === listRequestSeq && _view !== 'history'
      && (!startup || startup.token === navToken);
    list.innerHTML = _viewButtons() + _templateContent('<div class="panel-loading">⏳ 加载工作流...</div>');
    try {
      const data = startup ? await requestEditorJson(API.list, undefined, startup) : await _requestJson(API.list);
      if (!isCurrent()) return false;
      if (!Array.isArray(data?.templates)) throw new Error('工作流列表响应无法判读');
      _templates = data.templates;
      _definitionStatus = data.definition_status || null;
      _renderList();
      return true;
    } catch (e) {
      if (isCurrent()) list.innerHTML = _viewButtons()
        + _templateContent(`<div class="panel-empty">⚠ 加载失败: ${escapeHtml(e.message)}</div>`);
      return false;
    }
  }

  const VIEW_LABELS = {canvas:'🎨 交互画布', templates:'📋 模板与运行', history:'📜 运行历史'};

  function _viewButtons() {
    return `<nav class="wf-view-switcher" aria-label="研究流程视图">${Object.entries(VIEW_LABELS).map(([view, label]) =>
      `<button type="button" class="${view === _view ? 'active' : ''}" aria-pressed="${view === _view}" data-wf-view="${view}">${label}</button>`
    ).join('')}</nav><div id="wf-canvas-retry" class="wf-definition-warning" role="status"${_view === 'templates' && canvasStartupFailed ? '' : ' hidden'}>交互画布暂不可用。可点击“交互画布”重试，或从模板配置并运行工作流。</div>`;
  }

  function _templateContent(html) {
    return `<div id="wf-template-content"${_view === 'canvas' && _editor ? ' hidden' : ''}>${html}</div>`;
  }

  function setView(view, resume = true) {
    if (view !== 'canvas') {
      cancelCanvasStartup();
      if (_view === 'canvas' || (view !== _view && (canvasRun || _editor?.canvasPreparation))) resetCanvasRun();
    }
    else canvasStartupFailed = false;
    const previous = _view;
    _view = view;
    const workspace = el('view-workflows'), panel = _editor?.panel;
    if (view === 'canvas') workspace?.classList.add('wf-workspace-canvas');
    else workspace?.classList.remove('wf-workspace-canvas');
    if (panel && view === 'canvas') {
      placeEditor();
      panel.hidden = false;
      if (previous !== 'canvas' && !el('wf-definition-canvas').hidden) {
        _editor.graph?.redraw();
        if (resume) {
          configureCanvasRun();
          resumeCanvasRun();
        }
      }
    } else if (panel && (previous === 'canvas' || panel.parentNode === workspace)) panel.hidden = true;
    const content = el('wf-template-content');
    if (content) content.hidden = view === 'canvas' && Boolean(panel);
    const retry = el('wf-canvas-retry');
    if (retry) retry.hidden = view !== 'templates' || !canvasStartupFailed;
    el('wf-list')?.querySelectorAll('[data-wf-view]').forEach(button => {
      const active = button.dataset.wfView === view;
      if (active) button.classList.add('active');
      else button.classList.remove('active');
      button.setAttribute('aria-pressed', String(active));
    });
  }

  function cancelCanvasStartup() {
    if (!canvasStartup) return;
    const startup = canvasStartup;
    ++navToken;
    canvasStartup = null;
    startup.controller?.abort();
    startup.release?.();
  }

  async function ensureCanvas(templates, startup) {
    if (editorBusy()) return;
    if (_editor?.hasSourceDraft || _hasUnsavedEditorChanges()) {
      if (await showCanvas(startup)) return;
    } else {
      const preferred = templates.find(t => t.name === 'preregister_experiment_gate')
        || templates.find(t => t.name === 'scoop_and_abc_design')
        || templates.find(isPersonalPlaybook) || templates[0];
      if (preferred && await openDefinition(preferred.name, false, true, startup)) return;
      if (startup.token !== navToken || await openNewInCanvas(startup)) return;
    }
    if (startup.token === navToken) {
      canvasStartupFailed = true;
      setView('templates');
    }
  }

  function _taskContextHtml(context, archived = false) {
    if (!context) return '';
    const source = context.source;
    const paper = source ? `<div>任务原始论文来源：${escapeHtml(source.title || '')} · ${escapeHtml(source.paper_id || '')}</div>` : '';
    const p = context.plan, step = p?.step;
    const plan = p && step ? `<div>批准时课题：${escapeHtml(p.project_title)} · 目标版本 ${escapeHtml(p.project_revision)} · 第 ${escapeHtml(p.step_number)} 步</div>
      <div>研究目标：${escapeHtml(p.objective)}</div><div>执行说明：${escapeHtml(step.instructions)}</div>
      <div>预期产物：${escapeHtml(step.output)}</div><div>验收要求：${escapeHtml(step.acceptance)}</div>` : '';
    const materials = p?.literature?.packet?.papers;
    const literature = Array.isArray(materials) ? `<details><summary>批准时固定文献背景 · ${materials.length} 篇（原摘要与备注） · ${p.literature.packet.excerpts?.length || 0} 个索引文本选段</summary>
      ${materials.map(m => `<div>${escapeHtml(m.label)} · ${escapeHtml(m.title)} · ${escapeHtml(m.paper_id)}${m.abstract_truncated ? ' · 摘要已截短' : ''}</div>`).join('')}
      <div>手动阅读标记与备注不代表正文已核查。</div></details>` : '';
    return `<div class="wf-task-context"><strong>${archived ? '受理时关联的科研任务' : '当前关联科研任务'}：${escapeHtml(context.title)}</strong>
      ${paper}${plan}${literature}<div>${archived ? '模型背景使用情况见各步骤记录；早期运行可能没有此记录。' : '运行时，任务与批准时材料会作为背景交给生成步骤的当前模型；使用云端模型时会随请求发送。'}</div>
      <div>执行对象以工作流参数为准；工作流结束后，由你确认任务是否完成。</div>
      ${archived ? '' : `<div>${escapeHtml(_taskDraftNotice)}</div><button type="button" data-wf-task-clear>解除任务关联</button>`}</div>`;
  }

  async function prepareTask(task) {
    if (!task || !/^[a-f0-9]{32}$/.test(task.id || '') || typeof task.title !== 'string'
        || task.source_status === 'unavailable' || task.plan_status === 'unavailable') throw new Error('科研任务或来源记录无法判读');
    if (_runningRequests.size || _taskRunBodies.size) throw new Error('已有运行在途或请求未确认，请先查看或重试原运行。');
    ++_prefillRequest;
    _prefillContext = null;
    _capturePanelState();
    if (_taskContext?.id !== task.id) _literatureDrafts.clear();
    _taskContext = {id:task.id,title:task.title,source:task.source || null};
    if (task.plan_context) _taskContext.plan = task.plan_context;
    _taskDraftNotice = '';
    const arxiv = (task.source?.paper_id || '').match(/^arxiv:(\d{4}\.\d{4,5}(?:v\d+)?|[a-z-]+(?:\.[A-Z]{2})?\/\d{7}(?:v\d+)?)$/);
    if (arxiv) {
      if (_drafts.has('paper_deep_read')) _taskDraftNotice = '沿用已有参数草稿，运行前请核对论文 ID 和研究目标。';
      else _drafts.set('paper_deep_read',new Map([['arxiv_id',{type:'string',value:arxiv[1]}],['focus',{type:'string',value:task.title}]]));
      _activeName = 'paper_deep_read';
    }
    if (task.plan_context?.step?.workflow && task.plan_context.step.workflow !== 'manual') {
      _activeName = task.plan_context.step.workflow;
      _taskDraftNotice = '已选择计划建议的工作流。请自行核对实际材料和参数；计划说明不会自动填入代码或文件路径。';
    }
    setView('templates'); _searchTerm = '';
    if (el('wf-search')) el('wf-search').value = '';
    if (window.Chat?.setActivity) window.Chat.setActivity('workflows');
    await refresh();
  }

  function prefillNotice(message) {
    if (window.ResearchShell?.toast) window.ResearchShell.toast(message);
    else el('wf-list')?.insertAdjacentHTML?.('beforeend', `<div class="panel-empty" role="status">${escapeHtml(message)}</div>`);
    return false;
  }

  async function openWithParams(templateName, prefillParams = {}, meta = {}) {
    const busy = '已有工作流运行在途或请求未确认，请先查看原运行。';
    if (_runningRequests.size || _taskRunBodies.size) return prefillNotice(busy);
    const request = ++_prefillRequest;
    setView('templates');
    _searchTerm = '';
    if (el('wf-search')) el('wf-search').value = '';
    const loading = window.Chat?.setActivity?.('workflows');
    if (typeof loading?.then === 'function') await loading;
    else await refresh();
    const activeView = document.body?.dataset.activeView;
    if (request !== _prefillRequest || _view !== 'templates' || (activeView && activeView !== 'workflows')) return false;
    if (_runningRequests.size || _taskRunBodies.size) return prefillNotice(busy);

    const missing = '暂时找不到这个工作流模板，可重新读取工作流后再试。';
    const findCard = () => Array.from(el('wf-list')?.querySelectorAll('.wf-card') || [])
      .find(card => card.dataset.name === templateName);
    if (!findCard()) return prefillNotice(missing);
    const template = _templates.find(tpl => tpl.name === templateName);

    _taskContext = null;
    _taskDraftNotice = '';
    _literatureDrafts.clear();
    _activeName = templateName;
    _prefillContext = {name: templateName, meta, params: prefillParams};
    ++listRequestSeq;
    _renderList();
    const card = findCard();
    if (!card) return prefillNotice(missing);
    const projectScoped = Boolean(meta.projectId);
    const defaults = new Map((template?.params || []).map(param => [param.name, param.default]));
    const consent = card.querySelector('.wf-capture-values');
    if (projectScoped && consent) consent.checked = false;
    card.querySelectorAll('.wf-param-input').forEach(input => {
      const key = input.dataset.pname;
      const supplied = Object.hasOwn(prefillParams, key);
      if (!supplied && !projectScoped) return;
      const value = supplied ? prefillParams[key] : defaults.get(key);
      input.value = value == null ? '' : typeof value === 'object' ? JSON.stringify(value) : String(value);
      input.dispatchEvent(new Event('input', {bubbles: true}));
    });
    card.scrollIntoView?.({behavior: 'smooth', block: 'start'});
    return true;
  }

  function clearTask() {
    if (_runningRequests.size || _taskRunBodies.size) return;
    _taskContext = null; _literatureDrafts.clear(); _taskDraftNotice = ''; _renderList();
  }

  async function _requestJson(url, options) {
    const response = await fetch(url, options);
    const data = await response.json();
    if (response.ok === false) throw new Error(requestErrorText(data, response.status));
    return data;
  }

  const EDITOR_REQUEST_TIMEOUT = 12000;

  async function requestEditorJson(url, options, startup) {
    if (typeof AbortController !== 'function') return _requestJson(url, options);
    const controller = new AbortController();
    const navigation = startup?.controller?.signal;
    const cancelMessage = '画布读取已取消';
    if (navigation?.aborted) throw new Error(cancelMessage);
    let rejectRequest;
    const interrupted = new Promise((_, reject) => { rejectRequest = reject; });
    const interrupt = message => {
      rejectRequest(new Error(message));
      controller.abort();
    };
    const cancel = () => interrupt(cancelMessage);
    navigation?.addEventListener('abort', cancel);
    // 请求与响应体共用同一个时限，超时只中断这一步，仍可尝试起始画布。
    const timer = setTimeout(() => interrupt('读取工作流超时，请重试'), EDITOR_REQUEST_TIMEOUT);
    try {
      return await Promise.race([_requestJson(url, {...options, signal:controller.signal}), interrupted]);
    } finally {
      clearTimeout(timer);
      navigation?.removeEventListener('abort', cancel);
    }
  }

  async function switchView(view) {
    const templatesReady = view === 'templates' && canvasStartup?.templatesLoaded;
    setView(Object.hasOwn(VIEW_LABELS, view) ? view : 'templates');
    if (templatesReady) return true;
    return refresh(view === 'canvas');
  }

  function recentRunChoices(runs) {
    return runs.filter(run => ['ok','partial','failed','interrupted'].includes(run.status))
      .map(({run_id, name, status, started_at}) => ({run_id, name, status, started_at}));
  }

  async function loadHistory() {
    const request = ++_historyRequest;
    const list = el('wf-list');
    if (!list) return;
    _capturePanelState();
    list.innerHTML = _viewButtons() + _templateContent('<div class="panel-loading">正在读取科研运行历史…</div>');
    const url = API.history + '?limit=50&offset=' + _historyOffset
      + (_historyName ? '&name=' + encodeURIComponent(_historyName) : '')
      + (_historyStatus ? '&status=' + encodeURIComponent(_historyStatus) : '');
    const recentRequest = !_historyName && !_historyStatus && _historyOffset === 0 ? ++recentRunsSeq : null;
    try {
      const data = await _requestJson(url);
      if (data.status !== 'ok' || !Array.isArray(data.runs)) throw new Error(data.error || '运行历史响应无法判读');
      if (_view !== 'history' || request !== _historyRequest) return;
      if (recentRequest === recentRunsSeq) _recentRuns = recentRunChoices(data.runs);
      const names = (data.names || []).map(name => `<option value="${escapeHtml(name)}"${name === _historyName ? ' selected' : ''}>${escapeHtml(name)}</option>`).join('');
      const states = Object.entries(RUN_LABEL).map(([key, label]) => `<option value="${key}"${key === _historyStatus ? ' selected' : ''}>${label}</option>`).join('');
      const cards = data.runs.map(run => `<div class="wf-history-item">
        <button type="button" data-wf-history="${escapeHtml(run.run_id)}">${escapeHtml(run.name)}</button>
        <span>${escapeHtml(RUN_LABEL[run.status] || '状态未知')} · ${escapeHtml(run.started_at || '')}</span>
        <span>${(run.steps || []).filter(step => step.output_path).length} 个产物引用 · ${run.elapsed_ms == null ? '耗时未知' : escapeHtml(String(run.elapsed_ms)) + ' ms'}</span>
      </div>`).join('');
      const legacy = (data.legacy_artifacts || []).map(file => `<div class="wf-history-item">
        <span>${escapeHtml(file.folder)} / ${escapeHtml(file.name)}</span>
        <button type="button" data-wf-legacy="${escapeHtml(file.path)}">查看早期产物</button>
        <a href="/api/workflows/output/download?path=${encodeURIComponent(file.path)}" download>下载</a>
      </div>`).join('');
      list.innerHTML = _viewButtons() + _templateContent(`<div class="pro-meta">共保存 ${data.total} 次运行 · 历史从 ${escapeHtml(data.tracking_since ? new Date(data.tracking_since * 1000).toLocaleString() : '后端未提供起点')} 开始</div>
        <div class="wf-history-filters"><label>工作流 <select id="wf-history-name"><option value="">全部</option>${names}</select></label>
        <label>状态 <select id="wf-history-status"><option value="">全部</option>${states}</select></label></div>
        ${cards || '<div class="panel-empty">没有已保存的运行记录</div>'}
        <div class="wf-history-tabs"><button type="button" data-wf-page="${Math.max(0, _historyOffset - 50)}"${_historyOffset === 0 ? ' disabled' : ''}>上一页</button>
        <button type="button" data-wf-page="${_historyOffset + 50}"${_historyOffset + data.runs.length >= data.total ? ' disabled' : ''}>下一页</button></div>
        <div id="wf-history-detail"></div>
        <div class="pro-meta">早期产物没有执行记录，不能据此判断运行成功或通过验收。</div>
        ${legacy || (data.legacy_status && data.legacy_status.state !== 'ok' ? '' : '<div class="pro-desc">没有未登记的早期产物</div>')}
        ${data.legacy_truncated ? '<div class="pro-desc">仅列出最近 100 个早期产物</div>' : ''}
        ${data.legacy_status && data.legacy_status.state !== 'ok' ? `<div class="panel-empty">早期产物读取失败：${escapeHtml(data.legacy_status.reason)}</div>` : ''}`);
    } catch (e) {
      if (_view === 'history' && request === _historyRequest) list.innerHTML = _viewButtons() + _templateContent(`<div class="panel-empty">运行历史读取失败：${escapeHtml(e.message)}</div>`);
    }
  }

  async function viewRun(runId, activate = false) {
    const request = ++_detailRequest;
    if (activate) {
      setView('history');
      const loading = window.Chat?.setActivity?.('workflows');
      if (typeof loading?.then === 'function') await loading;
      else await refresh();
    } else if (_view !== 'history' || !el('wf-history-detail')) await switchView('history');
    if (_view !== 'history' || request !== _detailRequest) return;
    const detail = el('wf-history-detail');
    if (!detail) return;
    detail.innerHTML = '<div class="panel-loading">正在读取运行记录…</div>';
    try {
      const run = await _requestJson(API.status(runId));
      if (_view !== 'history' || request !== _detailRequest) return;
      if (!RUN_LABEL[run.status] || !Array.isArray(run.steps)) throw new Error(run.reason || '运行记录无法判读');
      rememberActiveRun(run.name, runId, run);
      detail.innerHTML = `<div class="pro-meta">${escapeHtml(run.name || '')} · ${escapeHtml(RUN_LABEL[run.status])}</div><div class="wf-flowchart-host"></div>`;
      if (run.name) {
        const canvasButton = document.createElement('button');
        canvasButton.type = 'button'; canvasButton.className = 'panel-btn';
        canvasButton.textContent = '🎨 画布编排';
        canvasButton.addEventListener('click', () => openDefinition(run.name, false, true, null, runId));
        detail.appendChild(canvasButton);
      }
      detail.insertAdjacentHTML('beforeend', _taskContextHtml(run.task_context, true));
      if (run.task_context?.id && /^[a-f0-9]{32}$/.test(run.task_context.id)) detail.insertAdjacentHTML('beforeend', `<button type="button" data-task-review="${escapeHtml(run.task_context.id)}" data-review-run="${escapeHtml(runId)}">验收本次运行的科研证据</button>`);
      detail.insertAdjacentHTML('beforeend', stopControlsHtml(runId, run));
      const text = document.createElement('div'); text.className = 'wf-progress-text';
      const log = document.createElement('div'); log.className = 'wf-log';
      detail.appendChild(text); detail.appendChild(log);
      updateApprovalControls(runId, run);
      if (['running', 'pending'].includes(run.status)) {
        updateFlowchart(log, run);
        _appendLog(log, '这次运行尚未结束；重新打开此记录可读取最新状态。');
        run.steps.forEach(step => { const block = stepLineBlock(step); _appendLog(log, block.text, block.cls); _appendValueRecord(log, step, Boolean(run.task_context)); });
      } else _renderResult(run, null, text, log);
    } catch (e) { if (request === _detailRequest) detail.innerHTML = `<div class="panel-empty">运行记录读取失败：${escapeHtml(e.message)}</div>`; }
  }

  function openRun(runId) {
    return viewRun(runId, true);
  }

  async function viewLegacy(path) {
    const request = ++_detailRequest;
    const detail = el('wf-history-detail');
    if (!detail) return;
    try {
      const data = await _requestJson('/api/workflows/output?path=' + encodeURIComponent(path));
      if (request !== _detailRequest) return;
      if (data.status !== 'ok' || typeof data.content !== 'string') throw new Error(data.error || '产物响应无法判读');
      detail.innerHTML = '<div class="pro-meta">早期产物 · 没有对应的执行与验收记录</div>';
      const pre = document.createElement('pre'); pre.className = 'wf-out-body'; pre.textContent = data.content;
      detail.appendChild(pre);
    } catch (e) { if (request === _detailRequest) detail.innerHTML = `<div class="panel-empty">产物读取失败：${escapeHtml(e.message)}</div>`; }
  }

  function _filtered() {
    const t = (_searchTerm || '').toLowerCase().trim();
    if (!t) return _templates;
    return _templates.filter(w =>
      (w.name || '').toLowerCase().includes(t) ||
      (w.description || '').toLowerCase().includes(t) ||
      (w.tags || []).some(tg => (tg || '').toLowerCase().includes(t))
    );
  }

  function _iconFor(name) {
    const map = {
      daily_paper_digest: '📚',
      paper_ingest: '📥',
      citation_network: '🔗',
      experiment_compare: '📊',
      report_generator: '📝',
      code_reproduce: '🧪',
    };
    return map[name] || '🔁';
  }

  function _draftKey(card) {
    const {name, projectId} = card.dataset;
    return projectId ? `${name}::${projectId}` : name;
  }

  function _capturePanelState() {
    const list = el('wf-list');
    if (!list) return;
    list.querySelectorAll('.wf-card').forEach(card => {
      const name = card.dataset.name;
      const key = _draftKey(card);
      const inputs = Array.from(card.querySelectorAll('.wf-param-input'));
      if (inputs.length) _drafts.set(key, new Map(inputs.map(input => [input.dataset.pname,
        { type: input.dataset.ptype || 'string', value: input.value }])));
      const values = card.querySelector('.wf-capture-values');
      if (values) _valueDrafts.set(key, !!values.checked);
      const literature = card.querySelector('.wf-report-literature');
      if (literature) _literatureDrafts.set(name, !!literature.checked);
      const runner = el(`wf-runner-${name}`);
      if (runner && !runner.hidden) _runnerNodes.set(name, runner);
    });
  }

  function _restorePanelState(list) {
    list.querySelectorAll('.wf-card').forEach(card => {
      const name = card.dataset.name;
      const key = _draftKey(card);
      const draft = _drafts.get(key);
      card.querySelectorAll('.wf-param-input').forEach(input => {
        const saved = draft && draft.get(input.dataset.pname);
        // 声明类型改变时使用新控件默认值，不把旧草稿套到另一种类型。
        if (saved && saved.type === (input.dataset.ptype || 'string')) input.value = saved.value;
      });
      const values = card.querySelector('.wf-capture-values');
      if (values) values.checked = _valueDrafts.get(key) === true;
      const literature = card.querySelector('.wf-report-literature');
      if (literature) literature.checked = _literatureDrafts.get(name) === true;
      const savedRunner = _runnerNodes.get(name);
      const placeholder = el(`wf-runner-${name}`);
      if (savedRunner && placeholder && savedRunner !== placeholder) {
        placeholder.replaceWith(savedRunner);
        const log = savedRunner.querySelector('.wf-log');
        if (log && _flowchartRuns.has(log)) updateFlowchart(log);
      }
      const execute = card.querySelector('.wf-execute-btn');
      if (execute) {
        execute.disabled = _runningRequests.has(name);
        if (_taskRunBodies.has(name)) execute.textContent = '重试同一运行请求';
      }
      if (_taskRunBodies.has(name)) card.querySelectorAll('.wf-param-input,.wf-capture-values,.wf-report-literature').forEach(input => {input.disabled=true;});
    });
  }

  function _renderList() {
    const list = el('wf-list');
    if (!list) return;
    _capturePanelState();
    const items = _filtered();
    if (!items.length) {
      list.innerHTML = _viewButtons() + _templateContent(_taskContextHtml(_taskContext) + '<div class="panel-empty">🔍 没有匹配的工作流</div>');
      updateCanvasSwitcher();
      return;
    }
    const warning = _definitionStatus && _definitionStatus.state !== 'ok'
      ? `<div class="wf-definition-warning">⚠ 部分个人工作流不可用：${escapeHtml((_definitionStatus.errors || []).map(e => (e.name || '') + ' ' + e.reason).join('；'))}</div>` : '';
    const playbooks = items.filter(isPersonalPlaybook);
    const playbookSection = playbooks.length
      ? '<h3 class="wf-playbook-section-title">🧭 我的科研范式工作流</h3>' + playbooks.map(_cardHtml).join('') : '';
    list.innerHTML = _viewButtons() + _templateContent(_taskContextHtml(_taskContext) + warning + playbookSection
      + items.filter(w => !isPersonalPlaybook(w)).map(_cardHtml).join(''));
    updateCanvasSwitcher();
    _restorePanelState(list);
    // 绑定卡片点击展开
    list.querySelectorAll('.wf-card').forEach(card => {
      card.addEventListener('click', (ev) => {
        // 正文的预览、下载、参数和执行按钮不应折叠整张卡片。
        if (!ev.target.closest('.wf-card-head')) return;
        if (ev.target.closest('.wf-run-btn')) return; // 不和按钮冲突
        if (ev.target.closest('[data-wf-definition]') || ev.target.closest('[data-wf-open-canvas]')) return;
        const name = card.dataset.name;
        _activeName = _activeName === name ? null : name;
        _renderList();
      });
    });
    // 卡片入口先配置，只有参数区的执行按钮才提交。
    list.querySelectorAll('.wf-run-btn').forEach(btn => {
      btn.addEventListener('click', (ev) => {
        ev.stopPropagation();
        _activeName = btn.dataset.name;
        _renderList();
        const det = el('wf-detail');
        if (det) det.scrollIntoView({ behavior: 'smooth', block: 'start' });
      });
    });
    // 新建接真实定义存储，画布与 YAML 共用这份定义。
    list.querySelectorAll('.wf-new').forEach(btn => {
      btn.addEventListener('click', (ev) => {
        ev.stopPropagation();
        newDraft();
      });
    });
  }

  function _cardHtml(w) {
    const expanded = (_activeName === w.name);
    const projectId = _prefillContext?.name === w.name ? _prefillContext.meta.projectId : null;
    const tags = (w.tags || []).slice(0, 3).map(t =>
      `<span class="wf-tag">${escapeHtml(t)}</span>`).join('');
    const nodeCount = w.node_count || (w.steps || []).length || 0;
    const cat = w.category && w.category !== 'general'
      ? `<span class="wf-cat">${escapeHtml(w.category)}</span>` : '';
    return `
      <div class="wf-card${expanded ? ' expanded' : ''}" data-name="${escapeHtml(w.name)}"${projectId ? ` data-project-id="${escapeHtml(projectId)}"` : ''}>
        <div class="wf-card-head">
          <span class="wf-icon">${_iconFor(w.name)}</span>
          <div class="wf-meta">
            <div class="wf-name">${escapeHtml(w.name)}</div>
            <div class="wf-desc">${escapeHtml(w.description || '(无描述)')}</div>
            <div class="wf-tags">
              ${cat}
              <span class="wf-tag wf-tag-muted">${w.source === 'custom' ? '个人' : '内置'}</span>
              <span class="wf-tag wf-tag-muted">⚙ ${nodeCount} 节点</span>
              ${hasHumanGate(w) ? '<span class="wf-gate-badge">🛑 含人工拍板</span>' : ''}
              ${tags}
            </div>
          </div>
          <button type="button" class="wf-run-btn" data-name="${escapeHtml(w.name)}" title="配置参数">⚙ 配置参数</button>
          <button type="button" class="wf-definition-btn" data-wf-definition="${escapeHtml(w.name)}" data-copy="${w.source === 'custom' ? '0' : '1'}">${w.source === 'custom' ? '编辑定义' : '复制并编辑'}</button>
          <button type="button" class="panel-btn wf-open-canvas" data-wf-open-canvas="${escapeHtml(w.name)}" data-copy="${(w.editable ?? (w.source === 'custom')) ? '0' : '1'}">🎨 画布编排</button>
        </div>
        ${expanded ? _detailHtml(w) : ''}
      </div>
    `;
  }

  function parameterControlHtml(p, multiline = false, blankCollections = false) {
    const type = p.type || 'string';
    const attrs = `class="wf-param-input" data-pname="${escapeHtml(p.name)}" data-ptype="${escapeHtml(type)}" aria-label="${escapeHtml(p.name)}"`;
    if (type === 'boolean') {
      return `<select ${attrs}>${p.default == null ? '<option value="" selected>请选择</option>' : ''}<option value="true"${p.default === true ? ' selected' : ''}>true</option><option value="false"${p.default === false ? ' selected' : ''}>false</option></select>`;
    }
    if (type === 'array' || type === 'object' || type === 'list') {
      const value = p.default == null ? (blankCollections ? '' : type === 'object' ? '{}' : '[]') : JSON.stringify(p.default);
      return `<textarea ${attrs} rows="3" spellcheck="false" placeholder="${type === 'object' ? 'JSON 对象' : 'JSON 数组，例如 [&quot;/path/paper.pdf&quot;]'}">${escapeHtml(value)}</textarea>`;
    }
    if (type === 'string' && multiline) {
      return `<textarea ${attrs} rows="3" placeholder="${escapeHtml(p.description || p.name)}">${escapeHtml(p.default ?? '')}</textarea>`;
    }
    const numeric = type === 'integer' || type === 'number';
    return `<input ${attrs} type="${numeric ? 'number' : 'text'}"${numeric ? ` step="${type === 'integer' ? '1' : 'any'}"` : ''}
      value="${escapeHtml(p.default ?? '')}" placeholder="${escapeHtml(p.description || p.name)}" />`;
  }

  function collectParameters(inputs) {
    const params = Object.create(null);
    for (const inp of inputs) {
      const key = inp.dataset.pname, type = inp.dataset.ptype || 'string', raw = inp.value;
      const invalid = why => { throw new Error(`${key}：${why}`); };
      if (type === 'string') params[key] = raw;
      else if (type === 'boolean') {
        if (raw !== 'true' && raw !== 'false') invalid('请选择 true 或 false');
        params[key] = raw === 'true';
      } else if (type === 'number' || type === 'integer') {
        const num = Number(raw);
        if (!raw.trim() || !/^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$/.test(raw.trim()) || !Number.isFinite(num)) invalid('请输入有限数值');
        if (type === 'integer' && !Number.isSafeInteger(num)) invalid('请输入可精确表示的整数');
        params[key] = num;
      } else if (type === 'array' || type === 'list' || type === 'object') {
        let value;
        try { value = JSON.parse(raw); } catch { invalid(type === 'object' ? '请输入 JSON 对象' : '请输入 JSON 数组'); }
        if (type === 'object' ? value === null || typeof value !== 'object' || Array.isArray(value) : !Array.isArray(value)) invalid(type === 'object' ? '请输入 JSON 对象' : '请输入 JSON 数组');
        params[key] = value;
      } else invalid('模板的参数类型尚不支持');
    }
    return params;
  }

  function requestErrorText(data, status) {
    const detail = data?.detail;
    if (Array.isArray(detail)) return detail.map(item => item.msg).filter(Boolean).join('；') || 'HTTP ' + status;
    if (detail && typeof detail === 'object' && detail.errors) {
      return Object.entries(detail.errors).map(([key, why]) => `${key}：${why}`).join('；');
    }
    return typeof detail === 'string' ? detail : data?.error || 'HTTP ' + status;
  }

  function _detailHtml(w) {
    const playbook = isPersonalPlaybook(w);
    const params = (w.params || []).map(p => `
      <div class="wf-param">
        <label>${escapeHtml(p.name)}
          <span class="wf-param-desc">${escapeHtml(p.description || '')}</span>
        </label>
        ${parameterControlHtml(p, playbook && PLAYBOOK_MULTILINE_PARAMS.has(p.name))}
      </div>
    `).join('');

    const prefill = _prefillContext?.name === w.name && !_prefillContext.dismissed ? _prefillContext : null;
    const hasPrefill = prefill && (w.params || []).some(p => Object.hasOwn(prefill.params, p.name));
    const context = prefill?.meta.projectTitle ? `课题「${prefill.meta.projectTitle}」` : prefill?.meta.presetTitle || '所选科研范式';
    const banner = prefill ? `<div class="wf-prefill-banner">
      <span role="status">${escapeHtml(hasPrefill ? `已从${context}自动预填上下文 · 可按需微调后直接运行` : `已打开${context}的工作流 · 请核对并填写参数`)}</span>
      <button type="button" data-wf-prefill-dismiss aria-label="关闭预填提示">×</button>
    </div>` : '';

    return `
      <div class="wf-detail" id="wf-detail">
        ${banner}
        <div class="wf-section wf-params">
          <div class="wf-section-title">📝 参数</div>
          ${params || '<div class="wf-empty-hint">无参数</div>'}
        </div>
        <div class="wf-section wf-steps">
          <div class="wf-section-title">🪜 步骤流程</div>
          <div class="wf-flowchart-host">${renderFlowchartStripHtml(w.steps)}</div>
        </div>
        <div class="wf-section">
          <label class="wf-capture-label"><input type="checkbox" class="wf-capture-values" />将节点输入与结果存入本机运行历史</label>
          <p class="wf-empty-hint">默认关闭。开启后可含论文文本；常见凭证字段打码，单项预览最多 32 KiB、每次值内容最多 512 KiB。记录是预览，不是完整备份。</p>
        </div>
        ${w.name === 'experiment_report' && _taskContext?.plan?.literature ? `<div class="wf-section"><label><input type="checkbox" class="wf-report-literature" />将批准时文献材料纳入报告与材料包</label><p class="wf-empty-hint">默认关闭。包含保存的摘要、备注和索引文本选段；这些是背景，不补齐实验配置或测量值。输入结果目录保持原样。</p></div>` : ''}
        <div class="wf-actions">
          <button class="wf-execute-btn" data-name="${escapeHtml(w.name)}">▶ 执行工作流</button>
        </div>
        <div class="wf-runner" id="wf-runner-${escapeHtml(w.name)}" hidden>
          <div class="wf-progress">
            <div class="wf-progress-bar"><div class="wf-progress-fill" style="width:0%"></div></div>
            <div class="wf-progress-text">⏳ 准备中...</div>
          </div>
          <div class="wf-log" id="wf-log-${escapeHtml(w.name)}"></div>
        </div>
      </div>
    `;
  }

  // ============ 运行 ============
  async function readStepOutput(path, signal) {
    const data = await _requestJson(API.output(path), {signal});
    if (data.status !== 'ok' || typeof data.content !== 'string') throw new Error(data.error || '产物响应无法判读');
    return data.content;
  }

  function stopControlsHtml(runId, run) {
    if (!run || !['pending', 'running'].includes(run.status)) return '';
    const requested = run.stop_requested === true;
    return `<div class="wf-stop-controls">
      <button type="button" data-wf-stop="${escapeHtml(runId)}"${requested ? ' disabled' : ''}>${requested ? '等待当前步骤返回' : '⏹ 停止后续步骤'}</button>
      <button type="button" data-wf-refresh="${escapeHtml(runId)}">查看最新状态</button>
      <div class="pro-meta" data-wf-stop-note>${requested ? '停止请求已接收；当前步骤返回后结束运行。' : '停止后保留已完成产物；当前步骤需等待返回。'}</div>
      <div class="wf-approval-host" data-wf-approval-host="${escapeHtml(runId)}"></div>
    </div>`;
  }

  function mountApproval(host, runId, run) {
    const approval = run.approval;
    if (!['pending','running'].includes(run.status) || run.stop_requested || !approval
        || approval.state !== 'waiting' || !approval.request_id || !approval.step_id) {
      host.textContent = ''; host.dataset.request = ''; return;
    }
    if (host.dataset.request === approval.request_id) return;
    host.textContent = ''; host.dataset.request = approval.request_id;
    const title = document.createElement('h4'); title.textContent = '等待人工确认 · ' + approval.step_id;
    const pre = document.createElement('pre');
    const preview = approval.preview || {};
    const readable = ['recorded','partial'].includes(preview.state) && Object.hasOwn(preview,'value');
    pre.textContent = readable ? (preview.state === 'partial' ? '部分预览' + (preview.redacted ? ' · 含打码' : '')
      + '：' + (Array.isArray(preview.reasons) ? preview.reasons.join('、') : '') + '\n' : '')
      + JSON.stringify(preview.value,null,2) : (preview.reason || '输入预览不可用，不能同意执行');
    const hint = document.createElement('div'); hint.className = 'pro-meta';
    hint.textContent = '确认绑定当前运行与节点。过期时间：' + new Date(approval.expires_at * 1000).toLocaleString()
      + '；同意后按原工作流继续，拒绝则不再执行后续节点。';
    const note = document.createElement('div'); note.className = 'pro-meta'; note.dataset.wfApprovalNote = '';
    host.appendChild(title); host.appendChild(pre); host.appendChild(hint);
    for (const approved of [true,false]) {
      const button = document.createElement('button'); button.type = 'button'; button.className = 'wf-approval-choice';
      button.textContent = approved ? '同意并继续' : '拒绝并结束';
      Object.assign(button.dataset,{runId,stepId:approval.step_id,requestId:approval.request_id,approved:String(approved),allowed:String(!approved || readable)});
      button.disabled = approved && !readable;
      button.addEventListener('click', () => decideRun(button)); host.appendChild(button);
    }
    host.appendChild(note);
  }

  function updateApprovalControls(runId, run) {
    document.querySelectorAll('[data-wf-approval-host]').forEach(host => {
      if (host.dataset.wfApprovalHost === runId) mountApproval(host, runId, run);
    });
  }

  async function decideRun(button) {
    if (button.disabled) return;
    const host = button.parentElement, buttons = host.querySelectorAll('.wf-approval-choice');
    const note = host.querySelector('[data-wf-approval-note]');
    buttons.forEach(b => { b.disabled = true; }); note.textContent = '正在提交当前节点的决定…';
    const {runId,stepId,requestId,approved} = button.dataset;
    try {
      await requestApproval(runId, stepId, requestId, approved==='true');
      note.textContent = '决定已接收；等待后续实际运行状态。可点“查看最新状态”读取结果。';
    } catch (e) {
      buttons.forEach(b => { b.disabled = b.dataset.allowed !== 'true'; });
      note.textContent = '决定未确认：' + e.message + '；请查看最新状态，不要据此判断后续已执行。';
    }
  }

  async function requestApproval(runId, stepId, requestId, approved, signal) {
    const data = await _requestJson(API.approval(runId), {method:'POST',headers:{'Content-Type':'application/json'},signal,
      body:JSON.stringify({step_id:stepId,request_id:requestId,approved})});
    if (data.status !== 'decision_received' || data.run_id !== runId || data.decision?.request_id !== requestId
        || data.decision?.step_id !== stepId || data.decision?.state !== (approved ? 'approved':'rejected'))
      throw new Error('确认回执与当前请求不一致');
  }

  async function stopRun(button) {
    const runId = button.dataset.wfStop;
    const note = button.parentElement.querySelector('[data-wf-stop-note]');
    button.disabled = true;
    if (note) note.textContent = '正在发送停止请求…';
    try {
      const data = await requestStop(runId);
      button.textContent = data.status === 'stop_requested' ? '等待当前步骤返回' : '运行已结束';
      if (note) note.textContent = data.message;
    } catch (e) {
      button.disabled = false;
      if (note) note.textContent = `停止请求未确认：${e.message}；请查看最新状态。`;
    }
  }

  async function requestStop(runId, signal) {
    const data = await _requestJson(API.stop(runId), {method:'POST',signal});
    if (!['stop_requested', 'already_finished'].includes(data.status)) throw new Error('停止回执无法判读');
    return data;
  }

  function updateStopControls(runId, run) {
    document.querySelectorAll('[data-wf-stop]').forEach(button => {
      if (button.dataset.wfStop !== runId) return;
      const note = button.parentElement.querySelector('[data-wf-stop-note]');
      const terminal = ['ok', 'partial', 'failed', 'interrupted'].includes(run.status);
      if (terminal || run.stop_requested) {
        button.disabled = true;
        button.textContent = terminal ? '运行已结束' : '等待当前步骤返回';
        if (note) note.textContent = terminal
          ? (run.stop_reason === 'user' ? '已按请求停止；已完成产物仍可查看。' : '运行已结束，请查看实际结果。')
          : '停止请求已接收；当前步骤返回后结束运行。';
      }
    });
  }

  async function _run(name) {
    if (_runningRequests.has(name)) return;
    _runningRequests.add(name);
    const executeButton = () => document.querySelector(`.wf-card[data-name="${CSS.escape(name)}"]`)?.querySelector('.wf-execute-btn');
    const button = executeButton();
    if (button) button.disabled = true;
    try { return await _executeRun(name); }
    finally {
      _runningRequests.delete(name);
      const current = executeButton();
      if (current) {current.disabled = false;current.textContent = _taskRunBodies.has(name) ? '重试同一运行请求' : '▶ 执行工作流';}
      const card = document.querySelector(`.wf-card[data-name="${CSS.escape(name)}"]`);
      card?.querySelectorAll('.wf-param-input,.wf-capture-values,.wf-report-literature').forEach(input => {input.disabled=_taskRunBodies.has(name);});
    }
  }

  async function _executeRun(name) {
    const card = document.querySelector(`.wf-card[data-name="${CSS.escape(name)}"]`);
    if (!card) return;
    const runner = el(`wf-runner-${name}`);
    const log = el(`wf-log-${name}`);
    const bar = card.querySelector('.wf-progress-fill');
    const text = card.querySelector('.wf-progress-text');
    if (runner) runner.hidden = false;
    if (log) log.innerHTML = '';
    updateFlowchart(log, null, _templates.find(t => t.name === name)?.steps || []);
    _setProgress(bar, text, 0, '⏳ 提交请求...');

    // 收集参数
    let params;
    try {
      params = _taskRunBodies.get(name)?.params || collectParameters(card.querySelectorAll('.wf-param-input'));
    } catch (e) {
      _setProgress(bar, text, 0, `请修正参数：${e.message}`);
      _appendLog(log, `参数未提交：${e.message}`, 'err');
      return;
    }

    // ⚠⚠⚠ 2026-10-07 **删掉了一段假进度**。
    //
    // 原来这里有一个写死的三档进度数组（10% / 25% / 45%），
    // 每档 `setTimeout` 220ms 后推进，**走完才发 fetch**。
    // 它自己的注释写着「engine 是同步阻塞跑(几 ms)」——
    // **那个前提今天不成立**（实测）：
    //     repro_bench 默认配置（dry_run）  27.1s ← 其中 27064ms 全在 report 步
    //     benchmark 真跑一格（20 道题）    ≈ 600s ← 单格 10 分钟
    // ⇒ 那一段实际做的是：**先把进度推到 45% 并停住，
    //   然后在同一个 45% 上干等几十分钟，期间零反馈**。
    //   界面上写着「执行步骤中」，而**那一刻请求还没发出去**。
    //   这与本项目治过的「一格没跑却显示 100%」是同一族的谎，
    //   只是发生在**时间轴**上而不是状态上。
    //
    // ⚠ 刻意**不把旧代码逐字抄进注释**：抄一份「写死 45%」的代码进注释，
    //   下一个读的人要分辨「这段是注释还是活的」，而判据也只能靠正则猜。
    //   事实用散文说清楚，旧标识符一个都不留。
    //
    // ⚠ 为什么**不是**直接接 SSE：后端没有可轮询的中间状态。
    //   `run_id` 确实在请求时就生成了（`workflows_api.py:311`），
    //   但整个 HTTP 响应要等 run 结束才到，前端拿不到它；
    //   `memory_store/workflow_runs/<run>/` 里只落**产出**（.md/.png），
    //   没有实时状态文件。要真拿到进度必须先给后端加状态通道 ——
    //   那是另一笔，不在这里假装已经接上了。
    //
    // ⇒ 这里改成**不确定态进度**：条一直动，但**不假装知道百分比**，
    //   同时如实报「已用 N 秒」。用户能看见的只有一件真事：还在跑。
    _startIndeterminate(bar, text, log, name);

    let resp, data;
    const body = _taskRunBodies.get(name) || {params,async:1,interactive_human:true,run_id:_newRunId(name),
      ...(card.querySelector('.wf-capture-values')?.checked ? {capture_values:true} : {}),
      ...(_taskContext ? {task_id:_taskContext.id} : {}),
      ...(name === 'experiment_report' && _taskContext?.plan?.literature && card.querySelector('.wf-report-literature')?.checked ? {report_literature:true} : {})};
    if (body.task_id) {
      _taskRunBodies.set(name,body);
      card.querySelectorAll('.wf-param-input,.wf-capture-values,.wf-report-literature').forEach(input => {input.disabled=true;});
    }
    try {
      resp = await fetch(API.run(name), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        // ⚠⚠⚠ 2026-10-07：改成**异步模式**。
        // 同步模式下整个响应要等 run 结束才到（实测 27.1s ~ 600s），
        // 期间前端**什么都拿不到** —— 不确定态只能报「已用 N 秒」。
        // 异步模式下后端 0.647s 就回 run_id，之后轮询能看到每一步的真状态。
        // ⚠ run_id 由**前端生成**并回传，后端沿用它 ——
        //   否则响应回来才拿到的 id 对「等待期间」的轮询毫无用处。
        body: JSON.stringify(body),
      });
      data = await resp.json();
      if (!resp.ok) throw new Error(requestErrorText(data, resp.status));
      if (body.task_id && (data.status !== 'accepted' || data.run_id !== body.run_id
          || data.name !== name || data.task_context?.id !== body.task_id || data.history_status?.state !== 'ok'
          || (body.report_literature === true && data.report_literature !== true))) {
        throw new Error('运行回执与任务请求不一致，尚未确认；可重试同一请求。');
      }
    } catch (e) {
      if (body.task_id && [404,409,422].includes(resp?.status)) _taskRunBodies.delete(name);
      _stopIndeterminate();
      _setProgress(bar, text, 100, `❌ 请求失败: ${e.message}`);
      _appendLog(log, `❌ ${e.message}`, 'err');
      return;
    }
    if (body.task_id) {
      _taskRunBodies.delete(name);
      _appendLog(log,'已登记关联科研任务：' + data.task_context.title + '；运行结束不自动完成任务。');
    }
    // ⚠⚠⚠ 异步模式：后端已经收下任务直接返回了，
    // **结果不在这个响应里**，要去轮询状态端点取。
    //
    // ⚠ 这里**不能**先 `_stopIndeterminate()`（2026-10-07 修的自己的 bug）：
    //   走位条正是这一段唯一诚实的表示 —— 后端说「在跑」但不知道跑到哪了，
    //   条继续走、文案只报已用时与后端 status，两者都不含百分比。
    //   原来在这里停掉条、再让 `_pollRun` 每轮写 `width=100%`，
    //   结果整段轮询（实测可达 10~600s）是一条**静止的满条** ——
    //   「还在跑」被画成「100%」。**换了张脸的同一个假进度。**
    if (data && data.status === 'accepted' && data.run_id) {
      rememberActiveRun(name, data.run_id, {status:'pending'},true);
      if (_view === 'canvas' && savedCanvasName() === name) resumeCanvasRun();
      if (runner) {
        const previous = runner.querySelector('.wf-stop-controls');
        if (previous) previous.remove();
        runner.insertAdjacentHTML('beforeend', stopControlsHtml(data.run_id, { status: 'pending' }));
      }
      await _pollRun(data.run_id, name, bar, text, log);   // 收尾由它负责
      return;
    }
    _stopIndeterminate();

    // ⚠ 2026-10-03 修：错误信封原来被 `|| {}` 整个吞掉。
    //   后端三类错误（`app/backend/workflows_api.py`：
    //   「workflow 'X' not found」/「engine 不可用」/ 未捕获异常）
    //   返回的是 `{status, error, run_id}`，**没有 `result` 键**；
    //   而成功信封有 `result` 但**没有 `error` 键** ⇒ `data.error` 是干净的判别式。
    //
    //   原来 `result = data.result || {}` ⇒ `{}` → `steps=[]` →
    //   `finalStatus='unknown'` → 落进 else 分支，于是面板显示：
    //       ❌ 失败 · 0 步出错        ← 自相矛盾：0 步怎么会有步出错
    //       ⛔ 工作流失败 · 详见日志   ← 空头支票：日志里什么都没有
    //   真实原因（模板不存在 / engine 不可用）**一次都没被渲染过**
    //   （`grep 'data\.error' workflow-client.js` 零命中）。
    //   而用户照着「0 步出错」去查步骤，永远查不出来。
    const envelope = runErrorEnvelope(data);
    if (envelope) {
      _setProgress(bar, text, envelope.pct, envelope.text);
      _appendLog(log, envelope.log, envelope.cls);
      return;
    }

    _renderResult((data && data.result) || {}, bar, text, log);
  }

  function _renderResult(result, bar, text, log) {
    updateFlowchart(log, result);
    if (result.run_id && _recentRuns.length) {
      const recent = recentRunChoices([result]);
      if (recent.length) {
        recentRunsSeq++;
        _recentRuns = [...recent, ..._recentRuns.filter(run => run.run_id !== result.run_id)].slice(0, 50);
      }
    }
    const steps = result.steps || [];
    steps.forEach(s => {
      const blk = stepLineBlock(s);
      if (s.human_decision) blk.text += ' · 人工确认：' + humanDecisionText(s);
      const line = _appendLog(log, blk.text, blk.cls);
      _appendValueRecord(log, s, Boolean(result.task_context));
      if (s.output_path) {
        const out = document.createElement('div');
        out.className = 'wf-out';
        const btn = document.createElement('button');
        btn.type = 'button'; btn.className = 'wf-out-btn';
        btn.textContent = '📄 查看产出';
        const pre = document.createElement('pre');
        pre.className = 'wf-out-body hidden';
        btn.addEventListener('click', async () => {
          if (pre.dataset.loaded) { pre.classList.toggle('hidden'); return; }
          btn.disabled = true;
          try {
            pre.textContent = await readStepOutput(s.output_path) || '（产出是空文件）';
            pre.dataset.loaded = '1';
          } catch (e) { pre.textContent = '读不出来：' + e.message; }
          finally { btn.disabled = false; pre.classList.remove('hidden'); }
        });
        const download = document.createElement('a');
        download.textContent = '下载产物'; download.className = 'wf-download';
        download.href = '/api/workflows/output/download?path=' + encodeURIComponent(s.output_path);
        download.setAttribute('download', '');
        out.appendChild(btn); out.appendChild(download); out.appendChild(pre);
        if (s.bundle_path) {
          const bundle = document.createElement('a');
          bundle.textContent = '下载报告与原始材料'; bundle.className = 'wf-download';
          bundle.href = '/api/workflows/output/download?path=' + encodeURIComponent(s.bundle_path);
          bundle.setAttribute('download', ''); out.appendChild(bundle);
        }
        (line && line.parentNode ? line.parentNode : log).appendChild(out);
      }
    });
    const sum = runSummaryText(steps, result);
    _setProgress(bar, text, sum.pct, sum.summary, sum.cls);
    _appendLog(log, sum.logMsg, sum.cls);
    if (result.history_status && result.history_status.state !== 'ok') {
      _appendLog(log, result.history_status.reason || '运行历史未保存', 'warn');
    }
    if (result.error) _appendLog(log, result.error, 'warn');
  }

  function humanDecisionText(step) {
    const labels = {waiting:'等待确认，尚未放行',approved:'已同意当前节点',rejected:'已拒绝，后续未放行',expired:'已过期，后续未放行',stopped:'确认期间已停止',interrupted:'应用退出导致确认中断，未自动放行',unavailable:'确认不可用，未放行'};
    return labels[step?.human_decision?.state] || '未记录有效人工决定';
  }

  function valueRecordText(step) {
    const values = step?.values;
    if (!values || typeof values !== 'object') return '旧记录没有节点值；无法从当前定义补回当时的输入和结果。';
    if (values.state === 'not_recorded') return '本次未开启节点值记录。';
    if (values.state === 'not_executed') return '本节点未执行，没有输入与结果记录。';
    if (values.state !== 'recorded') return '节点值记录不可用。';
    return [['解析后的节点输入',values.inputs],['节点返回结果',values.output]].map(([label,record]) => {
      if (!record || !['recorded','partial'].includes(record.state) || !Object.hasOwn(record,'value')) return label + '：' + (record?.reason || '尚未记录');
      const reasons = Array.isArray(record.reasons) ? record.reasons.filter(r => typeof r === 'string').join('、') : '';
      const note = record.state === 'partial' ? '（部分记录' + (record.redacted ? '，含打码' : '') + (reasons ? '；' + reasons : '') + '）' : '';
      return label + note + '\n' + JSON.stringify(record.value,null,2);
    }).join('\n\n');
  }

  function researchContextText(step) {
    const c = step?.research_context;
    if (!c) return '没有记录任务背景的模型调用情况，无法判断是否使用。';
    if (!['not_used','attempted'].includes(c.state) || c.scope !== 'background_only'
        || !/^[a-f0-9]{32}$/.test(c.task_id || '') || !/^[a-f0-9]{64}$/.test(c.sha256 || '')
        || !Number.isInteger(c.context_chars) || c.context_chars < 1
        || !Number.isInteger(c.model_calls_attempted) || c.model_calls_attempted < 0
        || (c.literature_sha256 != null && !/^[a-f0-9]{64}$/.test(c.literature_sha256))
        || ((c.state === 'not_used') !== (c.model_calls_attempted === 0))) return '任务背景的模型调用记录无法判读。';
    const usage = c.state === 'attempted' ? `已尝试带背景调用模型 ${c.model_calls_attempted} 次；不代表模型已采纳或结论成立。`
      : ['pending','running'].includes(step.status) ? '尚未尝试带背景调用模型。' : '本步骤没有带关联背景发起模型调用。';
    return usage + `\n固定背景：${c.context_chars} 字符 · 标识 ${c.sha256}`
      + (c.literature_sha256 ? '\n批准时文献标识：' + c.literature_sha256 : '');
  }

  function _appendValueRecord(log, step, linked = false) {
    if (linked || step.research_context) {
      const background = document.createElement('details'); background.className = 'wf-node-values';
      const label = document.createElement('summary'); label.textContent = '任务背景与模型调用 · ' + step.id;
      const record = document.createElement('pre'); record.textContent = researchContextText(step);
      background.appendChild(label); background.appendChild(record); log.appendChild(background);
    }
    const box = document.createElement('details'); box.className = 'wf-node-values';
    const title = document.createElement('summary'); title.textContent = '查看节点输入与结果 · ' + step.id;
    const pre = document.createElement('pre'); pre.textContent = valueRecordText(step);
    box.appendChild(title); box.appendChild(pre); log.appendChild(box);
  }

  function _setProgress(bar, text, pct, msg, cls) {
    if (bar) bar.style.width = `${Math.max(0, Math.min(100, pct))}%`;
    if (text) {
      text.textContent = msg;
      text.className = 'wf-progress-text' + (cls ? ' ' + cls : '');
    }
  }

  // ── 不确定态进度（2026-10-07）────────────────────────────────
  //
  // ⚠⚠ **它必须能被停掉**。这不是洁癖：本项目刚在 Python 侧治过同一个形态
  //   （`3b36c6c`：lifespan 里起的探测线程活过了 lifespan）。
  //   这里的定时器如果在下一次 `_run()` 时还活着，
  //   旧 run 的计时会继续往**新 run 的进度条**上写 ——
  //   两个 run 的时间叠在一个数字里，而那个数字是给用户看的。
  //   ⇒ `stop_background_probe` 那条规矩在 JS 侧同样成立：
  //     **加了启动器就必须加停止器**，且停止器要幂等。
  let _indetTimer = null;
  let _indetStart = 0;
  // ⚠ 走位条的元素与「轮询期间的后端真状态」。
  //   后者是给 `_pollRun` 用的：轮询拿到了后端报的 status，
  //   但**不该由轮询自己写 textContent** —— 走位条每秒也在写同一个字段，
  //   两个写者会互相覆盖，用户看到的状态每秒闪一次。
  //   ⇒ 约定：**走位条是文案的唯一写者**，别的模块只喂 `_indetLiveStatus`。
  let _indetBar = null;
  let _indetLiveStatus = '';

  function _stopIndeterminate() {
    if (_indetTimer !== null) {
      clearInterval(_indetTimer);
      _indetTimer = null;       // 幂等：重复调用不会误清别人的定时器
    }
    // ⚠⚠⚠ 2026-10-07 补上**类**的回收。
    //   原来这里只停定时器，不动 class ⇒ 条一旦加上
    //   `wf-progress-fill--indeterminate` 就永远带着条纹动画，
    //   连跑两次 run 时**上一条**的动画会套在下一条的进度条上。
    //   同一条规矩：`stop_background_probe` 停的不只是线程，
    //   还包括它留下的痕迹。
    if (_indetBar) {
      _indetBar.classList.remove('wf-progress-fill--indeterminate');
      _indetBar = null;
    }
    _indetLiveStatus = '';
  }

  function _fmtElapsed(ms) {
    const s = Math.floor(ms / 1000);
    if (s < 60) return `${s} 秒`;
    const m = Math.floor(s / 60);
    return `${m} 分 ${s % 60} 秒`;
  }

  /** 生成 run_id。⚠ 必须**前端生成**并回传 ——
   *  后端异步模式下 0.6s 就返回 run_id，若等响应才知道，
   *  那「等待期间」就根本没有可查的句柄。 */
  function _newRunId(name) {
    const unique = window.crypto && window.crypto.randomUUID
      ? window.crypto.randomUUID()
      : Date.now() + '-' + Math.random().toString(36).slice(2) + '-' + Math.random().toString(36).slice(2);
    return 'wf-' + unique;
  }

  const _POLL_MS = 800;
  const _POLL_MAX_MS = 2 * 60 * 60 * 1000;   // 两小时：真评测一格 ~10 分钟

  const _步骤图标 = {
    pending: '⏳', running: '▶', ok: '✅', skipped: '⏭️', failed: '❌',
  };

  /**
   * 轮询一条**进行中**的 run，把每一步的真状态画出来。
   *
   * ⚠⚠⚠ 为什么这不是「又一个假进度」：
   *   这里的每一个状态都来自后端 `GET /api/workflows/runs/{id}`，
   *   那是引擎每跑完一步真实发布的（`engine.py` 的 `on_step` 回调）。
   *   实测（`.runtime/probe_async.py`）：`report` 从 `pending`
   *   变成 `ok / 10730ms`，run 从 `running` 变成 `partial` ——
   *   **两次变化都是真的**。
   *
   * ⚠ 进度条**不给百分比**：`steps.length` 已知，但引擎不保证
   *   每步耗时相同（实测 find_repo 0ms / report 10730ms），
   *   按「已完成步数/总步数」画条会把「跑得快」说成「快到 80%」。
   * ⇒ 只画**真实步状态列表**，条继续走位。
   */
  async function _pollRun(runId, name, bar, text, log) {
    const t0 = Date.now();
    let last = '';
    let 见过 = false;
    for (;;) {
      if (Date.now() - t0 > _POLL_MAX_MS) {
        // ⚠⚠⚠ **不许把条设成 100%。** 后端还在跑，而我们不知道它跑到哪。
        //   只停动画、不动宽度 —— 条**冻在它最后走到的地方**，
        //   那是最诚实的表示：「到这里停了，我们不知道后面还有多少」。
        //   （2026-10-07 修：这一支原来调 `_setProgress(..., 100, '仍未拿到终态')`
        //     —— 条说「跑完了」、文案说「没跑完」，同一屏上两个相反的事实。）
        _stopIndeterminate();
        if (text) {
          text.textContent = `⏱ 已等 ${_fmtElapsed(Date.now() - t0)}，仍未拿到终态。`
            + `这条运行仍在后端进行中（句柄 ${runId}），可以继续等`;
        }
        _appendLog(log, `⏱ 轮询超过 2 小时仍未见终态。后端可能仍在跑：${runId}`, 'err');
        return;
      }
      let j = null;
      try {
        const r = await fetch(API.status(runId), { method: 'GET' });
        if (!r.ok) throw new Error('HTTP ' + r.status);
        j = await r.json();
        if (j && j.status === 'unavailable') throw new Error(j.reason || '运行历史不可读');
      } catch (e) {
        // ⚠ 查状态失败**不等于** run 失败 —— 后端可能正忙。
        //   直接报「失败」是把「看不到」说成「没了」。
        _appendLog(log, `查状态暂时失败：${e.message}（继续等）`);
        await new Promise(r => setTimeout(r, _POLL_MS));
        continue;
      }
      if (j) { updateStopControls(runId, j); updateApprovalControls(runId, j); }
      if (j) rememberActiveRun(name, runId, j);
      if (j && j.status === 'unknown') {
        _stopIndeterminate();
        if (text) {
          text.textContent = `❓ 查不到这条运行：${(j && j.reason) || '未知原因'}`;
        }
        _appendLog(log, `❓ ${(j && j.reason) || '查不到这条运行'}`, 'err');
        return;
      }
      if (j && Array.isArray(j.steps)) updateFlowchart(log, j);
      const 步行 = ((j && j.steps) || []).map(s =>
        `${_步骤图标[s.status] || '·'} ${s.id}：${s.status}`
        + (s.elapsed_ms ? ` · ${_fmtElapsed(s.elapsed_ms)}` : '')
        + (s.error ? ` — ${s.error}` : '')
        + (s.warning ? ` ⚠ ${s.warning}` : '')
        + (j.task_context ? '\n  任务背景：' + researchContextText(s).split('\n')[0] : '')).join('\n');
      if (步行 && 步行 !== last) {
        last = 步行;
        if (!见过) {
          _appendLog(log, `已提交「${name}」，下面是后端**实时**报告的步骤状态`);
          见过 = true;
        }
        _appendLog(log, 步行);
      }
      // ⚠ **只喂状态，不写文案、不写宽度。**
      //   走位条每秒都在写同一个 textContent 和同一个 width；
      //   这里再写一遍，两个写者每秒互相覆盖一次，用户看到的状态在闪。
      //   约定：走位条是文案与宽度的唯一写者（见 `_indetLiveStatus`）。
      _indetLiveStatus = j?.approval?.state === 'waiting' ? '等待人工确认 · ' + j.approval.step_id : `当前 ${(j && j.status) || '?'}`;
      if (j && ['ok', 'partial', 'failed', 'interrupted'].includes(j.status)) {
        // 终态：这才允许把条收到 100%。
        _stopIndeterminate();
        _setProgress(bar, text, 100,
          `${j.status === 'ok' ? '✅' : j.status === 'partial' ? '⚠️' : '❌'} `
          + `执行完毕：${j.status} · 共 ${_fmtElapsed(Date.now() - t0)}`);
        _appendLog(log, `执行完毕：${j.status}（句柄 ${runId}）`);
        _renderResult(j, bar, text, log);
        return;
      }
      await new Promise(r => setTimeout(r, _POLL_MS));
    }
  }

  /** 等待期的完整文案。抽成纯函数 = 判据能 `node:vm` 真执行它。 */
  function indeterminateText(name, ms) {
    return `⏳ 正在执行「${name}」· 已用 ${_fmtElapsed(ms)}`
      + `（进度未知，真跑评测可能要几十分钟）`;
  }

  /** 开始不确定态进度。`pct` 传 null = 不声称知道百分比。 */
  function _startIndeterminate(bar, text, log, name) {
    _stopIndeterminate();          // 上一次没停干净的，在这里收掉
    _indetStart = Date.now();
    _indetBar = bar;
    let phase = 0;
    // 走位条：0→100 之间来回，而不是停在某个假数字上。
    const 走位 = [8, 22, 38, 55, 71, 86, 94, 86, 71, 55, 38, 22];
    const tick = () => {
      const pct = 走位[phase % 走位.length];
      phase++;
      if (bar) {
        bar.style.width = `${pct}%`;
        // ⚠ 标成不确定态 ⇒ CSS 给一条**动起来**的条纹。
        //   不加这个类，那条 6px 的实心条在 86% 上静止不动，
        //   用户看到的是「卡死了」，而它其实在正常跑。
        bar.classList.add('wf-progress-fill--indeterminate');
      }
      if (text) {
        // ⚠ 文案里**不含任何百分比**。前端不知道后端跑到哪了 ——
        //   「45%」在旧代码里是写死的，与真实进度毫无关系。
        text.textContent = indeterminateText(name, Date.now() - _indetStart)
          + (_indetLiveStatus ? ` · ${_indetLiveStatus}` : '');
      }
    };
    tick();
    if (log) _appendLog(log, `⏳ 已提交「${name}」，等待后端回执。`
      + `回执到之前条是走位状态（不给百分比）；`
      + `回执之后开始轮询后端报告的**真实步骤状态**。`);
    _indetTimer = setInterval(tick, 1000);
  }

  function _appendLog(log, msg, cls) {
    if (!log) return null;
    const line = document.createElement('div');
    line.className = 'wf-log-line' + (cls ? ' ' + cls : '');
    const ts = new Date().toLocaleTimeString('zh-CN', { hour12: false });
    line.innerHTML = `<span class="wf-log-ts">${ts}</span> ${escapeHtml(msg)}`;
    log.appendChild(line);
    log.scrollTop = log.scrollHeight;
    // 返回刚建的这行：调用方要往**这一步后面**挂东西（产出按钮就是），
    // 不返回的话只能退化到 log 末尾挂，顺序会乱。
    return line;
  }

  function _statusIcon(s) {
    return ({ ok: '✅', failed: '❌', skipped: '⏭️', pending: '⏳', running: '▶' })[s] || '·';
  }

  function _showToast(msg, kind) {
    // 复用 chat.js 已有 toast(若在);否则最简 inline
    if (window.Chat && Chat.toast) return Chat.toast(msg, kind);
    if (typeof alert === 'function') alert(msg);
  }

  const NEW_DEFINITION = `name: custom_workflow
description: 实验单位换算示例，可改成自己的科研流程
params:
  value:
    type: number
    default: 25
  from_unit:
    type: string
    default: cm
  to_unit:
    type: string
    default: m
steps:
  - id: convert
    skill: unit_convert
    params:
      value: "\${value}"
      from_unit: "\${from_unit}"
      to_unit: "\${to_unit}"
    accept:
      output_contains: '"value": 0.25'
`;

  const ACADEMIC_STARTER = name => `name: ${name}
description: 检索相关论文并整理研究证据
params:
  topic:
    type: string
    default: retrieval augmented generation
steps:
  - id: search
    label: 检索论文
    skill: arxiv_search
    params:
      query: "\${topic}"
      max_results: 5
  - id: summarize
    label: 整理研究证据
    type: prompt
    depends_on: [search]
    prompt: |
      请整理以下检索结果的研究问题、方法和主要证据。
      \${steps.search.result}
`;

  function mountAuthorToolbar() {
    const toolbar = el('view-workflows')?.querySelector('.wf-toolbar');
    if (toolbar && !toolbar.querySelector('[data-wf-author]')) {
      toolbar.insertAdjacentHTML('beforeend', `<button class="panel-btn" type="button" data-wf-author="generate">✨ AI 生成工作流</button>
        <button class="panel-btn" type="button" data-wf-author="distill">🧪 从任务提炼可复用工作流</button>`);
      toolbar.querySelectorAll('[data-wf-author]').forEach(button => {
        button.addEventListener('click', () => openAuthorPanel(button.dataset.wfAuthor, button));
      });
    }
    if (toolbar && !toolbar.querySelector('[data-wf-new-canvas]')) {
      toolbar.insertAdjacentHTML('beforeend', '<button class="panel-btn wf-canvas-primary" type="button" data-wf-new-canvas>🎨 打开交互画布</button>');
      toolbar.querySelector('[data-wf-new-canvas]').addEventListener('click', () => openNewInCanvas());
    }
    if (!document.head || el('wf-author-styles')) return;
    const style = document.createElement('style');
    style.id = 'wf-author-styles';
    style.textContent = `
      .wf-toolbar { flex-wrap: wrap; }
      .wf-toolbar [data-wf-author] { color:var(--fg-strong, var(--text));
        background:var(--bg-elevated, var(--bg)); border:1px solid var(--border); }
      .wf-toolbar [data-wf-author]:hover { background:var(--bg-hover, var(--bg-sidebar)); }
      .wf-flowchart-strip { display:flex; align-items:center; gap:9px; overflow-x:auto; padding:4px 2px 9px; }
      .wf-flowchart-layer { display:grid; gap:7px; flex:0 0 auto; }
      .wf-flowchart-node { display:grid; gap:3px; min-width:120px; max-width:205px; padding:8px 10px;
        border:1px solid var(--border); border-radius:7px; color:var(--fg-strong, var(--text));
        background:var(--bg-elevated, var(--bg)); font-size:13px; overflow-wrap:anywhere; }
      .wf-flowchart-node strong { font-size:inherit; }
      .wf-flowchart-type, .wf-flowchart-node small, .wf-flowchart-arrow { color:var(--fg-muted, var(--text-muted)); font-size:11px; }
      .wf-flowchart-arrow { font-size:18px; flex:none; }
      .wf-flowchart-node .wf-flowchart-state { font-weight:600; }
      .wf-flowchart-node.is-pending, .wf-flowchart-node.is-skipped { border-style:dashed; }
      .wf-flowchart-node.is-running { border-color:var(--accent); }
      .wf-flowchart-node.is-waiting, .wf-flowchart-node.is-warn { border-color:var(--warning, #b58900); }
      .wf-flowchart-node.is-ok { border-color:var(--success, #4e8f63); }
      .wf-flowchart-node.is-failed { border-color:var(--error, #c94747); }
      .wf-flowchart-node.is-running .wf-flowchart-state { color:var(--accent); }
      .wf-flowchart-node.is-waiting .wf-flowchart-state, .wf-flowchart-node.is-warn .wf-flowchart-state { color:var(--warning, #b58900); }
      .wf-flowchart-node.is-ok .wf-flowchart-state { color:var(--success, #4e8f63); }
      .wf-flowchart-node.is-failed .wf-flowchart-state { color:var(--error, #c94747); }
      .wf-author .wf-editor-box { width:min(540px, 100%); }
      .wf-author textarea { display:block; margin-top:5px; min-height:106px; resize:vertical; }
      .wf-author input[type=checkbox] { width:auto; }
      .wf-author select { max-width:100%; padding:5px; color:inherit;
        background:var(--bg-elevated, var(--bg)); border:1px solid var(--border); border-radius:5px; }
      .wf-author select { display:block; margin-top:5px; width:100%; }
    `;
    document.head.appendChild(style);
  }

  async function openAuthorPanel(action, trigger) {
    if (_authorPanel) return;
    const distill = action === 'distill';
    const title = distill ? '从任务提炼可复用工作流' : 'AI 生成工作流';
    const panel = document.createElement('section');
    panel.className = 'wf-editor wf-author';
    panel.setAttribute('role', 'dialog');
    panel.setAttribute('aria-modal', 'true');
    panel.setAttribute('aria-label', title);
    panel.innerHTML = `<form class="wf-editor-box">
      <h3>${title}</h3>
      ${distill ? '<label>已结束的运行 <select id="wf-author-run"><option value="">使用下方任务记录</option></select></label>' : ''}
      <label>${distill ? '任务、会话或阶段记录' : '工作流目标'}
        <textarea id="wf-author-text" maxlength="${distill ? 16000 : 8000}" placeholder="${distill ? '记录实际步骤、关键决策和验收条件' : '例如，检索先行研究，整理对照证据，再由我确认研究路线'}"></textarea>
      </label>
      <label><input type="checkbox" id="wf-author-gate" checked /> 包含人工拍板闸门</label>
      <p class="wf-editor-hint" id="wf-author-history-note"></p>
      <p role="status" id="wf-author-status"></p>
      <div class="wf-editor-actions">
        <button type="submit" id="wf-author-submit">${distill ? '提炼并打开画布' : '生成并打开画布'}</button>
        <button type="button" id="wf-author-close">关闭</button>
      </div>
    </form>`;
    document.body.appendChild(panel);
    _authorPanel = panel;
    const field = el('wf-author-text'), status = el('wf-author-status');
    const submit = el('wf-author-submit'), runSelect = el('wf-author-run');
    const gate = el('wf-author-gate');
    const staleMessage = '表单已修改，请重新提交。';
    const close = (restoreFocus = true) => {
      if (_authorPanel !== panel) return;
      aiReqSeq++;
      _authorPanel = null;
      panel.remove();
      if (restoreFocus) trigger?.focus?.();
    };
    el('wf-author-close').addEventListener('click', () => close());
    panel.addEventListener('keydown', ev => { if (ev.key === 'Escape') close(); });
    const invalidateSubmission = () => {
      if (_authorPanel !== panel || !submit.disabled) return;
      aiReqSeq++;
      status.textContent = staleMessage;
    };
    field.addEventListener('input', invalidateSubmission);
    gate.addEventListener('change', invalidateSubmission);
    runSelect?.addEventListener('change', invalidateSubmission);
    panel.querySelector('form').addEventListener('submit', async ev => {
      ev.preventDefault();
      if (submit.disabled || _authorPanel !== panel) return;
      const snapshot = {text:field.value, runId:runSelect?.value, gate:gate.checked};
      const input = snapshot.text.trim(), runId = snapshot.runId;
      if (!input && !runId) {
        status.textContent = distill ? '请填写任务记录或选择一次已结束的运行。' : '请填写工作流目标。';
        field.focus?.();
        return;
      }
      const body = distill ? {source_type:runId ? 'run' : 'task_summary', trace_text:input, include_human_gate:snapshot.gate}
        : {goal:input, include_human_gate:snapshot.gate};
      if (runId) body.run_id = runId;
      const request = ++aiReqSeq;
      const isCurrent = () => {
        if (_authorPanel !== panel || request !== aiReqSeq) return false;
        if (field.value === snapshot.text && runSelect?.value === snapshot.runId && gate.checked === snapshot.gate) return true;
        status.textContent = staleMessage;
        return false;
      };
      submit.disabled = true;
      status.textContent = distill ? '正在提炼并校验工作流…' : '正在生成并校验工作流…';
      try {
        const data = await _requestJson(distill ? API.distill : API.generate, {method:'POST',
          headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)});
        if (!isCurrent()) return;
        if (data.status !== 'ok' || typeof data.yaml !== 'string' || typeof data.name !== 'string')
          throw new Error('工作流草稿响应无法判读');
        cancelCanvasStartup();
        if (editorBusy()) throw new Error('工作流编辑窗口正在处理，请稍后重试');
        close(false);
        await openGeneratedDraft(data.yaml, data.name, data.note);
      } catch (error) {
        if (isCurrent()) status.textContent = '未取得工作流草稿：' + error.message;
      } finally {
        if (_authorPanel === panel) submit.disabled = false;
      }
    });
    field.focus?.();
    if (runSelect) {
      const historyNote = el('wf-author-history-note');
      try {
        if (!_recentRuns.length) {
          const request = ++recentRunsSeq;
          historyNote.textContent = '正在读取近期运行…';
          const data = await _requestJson(API.history + '?limit=50&offset=0');
          if (_authorPanel !== panel) return;
          if (data.status !== 'ok' || !Array.isArray(data.runs)) throw new Error('运行历史不可用');
          if (request === recentRunsSeq) _recentRuns = recentRunChoices(data.runs);
        }
        if (_authorPanel !== panel) return;
        runSelect.insertAdjacentHTML('beforeend', _recentRuns.map(run =>
          `<option value="${escapeHtml(run.run_id)}">${escapeHtml(run.name)} · ${RUN_LABEL[run.status]} · ${escapeHtml(run.started_at || '')}</option>`
        ).join(''));
        historyNote.textContent = _recentRuns.length ? '' : '近期没有已结束的运行，可填写任务记录。';
      } catch {
        if (_authorPanel === panel) historyNote.textContent = '运行历史暂不可用，可填写任务记录。';
      }
    }
  }

  function newDraft() {
    if (_editor) { placeEditor(); _editor.panel.hidden = false; return; }
    const panel = document.createElement('section');
    panel.id = 'wf-definition-panel'; panel.className = 'wf-editor'; panel.setAttribute('role', 'dialog');
    panel.setAttribute('aria-modal', 'true'); panel.setAttribute('aria-label', '编辑工作流定义');
    panel.innerHTML = `<div class="wf-editor-box">
      <div id="wf-canvas-switcher" class="wf-canvas-switcher" hidden>
        <label for="wf-canvas-template-select">当前编排工作流</label>
        <select id="wf-canvas-template-select"></select>
        <button class="panel-btn" type="button" data-wf-author="generate">✨ AI 生成工作流</button>
        <button class="panel-btn" type="button" data-wf-author="distill">🧪 从任务提炼工作流</button>
      </div>
      <header class="wf-definition-header"><h3 id="wf-definition-title">编辑工作流定义</h3>
        <div class="wf-canvas-header-actions">
          <button type="button" class="panel-btn wf-canvas-primary" id="wf-definition-save-run" hidden>▶ 保存并去运行</button>
          <button type="button" class="panel-btn wf-canvas-primary" id="wf-definition-run-now" hidden>▶ 原地运行</button>
        </div>
      </header>
      <p id="wf-definition-source-description">保存为本机个人工作流，可从运行面板配置并执行。保存和校验不会执行节点。</p>
      <label for="wf-definition-name">保存名称（与 YAML name 一致）</label>
      <input id="wf-definition-name" type="text" spellcheck="false" />
      <div class="wf-editor-actions"><button type="button" id="wf-definition-visual">画布编辑</button><button type="button" id="wf-definition-source" hidden>返回 YAML</button></div>
      <details id="wf-canvas-run-bar" hidden>
        <summary>运行参数与拍板设置</summary>
        <div id="wf-canvas-run-params"></div>
        <div class="wf-canvas-run-options">
          <label><input type="checkbox" id="wf-canvas-interactive-human"> 交互式人工拍板</label>
          <button type="button" class="panel-btn" id="wf-canvas-run-confirm">确认并运行</button>
        </div>
      </details>
      <div id="wf-canvas-run-status" class="wf-canvas-run-status" hidden>
        <div class="wf-canvas-run-meta">
          <strong id="wf-canvas-run-summary" role="status"></strong>
          <span id="wf-canvas-run-elapsed"></span>
          <span id="wf-canvas-run-telemetry" class="wf-canvas-telemetry" hidden></span>
        </div>
        <div class="wf-canvas-run-options">
          <button type="button" class="panel-btn" id="wf-canvas-run-stop" hidden>⏹ 停止运行</button>
          <button type="button" class="panel-btn" id="wf-canvas-run-clear">清除运行态</button>
        </div>
        <div id="wf-canvas-run-note" role="status" hidden></div>
        <div id="wf-canvas-approval-fallback" class="wf-node-values" hidden>
          <pre id="wf-canvas-approval-evidence" class="wf-graph-live-evidence"></pre>
          <div class="wf-graph-run-actions">
            <button type="button" data-wf-canvas-decision="approve">✅ 批准并继续</button>
            <button type="button" data-wf-canvas-decision="reject">✋ 拒绝并中止</button>
          </div>
        </div>
      </div>
      <section id="wf-definition-canvas" hidden aria-label="可视化编辑区"></section>
      <label id="wf-definition-yaml-label" for="wf-definition-yaml">YAML 定义</label>
      <textarea id="wf-definition-yaml" spellcheck="false" aria-label="YAML 定义"></textarea>
      <p id="wf-definition-source-hint" class="wf-editor-hint">步骤用 steps；技能用 skill；参数用 \${参数名}，上游结果用 \${steps.节点ID.result}。可在已有科研模板上点“复制并编辑”。</p>
      <div id="wf-definition-status" role="status">修改后先校验，再保存。校验定义不代表运行或科研验收通过。</div>
      <div class="wf-editor-actions"><button type="button" id="wf-definition-validate">校验定义</button>
      <button type="button" id="wf-definition-save">保存定义</button>
      <button type="button" id="wf-definition-close">关闭编辑</button></div></div>`;
    document.body.appendChild(panel);
    _editor = {panel, name: null, templateName: null, revision: null, graph: null, canvasSource: null, canvasLoading: false,
      canvasDirty: false, hasLoadedDraft: false, hasSourceDraft: false, editSeq: 0};
    placeEditor();
    if (_view === 'canvas') setView('canvas');
    updateCanvasSwitcher();
    setEditorSource('custom_workflow', NEW_DEFINITION);
    el('wf-definition-name').addEventListener('input', () => { _editor.editSeq++; });
    el('wf-definition-yaml').addEventListener('input', () => { _editor.editSeq++; });
    el('wf-definition-canvas').addEventListener('input', ev => {
      if (ev.target === _editor.graph?.inspector.querySelector('textarea')) _editor.editSeq++;
    });
    el('wf-definition-close').addEventListener('click', () => {
      panel.hidden = true;
      if (_view === 'canvas') return switchView('templates');
      resetCanvasRun();
    });
    el('wf-canvas-template-select').addEventListener('change', async ev => {
      const select = ev.target, name = select.value;
      if (name) await openInCanvas(name);
      else await openNewInCanvas();
      updateCanvasSwitcher();
    });
    el('wf-canvas-switcher').querySelectorAll('[data-wf-author]').forEach(button => {
      button.addEventListener('click', () => openAuthorPanel(button.dataset.wfAuthor, button));
    });
    el('wf-definition-validate').addEventListener('click', () => editDefinition('validate'));
    el('wf-definition-save').addEventListener('click', () => editDefinition('save'));
    el('wf-definition-save-run').addEventListener('click', saveAndOpenRunPanel);
    el('wf-definition-run-now').addEventListener('click', () => runInCanvas(false));
    el('wf-canvas-run-confirm').addEventListener('click', () => runInCanvas(true));
    el('wf-canvas-interactive-human').addEventListener('change', () => { _editor.canvasHumanEdited = true; });
    el('wf-canvas-run-stop').addEventListener('click', () => stopCanvasRun(canvasRun));
    el('wf-canvas-run-clear').addEventListener('click', resetCanvasRun);
    el('wf-canvas-approval-fallback').addEventListener('click', event => {
      const choice = event.target.closest('[data-wf-canvas-decision]');
      const gate = canvasRun && window.WorkflowGraph.pendingApproval(canvasRun.snapshot);
      if (choice && !choice.disabled && gate && !el('wf-canvas-approval-fallback').hidden)
        return decideCanvasApproval(canvasRun,gate,choice.dataset.wfCanvasDecision === 'approve');
    });
    el('wf-definition-visual').addEventListener('click', () => showCanvas());
    el('wf-definition-source').addEventListener('click', async () => { if (await applyCanvas()) _canvasMode(false); });
  }

  function placeEditor() {
    const workspace = _view === 'canvas' && el('view-workflows');
    const panel = _editor.panel, host = workspace || document.body;
    if (panel.parentNode !== host) host.appendChild(panel);
    if (workspace) panel.classList.add('wf-editor-inline');
    else panel.classList.remove('wf-editor-inline');
    panel.setAttribute('role', workspace ? 'region' : 'dialog');
    panel.setAttribute('aria-modal', String(!workspace));
  }

  function updateCanvasSwitcher() {
    const select = el('wf-canvas-template-select');
    if (!select) return;
    const name = _editor.templateName;
    const selected = _templates.some(template => template.name === name) ? name : ':draft';
    const groups = [
      ['🧭 个人科研范式', isPersonalPlaybook],
      ['👤 我的自定义工作流', t => !isPersonalPlaybook(t) && (t.editable ?? (t.source === 'custom'))],
      ['📚 其他内置模板', t => !isPersonalPlaybook(t) && !(t.editable ?? (t.source === 'custom'))],
    ];
    select.innerHTML = '<option value=":draft" disabled>当前工作流草稿</option><option value="">＋ 新建空白科研画布</option>'
      + groups.map(([label, include]) => {
        const options = _templates.filter(include).map(t => `<option value="${escapeHtml(t.name)}">${escapeHtml(t.name)}</option>`).join('');
        return options ? `<optgroup label="${label}">${options}</optgroup>` : '';
      }).join('');
    select.value = selected;
  }

  function setEditorSource(name, yaml) {
    const nameField = el('wf-definition-name'), yamlField = el('wf-definition-yaml');
    nameField.value = name; yamlField.value = yaml;
    _editor.baselineName = nameField.value; _editor.baselineYaml = yamlField.value;
    _editor.canvasDirty = false;
  }

  function markCanvasDirty() {
    _editor.canvasDirty = true;
    _editor.editSeq++;
    configureCanvasRun();
    if (currentCanvasRun(canvasRun)) paintCanvasApprovalFallback(canvasRun,canvasApprovalState(canvasRun));
  }

  function _hasUnsavedEditorChanges() {
    return Boolean(_editor && (_editor.canvasDirty || _editor.graph?.hasDrafts()
      || el('wf-definition-name').value !== _editor.baselineName
      || el('wf-definition-yaml').value !== _editor.baselineYaml));
  }

  function setCanvasBusy(graph, busy) {
    if (!graph) return;
    graph.busy = busy;
    graph.host.inert = busy;
    graph.setInspectorDisabled(busy);
  }

  function editorBusy() {
    return _editor?.canvasLoading || _editor?.graph?.busy || el('wf-definition-save')?.disabled;
  }

  function releaseOnStartupCancel(startup, cleanup) {
    if (!startup) return cleanup;
    const release = () => {
      if (startup.release !== release) return;
      startup.release = null;
      cleanup();
    };
    startup.release = release;
    return release;
  }

  function beginCanvasOpen(startup) {
    const {panel} = _editor;
    const switcher = el('wf-canvas-switcher');
    panel.classList.add('wf-editor-opening-canvas');
    if (startup) switcher.hidden = false;
    return () => {
      panel.classList.remove('wf-editor-opening-canvas');
      switcher.hidden = el('wf-definition-canvas').hidden;
    };
  }

  function _canvasMode(visible) {
    el('wf-definition-canvas').hidden = !visible;
    el('wf-definition-yaml').hidden = visible;
    el('wf-definition-yaml-label').hidden = visible;
    el('wf-definition-source-description').hidden = visible;
    el('wf-definition-source-hint').hidden = visible;
    el('wf-definition-visual').hidden = visible;
    el('wf-definition-source').hidden = !visible;
    el('wf-definition-save-run').hidden = !visible;
    el('wf-definition-run-now').hidden = !visible;
    el('wf-canvas-switcher').hidden = !visible;
    el('wf-definition-title').textContent = visible ? '工作流编排画布' : '编辑工作流定义';
    if (visible) _editor.panel.classList.add('wf-editor-visual');
    else {
      _editor.panel.classList.remove('wf-editor-visual');
      el('wf-canvas-run-bar').hidden = true;
      resetCanvasRun();
    }
  }

  async function readCanvas(source, startup) {
    if (!window.WorkflowGraph) await import('/static/js/workflow-graph.js');
    const data = await requestEditorJson('/api/workflows/definitions/canvas',
      {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({yaml:source})}, startup);
    if (data.editable === false) throw new Error(data.reason || '此定义请使用 YAML 编辑');
    if (!Array.isArray(data.spec?.steps)) throw new Error('画布响应无法判读');
    return data.spec;
  }

  function mountCanvas(spec, source) {
    const previous = _editor.graph;
    resetCanvasRun();
    _editor.canvasParamKey = null;
    const wasVisible = !el('wf-definition-canvas').hidden;
    _canvasMode(true);
    try {
      _editor.graph = new window.WorkflowGraph.Editor(el('wf-definition-canvas'), spec, markCanvasDirty);
    } catch (error) {
      _canvasMode(wasVisible);
      throw error;
    }
    previous?.destroy();
    _editor.canvasSource = source;
    _editor.hasLoadedDraft = true;
    _editor.hasSourceDraft = true;
    el('wf-definition-status').textContent = '画布编辑尚未保存或执行。修改的节点片段会整理格式，其他片段保持原文。';
  }

  async function showCanvas(startup = null) {
    if (!startup) cancelCanvasStartup();
    if (!_editor || editorBusy()) return false;
    _editor.canvasLoading = true;
    const finishOpening = startup && beginCanvasOpen(startup);
    const release = releaseOnStartupCancel(startup, () => {
      _editor.canvasLoading = false;
      finishOpening?.();
    });
    const isCurrent = () => !startup || startup.token === navToken;
    const source = el('wf-definition-yaml').value;
    try {
      const spec = await readCanvas(source, startup);
      if (!isCurrent()) return false;
      if (source !== el('wf-definition-yaml').value) throw new Error('读取期间原文已修改，请重新打开画布');
      mountCanvas(spec, source);
      configureCanvasRun();
      resumeCanvasRun();
      return true;
    } catch (error) {
      if (isCurrent()) {
        _canvasMode(false);
        el('wf-definition-status').textContent = '画布未打开：' + error.message;
      }
      return false;
    } finally {
      release();
      updateCanvasRunButtons();
    }
  }

  function openGeneratedDraft(yaml, name, note = '') {
    return openEditorDefinition(() => ({target:name, yaml, note}), {
      inCanvas:true, keepYamlOnFailure:true, confirmation:'当前编辑器有未保存的修改，是否用新生成的工作流覆盖？',
    });
  }

  function openNewInCanvas(startup = null) {
    const names = new Set(_templates.map(template => template.name));
    let name = 'research_workflow';
    for (let n=2; names.has(name); n++) name = 'research_workflow_' + n;
    return openEditorDefinition(() => ({target:name, yaml:ACADEMIC_STARTER(name)}), {inCanvas:true, startup});
  }

  function openInCanvas(name, copy = false) {
    return openDefinition(name, copy, true);
  }

  async function applyCanvas() {
    const graph = _editor.graph;
    if (!graph || el('wf-definition-canvas').hidden) return true;
    if (graph.busy) return false;
    setCanvasBusy(graph, true);
    try { return await syncCanvas(graph); }
    finally { setCanvasBusy(graph, false); }
  }

  async function syncCanvas(graph) {
    if (!graph || el('wf-definition-canvas').hidden) return true;
    try {
      graph.flushDrafts();
      const spec = graph.model.export(); spec.name = el('wf-definition-name').value.trim();
      const version = graph.model.version, source = el('wf-definition-yaml').value;
      const propertySource = graph.inspector.querySelector('textarea')?.value;
      if (source !== _editor.canvasSource) throw new Error('YAML 原文已变化，请返回原文重新打开画布');
      const data = await _requestJson('/api/workflows/definitions/canvas', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({yaml:source,spec})});
      if (typeof data.yaml !== 'string' || !data.yaml.trim()) throw new Error('画布转换未返回可保存的 YAML');
      if (graph !== _editor.graph || graph.model.version !== version || el('wf-definition-yaml').value !== source
          || el('wf-definition-name').value.trim() !== spec.name || graph.inspector.querySelector('textarea')?.value !== propertySource || graph.hasDrafts())
        throw new Error('转换期间定义已修改，请重新应用画布');
      el('wf-definition-yaml').value = data.yaml; _editor.canvasSource = data.yaml;
      graph.message('画布修改已同步到 YAML，尚未保存或执行。');
      return true;
    } catch(error) { el('wf-definition-status').textContent = '画布未应用：' + error.message; return false; }
  }

  function openDefinition(name, copy = false, inCanvas = false, startup = null, runId = null) {
    return openEditorDefinition(async () => {
      const {definition} = await requestEditorJson('/api/workflows/definitions/' + encodeURIComponent(name), undefined, startup);
      if (typeof definition?.yaml !== 'string' || !definition.yaml.trim())
        throw new Error('工作流定义响应无法判读');
      const cloned = copy || !definition.editable;
      const target = cloned ? name + '_copy' : name;
      return {
        target, templateName:name, name:cloned ? null : name, revision:cloned ? null : definition.revision,
        runOriginal:!definition.editable, publishedName:definition.name === name ? name : null,
        yaml:cloned ? definition.yaml.replace(/^name:.*$/m, 'name: ' + target) : definition.yaml,
        note:cloned ? '已复制原定义。可修改 name 后另存个人工作流。' : '已读取保存版本。修改后可校验并保存。',
      };
    }, {inCanvas, startup, runId});
  }

  async function openEditorDefinition(load, {
    inCanvas, startup, runId, keepYamlOnFailure, confirmation = '当前编辑器有未保存的修改，是否打开另一个工作流？',
  }) {
    if (!startup) cancelCanvasStartup();
    if (editorBusy()) return false;
    if (_hasUnsavedEditorChanges() && typeof window.confirm === 'function'
        && !window.confirm(confirmation)) return false;
    if (inCanvas) setView('canvas', false);
    newDraft();
    resetCanvasRun();
    const status = el('wf-definition-status');
    const fields = ['save', 'save-run', 'run-now', 'validate', 'visual', 'source', 'name', 'yaml', 'close'].map(id => el('wf-definition-' + id));
    if (!startup) fields.push(el('wf-canvas-template-select'));
    const graph = _editor.graph;
    fields.forEach(field => { field.disabled = true; });
    setCanvasBusy(graph, true);
    const finishOpening = inCanvas ? beginCanvasOpen(startup) : null;
    const release = releaseOnStartupCancel(startup, () => {
      fields.forEach(field => { field.disabled = false; });
      setCanvasBusy(graph, false);
      finishOpening?.();
    });
    const isCurrent = () => (!startup || startup.token === navToken)
      && (!inCanvas || keepYamlOnFailure || _view === 'canvas');
    status.textContent = inCanvas ? '正在打开工作流画布…' : '正在读取保存定义…';
    let opened = false;
    try {
      const {target, yaml, name = null, templateName = null, revision = null, runOriginal = false, publishedName = null, note} = await load();
      if (!isCurrent()) return false;
      let fallbackStatus;
      if (inCanvas) {
        try {
          const spec = await readCanvas(yaml, startup);
          if (!isCurrent()) return false;
          mountCanvas(spec, yaml);
        } catch (error) {
          if (!keepYamlOnFailure) throw error;
          if (!isCurrent()) return false;
          fallbackStatus = '画布转换失败，已保留生成的 YAML 源码以便检查与保存';
        }
      }
      if (!inCanvas || fallbackStatus) {
        graph?.destroy();
        Object.assign(_editor, {graph:null, canvasSource:null, hasLoadedDraft:false});
        _canvasMode(false);
        status.textContent = fallbackStatus || note;
      } else if (note && !templateName) {
        status.textContent = note + ' 草稿尚未保存或执行。';
      }
      setEditorSource(target, yaml);
      Object.assign(_editor, {name, revision, templateName, canvasTemplate:templateName, runOriginal, publishedName, hasSourceDraft:true});
      updateCanvasSwitcher();
      if (!el('wf-definition-canvas').hidden) configureCanvasRun();
      opened = true;
      return true;
    } catch (error) {
      if (isCurrent()) status.textContent = (inCanvas ? '画布未打开：' : '读取失败：') + error.message;
      return false;
    } finally {
      release();
      if (inCanvas && isCurrent()) resumeCanvasRun(opened ? runId : null);
      updateCanvasRunButtons();
    }
  }

  async function editDefinition(action, openCard = false, inPlace = false) {
    const graph = _editor.graph;
    if (el('wf-definition-save').disabled || el('wf-definition-validate').disabled || graph?.busy) return;
    const enteredName = el('wf-definition-name').value, name = enteredName.trim();
    const status = el('wf-definition-status');
    const fields = ['save', 'save-run', 'run-now', 'validate', 'visual', 'source', 'name', 'yaml', 'close'].map(id => el('wf-definition-' + id));
    fields.forEach(field => { field.disabled = true; });
    setCanvasBusy(graph, true);
    try {
      if (_editor.canvasLoading) throw new Error('画布正在读取，请稍后再试');
      if (!await syncCanvas(graph)) return;
      const source = el('wf-definition-yaml').value;
      const editSeq = _editor.editSeq;
      const data = await _requestJson(action === 'save' ? '/api/workflows/definitions/' + encodeURIComponent(name) : '/api/workflows/definitions/validate',
        {method: action === 'save' ? 'PUT' : 'POST', headers: {'Content-Type': 'application/json'},
         body: JSON.stringify({yaml: source, revision: name === _editor.name ? _editor.revision : null})});
      if (action === 'save') {
        if (inPlace && (data.definition?.name !== name || !data.definition.revision)) throw new Error('保存回执与当前定义不一致');
        _editor.name = data.definition.name; _editor.revision = data.definition.revision;
        _editor.publishedName = data.definition.name;
        _editor.hasSourceDraft = true;
        _editor.baselineName = enteredName; _editor.baselineYaml = source;
        if (editSeq === _editor.editSeq) _editor.canvasDirty = false;
        if (inPlace) {
          status.textContent = '定义已保存并校验。';
          graph?.message(status.textContent);
          _editor.templateName = data.definition.name;
          updateCanvasSwitcher();
          return data.definition.name;
        }
        status.textContent = '已保存个人工作流，尚未执行。关闭编辑后可配置并运行。';
        graph?.message('个人工作流已保存，尚未执行。关闭编辑后可配置并运行。');
        _editor.templateName = data.definition.name;
        _activeName = data.definition.name;
        if (openCard || _view !== 'canvas') _searchTerm = data.definition.name;
        if (!_view) setView('templates');
        if (el('wf-search')) el('wf-search').value = _searchTerm;
        const refreshed = await refresh();
        if (openCard) {
          const card = refreshed && [...(el('wf-list')?.querySelectorAll('.wf-card') || [])]
            .find(node => node.dataset.name === data.definition.name && node.className.split(/\s+/).includes('expanded'));
          if (!card) {
            status.textContent = '工作流已保存，但刷新列表失败，可重试打开卡片';
            graph?.message(status.textContent);
          } else if (!_hasUnsavedEditorChanges()) {
            _editor.panel.hidden = true;
            setView('templates');
            card.scrollIntoView({block:'start'});
            (card.querySelector('.wf-execute-btn') || card.querySelector('.wf-run-btn'))?.focus?.({preventScroll:true});
          }
        }
        return data.definition.name;
      } else status.textContent = data.message;
    } catch (error) { status.textContent = '未' + (action === 'save' ? '保存' : '通过校验') + '：' + error.message; }
    finally {
      setCanvasBusy(graph, false);
      fields.forEach(field => { field.disabled = false; });
      updateCanvasRunButtons();
    }
  }

  function saveAndOpenRunPanel() {
    return editDefinition('save', true);
  }

  function savedCanvasName() {
    // 未修改的内置画布仍对应原模板；修改后由保存回执提供个人工作流名称。
    return _editor?.name || (_editor?.runOriginal && _editor.templateName) || null;
  }

  function canvasParameterMetadata() {
    const template = _editor.canvasTemplate ?? _editor.templateName;
    const declared = _editor.graph.model.spec.params ?? _templates.find(t => t.name === template)?.params ?? [];
    const entries = Array.isArray(declared) ? declared : Object.entries(declared).map(([name, value]) => ({
      ...(value && typeof value === 'object' && !Array.isArray(value) ? value : {default:value}), name,
    }));
    const prefill = _prefillContext?.name === template && !_prefillContext.dismissed ? _prefillContext.params : {};
    const aliases = new Map([['list','array'],['int','integer'],['float','number'],['bool','boolean'],['str','string']]);
    return entries.map(param => {
      const value = param.default;
      const inferred = Array.isArray(value) ? 'array' : value == null ? 'string' : typeof value;
      const type = aliases.get(param.type) || param.type || (Number.isInteger(value) ? 'integer' : inferred);
      let initial = Object.hasOwn(prefill,param.name) ? prefill[param.name] : value;
      if (type === 'boolean' && typeof initial === 'string') {
        const literal = initial.trim().toLowerCase();
        if (['true','1','yes','是'].includes(literal)) initial = true;
        if (['false','0','no','否'].includes(literal)) initial = false;
      }
      if (['array','object'].includes(type) && typeof initial === 'string') {
        try { initial = JSON.parse(initial); } catch { /* 参数输入保留原值供修改。 */ }
      }
      return {...param,type,default:initial};
    });
  }

  function configureCanvasRun() {
    const graph = _editor?.graph, bar = el('wf-canvas-run-bar');
    if (!graph || !bar || graph.host.hidden) return;
    const params = _editor.canvasParams = canvasParameterMetadata();
    const hasGate = graph.model.spec.steps.some(step => step.type === 'human' ||
      (!step.type && !Object.hasOwn(step,'skill') && !Object.hasOwn(step,'prompt')));
    const key = JSON.stringify(params);
    if (_editor.canvasParamKey !== key) {
      _editor.canvasParamKey = key;
      _editor.canvasHumanEdited = false;
      bar.open = false;
      el('wf-canvas-run-params').innerHTML = params.map(p => `<label>${escapeHtml(p.name)}${p.required === true ? ' <small>必填</small>' : ''}
        ${parameterControlHtml(p,PLAYBOOK_MULTILINE_PARAMS.has(p.name),true)}</label>`).join('');
    }
    if (!_editor.canvasHumanEdited) el('wf-canvas-interactive-human').checked = hasGate;
    bar.hidden = !params.length && !hasGate;
  }

  function collectCanvasParameters() {
    const fields = [...el('wf-canvas-run-params').querySelectorAll('.wf-param-input')];
    const declarations = new Map((_editor.canvasParams || []).map(p => [p.name,p]));
    const params = collectParameters(fields.filter(field => {
      const decl = declarations.get(field.dataset.pname);
      if (field.value.trim()) return true;
      if (decl.required === true) throw new Error(decl.name + '：请填写必填参数');
      return decl.default != null && decl.type === 'string';
    }));
    for (const {name,required} of declarations.values()) {
      const value = params[name];
      if (required === true && value && typeof value === 'object' && !Object.keys(value).length)
        throw new Error(name + '：请填写必填参数');
    }
    return params;
  }

  function canvasRunIsActive(run) {
    return ['pending','running','waiting'].includes(run?.status);
  }

  function rememberActiveRun(name, runId, run, prefer = false) {
    if (!name || !runId || (run.name && run.name !== name)) return;
    const latest = activeRunIds.get(name);
    if (canvasRunIsActive(run) && (prefer || !latest)) activeRunIds.set(name,runId);
    else if (!canvasRunIsActive(run) && latest === runId && run.status !== 'unavailable') activeRunIds.delete(name);
  }

  function updateCanvasRunButtons() {
    const button = el('wf-definition-run-now');
    if (!button) return;
    const busy = Boolean(editorBusy() || _editor.canvasPreparation || canvasRun?.submitting || canvasRun?.recovering
      || (canvasRunIsActive(canvasRun?.snapshot) && !canvasRun.finished));
    button.disabled = busy;
    el('wf-canvas-run-confirm').disabled = busy;
  }

  function cancelCanvasPoll(session) {
    if (!session) return;
    clearTimeout(session.timer);
    session.timer = null;
    const poll = session.poll;
    session.poll = null;
    poll?.controller?.abort();
  }

  function resetCanvasRun() {
    ++canvasRunToken;
    const session = canvasRun;
    canvasRun = null;
    if (_editor) _editor.canvasPreparation = null;
    cancelCanvasPoll(session);
    session?.controller?.abort();
    _editor?.graph?.setRunState(null);
    const status = el('wf-canvas-run-status');
    if (status) {
      status.hidden = true;
      el('wf-canvas-approval-fallback').hidden = true;
      updateCanvasRunButtons();
    }
  }

  function canvasAbortController() {
    return typeof AbortController === 'function' ? new AbortController() : null;
  }

  function beginCanvasRun(name) {
    resetCanvasRun();
    canvasRun = {name, graph:_editor.graph, token:canvasRunToken, controller:canvasAbortController(), watchStart:Date.now()};
    return canvasRun;
  }

  function currentCanvasRun(session) {
    return Boolean(session && session === canvasRun && session.token === canvasRunToken &&
      _editor?.graph === session.graph && !session.graph.host.hidden && !_editor.panel.hidden);
  }

  function resumeCanvasRun(runId = null) {
    const name = savedCanvasName();
    if (!name || !_editor.graph || _editor.graph.host.hidden || _editor.panel.hidden || _editor.canvasPreparation) return;
    if (canvasRun) return;
    const known = runId || submittedCanvasRunIds.get(name) || activeRunIds.get(name);
    if (known) {
      const session = beginCanvasRecovery(name,known);
      void pollCanvasRun(session);
    } else if (_editor.publishedName === name) {
      const session = beginCanvasRecovery(name);
      void discoverCanvasRun(session);
    }
  }

  function beginCanvasRecovery(name, runId) {
    const session = beginCanvasRun(name);
    Object.assign(session,{recovering:true,runId});
    paintCanvasRun(session);
    return session;
  }

  async function discoverCanvasRun(session) {
    const name = encodeURIComponent(session.name);
    const results = await Promise.allSettled(['running','pending'].map(status =>
      _requestJson(API.history + '?limit=1&name=' + name + '&status=' + status, {signal:session.controller?.signal})));
    if (!currentCanvasRun(session)) return;
    const candidates = results.flatMap(result => result.status === 'fulfilled' && Array.isArray(result.value.runs) ? result.value.runs : [])
      .filter(run => run.name === session.name && run.run_id && canvasRunIsActive(run))
      .sort((a,b) => (b.started_ts || 0) - (a.started_ts || 0));
    session.runId = submittedCanvasRunIds.get(session.name) || activeRunIds.get(session.name) || candidates[0]?.run_id;
    if (session.runId) void pollCanvasRun(session);
    else resetCanvasRun();
  }

  function canvasApprovalKey(runId, requestId) {
    return `${runId}:${requestId}`;
  }

  function canvasApprovalState(session) {
    const gate = window.WorkflowGraph.pendingApproval(session.snapshot);
    const request = gate && canvasApprovalRequests.get(canvasApprovalKey(session.runId,gate.request_id));
    const receipt = canvasApprovalReceipts.get(session.runId);
    const received = gate && receipt?.requestId === gate.request_id;
    return {
      gate, evidence:gate ? window.WorkflowGraph.approvalEvidence(gate) : null,
      locked:Boolean(session.finished || session.stopPending || session.stopReceived || request || received),
      note:request?.note || (received ? receipt : session.approvalNote),
    };
  }

  function paintCanvasApprovalFallback(session, approval) {
    const {gate,evidence,locked} = approval;
    const fallback = el('wf-canvas-approval-fallback');
    fallback.hidden = !gate || session.graph.model.spec.steps.some(step => step.id === gate.step_id);
    if (!fallback.hidden) {
      setCanvasText('wf-canvas-approval-evidence',evidence.text);
      const [approve,reject] = fallback.querySelectorAll('[data-wf-canvas-decision]');
      approve.disabled = locked || !evidence.readable;
      reject.disabled = locked;
    }
  }

  function canvasTelemetry(run) {
    const chips = [];
    const budget = run?.budget_state;
    const state = typeof budget === 'string' ? budget : budget?.stage || budget?.state || budget?.mode || budget?.status;
    const tokens = budget?.spent_tokens ?? budget?.tokens_used ?? budget?.used_tokens ?? budget?.total_tokens ?? budget?.tokens;
    if ((typeof state === 'string' && state) || Number.isFinite(tokens)) {
      const used = Number.isFinite(tokens) ? (tokens >= 1000 ? +(tokens / 1000).toFixed(1) + 'k' : tokens) + ' tok' : '';
      chips.push('预算 ' + [typeof state === 'string' ? state : '',used].filter(Boolean).join(' · '));
    }
    const relay = Array.isArray(run?.relay_events) && run.relay_events.at(-1);
    const target = relay?.to || relay?.to_provider || relay?.target || relay?.provider;
    if (typeof target === 'string' && target) chips.push('已接力 → ' + target);
    return chips.join(' / ');
  }

  function paintCanvasRun(session) {
    if (!currentCanvasRun(session)) return;
    const run = session.snapshot;
    const active = canvasRunIsActive(run) && !session.finished;
    const approval = canvasApprovalState(session);
    const {gate,evidence,locked,note} = approval;
    const summary = run && !canvasRunIsActive(run) ? runSummaryText(run.steps,run).summary
      : gate ? '等待人工拍板 · ' + gate.step_id
      : RUN_LABEL[run?.status] || (session.recovering ? '正在确认运行状态…' : '正在提交运行请求…');
    const elapsed = run?.elapsed_ms;
    const telemetry = canvasTelemetry(run);
    el('wf-canvas-run-status').hidden = false;
    setCanvasText('wf-canvas-run-summary',session.message || summary);
    setCanvasText('wf-canvas-run-elapsed',Number.isFinite(elapsed) ? '耗时 ' + (elapsed < 1000 ? elapsed + ' ms' : _fmtElapsed(elapsed)) : '');
    setCanvasText('wf-canvas-run-telemetry',telemetry);
    const evidenceWarning = evidence && !evidence.readable ? evidence.text : '';
    setCanvasText('wf-canvas-run-note',[session.stopNote,note?.text,evidenceWarning,session.pollNote,run?.error || run?.reason].filter(Boolean).join(' · '));
    const stop = el('wf-canvas-run-stop');
    stop.hidden = !active;
    stop.disabled = Boolean(run?.stop_requested || session.stopPending || session.stopReceived);
    stop.textContent = stop.disabled ? '等待当前步骤返回' : '⏹ 停止运行';
    el('wf-canvas-run-clear').disabled = Boolean(session.submitting || session.recovering);
    paintCanvasApprovalFallback(session,approval);
    session.graph.setRunState(run, {approvalLocked:locked,allowApproval:evidence?.readable,approvalNote:note,
      decideApproval:(approval,approved) => decideCanvasApproval(session,approval,approved),
      readOutput:readStepOutput});
    updateCanvasRunButtons();
  }

  function setCanvasText(id, value) {
    const field = el(id);
    if (field.textContent !== value) field.textContent = value;
    field.hidden = !value;
  }

  function observeCanvasApproval(session, run) {
    const requestId = window.WorkflowGraph.pendingApproval(run)?.request_id;
    for (const [key,request] of canvasApprovalRequests) {
      if (request.runId === session.runId && request.requestId !== requestId) canvasApprovalRequests.delete(key);
    }
    const receipt = canvasApprovalReceipts.get(session.runId);
    if (receipt && receipt.requestId !== requestId) {
      session.approvalNote = receipt;
      canvasApprovalReceipts.delete(session.runId);
    }
  }

  function forgetSubmittedCanvasRun(name, runId) {
    if (submittedCanvasRunIds.get(name) === runId) submittedCanvasRunIds.delete(name);
  }

  async function pollCanvasRun(session) {
    if (!currentCanvasRun(session) || session.finished) return;
    // 停止或拍板回执会立即发起新查询，旧查询即使迟到也不能覆盖它。
    cancelCanvasPoll(session);
    if (Date.now() - session.watchStart > _POLL_MAX_MS) {
      session.finished = true;
      session.recovering = false;
      session.message = '仍未收到终态，后端可能仍在运行';
      paintCanvasRun(session);
      return;
    }
    const poll = {controller:canvasAbortController()};
    session.poll = poll;
    const isCurrent = () => currentCanvasRun(session) && session.poll === poll;
    try {
      const run = await _requestJson(API.status(session.runId), {method:'GET',signal:poll.controller?.signal});
      if (!isCurrent()) return;
      if ((run.run_id && run.run_id !== session.runId) || (run.name && run.name !== session.name)) {
        session.finished = true;
        session.recovering = false;
        session.message = '运行记录与当前工作流不匹配';
      } else if (run.status === 'unknown') {
        session.finished = true;
        session.recovering = false;
        session.pollNote = session.launchError || '';
        session.message = '查不到这条运行：' + (run.reason || '未知原因');
        forgetSubmittedCanvasRun(session.name,session.runId);
        rememberActiveRun(session.name,session.runId,run);
      } else {
        if (!Array.isArray(run.steps) || !['waiting',...Object.keys(RUN_LABEL)].includes(run.status))
          throw new Error(run.reason || '运行状态响应无法判读');
        session.pollNote = '';
        session.recovering = false;
        session.snapshot = {...run,run_id:session.runId};
        session.finished = !canvasRunIsActive(run);
        forgetSubmittedCanvasRun(session.name,session.runId);
        observeCanvasApproval(session,run);
        rememberActiveRun(session.name,session.runId,run);
      }
    } catch (error) {
      if (!isCurrent()) return;
      session.pollNote = '暂时无法读取运行状态：' + error.message + '（继续查询）';
    }
    if (!isCurrent()) return;
    session.poll = null;
    paintCanvasRun(session);
    if (!session.finished && currentCanvasRun(session)) session.timer = setTimeout(() => { void pollCanvasRun(session); },_POLL_MS);
  }

  async function decideCanvasApproval(session, approval, approved) {
    if (!currentCanvasRun(session)) return;
    const {gate,evidence,locked} = canvasApprovalState(session);
    if (locked || !gate || gate.request_id !== approval.request_id || gate.step_id !== approval.step_id ||
        (approved && !evidence.readable)) return;
    const {runId} = session, stepId = gate.step_id, requestId = gate.request_id;
    const key = canvasApprovalKey(runId,requestId);
    const sequence = ++canvasApprovalSequence;
    const request = {runId,requestId,note:{stepId,text:'正在提交当前节点的决定…'}};
    canvasApprovalRequests.set(key,request);
    paintCanvasRun(session);
    let note;
    try {
      // 决定绑定运行与请求，而非画布导航；离开画布后仍等待此 POST 回执。
      await requestApproval(runId,stepId,requestId,approved);
      note = {stepId,requestId,sequence,text:approved ? '批准已接收，等待后续运行状态。' : '拒绝已接收，等待运行结束。'};
      if (canvasApprovalRequests.get(key) === request) canvasApprovalReceipts.set(runId,note);
    } catch (error) {
      note = {stepId,requestId,sequence,text:'决定未确认：' + error.message};
    } finally {
      if (canvasApprovalRequests.get(key) === request) canvasApprovalRequests.delete(key);
      const viewing = canvasRun;
      if (currentCanvasRun(viewing) && viewing.runId === runId) {
        const currentGate = window.WorkflowGraph.pendingApproval(viewing.snapshot);
        if ((!currentGate || currentGate.request_id === requestId) && sequence >= (viewing.approvalNote?.sequence || 0)) {
          viewing.approvalNote = note;
          paintCanvasRun(viewing);
          void pollCanvasRun(viewing);
        }
      }
    }
  }

  async function stopCanvasRun(session) {
    if (!currentCanvasRun(session) || session.finished || !canvasRunIsActive(session.snapshot)
        || session.snapshot.stop_requested || session.stopPending || session.stopReceived) return;
    session.stopPending = true;
    session.stopNote = '正在发送停止请求…';
    paintCanvasRun(session);
    try {
      const data = await requestStop(session.runId,session.controller?.signal);
      if (!currentCanvasRun(session)) return;
      session.stopReceived = true;
      session.stopNote = data.message || (data.status === 'already_finished' ? '运行已结束。' : '停止请求已接收。');
    } catch (error) {
      if (!currentCanvasRun(session)) return;
      session.stopNote = '停止请求未确认：' + error.message;
    } finally {
      if (currentCanvasRun(session)) {
        session.stopPending = false;
        paintCanvasRun(session);
        void pollCanvasRun(session);
      }
    }
  }

  async function runInCanvas(confirmed) {
    const graph = _editor?.graph;
    if (!graph || graph.host.hidden || _editor.panel.hidden || el('wf-definition-run-now').disabled) return;
    const details = el('wf-canvas-run-bar'), status = el('wf-definition-status');
    const preparation = {};
    const dirty = _hasUnsavedEditorChanges();
    let name = savedCanvasName();
    _editor.canvasPreparation = preparation;
    updateCanvasRunButtons();
    try {
      if (dirty || !name) {
        name = await editDefinition('save',false,true);
        if (!name || _editor.canvasPreparation !== preparation || graph !== _editor.graph || _editor.panel.hidden ||
            graph.host.hidden || _hasUnsavedEditorChanges()) return;
      }
      configureCanvasRun();
      if (!confirmed && _editor.canvasParams.some(param => param.required === true)) {
        details.open = true;
        details.querySelector('.wf-param-input')?.focus?.();
        return;
      }
      let params;
      try { params = collectCanvasParameters(); }
      catch (error) {
        details.open = true;
        status.textContent = '请修正参数：' + error.message;
        return;
      }
      const body = {params,async:true,interactive_human:el('wf-canvas-interactive-human').checked,run_id:_newRunId(name)};
      const submitted = submittedCanvasRunIds.get(name);
      if (submitted) {
        void pollCanvasRun(beginCanvasRecovery(name,submitted));
        return;
      }
      const session = beginCanvasRun(name);
      session.submitting = true;
      submittedCanvasRunIds.set(name,body.run_id);
      status.textContent = '';
      paintCanvasRun(session);
      let response, data;
      try {
        response = await fetch(API.run(name), {method:'POST',headers:{'Content-Type':'application/json'},
          signal:session.controller?.signal,body:JSON.stringify(body)});
        data = await response.json();
      } catch (error) {
        if (!currentCanvasRun(session)) return;
        session.submitting = false;
        session.recovering = true;
        session.runId = body.run_id;
        session.launchError = '启动回执未收到：' + error.message;
        session.pollNote = session.launchError;
        paintCanvasRun(session);
        void pollCanvasRun(session);
        return;
      }
      if (!currentCanvasRun(session)) return;
      const envelope = runErrorEnvelope(data);
      session.submitting = false;
      forgetSubmittedCanvasRun(name,body.run_id);
      if (response.ok === false || envelope || data?.status !== 'accepted' || !data.run_id || (data.name && data.name !== name)) {
        session.finished = true;
        session.message = '启动未确认：' + (response.ok === false ? requestErrorText(data,response.status) : envelope?.text || '运行回执无法判读');
      } else {
        session.runId = data.run_id;
        session.snapshot = {run_id:data.run_id,status:'pending',steps:[]};
        rememberActiveRun(name,data.run_id,session.snapshot,true);
      }
      paintCanvasRun(session);
      if (session.runId) void pollCanvasRun(session);
    } finally {
      if (_editor.canvasPreparation === preparation) {
        _editor.canvasPreparation = null;
        updateCanvasRunButtons();
      }
    }
  }

  // ============ 启动绑定 ============
  window.addEventListener?.('activity-changed', event => {
    if (event.detail.name !== 'workflows') setView(null);
  });
  document.addEventListener('DOMContentLoaded', () => {
    mountAuthorToolbar();
    // 搜索框:实时过滤
    const search = el('wf-search');
    if (search) {
      search.addEventListener('input', () => {
        _searchTerm = search.value || '';
        if (_view === 'templates') _renderList();
      });
    }
    // 视图切换由 chat.js 的 setActivity 统一分发（它会调 WorkflowClient.refresh()）。
    // 这里原本还包了一层 window.setActivity 的 monkey patch，导致每次点「工作流」
    // 都会并发发两个 /api/workflows，已删除。
    // 命令式入口:window.runWorkflow(name)
    window.runWorkflow = function (name) {
      setView('templates');
      _activeName = name;
      refresh().then(() => _run(name));
    };
    // 委托:点 .wf-execute-btn 也跑
    document.addEventListener('click', (ev) => {
      if (ev.target.closest('[data-wf-task-clear]')) { clearTask(); return; }
      const dismissPrefill = ev.target.closest('[data-wf-prefill-dismiss]');
      if (dismissPrefill) {
        if (_prefillContext) _prefillContext.dismissed = true;
        dismissPrefill.closest('.wf-prefill-banner')?.remove();
        return;
      }
      const stop = ev.target.closest('[data-wf-stop]');
      if (stop) { stopRun(stop); return; }
      const latest = ev.target.closest('[data-wf-refresh]');
      if (latest) { openRun(latest.dataset.wfRefresh); return; }
      const view = ev.target.closest('[data-wf-view]');
      if (view) return switchView(view.dataset.wfView);
      const history = ev.target.closest('[data-wf-history]');
      if (history) return viewRun(history.dataset.wfHistory);
      const legacy = ev.target.closest('[data-wf-legacy]');
      if (legacy) { viewLegacy(legacy.dataset.wfLegacy); return; }
      const page = ev.target.closest('[data-wf-page]');
      if (page) { _historyOffset = Number(page.dataset.wfPage); loadHistory(); return; }
      const definition = ev.target.closest('[data-wf-definition]');
      if (definition) { openDefinition(definition.dataset.wfDefinition, definition.dataset.copy === '1'); return; }
      const canvas = ev.target.closest('[data-wf-open-canvas]');
      if (canvas) return openInCanvas(canvas.dataset.wfOpenCanvas, canvas.dataset.copy === '1');
      const btn = ev.target.closest('.wf-execute-btn');
      if (!btn) return;
      _run(btn.dataset.name);
    });
  });

    document.addEventListener('change', ev => {
      if (ev.target.id === 'wf-history-name') _historyName = ev.target.value;
      else if (ev.target.id === 'wf-history-status') _historyStatus = ev.target.value;
      else return;
      _historyOffset = 0; loadHistory();
    });

  // ============ 对外 API ============
  window.WorkflowClient = {
    prepareTask,
    hasHumanGate,
    isPersonalPlaybook,
    openWithParams,
    clearTask,
    mountApproval,
    decideRun,
    humanDecisionText,
    refresh,
    switchView,
    viewRun,
    openRun,
    viewLegacy,
    newDraft,
    openNewInCanvas,
    openInCanvas,
    openGeneratedDraft,
    renderFlowchartStripHtml,
    openDefinition,
    editDefinition,
    showCanvas,
    applyCanvas,
    run: _run,
    // **必须导出**：收尾文案的判据要 `node:vm` 真执行它，
    // 而不是像 `workflow_status.test.mjs` 原来那样复刻一份同构函数
    // （复刻品不会随真实代码变红）。
    runSummaryText,
    // 错误信封的显示判定。必须导出：内联在 run() 里的话，
    // 判据只能对源码做正则匹配，而这段的错误恰恰「看起来对」。
    runErrorEnvelope,
    // 同理：步骤行文案 2026-10-03 也从 setTimeout 里抽了出来。
    // 抽之前 `tests/app` 只能用源码正则守它，而正则守不住
    // 「把 warned 从三元里删掉、但把声明留在原地」这种变异。
    stepLineBlock,
    // 2026-10-07：不确定态进度的文案与计时。
    // 必须导出 —— 判据要真执行它，而不是对源码做正则匹配：
    // 「文案里混进一个百分号」这种变异，正则守不住。
    indeterminateText,
    fmtElapsed: _fmtElapsed,
    stopControlsHtml,
    stopRun,
    updateStopControls,
    parameterControlHtml,
    collectParameters,
    valueRecordText,
    researchContextText,
  };
})();
