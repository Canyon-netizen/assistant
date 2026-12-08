/* app/frontend/js/chat.js — Cursor Composer 风格聊天
   特性:
   - 全屏对话(无侧栏,可切换)
   - diff 并排显示(原代码 vs 新代码)
   - 工具调用卡片(Edit/Bash 折叠)
   - Markdown 渲染 + 代码高亮
   - 流式响应 + 停止
   - 视图切换: chat / history / skills / files / monitor
*/

const Chat = (() => {
  let currentSessionId = null;
  let isStreaming = false;
  let abortController = null;
  let currentAiMsg = null;
  let currentView = 'chat';
  const SEND_MODE_KEY = 'ra_send_during_stream_v1';
  let _sendDuringStreamMode = (() => {
    try { return localStorage.getItem(SEND_MODE_KEY) === 'steer' ? 'steer' : 'queue'; }
    catch (_) { return 'queue'; }
  })();
  let _pendingSendQueue = [];
  let _streamRunSeq = 0;
  let _manualStopFlag = false;
  const _steeredRunTokens = new Set();
  const defaultEmptyState = document.getElementById?.('empty-state')?.outerHTML || '';
  let sessionScopeReady = true, sessionLoad = 0;

  // ★ 单篇作用域（2026-10-03）。用户在论文详情点「问这一篇」之后，
  //   接下来这几轮检索都限定在这一篇里。
  //
  //   为什么必须有：真库实测（2026-10-03）用户读论文时最自然的四个提问
  //     这篇的核心贡献是什么 / 它的实验是怎么做的 / 作者用了什么方法 /
  //     这篇的方法能复现吗
  //   **全库 0 条**（98.4% 的正文是英文，这些中文串检索不到任何东西）；
  //   而「它的baseline是什么」返回 4 条 —— 全是**别的**论文。
  //   没有作用域，用户读一篇论文再问它，得到的永远是别人的内容。
  //
  //   存 {id, title} 而不是只存 id：输入框上要显示"正在问哪一篇"，
  //   只存 id 的话用户看到的是一串 arXiv 编号，没法确认自己问对了没有。
  let paperScope = null;

  // ⚠⚠ 2026-10-04 `section`：把检索再收窄到「这一篇的这一节」。
  //   只在**确实有 section** 时才有意义，也只在**有 paper_id** 时才发
  //   （后端也会再挡一次）—— 带着 section 却没 paper_id 等于按小节名
  //   过滤全库，而那个小节名有一万个同名兄弟。
  function setPaperScope(id, title, section) {
    const pid = String(id || '').trim();
    if (!pid) return clearPaperScope();
    const sec = pid ? String(section || '').trim() : '';
    paperScope = { id: pid, title: String(title || pid), section: sec };
    renderPaperScopeBar();
  }

  function clearPaperScope() {
    paperScope = null;
    renderPaperScopeBar();
  }

  // ⚠⚠ 2026-10-04：只**取消小节**，保留单篇作用域。
  //   为什么不能和 clearPaperScope 合成一个按钮：
  //   界面上只有一个「✕ 取消」时，它到底取消的是哪一层只能靠猜 ——
  //   猜错的后果不是多点一次，而是用户以为回到整篇、实际还在某一节里，
  //   于是继续拿到「看着像整篇答案」的节内片段。
  //   收窄必须**一路能退回去**，否则小节作用域就是一条单行道。
  function clearPaperSection() {
    if (!paperScope) return renderPaperScopeBar();
    paperScope = { id: paperScope.id, title: paperScope.title, section: '' };
    renderPaperScopeBar();
  }

  function renderPaperScopeBar() {
    const bar = el('paper-scope-bar');
    if (!bar) return;
    if (!paperScope) { bar.classList.add('hidden'); return; }
    bar.classList.remove('hidden');
    // 「取消小节」只在**真的有小节**时出现。没有小节时显示一个灰掉的
    // 按钮，比「点它发现什么也没发生」好 —— 后者是本项目反复治的哑失败。
    const secBtn = el('paper-scope-section-clear');
    if (secBtn) secBtn.classList.toggle('hidden',
      !String((paperScope && paperScope.section) || '').trim());
    const text = el('paper-scope-text');
    // ⚠ 标题走 textContent 而不是 innerHTML：论文标题来自 arXiv/bioRxiv，
    //   是外部内容，拼进 innerHTML 就是一个存储型 XSS 入口。
    //   而且**不能**写 bar.textContent —— 那会把「✕ 取消」按钮一起抹掉
    //   （那正是"作用域设上了却清不掉"的成因：作用域还在，入口没了）。
    if (text) {
      // ⚠ 小节名**逐字**来自库里（也可能来自会话恢复的旧值），
      //   走 textContent 与标题同一道处理：拼进 innerHTML 就是 XSS 入口。
      //   ⚠ 有小节时**必须说出来**：用户点的是全文面板里的某一节，
      //   他有权知道这一问被限定到了那里 —— 不知道就等于被悄悄改了问题。
      const sec = String((paperScope && paperScope.section) || '').trim();
      // 窄窗口会省略标题，小节先出现才看得清本轮限定；悬停可读完整范围值。
      text.textContent = sec
        ? ('正在问：' + sec + ' 这一节 · ' + paperScope.title)
        : ('正在问：' + paperScope.title);
      text.title = text.textContent;
    }
  }

  function el(id) { return document.getElementById(id); }
  function qs(sel) { return document.querySelector(sel); }
  function qsa(sel) { return document.querySelectorAll(sel); }

  /**
   * 降级提示里那份小节清单 → 逐个可点的 chip（2026-10-06）。
   *
   * ## 为什么要改
   *
   * 原先是**纯文字**：`escapeHtml(secs.join(' · '))` 后面跟一句
   * 「直接问其中一节的名字就能定位到段落」。
   * 那句建议**不可执行** —— 用户得先退出对话、去翻目录、
   * 把小节名抄下来、再回来。对一条中文框式问句尤其荒唐：
   * 他不知道该打哪一句，而「不知道」正是这个产品一直在治的病。
   *
   * 背景（`docs/experiments/llm-exp-method.md` 实验 F）：
   *   答案「在论文里」的比率 **69%**，产品最多拿出 **24%**；
   *   而实测「替用户猜哪一节」**行不通**（定位节 9% < 摘要 24%），
   *   所以只能**把选择权原样交回去**，而不是替他选。
   *
   * ## 三条刻意的取舍
   *
   * 1. **小节名逐字来自库里** ⇒ 走 `textContent` 建元素，**不**拼
   *    innerHTML（与 `renderPaperScopeBar` 同一道处理）。
   * 2. **点击只设作用域、不自动发问** —— 自动发问等于系统替用户编了
   *    一句他没写的话。设完作用域，作用域条上带「✕ 取消小节」，
   *    **收窄一路能退回去**，不会变成单行道。
   * 3. 作用域条要显示**标题**，所以从 `scoped_paper_title` 取
   *    （后端 `_paper_title_of`）；拿不到就退回 `scoped_paper` 那个 id，
   *    但**必须显示点什么** —— 空标题会让作用域条形同虚设。
   * 4. 设完作用域**把焦点送进输入框**。用户点 chip 之后的**下一件事
   *    就是打字**，不该再让他自己找一次输入框。
   *    ⚠ 刻意**不**把聚焦写进 `setPaperScope`：那个函数是纯状态 setter，
   *      另外两个调用方（`chat.js:3139` 按小节浏览、`papers.js:4716`
   *      在论文库里点开一篇）的用户接下来**不一定**要打字 ——
   *      焦点该去哪是**各调用点自己的决定**，不该由被调方替它定。
   *      这与「收窄一路能退回去」是同一形状：每一步都留在用户手上。
   *
   * ## ⚠⚠ 这里的尾巴**不能**用 `box.innerHTML +=`
   *
   * `+=` 是**读出整段 innerHTML 再重新赋值**，会把上面 `appendChild`
   * 刚挂上去的 chip **全部冲掉**。症状极隐蔽：尾巴照样显示、
   * 代码读起来完全正常，而 chip 一个都不剩 ——
   * **只有真去点一下才会发现**。本函数第一版就踩了这个。
   *
   * 抽成模块级函数是为了能被 `tests/chat_sec_chips.test.mjs`
   * **切出来真跑**（见本仓「判据要执行、不能只读源码」那条规矩）。
   *
   * @param {HTMLElement} box   容器（已挂好 label 节点）
   * @param {string[]} secs     本篇有正文的小节名
   * @param {string} more       「（还有 N 个没列出）」这类尾巴，可空
   * @param {object} payload    SSE 载荷（取 scoped_paper[_title]）
   * @param {Function} [setScope] 设作用域的回调（默认用模块内的 setPaperScope）
   * @returns {number} 实际挂上的 chip 数
   */
  function appendSectionChips(box, secs, more, payload, setScope) {
    const set = setScope || setPaperScope;
    const pid = String((payload && payload.scoped_paper) || '');
    const ptitle = String((payload && payload.scoped_paper_title) || '') || pid;
    const list = Array.isArray(secs) ? secs.filter(Boolean) : [];
    for (const s of list) {
      const name = String(s);
      const chip = document.createElement('button');
      chip.type = 'button';
      chip.className = 'sec-chip';
      chip.textContent = name;              // ← 不是 innerHTML
      chip.title = `把提问范围收窄到「${name}」这一节`;
      chip.addEventListener('click', () => {
        set(pid, ptitle, name);
        // 焦点送进输入框（见上方取舍 4）。两处都判一下：
        // 有些夹具只给 createElement，给一个真的 getElementById 才能验它。
        const input = document.getElementById
          && document.getElementById('input');
        if (input && typeof input.focus === 'function') input.focus();
      });
      box.appendChild(chip);
    }
    const tail = document.createElement('span');
    tail.className = 'web-search-skip-hint';
    tail.textContent =
      ` ${more || ''}—— 点其中一节就把提问范围收窄到那一节`
      + `（作用域条上可「✕ 取消小节」退回）`;
    box.appendChild(tail);
    return list.length;
  }

  // ============ Markdown 渲染 ============
  // 注意: <thinking>...</thinking> 块会自动折叠(Cursor 风格)

  // ============ 代码块复制按钮 ============
  // 事件委托:点 .code-copy → 复制相邻 <pre><code> 文本 → 切到 "✓ 已复制" 1 秒后还原
  // toast: 屏幕中央底部浮 "已复制" 一秒
  let _codeCopyToast = null;
  function _ensureToast() {
    if (_codeCopyToast && document.body.contains(_codeCopyToast)) return _codeCopyToast;
    const t = document.createElement('div');
    t.className = 'code-copy-toast';
    t.textContent = '已复制';
    document.body.appendChild(t);
    _codeCopyToast = t;
    return t;
  }

  function _showToast(text) {
    const t = _ensureToast();
    t.textContent = text || '已复制';
    // 触发回流再加 class,确保 transition 生效
    requestAnimationFrame(() => t.classList.add('show'));
    clearTimeout(t._hideTimer);
    t._hideTimer = setTimeout(() => t.classList.remove('show'), 1000);
  }

  function _readCodeFromButton(btn) {
    const block = btn.closest('.code-block');
    if (!block) return '';
    const code = block.querySelector('pre code');
    return code ? code.textContent : '';
  }

  function _copyText(text) {
    // 优先用 Clipboard API,不可用时回退到 textarea + execCommand
    if (navigator.clipboard && window.isSecureContext) {
      return navigator.clipboard.writeText(text);
    }
    return new Promise((resolve, reject) => {
      try {
        const ta = document.createElement('textarea');
        ta.value = text;
        ta.style.position = 'fixed';
        ta.style.opacity = '0';
        ta.style.left = '-9999px';
        document.body.appendChild(ta);
        ta.focus();
        ta.select();
        const ok = document.execCommand('copy');
        document.body.removeChild(ta);
        ok ? resolve() : reject(new Error('execCommand failed'));
      } catch (e) {
        reject(e);
      }
    });
  }

  function _onCodeCopyClick(e) {
    const btn = e.target.closest('.code-copy');
    if (!btn) return;
    e.preventDefault();
    const text = _readCodeFromButton(btn);
    if (!text) return;
    const original = btn.dataset.originalLabel || btn.textContent;
    btn.dataset.originalLabel = original;
    _copyText(text).then(() => {
      btn.textContent = '✓ 已复制';
      btn.classList.add('copied');
      _showToast('已复制');
      setTimeout(() => {
        btn.textContent = original;
        btn.classList.remove('copied');
      }, 1000);
    }).catch((err) => {
      console.warn('[code-copy] failed:', err);
      _showToast('复制失败');
    });
  }

  // 全局事件委托:挂到 document 一次,所有 .code-copy 都生效
  document.addEventListener('click', _onCodeCopyClick);

  /**
   * 工作流产出路径的抓手：点一下复制绝对路径。
   *
   * 为什么是「复制」而不是「打开」：
   *   - 产物是 markdown / 文本，用户的下一步通常是丢进自己的编辑器，
   *     拿路径就够了；
   *   - file:// 跳转在 pywebview 里的外开行为**没验过**，不能拿一个没法验证的
   *     动作去替换另一个没法用的动作（这正是原实现的问题：只有一段死文本）。
   *   - 复制失败必须说「复制失败」，不能假装成功。
   */
  function _onWorkflowOutputPathClick(e) {
    const btn = e.target.closest && e.target.closest('.wf-step-out-path');
    if (!btn) return;
    e.preventDefault();
    const path = String(btn.dataset.outPath || '').trim();
    if (!path) {
      toast('这条产物没有落盘路径', 'warn');
      return;
    }
    _copyText(path).then(() => {
      toast('已复制产物路径：' + path, 'success');
    }).catch((err) => {
      console.warn('[wf-out-path] 复制失败:', err);
      // 复制失败就把路径原样摆出来，让用户还能手动选中 —— 不能只弹一句「失败」
      toast('复制失败，请手动选中路径复制：' + path, 'warn');
    });
  }

  document.addEventListener('click', _onWorkflowOutputPathClick);

  // ============ Citation 弹窗 ============
  // 事件委托到 document:点 .citation → 在附近弹出小卡片(标题/来源/摘要)
  // 关闭:Esc / 点 popover 外部 / 关闭按钮
  //
  // ⚠ 2026-10-01 改：这里曾经是**硬编码的假数据** ——
  //   `arXiv:24xx.xxxxx · chunk ${n}` + 一句「后端 RAG 接入后,此处会显示
  //   该 chunk 的真实文本片段」。而这行注释本身也在说谎：后端 RAG 早就在
  //   G-016 接通了，正文下方的来源卡（papers.js renderSources）拿的就是
  //   真 sources。点开一条真实引用却弹出虚构的 arXiv 号，
  //   是这个工具最不能犯的错 —— 用户会拿那个号去找原文。
  // 现在真数据存在宿主元素上（papers.js renderSources 里 msgEl._sources），
  // 由 _citationSource() 读。
  let _citPopover = null;
  function _ensureCitPopover() {
    if (_citPopover && document.body.contains(_citPopover)) return _citPopover;
    const el2 = document.createElement('div');
    el2.className = 'citation-popover hidden';
    el2.setAttribute('role', 'tooltip');
    el2.innerHTML = `
      <div class="cp-header">
        <span class="cp-num">[#0]</span>
        <span class="cp-title">引用</span>
        <button class="cp-close" type="button" aria-label="关闭">✕</button>
      </div>
      <div class="cp-body">
        <div class="cp-source">📄 <span class="cp-source-text">—</span></div>
        <div class="cp-abstract">—</div>
        <div class="cp-meta"></div>
        <button class="cp-open" type="button" hidden>打开论文全文 →</button>
      </div>
    `;
    document.body.appendChild(el2);
    el2.querySelector('.cp-close').addEventListener('click', (ev) => {
      ev.stopPropagation();
      _hideCitPopover();
    });
    // 「打开论文全文」：走 window.Papers.openPaper —— papers.js 已经实现了
    // 论文详情 + 全文分页的全部逻辑，这里只负责转交 paper_id。
    // 之所以不在 chat.js 里重复实现一遍：详情视图、全文分块、section 切换
    // 都在 papers.js 里，抄一份必然漂移。
    el2.querySelector('.cp-open').addEventListener('click', (ev) => {
      ev.stopPropagation();
      const pid = String(ev.currentTarget.dataset.paperId || '').trim();
      if (!pid) return;
      const papers = window.Papers;
      if (!papers || typeof papers.openPaper !== 'function') {
        // 论文库面板没就绪就说没就绪，别让按钮点了没反应
        _hideCitPopover();
        // 同模块直接调用；C8 等其他模块通过导出的 Chat.toast 使用同一提示层。
        toast('论文库面板尚未就绪，打不开全文', 'warn');
        return;
      }
      _hideCitPopover();
      // ⚠ 2026-10-03 修：把视图切到论文库。
      //   `papers.js::openCite` 里**已经**有一模一样的一行，而且它的注释
      //   原文就写着「详情开了但用户还停在聊天页，看起来就是『点了没反应』」
      //   —— 那个失效模式当时只在 `openCite` 那条入口补上，
      //   而**这个弹窗按钮才是用户最常点的出处入口**，一直没补。
      //   症状：弹窗关闭、聊天页毫无变化，用户以为全文取不到
      //   （其实已经取到并落在正确的小节了）。
      if (typeof window.setActivity === 'function') window.setActivity('papers');
      // 带上小节（见上面 paperSection 的注释）：这是「这条引用出自哪一节」
      // 唯一一次能把它送到正确位置的机会。
      papers.openPaper(pid, String(ev.currentTarget.dataset.paperSection || '').trim());
    });
    _citPopover = el2;
    return el2;
  }

  /**
   * 从角标自己往上找它所属的那条消息，再读那条消息的 sources。
   *
   * 为什么不读 currentAiMsg（旧的注释指的路）：
   *   ① currentAiMsg 只在**流式那一轮**有效，点历史消息里的角标时它是 null；
   *   ② 同一屏可能有好几条消息，global 分不清这个 [1] 是哪一条的 [1]。
   * 从锚点往上走天然没有这两个问题。
   */
  function _citationSource(anchor, n) {
    let host = null;
    try {
      host = anchor && anchor.closest ? anchor.closest('.message-container') : null;
    } catch (_) { host = null; }
    const list = (host && host._sources) || [];
    const want = String(n);
    for (let i = 0; i < list.length; i++) {
      const s = list[i];
      if (!s) continue;
      // n 缺失时与 papers.js 的卡片保持同一套兜底（用下标+1），
      // 否则「卡片显示 [2]、弹窗按 s.n 找不到」会自己跟自己打架
      const v = (s.n == null) ? (i + 1) : s.n;
      if (String(v) === want) return s;
    }
    return null;
  }

  // 来源命中方式的取值 → 中文。
  // 为什么要一张表而不是三元表达式：match 是**开放集合**，每加一个取值
  // 都要记得改渲染分支，漏改的后果是英文枚举值直接漏到界面上。
  //
  // ⚠⚠ 2026-10-03 补两个此前漏掉的取值（实测真库 2305.16291v1）：
  //   `overview`            来自 `PaperRetriever.paper_overview()`
  //   `references_section`  来自 `retrieve()` 里的参考文献小节腿
  // 原来表里只有 exact / relaxed / diffuse，而兜底是「原样渲染」，
  // ⇒ 这两个在中文界面上直接露出英文（实测 `match='overview'`）。
  // 而 :343 的注释本来就写着「会落进 else 分支被原样渲染成英文枚举值」——
  // **它描述了这个问题，然后把这个当成了可接受的兜底**。
  const SOURCE_MATCH_LABEL = {
    exact: '精确命中',
    relaxed: '宽放命中（只命中部分词）',
    parameter: '参数原文候选（需核对适用条件）',
    semantic: '语义召回（不要求原文包含问题里的词）',
    diffuse: '无区分度（该词在库里过于常见）',
    // ⚠ 这两条**不是**「关键词打中的方式」，是「这条结果从哪来的」：
    //
    // ⚠⚠ `overview` 第一版写的是「按你问的『整篇』给的」—— 那是在
    //   **替系统编一个用户没做过的动作**。真库实测（scoped 精读，
    //   `retrieve_sources_detailed` 打**同一个** `match=overview`）：
    //       「误差来源」    → scoped_fallback  检索 0 命中，退回开篇
    //       「结论是什么」  → scoped_fallback  同上
    //       「这篇讲了什么」→ scoped_overview  开篇就是答案
    //   ⇒ 前两种用户**没问整篇**。而那两种与第三种在弹窗里是同一个
    //     `match` 值、同一句标签，于是同屏出现两句互相打架的话：
    //         横幅：「在这一篇里没找到与问题对应的段落」
    //         弹窗：「按你问的「整篇」给的」
    //   横幅是对的（它读得到 `scoped_fallback`），弹窗在替系统开脱，
    //   还把原因推给用户。
    //   ⇒ 这里只说**它是什么**（原序的开篇、不按问题定位），
    //     「为什么给」由**能分辨那两种情况**的横幅去说。
    //     写法对齐下面 `references_section` 那条：同样只讲排序方式，
    //     不讲用户做了什么。
    structure: '论文结构原文候选（概述选段）',
    overview: '论文开篇（标题/摘要/引言，按文档顺序，不按问题定位）',
    references_section: '参考文献小节（按文档顺序，不按相关度）',
    // ⚠⚠⚠ 2026-10-06 加：只有摘要、**没有任何正文块**的论文。
    //
    // 后端 `PaperRetriever._fts_meta()` 的 `meta_only` 通道交出的结果
    // （真库实测 2145 篇：papers 2931 / 有正文块 786）。
    // 它的 `match` 是 `abstract_only`，而这张表里没有 ⇒ 落到
    // `|| '其他命中方式'` ⇒ 界面上写「其他命中方式」。
    //
    // ⚠⚠ 那句话**比不写更坏**：用户会以为这条引用与其它引用一样有正文支撑，
    //   而真相是**这条论文只到摘要为止**，正文一个字都没有。
    //   而「问对了却只给摘要」本该是个**值得说的降级**，不该被抹平。
    //
    // ⚠ 措辞仍按本表的老规矩：只讲**它是什么**，不讲用户做了什么。
    //   不写「因为库里没有正文所以只能给你摘要」—— 那是**理由**，
    //   理由要由能查清原因的地方说（论文库面板报 `index_legs`）；
    //   这里只说这条引用的实际边界。
    abstract_only: '仅标题/摘要（这篇论文尚未索引正文）',
  };
  // ⚠ 兜底**故意写成字面量**而不是另一个模块级常量：
  //   `source_match_label.test.mjs` 的装置把 `_showCitPopover` 切出来 eval，
  //   参数表里逐个列出它引用的同级标识符。新增一个标识符就要在那边也加一处，
  //   漏了会 ReferenceError —— **症状是「装置失配」，却长得像「产品坏了」**。
  //   所以能少加就少加（该文件第 105~118 行的注释记着同一个坑）。

  function _showCitPopover(anchor, n) {
    const p = _ensureCitPopover();
    // ⚠⚠ 先分清「没有来源上下文」与「来源里没有这个编号」。
    //   这两件事的**责任方完全不同**，混成一句话就是在替别人背锅：
    //     · 有 .message-container ⇒ 这是助手回答，[n] 确实是回答里的引用编号
    //     · 没有               ⇒ 这个角标是**别处**渲出来的（论文全文、
    //                           技能块等），[n] 是那段文字自带的写法，
    //                           **模型根本没参与**。
    //   之前两种都说「要么模型自己编了引用」——论文正文里的
    //   `As shown in [3]` 是参考文献标准写法，界面却在指控模型。
    let inAnswer = false;
    try {
      inAnswer = !!(anchor && anchor.closest &&
        anchor.closest('.message-container'));
    } catch (_) { inAnswer = false; }
    const src = _citationSource(anchor, n);
    p.querySelector('.cp-num').textContent = `[${n}]`;
    if (!src) {
      // 拿不到就说拿不到。**不许**再编一个 arXiv 号出来 ——
      // 那会让用户拿一个不存在的编号去找原文。
      p.querySelector('.cp-title').textContent = inAnswer
        ? `来源 #${n}` : `文中的 [${n}]`;
      p.querySelector('.cp-source-text').textContent = '—';
      p.querySelector('.cp-abstract').textContent = inAnswer
        ? (`这条回答里的 [${n}] 找不到对应来源：下方参考来源里没有编号 ${n} 的条目。`
           + `要么模型自己编了引用，要么那条来源没能渲染出来。`)
        : (`这里的 [${n}] 是这段文字自带的写法（常见于论文的参考文献标注），`
           + `不是本应用的引用编号，所以没有对应的出处可显示。`);
      p.querySelector('.cp-meta').textContent = inAnswer
        ? '来源对不上' : '非引用编号';
      const deadBtn = p.querySelector('.cp-open');
      if (deadBtn) deadBtn.hidden = true;   // 拿不到来源就别给一个点不动的按钮
    } else {
      p.querySelector('.cp-title').textContent = String(src.title || '(无标题)');
      const bits = [];
      if (src.section) bits.push(String(src.section));
      if (src.paper_id) {
        // paper_id 以前只是一串纯文本，用户看得见却点不动 ——
        // 「出处」在科研工具里的意义是**能回到原文核对**。
        // 2026-10-01 实测：GET /api/papers/{id} 和 /fulltext 两个端点
        // 都早就存在（papers.js 的 openPaper 就在用），而窗口.Papers
        // 也导出了 openPaper，缺的只是这一下接线。
        bits.push(String(src.paper_id));
      }
      if (src.source) {
        // ⚠⚠ 2026-10-03 修：原来这一行是
        //     `bits.push('检索：' + String(src.source));`
        //   两个问题：
        //   ① **6 个英文枚举直接露到中文界面上**。而**紧接的下一段**
        //      给 `match` 建了 `SOURCE_MATCH_LABEL` 中文表 —— 同一个函数
        //      里一半翻译一半不译，这几条是当年补 `match` 时漏掉的。
        //   ② `chunks` **不是一条检索腿**：`indexer/search.py:2202`
        //      `paper_overview()` 硬编码 `"source": "chunks"`，而那个函数
        //      是 `SELECT ... FROM chunks WHERE paper_id = ? ORDER BY seq`
        //      —— **全程没有 query 参数**。写「检索：chunks」等于宣称
        //      发生过一次叫 chunks 的检索。
        //      （正是 `indexer/search.py:2001-2006` 那个病
        //        「宣称一次没有发生的检索」在 `source` 上的残留形态。）
        //
        //   `srcs` 是**列表用 `+` 连接**（`search.py:2038` `"+".join(srcs)`），
        //   所以要按 `+` 拆开逐条翻译。
        //   ⚠ 翻译表**刻意写成函数内的字面量**而不是新的模块级常量：
        //     `source_match_label.test.mjs` 的装置把本函数切出来 eval，
        //     同级标识符要在那里逐个登记，漏一个就 ReferenceError ——
        //     **症状是「装置失配」却长得像「产品坏了」**（同 `chat.js:303`）。
        var SRC_LEG = {
          parameter: '参数名称/符号原文',
          vector: '向量（语义）',
          fts: '全文关键词',
          meta: '标题/摘要（该论文已索引正文）',
          // ⚠⚠⚠ 2026-10-07 补。`meta_abstract` 与 `meta` **不是一回事**，
          //   差的是给用户的**承诺**：
          //     meta          这篇论文**有**正文块，只是靠摘要腿命中的
          //                   ⇒ 用户点进去还能读到全文
          //     meta_abstract 这篇论文**一条正文块都没有**（`indexer/search.py`
          //                   的 `meta_only` 分支），载荷只有摘要
          //                   ⇒ 「能引全文」这件事对它不成立
          //
          //   ⚠ 原表里**没有**这一项 ⇒ 落在兜底里，被渲染成
          //     「检索腿：未知的检索腿 meta_abstract」。
          //   实测（2026-10-07，`retrieve_sources_detailed` 真库端到端）：
          //     一轮 8 条来源里 **5 条**是 `meta_abstract`，排第一的那条也是；
          //     真库里仅摘要的论文占绝大多数。
          //   ⇒ 这是**主力来源类型**在界面上露内部枚举值，不是边角。
          meta_abstract: '仅标题/摘要（这篇论文库里没有正文全文，只能引摘要）',
          ref: '参考文献小节',
          // 一条腿都没召回 —— 这是**故障兜底**，如实说，不编一个像样的名字
          no_leg: '检索腿都没召回（出了故障，不是这条结果没有出处）',
          // ⚠ 不是检索腿：paper_overview 是按小节直接取的
          chunks: '开篇（按小节取的，不是检索结果）',
        };
        var raw = String(src.source);
        var legs = raw.split('+');
        var isOverviewLeg = (legs.length === 1 && legs[0] === 'chunks');
        var parts = legs.map(function (lg) {
          // ⚠⚠ 兜底**不吐原始枚举值**（2026-10-07 对齐 `match` 那条）。
          //   原来这里是 `SRC_LEG[lg] || ('未知的检索腿 ' + lg)` ——
          //   而同一个函数里给 `match` 建的兜底是 SOURCE_MATCH_LABEL 的
          //   `|| '其他命中方式'`，**不吐字段名**。
          //   ⇒ 一个函数里两种规矩，而吐字段名那种正是本项目
          //     「在中文界面上露出未翻译的内部枚举值」这一族缺陷。
          //   ⚠ 代价是丢一点可调试性：界面上看不出是哪个新取值。
          //     取值清单改由 `citation_leg_label.test.mjs`
          //     **跨文件**对着 `indexer/search.py` 核 ——
          //     可调试性交给判据，不靠界面兜底。
          if (lg === 'chunks' && src.score_basis === 'validation_scope') return '验证范围正文选段';
          if (lg === 'chunks' && src.score_basis === 'method_allocation') return '方法正文选段';
          if (lg === 'chunks' && src.score_basis === 'overview_allocation') return '论文结构选段';
          return SRC_LEG[lg] || '未登记的检索腿（后端新增了取值，界面还没跟上）';
        });
        bits.push((isOverviewLeg ? '来源：' : '检索腿：') + parts.join('、'));
      }
      if (src.match) {
        // ⚠ match 有**三个**取值，不是两个。
        //   2026-10-02 之前只认 relaxed/exact，于是 diffuse（逐字精确命中但
        //   该词在全库泛用到没有指向性，实测搜 "a" 精确路命中 826/864 块）
        //   会落进 else 分支被原样渲染成 "diffuse"，在中文界面上露出一个
        //   未翻译的英文枚举值 —— 后端改对了、界面上看不出来。
        //   exact 同理：以前直接显示英文 "exact"。
        bits.push(src.match === 'structure' && src.score_basis === 'validation_scope'
          ? '验证范围原文候选' : SOURCE_MATCH_LABEL[String(src.match)] || '其他命中方式');
        if (src.match === 'diffuse' && src.exact_hits) {
          // ⚠ 2026-10-03 改文案。`exact_hits` 是**查询级**的数字：
          //   `indexer/search.py` 里 `exact_hits, exact_limit =
          //    self._exact_match_facts(query)` 只算一次，然后
          //   `r["exact_hits"] = exact_hits` 原样复制给每一条来源。
          //
          //   而这一行是挂在**单条来源**下面的。一条来源就是一个块，
          //   原来写「精确命中 38641 块」（实测搜 "a" 的真值）读起来
          //   像是"这一篇命中了 38641 块" —— 那不是谎报，是**作用域
          //   没说清**：数字是真的，说的是谁不是。
          //
          //   不删掉这个数字：它是用户判断"该换个词检索"的唯一量化依据
          //   （SOURCE_MATCH_LABEL 那句「过于常见」是定性，这是定量）。
          //   只把它写回它真正的范围。
          bits.push('本次查询全库精确命中 ' + String(src.exact_hits) + ' 块');
        }
      }
      p.querySelector('.cp-source-text').textContent = bits.join(' · ') || '—';
      p.querySelector('.cp-abstract').textContent =
        String(src.snippet || '').trim() || '（这条来源没有可显示的原文片段）';
      let pdfPreview = p.querySelector('.cp-pdf-table');
      if (pdfPreview) pdfPreview.remove();
      const pdfText = pdfTablePreview(src);
      if (pdfText) {
        pdfPreview=document.createElement('pre');pdfPreview.className='cp-pdf-table';
        pdfPreview.textContent=pdfText;pdfPreview.style.whiteSpace='pre-wrap';
        pdfPreview.style.maxHeight='260px';pdfPreview.style.overflowY='auto';p.appendChild(pdfPreview);
      }
      const meta = [];
      if (src.title_en && src.title_en !== src.title) meta.push('英文原题：' + String(src.title_en));
      // ⚠ 2026-10-03：原来这里写的是 `'相似度 ' + src.score`。
      //   那是**错的标签** —— `score` 来自 `chat.py` 透传的
      //   `PaperRetriever` 结果，最终值是 `rrf_fuse(...)` 的**名次融合分**，
      //   不是相似度（`indexer/search.py`），**有没有向量腿都一样**：
      //   向量腿内部确实算了余弦（`_cosine_scores`），但那个值在
      //   `rrf_fuse` 里被名次分覆盖掉了。
      //
      //   真库实测（`/api/papers/stats` 报 `embedded: 0`，一个向量都没有）：
      //     retrieve('注意力机制', top_k=4) → 0.016393 / 0.016129 /
      //                                        0.015873 / 0.015625，source 全 "fts"
      //   那是 1/(k+rank) 形态的名次。**排第一的那个 0.016393 会被读成
      //   「只有 1.6% 相似」—— 而它其实是第一名。**
      //
      //   ⇒ 数字不假，**假的是这个标签所声称的测量**。
      const _sm = scoreMeta(src);
      if (_sm) meta.push(_sm);
      // ⚠ 2026-10-02 补：本次检索剔掉多少参考文献块。
      //   参考文献整段都是「作者+标题+年份+会议」，天然富含检索词却答不了
      //   问题，实测占 top5 召回的 18%。这个数字是用户唯一能看见
      //   「有些命中被主动去掉了」的窗口 —— 不显示就等于这次过滤静默发生，
      //   用户会以为「库里就这些」。
      //   显示在这个弹窗里而不是来源卡片列表：它描述的是**整次检索**，
      //   点开任意一条引用时看到它就知道这一组一共少了多少。
      if (src.dropped_refs) {
        meta.push('本次检索已剔除 ' + String(src.dropped_refs) + ' 条参考文献');
      }
      // ⚠ 2026-10-20 补：剔掉多少**纯引文条目**（按正文内容判的）。
      //   与上面那行是**不同的两档**（小节名判的 vs 内容判的）⇒
      //   分开显示，用户才知道这次少掉的到底是什么。
      //   不显示就等于这次过滤静默发生，用户会以为「库里就这些」。
      if (src.dropped_cites) {
        meta.push('本次检索已剔除 ' + String(src.dropped_cites) + ' 条纯引文条目');
      }
      // ⚠⚠ 2026-10-21 补：剔掉多少「**没有可引正文**」的碎片
      //   （整块就是一行小节标题/标签的那种）。
      //   ⚖ 与上面两档**互不重叠**，三档分开显示，用户才知道少掉的是什么。
      //   ⚖⚠ **不含公式区标记**：那批块剥掉抽取器留下的控制字符后
      //     98.5% 是正常散文（真库实测）⇒ 剥掉即可，不该剔。
      if (src.dropped_fragments) {
        meta.push('本次检索已剔除 ' + String(src.dropped_fragments) + ' 条只有标题的碎片');
      }
      p.querySelector('.cp-meta').textContent = meta.join(' · ');

      // 「打开论文全文」：能点才点，没 paper_id 就别显示一个死按钮。
      const openBtn = p.querySelector('.cp-open');
      if (openBtn) {
        const pid = String(src.paper_id || '').trim();
        openBtn.hidden = !pid;
        openBtn.dataset.paperId = pid;
        // ★ 把引用所在的小节一起带过去（2026-10-03）。
        //   这个字段本来就在上面的 `bits` 里显示着（用户能看到
        //   「（3.2 Our Contributions）」），却**只用于显示**：
        //   点「打开论文全文」只传了 paper_id，于是用户被扔到论文开头，
        //   而引用本身在中位第 13 个小节。
        //
        //   真库实测（10 个真实查询 × top4，35 条可定位引用）：
        //     落在第 1 个小节   0%       前 3 个    6%
        //     前 5 个  29%     前 10 个  46%      前 20 个  71%
        //     中位序号 13，最大 43
        //   35 条里**没有一条**在开头。"能定位到它"这件事检索器知道、
        //   弹窗也显示了，只有跳转这一步把它扔了。
        openBtn.dataset.paperSection = String(src.section || '').trim();
      }
    }
    p.classList.remove('hidden');
    const body = p.querySelector('.cp-body');
    if (body) body.scrollTop = 0;
    // 固定定位使用视窗坐标；长原文在正文区滚动，标题和关闭键保持可见。
    const edge = 8;
    p.style.maxHeight = Math.max(0, window.innerHeight - edge * 2) + 'px';
    const rect = anchor.getBoundingClientRect();
    const pRect = p.getBoundingClientRect();
    const margin = 6;
    let top = rect.bottom + margin;
    if (top + pRect.height > window.innerHeight - edge) {
      top = rect.top - pRect.height - margin;
    }
    top = Math.max(edge, Math.min(top, window.innerHeight - pRect.height - edge));
    const left = Math.max(edge, Math.min(rect.left, window.innerWidth - pRect.width - edge));
    p.style.top = top + 'px';
    p.style.left = left + 'px';
  }

  function _hideCitPopover() {
    if (_citPopover) _citPopover.classList.add('hidden');
  }

  function _onCitationClick(e) {
    const a = e.target.closest && e.target.closest('a.citation');
    if (a) {
      e.preventDefault();
      e.stopPropagation();
      const href = a.getAttribute('href') || '';
      const m = href.match(/#ref-(\d+)/);
      const n = m ? m[1] : '?';
      _showCitPopover(a, n);
      return;
    }
    // 点击空白:关闭弹窗(但 popover 内部点击由 .cp-close 自处理)
    if (_citPopover && !_citPopover.classList.contains('hidden')) {
      if (e.target.closest('.citation-popover')) return; // popover 内部不关
      _hideCitPopover();
    }
  }

  document.addEventListener('click', _onCitationClick);
  // Esc 关闭 citation popover(独立于 inline <script> 的 Esc 处理)
  document.addEventListener('keydown', (e) => {
    if (e.key !== 'Escape') return;
    if (_citPopover && !_citPopover.classList.contains('hidden')) {
      _hideCitPopover();
      e.preventDefault();
    }
  });

  // 正文内部滚动保留弹窗；页面滚动或窗口变化时关闭，避免悬空。
  function _onCitationScroll(e) {
    if (e.target && e.target.closest && e.target.closest('.citation-popover')) return;
    _hideCitPopover();
  }
  window.addEventListener('scroll', _onCitationScroll, true);
  window.addEventListener('resize', _hideCitPopover);

  // 流式响应时 hljs 没自动扫描新插入的 <pre><code>:显式 highlight 一次
  function _highlightCodeBlocks(root) {
    if (typeof window.hljs === 'undefined') return;
    const scope = root || document;
    scope.querySelectorAll('pre code.hljs, pre code[class*="language-"]').forEach((el) => {
      try {
        // 只高亮未高亮过的(<span class="hljs-..."> 表示已处理)
        if (!el.dataset.hljshed && el.childElementCount === 0 && el.textContent.length > 0) {
          window.hljs.highlightElement(el);
          el.dataset.hljshed = '1';
        } else if (!el.dataset.hljshed) {
          el.dataset.hljshed = '1';
        }
      } catch (_) { /* ignore */ }
    });
  }

  // 暴露给其他模块(例如设置面板 / 历史回放)复用
  window.Chat_highlightCodeBlocks = _highlightCodeBlocks;
  // ── Markdown 块级语法（表格 / 列表 / 分隔线 / 链接）────────────────────
  //
  // 为什么手写而不用 marked/markdown-it：这些函数要在 escapeHtml **之后**运行
  // （原始文本已转义，不能再让 markdown 字符被转义掉），而主流库都是
  // "输入原文 → 自行转义"，直接接进来会双重转义，反而更糟。
  //
  // 代码块用**占位符**先摘出去，是整套逻辑能成立的前提：
  //   1. 代码块里出现 |---| 这种表头分隔行时，不会被误判成表格
  //   2. 代码块里出现 --- 不会被误判成分隔线
  //   3. 顺带修掉一个既有 bug —— 代码块内容里只要有空行，原来的
  //      h.split(/\n\n+/) 段落分割就会把 .code-block 这个 div 从中间劈开。

  /** 按 | 切分表格行，正确处理转义的 \| （手写而非用 lookbehind，兼容性更稳）。 */
  function _splitRow(line) {
    const s = line.trim().replace(/^\|/, '').replace(/\|$/, '');
    const cells = [];
    let cur = '';
    for (let i = 0; i < s.length; i++) {
      if (s[i] === '\\' && s[i + 1] === '|') { cur += '|'; i++; continue; }
      if (s[i] === '|') { cells.push(cur.trim()); cur = ''; continue; }
      cur += s[i];
    }
    cells.push(cur.trim());
    return cells;
  }

  const _SEP_CELL_RE = /^\s*:?-{1,}:?\s*$/;
  /** 是不是 GFM 表头分隔行：每个 cell 都得是纯 - / : 组合，且整行至少含一个 - */
  function _isSepRow(line) {
    if (!line.includes('|') || !line.includes('-')) return false;
    const cells = _splitRow(line);
    return cells.length > 0 && cells.every(c => _SEP_CELL_RE.test(c));
  }
  /** 是不是表格行：含 | 且不是分隔行（分隔行单独处理） */
  function _isTableRow(line) {
    return line.includes('|') && line.trim().length > 0 && !_isSepRow(line);
  }
  function _alignOf(cell) {
    const l = cell.startsWith(':'), r = cell.endsWith(':');
    if (l && r) return 'center';
    if (r) return 'right';
    if (l) return 'left';
    return '';
  }
  function _alignStyle(cell) {
    const a = _alignOf(cell);
    return a ? ` style="text-align:${a}"` : '';
  }

  function _renderTables(h) {
    const lines = h.split('\n');
    const out = [];
    for (let i = 0; i < lines.length; i++) {
      const sep = lines[i + 1];
      if (_isTableRow(lines[i]) && sep !== undefined && _isSepRow(sep)) {
        const head = _splitRow(lines[i]);
        const aligns = _splitRow(sep);
        // 收集数据行：连续的行都算，列数不齐也不崩（按表头列数补空）
        const body = [];
        let j = i + 2;
        while (j < lines.length && _isTableRow(lines[j])) { body.push(_splitRow(lines[j])); j++; }
        const ths = head.map((c, k) => `<th${_alignStyle(aligns[k] || '')}>${c}</th>`).join('');
        const trs = body.map(row => {
          const tds = head.map((_, k) => `<td${_alignStyle(aligns[k] || '')}>${row[k] ?? ''}</td>`).join('');
          return `<tr>${tds}</tr>`;
        }).join('');
        out.push(
          `<div class="md-table-wrap"><table class="md-table">` +
          `<thead><tr>${ths}</tr></thead><tbody>${trs}</tbody></table></div>`
        );
        i = j - 1;
      } else {
        out.push(lines[i]);
      }
    }
    return out.join('\n');
  }

  /**
   * 列表：支持有序（1. / 2)）、无序、缩进嵌套。
   * 缩进层用栈处理，嵌套列表嵌在父 <li> **内部**（而不是当兄弟），
   * 否则渲染出来是平铺而不是缩进。
   */
  function _renderLists(h) {
    const lines = h.split('\n');
    const out = [];
    const stack = [];          // [{indent, type}] 按缩进深度
    let prevIndent = -1;
    // 列表标记之间不插换行，否则会产出 <li>a\n</li> 这种带碎白的标签。
    // 非列表行自己带 '\n'，所以最后 join('')。
    const closeLevel = () => {
      const lv = stack.pop();
      out.push('</li></' + lv.type + '>');   // 合上本层最后一个 <li> 和列表本身
    };
    const closeAll = () => { while (stack.length) closeLevel(); };

    for (const line of lines) {
      const m = /^([ \t]*)([-*+]|\d+[.)])[ \t]+(.*)$/.exec(line);
      if (!m) {
        // 列表中的空行：直接丢掉。留着会让后面的段落分割器把列表从中间劈开，
        // 也会被 markdown 习惯性地当成松散列表 —— 模型输出里两者都很常见。
        if (!line.trim() && stack.length) continue;
        if (stack.length) {
          closeAll();
          prevIndent = -1;
          // 列表结束后必须补一个空行，否则紧跟的正文会和 </ul> 粘成同一段，
          // 段落包装那步只认「行首是 <」就跳过，正文就永远拿不到 <p>。
          if (line.trim()) out.push('\n\n');
        }
        out.push(line + '\n');
        continue;
      }
      const indent = m[1].replace(/\t/g, '    ').length;
      const type = /\d/.test(m[2]) ? 'ol' : 'ul';

      if (indent > prevIndent) {
        // 下钻一层：嵌进上一个还开着的 <li> 内部（不能在这里闭合它，
        // 父 <li> 要等回到同级、出现兄弟项时才闭合）
        out.push('<' + type + ' class="md-' + type + '">');
        stack.push({ indent, type });
      } else {
        while (stack.length && stack[stack.length - 1].indent > indent) closeLevel();
        if (stack.length && stack[stack.length - 1].indent === indent) {
          if (stack[stack.length - 1].type === type) {
            out.push('</li>');                       // 同级兄弟
          } else {
            closeLevel();                           // 同缩进但类型变了，重开
            out.push('<' + type + ' class="md-' + type + '">');
            stack.push({ indent, type });
          }
        } else {
          out.push('<' + type + ' class="md-' + type + '">');
          stack.push({ indent, type });
        }
      }
      let itemBody = m[3];
      const taskMatch = /^\[([ xX])\][ \t]+(.*)$/.exec(itemBody);
      if (taskMatch) {
        const checked = taskMatch[1].toLowerCase() === 'x';
        itemBody = `<span class="md-task-box${checked ? ' is-checked' : ''}" aria-hidden="true">${checked ? '☑' : '☐'}</span>${taskMatch[2]}`;
        out.push('<li class="md-task-item">' + itemBody);
      } else {
        out.push('<li>' + itemBody);
      }
      prevIndent = indent;
    }
    closeAll();
    return out.join('').replace(/\n+$/, '');
  }

  /** 只放行 http/https/mailto —— javascript: 之类必须挡掉，这是真实的 XSS 面。 */
  function _safeUrl(u) {
    const s = String(u || '').trim();
    return /^(https?:\/\/|mailto:)/i.test(s) ? s : '';
  }

  /**
   * 渲染一段 markdown。
   *
   * ⚠⚠ `opts.citations`：**引用角标必须显式开启**，默认关。
   *
   *   之前 `[n]` → 角标是无条件替换，而 `md()` 被**通用**地挂在
   *   `window.md` 上，论文全文面板和技能结果块都用它渲染。于是
   *   论文正文里 `As shown in [3]` 这种**参考文献写法**被渲成可点的
   *   引用角标，点开弹窗写「要么模型自己编了引用」——
   *   **模型根本没参与**，是界面在替论文文本背书说谎。
   *   技能块更糟：它会拿**同屏上一条聊天气泡**的 sources，
   *   于是弹出毫不相干的一篇论文 —— 指错比查不到更坏。
   *
   *   只有**助手回答**的正文里 `[n]` 才是引用编号，所以由那两个
   *   调用点（:1040 流式、:2963 历史）显式传 `{citations: true}`。
   */
  function md(text, opts) {
    const o = opts || {};
    if (!text) return '';
    text = String(text).replace(/\r\n?/g, '\n');

    // ── 数学：先摘成占位符，最后用 KaTeX 渲染 ────────────────────────
    // ⚠⚠ 必须在 `escapeHtml` **之前**摘。原因有两条，缺一条就会坏：
    //   ① LaTeX 里的 `\le` `\ne` `\langle` 含 `<`，escapeHtml 会变成
    //      `&lt;`，KaTeX 收到的是已经转义过的字符串；
    //   ② 下标 `h_i`、`x^2` 里的 `_` 与后面几条正则同处一个字符串。
    //   摘出来之后占位符里既没有反斜杠也没有 `$`/`_`，任何一条都碰不到它。
    // ⚠ 公式区**不得**从代码块里取：`` `$ref$` `` 在 shell/JS 代码里是字面量。
    //   判据用 fenced 区间的下标，而不是「先跑一遍代码块替换」——
    //   那条替换发生在 escapeHtml 之后，那时再判断就晚了。
    const _math = [];
    let _scan = text;
    let _mi = 0;
    const _fence = [];               // fenced 代码块在 _scan 上的区间
    const _fre = /```[\s\S]*?(?:```|$)/g;
    let _fm;
    while ((_fm = _fre.exec(_scan)) !== null) _fence.push([_fm.index, _fm.index + _fm[0].length]);
    const _inFence = (p) => _fence.some(([a, b]) => p >= a && p < b);
    const _mathRe = /\$\$([\s\S]+?)\$\$|(?<!\$)\$(?!\$)([^$\n]+?)(?<!\$)\$(?!\$)/g;
    text = text.replace(_mathRe, (m, disp, inl, off) => {
      if (_inFence(off)) return m;   // 代码块里的 `$` 不当公式
      _math.push({ tex: (disp !== undefined ? disp : inl), display: disp !== undefined });
      _mi = off;
      return '\u0000MATH' + (_math.length - 1) + '\u0000';
    });

    let h = escapeHtml(text);
    // thinking 块(折叠) - 在 escape 之后做
    // ⚠ 原正则只认 `<thinking>…</thinking>`，而 MiniMax / Qwen 这类模型行内吐的是
    //   `<think>…</think>`（少个 ing）→ 永远不命中，思考内容以字面量糊在正文里。
    // ⚠ 两条规则**分开写**而不是 `(thinking|think)` 一条：后者在两种标签混排时
    //   会交叉配对（`<think>A<thinking>` 被当成一对，正文就丢了 A）。
    // ⚠ 这条路径是**兜底**：主流情况思考由后端拆成独立字段走 renderThinking()，
    //   这里只处理"服务端没拆、思考混在正文里"的端点。
    const _mkThink = (content) => {
      if (!content || !content.trim()) return '';   // 开闭标签挨着 = 空思考
      const firstLine = content.trim().split('\n')[0].slice(0, 100);
      // 末尾补空行：模型常把 <think>…</think> 和正文写在同一行，不隔开的话
      // 段落包装那步会因为「这段以 < 开头」而整段跳过，正文拿不到 <p>。
      return `<details class="thinking-block"><summary><span class="thinking-label">思考过程</span><span class="thinking-preview">${firstLine}…</span></summary><pre class="thinking-content">${content}</pre></details>\n\n`;
    };
    h = h.replace(/&lt;thinking&gt;([\s\S]*?)&lt;\/thinking&gt;/g, (m, c) => _mkThink(c))
         .replace(/&lt;think&gt;([\s\S]*?)&lt;\/think&gt;/g, (m, c) => _mkThink(c));
    // 代码块(包一层 .code-block,加语言标签 + 复制按钮)
    // 先摘成占位符再处理块级语法,最后还原 —— 理由见上方 _renderTables 的注释。
    const _code = [];
    h = h.replace(/```([a-zA-Z0-9_+#.-]*)[ \t]*\n([\s\S]*?)(?:```|$)/g, (m, lang, code) => {
      const safeLang = escapeHtml(lang) || 'text';
      _code.push(`<div class="code-block">
        <div class="code-block-header">
          <span class="code-lang">${safeLang}</span>
          <button class="code-copy" type="button"
                  aria-label="复制代码">📋 复制</button>
        </div>
        <pre><code class="hljs language-${safeLang}">${code}</code></pre>
      </div>`);
      return `\u0000CODE${_code.length - 1}\u0000`;
    });
    // 表格 —— 必须在列表/段落之前，且此时代码块已被摘走
    h = _renderTables(h);
    // 分隔线 --- / *** （放在表格之后，免得吃掉表头分隔行）
    h = h.replace(/^[ \t]*(?:-{3,}|\*{3,}|_{3,})[ \t]*$/gm, '<hr class="md-hr">');
    // 列表（有序 + 无序 + 缩进嵌套）
    h = _renderLists(h);
    // 行内代码 —— ⚠ 2026-10-03 修：**也**要摘成占位符。
    //
    // 原来这里直接 `h.replace(/`([^`]+)`/g, '<code>$1</code>')`，
    // 内容**留在 h 里**，于是紧随其后的 citations 正则扫得到它：
    //
    //     取 `refs[0]` 的标题
    //   → 取 <code>refs<a class="citation" href="#ref-0">[0]</a></code> 的标题
    //
    // 实测一段行内代码产出 **3 个假角标**，其中两个指向根本不存在的
    // `#ref-0`；点开弹窗会显示「要么模型自己编了引用」——
    // **界面自己造出了假引用，反过来当众指控模型伪造。**
    //
    // ⚠ 下面 `:717` 那段注释声称「代码里的数组下标被当成引用角标」已修，
    //   但它只覆盖了**围栏**代码块（那半确实有占位符保护）。
    //   行内代码是同一个病的另一半，两年都没被发现是因为它长得像正文。
    // ⇒ 与围栏代码同样处理：摘成占位符，最后一步再还原。
    const _icode = [];
    h = h.replace(/`([^`\n]+)`/g, (_m, code) => {
      _icode.push(code);
      return `\u0000ICODE${_icode.length - 1}\u0000`;
    });
    // 链接 [文字](url) —— 必须排在 citations 前面，否则 [1](url) 会被
    // 角标正则先吃掉、变成一条指向 #ref-1 的假角标 + 一串裸 (url)
    h = h.replace(/\[([^\]\n]+)\]\(([^)\s]+)\)/g, (m, label, url) => {
      const safe = _safeUrl(url);
      if (!safe) return m;                       // 非 http(s)/mailto → 原样保留，不生成可点链接
      return `<a class="md-link" href="${safe}" target="_blank" rel="noopener">${label}</a>`;
    });
    // citations [n] —— **只有显式开启才转角标**，见函数头的说明。
    if (o.citations) {
      h = h.replace(/\[(\d+)\]/g, '<a class="citation" href="#ref-$1">[$1]</a>');
    }
    // 粗体 斜体
    //
    // ⚠⚠ 2026-10-06：转义过的字面星号（`\*`）**不能**参与定界符配对。
    //   下面两条替换是「成对」匹配 `\*([^*]+)\*` —— 而 `\*` 里的星号对它来说
    //   就是一个普通星号，于是**照样配对**。
    //   论文抽取件里星号遍地：脚注标记 `Saugat Adhikari1*` / `*Equal contribution` /
    //   `3D-FRONT*`，连公式里都有 `alignment * 2.0`。实测一篇 11 个星号，
    //   两两配对后剩最后一个把**从它到全文末尾**全吞进 `<em>` ⇒
    //   用户在论文库里看到的是**整篇斜体**（连 `Abstract` 小节标题都是斜的）。
    //   后端 `core/papertext.py::_escape_literal_stars` 负责把字面星号标成 `\*`，
    //   这里负责**认这个标记**：先摘成占位符走完全流程，最后还原成字面星号。
    //   （摘占位符而不是就地改写：占位符不含 `*`，才不会被下面两条正则扫到。）
    const _esc = [];
    h = h.replace(/\\([*_`~\\])/g, (_m, c) => {
      _esc.push(c);
      return '\u0000ESC' + (_esc.length - 1) + '\u0000';
    });
    // 按块级标签和换行切分后再匹配行内强调，防止未闭合的 `**` / `*` 跨行或跨 <li>/<h4> 倒置加粗
    const _segRe = /(<\/?(?:ul|ol|li|p|div|table|thead|tbody|tr|th|td|h[1-6]|blockquote|hr|details|summary|pre)\b[^>]*>|\n)/gi;
    h = h.split(_segRe).map((seg, idx) => {
      if (idx % 2 === 1 || !seg) return seg;
      let s = seg;
      s = s.replace(/\*\*\*([^*\n]+?)\*\*\*/g, '<strong><em>$1</em></strong>');
      s = s.replace(/\*\*([^*\n]+?)\*\*/g, '<strong>$1</strong>');
      s = s.replace(/\*([^*\n]+?)\*/g, '<em>$1</em>');
      s = s.replace(/~~([^~\n]+?)~~/g, '<del>$1</del>');
      return s;
    }).join('');
    h = h.replace(/\u0000ESC(\d+)\u0000/g, (_m, i) => escapeHtml(_esc[Number(i)]));
    // 标题 h1–h6（要求闭合 # 前有空白，避免把 C# 等词尾 # 误吞）
    h = h.replace(/^(#{1,6})[ \t]+(.+?)(?:[ \t]+#+)?[ \t]*$/gm, (_m, hashes, title) => `<h${hashes.length}>${title}</h${hashes.length}>`);
    // 引用（合并连续 blockquote 行）
    h = h.replace(/^&gt; (.+)$/gm, '<blockquote>$1</blockquote>')
         .replace(/<\/blockquote>\n<blockquote>/g, '<br>');
    // 段落
    h = h.split(/\n\n+/).map(p =>
      (/^<(?:h[1-6]|ul|ol|div|table|blockquote|hr|details|pre)\b/i.test(p) || /^\u0000CODE\d+\u0000$/.test(p.trim()))
        ? p
        : `<p>${p.replace(/\n/g, '<br>')}</p>`
    ).join('\n');
    // ⚠ 还原代码块**必须放在最后一步**（2026-10-01 修）。
    // 它原来排在 citations 之前，于是代码里的数组下标被当成引用角标：
    //   refs[0]["title"]  →  refs<a class="citation" href="#ref-0">[0]</a>["title"]
    // 三处假角标，而且 `#ref-1` 还跟真引用撞号。
    // 摘成占位符本来就是为了让代码内容不在 h 里 —— 只要**别提前**还原，
    // 后面所有正则都碰不到它。放最后一步是最省事也最不容易再犯的写法。
    // 两组占位符都必须在这里、也就是**所有正则都跑完之后**才还原 ——
    // 摘取发生在更早，那时 `h` 里只有占位符、正则一个都碰不到内容。
    //
    // ⚠ 2026-10-03 更正一行注释：我原先写「先还原行内再还原围栏，
    //   反过来的话围栏里的反引号会被当成行内代码再摘一次」——
    //   **这句是错的**。行内代码的摘取早在任何还原之前就做完了，
    //   那一刻 `h` 里只有 `\u0000CODEn\u0000`，根本没有反引号。
    //   所以两者之间的先后**并不承重**（实测把两条对调，全部用例照样全绿）。
    //   这里保持显式顺序只是为了读起来有先有后，别把它当约束。
    h = h.replace(/\u0000ICODE(\d+)\u0000/g, (_, i) => '<code>' + _icode[Number(i)] + '</code>');
    h = h.replace(/\u0000CODE(\d+)\u0000/g, (_, i) => _code[Number(i)]);

    // ── 数学：还原成 KaTeX ──────────────────────────────────────────
    // ⚠ **KaTeX 不可用时必须回落到字面量**，不能静默丢内容：
    //   脚本来自 CDN（index.html:17），离线 / 被墙 / CSP 拦截都会让
    //   `window.katex` 为 undefined。那种情况把 `$…$` 原样还回去，
    //   用户至少读得到公式源码；直接吞掉 = 内容凭空消失，更难排查。
    // ⚠ `\begin{equation}` 这层包装要剥：KaTeX 在数学模式里不认它
    //   （pandoc 从 .tex 转出的 markdown 会带上这层）。
    // ⚠ `throwOnError:false` ⇒ 公式自身写错时 KaTeX 只把出错片段染红，
    //   而不是抛异常把整篇渲染搞崩。
    if (_math.length) {
      h = h.replace(/\u0000MATH(\d+)\u0000/g, (_, i) => {
        const m = _math[Number(i)];
        const tex = String(m.tex).replace(
          /\\(?:begin|end)\{(?:equation\*?|align\*?|gather\*?|multline\*?|displaymath)\}/g, '');
        if (typeof window !== 'undefined' && window.katex &&
            typeof window.katex.renderToString === 'function') {
          try {
            return window.katex.renderToString(tex, {
              displayMode: m.display, throwOnError: false, output: 'html'
            });
          } catch (e) { /* 落到字面量分支 */ }
        }
        const fence = m.display ? '$$' : '$';
        return '<code class="md-math-raw">' + escapeHtml(fence + tex + fence) + '</code>';
      });
    }
    return h;
  }

  // ============ 上下文用量(A-038 · Claude Code 弹出面板) ============
  // 数据源:GET /api/chat/context?session_id=<当前会话>
  //   token_count ← agents.context_budget.count_tokens 对会话全部消息求和(CJK 感知)
  //   max_tokens  ← config.llm.context_window(默认 32768)
  //   message_count / max_tokens_source / max_tokens_note ← 后端可能还没上线,缺失按缺省处理
  // composer(#token-counter,可点开浮层)与状态栏(#status-tokens)共用同一份数据、
  // 同一套渲染逻辑 —— 不要各算各的。
  const CTX_IDS = ['token-counter', 'status-tokens'];
  const CTX_TIGHT_RATIO = 0.8;   // 已用 ≥80% 视为「快满了」
  let _ctxTimer = null;
  // 浮层内容直接读这份缓存(而不是每次重新拉接口),打开即显示;收到新数据再刷新
  let _ctxLast = {
    used: 0, max: 0, msgCount: null, source: '', note: '', state: 'unknown',
    compaction: null, lastUsage: null, rawUsed: 0, activeMsgCount: null,
  };

  // 窗口大小「从哪来」是人话标签。诚实性要求:32768 可能只是配置里的默认值,
  // 不等于模型真实上限,所以必须把来源写出来,而不是假装它是准的。
  const CTX_SRC_LABEL = {
    config: '按设置值',
    provider: '从模型接口探测',
    default: '默认值(未设置)',
  };
  const CTX_SRC_FALLBACK_NOTE =
    '窗口大小取自本地设置(config.llm.context_window),未必等于模型真实上限,可在设置里改。';

  function _ctxSrcLabel(src) {
    const k = String(src || '').toLowerCase();
    return CTX_SRC_LABEL[k] || CTX_SRC_LABEL.config;   // 字段缺失 → 按设置值
  }

  // 1234 → 1.2k;12345 → 12k;12345678 → 12.3M(两处保持一致)
  // 上下文专用格式化：窗口大小按 **1024 进位、向下取整**，
  // 所以 32768 显示成 `32k` 而不是 `33k` —— 这是模型上下文窗口的通行写法
  // （32k 窗口就是 32768 tokens），也和 Claude Code 的显示一致。
  // 已用量是"用了多少"，四舍五入更贴近直觉，所以那一侧仍走 Math.round。
  function fmtCtxTokens(n) {
    n = Number(n);
    if (!isFinite(n) || n < 0) return '—';
    if (n < 1000) return String(Math.round(n));
    if (n < 10240) return (n / 1000).toFixed(1).replace(/\.0$/, '') + 'k';
    if (n < 1048576) return Math.floor(n / 1024) + 'k';
    return (n / 1048576).toFixed(1).replace(/\.0$/, '') + 'M';
  }

  // 把缓存写进浮层的各个槽位。DOM 在 index.html 里写死,这里只填值。
  function _renderCtxPop() {
    const pop = el('ctx-pop');
    if (!pop) return;
    const d = _ctxLast;
    const set = (id, txt) => { const n = el(id); if (n) n.textContent = txt; };

    pop.setAttribute('data-state', d.state);
    const pct = d.max > 0 ? Math.min(100, Math.max(0, d.used / d.max * 100)) : 0;
    set('ctx-pop-pct', d.max > 0 ? Math.round(pct) + '%' : '—');
    const fill = el('ctx-pop-fill');
    if (fill) fill.style.width = pct.toFixed(2) + '%';

    // 说明文字优先用后端给的人话版本,没有就用自己兜底的诚实版本
    set('ctx-pop-note', String(d.note || '').trim() || CTX_SRC_FALLBACK_NOTE);
    const cp = d.compaction && typeof d.compaction === 'object' ? d.compaction : null;
    const isCompacted = Boolean(cp && cp.active && Number(cp.shadowed_count) > 0);
    if (d.msgCount == null) {
      set('ctx-pop-msgs', '—');
    } else if (isCompacted && d.activeMsgCount != null) {
      set('ctx-pop-msgs', `${d.activeMsgCount} 条活跃 / 共 ${d.msgCount} 条`);
    } else {
      set('ctx-pop-msgs', d.msgCount + ' 条');
    }
    const compRow = el('ctx-pop-compacted-row');
    if (compRow) compRow.hidden = !isCompacted;
    if (isCompacted) {
      set('ctx-pop-compacted', `前 ${cp.shadowed_count} 条已折叠`);
    }
    const savedRow = el('ctx-pop-saved-row');
    if (savedRow) savedRow.hidden = !(isCompacted && Number(cp.saved_tokens) > 0);
    if (isCompacted && Number(cp.saved_tokens) > 0) {
      set('ctx-pop-saved', fmtCtxTokens(cp.saved_tokens) + ' tokens');
    }

    set('ctx-pop-used', d.max > 0 ? fmtCtxTokens(d.used) : '—');
    set('ctx-pop-left', d.max > 0 ? fmtCtxTokens(Math.max(0, d.max - d.used)) : '—');
    set('ctx-pop-src', _ctxSrcLabel(d.source));

    const usageGroup = el('ctx-pop-usage-group');
    const lu = d.lastUsage && typeof d.lastUsage === 'object' ? d.lastUsage : null;
    if (usageGroup) usageGroup.hidden = !lu;
    if (lu) {
      set('ctx-pop-last-io', `${fmtCtxTokens(lu.input_tokens || 0)} / ${fmtCtxTokens(lu.output_tokens || 0)}`);
      const cacheParts = [];
      if (Number(lu.cache_read_tokens) > 0) cacheParts.push(`缓存 ${fmtCtxTokens(lu.cache_read_tokens)}`);
      if (Number(lu.reasoning_tokens) > 0) cacheParts.push(`推理 ${fmtCtxTokens(lu.reasoning_tokens)}`);
      set('ctx-pop-last-cache', cacheParts.length ? cacheParts.join(' · ') : '—');
    }

    const clearBtn = el('ctx-pop-clear-compact-btn');
    if (clearBtn) clearBtn.hidden = !isCompacted;
  }

  // 已用 used / 窗口 maxTokens → 同时驱动两处的文案、进度条、tooltip、状态色
  // meta 是可选的附加字段({ messageCount, maxTokensSource, maxTokensNote }),
  // 后端没返回就整个传空对象,不影响上面这条老路径。
  function renderContextUsage(used, maxTokens, meta) {
    const m = meta || {};
    const win = Number(maxTokens) > 0 ? Number(maxTokens) : 0;
    const use = Math.max(0, Number(used) || 0);

    let state, text, tip = '', pct = 0;

    if (!win) {
      // 拿不到窗口大小(如还没开会话)→ 整条弱化,不假装有进度
      state = 'unknown';
      text = '上下文 —';
    } else {
      const remain = Math.max(0, win - use);
      pct = Math.min(100, Math.max(0, use / win * 100));
      const remainPct = Math.max(0, Math.min(100, Math.round(remain / win * 100)));
      const usePct = Math.max(0, Math.min(100, Math.round(pct)));
      const uTxt = fmtCtxTokens(use);
      const wTxt = fmtCtxTokens(win);
      tip = `上下文窗口 = ${wTxt} tokens,已用 ${uTxt},还剩 ${fmtCtxTokens(remain)}`
          + `(剩余 ${remainPct}%);满了会自动压缩历史消息。`;

      const cp = m.compaction && typeof m.compaction === 'object' ? m.compaction : null;
      const compactedTag = (cp && cp.active && Number(cp.shadowed_count) > 0) ? ' · 已压缩' : '';
      if (use >= win || m.pressureState === 'full') {
        state = 'full';
        text = '已满 · 将压缩';
      } else if (m.pressureState === 'tight' || use / win >= CTX_TIGHT_RATIO) {
        state = 'tight';
        // 触发器只留百分比(明细在浮层里),状态色由 data-state 承担
        text = `已用 ${usePct}%${compactedTag}`;
      } else if (m.pressureState === 'warn' || use / win >= 0.7) {
        state = 'warn';
        text = `已用 ${usePct}%${compactedTag}`;
      } else {
        state = 'normal';
        text = `已用 ${usePct}%${compactedTag}`;
      }
    }

    _ctxLast = {
      used: use,
      max: win,
      msgCount: m.messageCount == null ? null : Number(m.messageCount),
      activeMsgCount: m.activeMessageCount == null ? null : Number(m.activeMessageCount),
      rawUsed: Number(m.rawTokenCount) || use,
      source: m.maxTokensSource || '',
      note: m.maxTokensNote || '',
      state,
      compaction: m.compaction || null,
      lastUsage: m.lastUsage || null,
    };

    CTX_IDS.forEach((id) => {
      const node = el(id);
      if (!node) return;   // 元素被移除时静默跳过,不影响聊天
      node.setAttribute('data-state', state);
      node.setAttribute('data-tip', tip);
      const t = node.querySelector('.cu-ctx-text');
      if (t) t.textContent = text;
      const f = node.querySelector('.cu-ctx-fill');
      if (f) f.style.width = pct.toFixed(2) + '%';
    });

    // 浮层开着的时候也同步刷新,关着时只填缓存,下次打开再画
    const pop = el('ctx-pop');
    if (pop && !pop.hasAttribute('hidden')) _renderCtxPop();
    return state;
  }

  async function refreshContextUsage() {
    const sid = currentSessionId;
    if (!sid) {
      renderContextUsage(0, 0);
      return;
    }
    try {
      const resp = await fetch(`/api/chat/context?session_id=${encodeURIComponent(sid)}`);
      const data = await resp.json();
      if (!data || data.status !== 'ok') throw new Error('context api error');
      // 下面三个字段后端可能还没上线,取不到就是 undefined,交给 renderContextUsage 容错
      renderContextUsage(data.token_count, data.max_tokens, {
        messageCount: data.message_count,
        activeMessageCount: data.active_message_count,
        rawTokenCount: data.raw_token_count,
        maxTokensSource: data.max_tokens_source,
        maxTokensNote: data.max_tokens_note,
        pressureState: data.pressure_state,
        compaction: data.compaction || null,
        lastUsage: data.last_usage || null,
      });
    } catch (e) {
      // 拉不到就退化成 unknown,不要停在上一轮的旧数字上骗人
      renderContextUsage(0, 0);
    }
  }

  // 连续发言 / 流式结束时合并请求,避免每条消息都打一次后端
  function scheduleContextUsage() {
    if (_ctxTimer) clearTimeout(_ctxTimer);
    _ctxTimer = setTimeout(() => {
      _ctxTimer = null;
      refreshContextUsage();
    }, 250);
  }

  // ── 浮层显隐 ──
  // 绑定策略:document 上只挂这一个 click / 一个 keydown,且在模块作用域执行一次
  // (chat.js 本身是 IIFE,只求值一次)→ 重复调用不会重复绑定,点一次只弹一次。
  function _openCtxPop() {
    const p = el('ctx-pop');
    if (!p) return;
    _renderCtxPop();
    p.removeAttribute('hidden');
    const trig = el('token-counter');
    if (trig) trig.setAttribute('aria-expanded', 'true');
    // 打开时顺手刷一次,拿最新的会话数据(浮层先用缓存渲染,不等它)
    refreshContextUsage();
  }

  function _hideCtxPop() {
    const p = el('ctx-pop');
    if (p) p.setAttribute('hidden', '');
    const trig = el('token-counter');
    if (trig) trig.setAttribute('aria-expanded', 'false');
  }

  function _toggleCtxPop() {
    const p = el('ctx-pop');
    if (!p) return;
    if (p.hasAttribute('hidden')) _openCtxPop(); else _hideCtxPop();
  }

  function renderCompactionBanner(compaction) {
    const container = el('messages');
    if (!container) return;
    const existing = container.querySelectorAll?.('.compaction-banner');
    if (existing && existing.length) existing.forEach((n) => n.remove());
    const cp = compaction && compaction.active ? compaction.active : (compaction && compaction.shadowed_count ? compaction : null);
    if (!cp || !Number(cp.shadowed_count)) return;

    const banner = document.createElement('div');
    banner.className = 'compaction-banner';
    const saved = Number(cp.saved_tokens) || 0;
    const modeLabel = cp.mode === 'llm' ? '模型摘要' : '结构化摘要';
    const summaryText = String(cp.summary || '').trim();
    banner.innerHTML =
      `<div class="compaction-banner-head">`
      + `<span class="compaction-banner-title">已非破坏性压缩前 ${Number(cp.shadowed_count)} 条历史（${modeLabel}${saved > 0 ? ` · 节省约 ${fmtCtxTokens(saved)} tokens` : ''}）</span>`
      + `<button type="button" class="compaction-banner-restore">恢复完整上下文</button>`
      + `</div>`
      + (summaryText ? `<details class="compaction-banner-details"><summary>查看压缩摘要检查点</summary><div class="compaction-banner-summary">${escapeHtml(summaryText)}</div></details>` : '');

    const restoreBtn = banner.querySelector('.compaction-banner-restore');
    if (restoreBtn) restoreBtn.addEventListener('click', () => clearCurrentCompaction());

    const msgNodes = container.querySelectorAll('.message-container');
    const idx = Number(cp.shadowed_count);
    if (msgNodes && idx > 0 && idx < msgNodes.length) {
      container.insertBefore(banner, msgNodes[idx]);
    } else {
      container.appendChild(banner);
    }
  }

  async function compactCurrentSession(focusOverride) {
    const sid = currentSessionId;
    const statusEl = el('ctx-pop-compact-status');
    const btn = el('ctx-pop-compact-btn');
    if (!sid) {
      if (statusEl) statusEl.textContent = '请先打开或创建会话';
      return null;
    }
    const focusInput = el('ctx-pop-compact-focus');
    const focus = typeof focusOverride === 'string' ? focusOverride : (focusInput ? focusInput.value.trim() : '');
    if (btn) btn.disabled = true;
    if (statusEl) statusEl.textContent = '正在压缩上下文…';
    try {
      const resp = await fetch(`/api/chat/sessions/${encodeURIComponent(sid)}/compact`, {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({ focus }),
      });
      const data = await resp.json();
      if (!resp.ok || data.status === 'error') {
        throw new Error(data.error || data.detail || '压缩失败');
      }
      if (data.compacted) {
        if (focusInput) focusInput.value = '';
        if (statusEl) statusEl.textContent = `已折叠前 ${data.checkpoint?.shadowed_count || 0} 条，节省 ${fmtCtxTokens(data.checkpoint?.saved_tokens || 0)} tokens`;
        if (data.session?.compaction) renderCompactionBanner(data.session.compaction);
      } else {
        if (statusEl) statusEl.textContent = data.reason || '当前暂无需压缩';
      }
      await refreshContextUsage();
      return data;
    } catch (e) {
      if (statusEl) statusEl.textContent = e.message || '压缩失败';
      return null;
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  async function clearCurrentCompaction() {
    const sid = currentSessionId;
    const statusEl = el('ctx-pop-compact-status');
    const btn = el('ctx-pop-clear-compact-btn');
    if (!sid) return null;
    if (btn) btn.disabled = true;
    if (statusEl) statusEl.textContent = '正在恢复完整上下文…';
    try {
      const resp = await fetch(`/api/chat/sessions/${encodeURIComponent(sid)}/compact`, {
        method: 'DELETE',
      });
      const data = await resp.json();
      if (!resp.ok || data.status !== 'ok') {
        throw new Error(data.error || data.detail || '恢复失败');
      }
      renderCompactionBanner(null);
      if (statusEl) statusEl.textContent = '已恢复完整上下文视图';
      await refreshContextUsage();
      return data;
    } catch (e) {
      if (statusEl) statusEl.textContent = e.message || '恢复失败';
      return null;
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  function _onCtxPopClick(e) {
    const t = e.target;
    if (!t || !t.closest) return;
    const pop = el('ctx-pop');

    // 浮层是触发器的后代,所以「在浮层内」必须先判,否则面板里的点击会被
    // 当成又点了触发器 → 刚打开就关掉。
    if (pop && t.closest('#ctx-pop')) {
      if (t.closest('#ctx-pop-close')) {
        e.stopPropagation();
        _hideCtxPop();
      } else if (t.closest('#ctx-pop-compact-btn')) {
        e.stopPropagation();
        compactCurrentSession();
      } else if (t.closest('#ctx-pop-clear-compact-btn')) {
        e.stopPropagation();
        clearCurrentCompaction();
      }
      return;   // 面板内其它点击一概不关
    }
    if (t.closest('#token-counter')) {
      e.preventDefault();
      _toggleCtxPop();
      return;
    }
    if (pop && !pop.hasAttribute('hidden')) _hideCtxPop();   // 点外面关闭
  }

  document.addEventListener('click', _onCtxPopClick);
  document.addEventListener('keydown', (e) => {
    if (e.key !== 'Escape') return;
    const pop = el('ctx-pop');
    if (pop && !pop.hasAttribute('hidden')) _hideCtxPop();
  });

  // ============ 工作区运行统计 ============
  // 数据源:
  //   - 今日/本周会话数 ← /api/chat/sessions?limit=1000 (按 created_at 计)
  //   - 已索引文档 ← /api/papers/stats 的 papers（真实论文篇数）
  //   - 可调用 skill ← /api/skills/list 的 count（**注册表全量**，2026-10-04 改）
  //     ⚠ 原来是 `KNOWN_SKILLS.length`（15，人工挑选的**建议列表**）配标签
  //       「常用 skill」—— 「常用」暗示频次统计，是假的；且 15 与真实的
  //       116 差 7.7 倍，用户会以为只能调那 15 个。
  //       `KNOWN_SKILLS` 本身**保留**：它仍是建议 chip 的数据源（`:2494`）。
  // 数字格式: <1000 显示原值; >=1000 显示 1.2k / 3.5k / 12k
  // 失败/未就绪 → 显示 "—"
  function _fmtCount(n) {
    if (n == null || isNaN(n)) return '—';
    if (n < 1000) return String(n);
    if (n < 10000) return (n / 1000).toFixed(1).replace(/\.0$/, '') + 'k';
    return Math.round(n / 1000) + 'k';
  }

  function _setStat(id, val) {
    const node = el(id);
    if (node) node.textContent = val;
  }

  async function loadWorkspaceStats() {
    // 展开运行详情时先显示读取状态。
    ['stat-sessions-today', 'stat-sessions-week', 'stat-docs', 'stat-skill']
      .forEach(id => _setStat(id, '...'));

    // 1) sessions 计数(今日 / 本周)
    try {
      const resp = await fetch('/api/chat/sessions?limit=1000');
      if (!resp.ok) throw new Error(`sessions HTTP ${resp.status}`);
      const data = await resp.json();
      const sessions = Array.isArray(data.sessions) ? data.sessions : [];
      const now = new Date();
      const todayStart = new Date(now.getFullYear(), now.getMonth(), now.getDate());
      // 周一起算
      const day = todayStart.getDay() || 7; // Sun=0 → 7
      const weekStart = new Date(todayStart);
      weekStart.setDate(todayStart.getDate() - (day - 1));

      let today = 0, week = 0;
      for (const s of sessions) {
        const ts = s.created_at || s.updated_at;
        if (!ts) continue;
        const d = new Date(ts);
        if (isNaN(d.getTime())) continue;
        if (d >= todayStart) today++;
        if (d >= weekStart) week++;
      }
      _setStat('stat-sessions-today', _fmtCount(today));
      _setStat('stat-sessions-week', _fmtCount(week));
    } catch (e) {
      console.warn('[empty-stats] sessions:', e);
      _setStat('stat-sessions-today', '—');
      _setStat('stat-sessions-week', '—');
    }

    // 2) 已索引文档 = 论文库里的论文数
    //
    //    ⚠️ 原来这里读的是 /api/memory/stats 的 `long.facts + mid.notes`，
    //    也就是「记忆条数」，却挂在「已索引文档」这个标签下（index.html:485）。
    //    字段名对得上、语义完全对不上：用户导入 837 篇论文，侧栏可能显示「42」。
    //    现在改读 /api/papers/stats 的 `papers`（library.py:1069，真实篇数）。
    //
    //    这个端点在 library.py:1493 注册于贪婪路由 /api/papers/{paper_id} **之前**，
    //    所以不会被 paper_id="stats" 吃掉。
    try {
      const resp = await fetch('/api/papers/stats');
      if (!resp.ok) throw new Error(`papers/stats HTTP ${resp.status}`);
      const data = await resp.json();
      if (data.status && data.status !== 'ok') {
        throw new Error(`papers/stats status=${data.status}`);
      }
      // 「库在磁盘上但读不出来」与「库里真的没有论文」必须分开显示：
      //   degraded && db_exists ⇒ 库坏了，报 0 篇是在骗人，显示 —
      //   否则（库不存在=还没导入，或读取正常）⇒ 如实显示篇数（含 0）
      if (data.degraded && data.db_exists) {
        throw new Error('论文库存在但无法读取：' + (data.degraded_reason || '未知原因'));
      }
      // ⚠️ 必须先挡掉 null/undefined：Number(null) === 0（不是 NaN），
      //    漏了这一步，`papers: null` 会显示成「0 篇」—— 那就是在谎报，
      //    正是这个分支存在的理由。守卫测试里就有这一条。
      if (data.papers == null) throw new Error('papers/stats 未返回 papers 字段');
      const n = Number(data.papers);
      if (!isFinite(n)) throw new Error('papers/stats 的 papers 不是数字：' + String(data.papers));
      _setStat('stat-docs', _fmtCount(n));
    } catch (e) {
      console.warn('[empty-stats] papers/stats:', e);
      _setStat('stat-docs', '—');
    }

    // 3) 可调用 skill 数 = **注册表全量**，不再用 KNOWN_SKILLS.length
    //
    // ⚠⚠ 2026-10-04 修：原来这里是
    //     _setStat('stat-skill', String(KNOWN_SKILLS.length));   // 15
    //  配着 `index.html` 里的标签「**常用 skill**」。两处都不成立：
    //
    //  ① **「常用」暗示频次统计**，而 `KNOWN_SKILLS`（`:2532`）是
    //     **人工硬编码挑选**的建议列表。代码注释自己承认过
    //     「没有 telemetry 频次统计，目前只是 skill 总数」——
    //     而那个注释还写着「12 个」，而列表实际是 15 个（注释本身也过期了）。
    //
    //  ② **数字差 7.7 倍**。实测同一台机器上：
    //       `reg.list_skills()`  /  `/api/skills/list` 的 count  → **116**
    //       `build_skill_catalog_prompt()` 推荐的科研子集        → 24
    //       `KNOWN_SKILLS.length`（界面上显示的）                → 15
    //     ⇒ 用户看到「15 常用 skill」与旁边「837 已索引文档」并排
    //       （那三个是真统计出来的），会以为**只能调那 15 个**。
    //
    // ⇒ 改用注册表的真实数量，标签也从「常用」改成「**可调用**」
    //   （准确描述数据来源：注册表里有的都能用 `/名字` 调；
    //    「已注册」不承诺一定能跑通 —— `mysql_query` 没配 MySQL 照样跑不了，
    //    而那是另一回事，不该由一个数字暗示）。
    //
    // ⚠ 口径与 `papers/stats` 分支保持一致：字段缺失 / 不是数字 ⇒ 抛
    //   ⇒ 显示 `—`，**不显示 0**。「读不到」不能渲染成「没有」。
    try {
      const resp = await fetch('/api/skills/list');
      if (!resp.ok) throw new Error(`skills/list HTTP ${resp.status}`);
      const data = await resp.json();
      if (data.count == null) throw new Error('skills/list 未返回 count 字段');
      const n = Number(data.count);
      if (!isFinite(n)) throw new Error('skills/list 的 count 不是数字：' + String(data.count));
      // 交叉核对：count 与 skills 数组长度不一致说明后端在骗我们，
      // 而这种不一致正是「数字看着对、其实不知道它指什么」的来源。
      if (Array.isArray(data.skills) && data.skills.length !== n) {
        throw new Error(`skills/list 的 count=${n} 与实际条数=${data.skills.length} 不一致`);
      }
      _setStat('stat-skill', _fmtCount(n));
    } catch (e) {
      console.warn('[empty-stats] skills/list:', e);
      _setStat('stat-skill', '—');
    }
  }

  // ============ 消息渲染 ============

  function renderUserMessage(text, ts) {
    const div = document.createElement('div');
    div.className = 'message-container user';
    div.innerHTML = `
      <span class="message-avatar user">U</span>
      <span class="message-content">${escapeHtml(text)}</span>
    `;
    if (ts) {
      const meta = document.createElement('div');
      meta.className = 'message-meta';
      meta.textContent = formatTime(ts);
      div.appendChild(meta);
    }
    return div;
  }

  /**
   * 把思考内容渲染成可折叠的「🧠 思考过程」块，插在消息正文**之前**。
   *
   * 为什么要单独一个函数（而不是只靠 md() 的正则）：后端三条协议都会把思考
   * **拆成独立字段**返回（Anthropic 是独立 content block，OpenAI 是
   * reasoning_content / reasoning_details，ollama 是 message.thinking）——
   * 它压根不在正文文本里，md() 那个正则永远看不到它。
   * md() 里的正则只作为「服务端没拆、思考混在正文里」的兜底。
   */
  function thinkingBlockHtml(thinkingText) {
    const raw = String(thinkingText ?? '').trim();
    if (!raw) return '';
    return '<details class="thinking-block"><summary><span class="thinking-label">' +
      `思考过程 · ${raw.length} 字</span>` +
      '<span class="thinking-preview">' + escapeHtml(thinkingPreview(raw)) +
      '</span></summary><pre class="thinking-content">' + escapeHtml(raw) + '</pre></details>';
  }

  function thinkingPreview(raw) {
    const first = raw.split('\n', 1)[0];
    return first.slice(0, 100) + (first.length > 100 ? '…' : '');
  }

  function renderThinking(msgEl, thinkingText) {
    const html = thinkingBlockHtml(thinkingText);
    if (!msgEl || !html) return false;
    const host = msgEl.querySelector('.message-content') || msgEl;
    for (const old of host.querySelectorAll('.thinking-block')) old.remove();
    host.insertAdjacentHTML('afterbegin', html);
    return true;
  }

  /** 流式帧传入本轮已累计的原文。只有创建思考块时才默认展开。 */
  function renderLiveThinking(msgEl, deltaText, options = {}) {
    const raw = String(deltaText ?? '');
    if (!msgEl || !raw.trim()) return false;
    const live = options.live === true;
    const host = msgEl.querySelector('.message-content') || msgEl;
    let block = host.querySelector('.thinking-block');
    if (!block) {
      block = document.createElement('details');
      block.className = live ? 'thinking-block thinking-live' : 'thinking-block';
      block.open = live;
      block.innerHTML = '<summary><span class="thinking-label"></span><span class="thinking-preview"></span></summary>' +
        '<pre class="thinking-content"></pre>';
      host.insertBefore(block, host.firstChild);
    } else if (live) {
      block.classList.add('thinking-live');
    } else if (host.querySelector('.thinking-live') === block) {
      block.classList.remove('thinking-live');
      block.open = false;
    }
    block.querySelector('.thinking-label').textContent = live ? '思考中…' : `思考过程 · ${raw.trim().length} 字`;
    block.querySelector('.thinking-preview').textContent = live ? thinkingPreview(raw.trimStart()) : '';
    const content = block.querySelector('.thinking-content');
    content.textContent = raw;
    if (block.open) content.scrollTop = content.scrollHeight;
    if (live) scrollToBottom();
    return true;
  }

  function renderAssistantMessage(text, ts, placeholder = false, sources = null,
                                 thinkingText = '', citationAudit = null) {
    const div = document.createElement('div');
    div.className = 'message-container assistant' + (placeholder ? ' thinking' : '');
    div.innerHTML = `
      <span class="message-avatar assistant" aria-hidden="true"><img src="/static/icon.svg" alt="" width="18" height="18"></span>
      <span class="message-content">${md(text, { citations: true }) || '<span class="typing-cursor"></span>'}</span>
    `;
    if (ts) {
      const meta = document.createElement('div');
      meta.className = 'message-meta';
      meta.textContent = formatTime(ts);
      div.appendChild(meta);
    }
    // 思考块插正文最前（读起来先看推理再看结论）
    if (thinkingText) renderThinking(div, thinkingText);
    // 载入历史时把出处卡补回来。
    // ⚠ 后端**一直**把 sources 跟消息一起落盘（`extra = {"sources": sources}`），
    //   但早先 appendMessage 只传 content/ts —— 于是刷新一下、切个会话再回来，
    //   正文里的 [1][2] 还在、底下那张卡没了，用户看着就像功能坏了。
    //   流式那条路径在收到 sources 时单独调 renderSources，两边共用同一个实现。
    if (sources && sources.length && !placeholder) {
      try {
        const P = window.Papers;
        if (P && typeof P.renderSources === 'function') P.renderSources(div, sources);
      } catch (_) { /* 出处卡渲染失败不能弄坏历史 */ }
    }
    // 渲染完成后触发 hljs 高亮(<pre><code> 由 md() 注入)
    _highlightCodeBlocks(div);
    if (!placeholder) renderCitationAudit(div, citationAudit, sources, text);
    if (!placeholder && text) injectAssistantActions(div, text);
    return div;
  }

  const toolTraces = new WeakMap();

  function renderToolEvent(payload, host = currentAiMsg) {
    if (!host || typeof payload?.call_id !== 'string' || !payload.call_id ||
        !['start', 'end'].includes(payload.phase)) return;
    let trace = toolTraces.get(host);
    if (!trace) {
      const node = document.createElement('div');
      node.className = 'harness-trace';
      node.innerHTML = '<details class="harness-trace-box"><summary class="harness-trace-summary">' +
        '<span class="harness-trace-summary-text" aria-live="polite"></span></summary><ol class="harness-trace-list"></ol></details>';
      const content = host.querySelector('.message-content');
      host.insertBefore(node, content?.parentNode === host ? content : host.firstChild);
      trace = { node, box: node.querySelector('details'), title: node.querySelector('.harness-trace-summary-text'),
        list: node.querySelector('ol'), steps: new Map() };
      toolTraces.set(host, trace);
    }

    const { call_id, phase } = payload;
    let step = trace.steps.get(call_id);
    if (step && step.state !== 'running' && phase === 'start') return;
    if (!step) {
      const row = document.createElement('li');
      row.className = 'harness-trace-step';
      row.dataset.callId = call_id;
      step = { row };
      trace.steps.set(call_id, step);
      trace.list.appendChild(row);
    }
    step.tool = payload.tool || step.tool || '';
    step.label = payload.label || step.label || step.tool || '科研工具';
    step.arguments = payload.arguments_preview ?? step.arguments;
    step.summary = payload.summary ?? step.summary;
    step.duration = payload.duration_ms ?? step.duration;
    step.ok = payload.ok ?? step.ok;
    step.state = phase === 'start' ? 'running' : step.ok === true ? 'ok' : 'error';
    renderToolTraceStep(step);
    updateToolTraceSummary(trace);
  }

  function renderToolTraceStep(step) {
    const { row, label, tool, state, duration, summary } = step;
    row.dataset.state = state;
    row.textContent = '';
    const line = document.createElement('div');
    line.className = 'harness-trace-line';
    const name = document.createElement('strong');
    name.textContent = label;
    line.appendChild(name);
    if (tool && tool !== label) {
      const id = document.createElement('code');
      id.textContent = tool;
      line.appendChild(id);
    }
    const status = document.createElement('span');
    status.className = 'harness-trace-step-status';
    status.textContent = state === 'running' ? '执行中' : state === 'ok' ? '已完成' : step.ok === false ? '失败' : '结果未确认';
    line.appendChild(status);
    if (Number.isFinite(duration) && duration >= 0) {
      const timing = document.createElement('span');
      timing.textContent = `${duration}ms`;
      line.appendChild(timing);
    }
    row.appendChild(line);
    if (step.arguments) {
      const args = document.createElement('p');
      args.textContent = `参数 · ${step.arguments}`;
      row.appendChild(args);
    }
    if (summary) {
      const result = document.createElement('p');
      result.textContent = summary;
      row.appendChild(result);
    }
  }

  function updateToolTraceSummary(trace) {
    const steps = [...trace.steps.values()];
    const running = steps.find(step => step.state === 'running');
    if (!running && trace.node.dataset.state === 'running') trace.box.open = false;
    trace.node.dataset.state = running ? 'running' : 'settled';
    const text = running ? `正在调用科研工具 · ${running.label}…`
      : `已使用 ${steps.length} 项科研工具 · ${[...new Set(steps.map(step => step.label))].join('、')}`;
    if (trace.title.textContent !== text) trace.title.textContent = text;
  }

  function renderToolTrace(steps, host) {
    if (!host || !Array.isArray(steps)) return;
    for (const step of steps) renderToolEvent({ ...step, phase: 'end' }, host);
  }

  function settleInterruptedToolTrace(host) {
    const trace = toolTraces.get(host);
    if (trace?.node.dataset.state !== 'running') return;
    for (const step of trace.steps.values()) {
      if (step.state !== 'running') continue;
      step.state = 'error';
      step.summary = '对话流已结束，未收到工具执行结果。';
      renderToolTraceStep(step);
    }
    updateToolTraceSummary(trace);
  }

  function renderAgentTodos(payload, host = currentAiMsg) {
    if (!host || !Array.isArray(payload?.todos)) return;
    const todos = payload.todos;
    let card = host.querySelector('.agent-todo-card');
    if (!todos.length) {
      card?.remove();
      return;
    }
    if (!card) {
      card = document.createElement('details');
      card.className = 'agent-todo-card';
      card.open = true;
      const summary = document.createElement('summary');
      summary.className = 'agent-todo-summary';
      const list = document.createElement('ul');
      list.className = 'agent-todo-list';
      card.append(summary, list);
      const content = host.querySelector('.message-content');
      host.insertBefore(card, content?.parentNode === host ? content : host.firstChild);
    }
    const doneCount = todos.filter(item => item?.status === 'completed').length;
    const summary = card.querySelector('.agent-todo-summary');
    if (summary) summary.textContent = `执行计划 · 已完成 ${doneCount} / 共 ${todos.length} 项`;
    const list = card.querySelector('.agent-todo-list');
    if (!list) return;
    list.textContent = '';
    const statusLabels = { pending: '待处理', in_progress: '进行中', completed: '已完成' };
    for (const item of todos) {
      if (!item || typeof item.content !== 'string') continue;
      const status = statusLabels[item.status] ? item.status : 'pending';
      const row = document.createElement('li');
      row.className = 'agent-todo-item';
      row.dataset.status = status;
      const badge = document.createElement('span');
      badge.className = 'agent-todo-status';
      badge.textContent = statusLabels[status];
      const text = document.createElement('span');
      text.className = 'agent-todo-text';
      text.textContent = item.content;
      row.append(badge, text);
      list.appendChild(row);
    }
  }

  function renderCitationAudit(host, audit, sources, replyText = '') {
    if (!host) return;
    const prior = host.querySelector('.citation-audit');
    if (prior) prior.remove();
    const hasSources = sources && sources.length;
    const quoteReport = audit && audit.quote_attribution;
    const hasQuotes = quoteReport && Array.isArray(quoteReport.entries) && quoteReport.entries.length;
    const hasMarker = host.querySelector('a.citation');
    if (!hasQuotes && !hasSources && !hasMarker && (!audit || (audit.status === 'not_checked' && audit.checked === 0))) return;
    const box = document.createElement('details');
    box.className = 'citation-audit' + (audit && audit.status === 'not_checked' && audit.checked === 0 && !audit.unresolved && !hasQuotes && !hasMarker ? ' citation-audit-passive' : '');
    box.style.cssText = 'margin:8px 0 0;font-size:12px;color:var(--fg-dim);';
    const heading = document.createElement('summary');
    const valid = audit && [1, 2].includes(audit.version) && Number.isInteger(audit.checked) && Number.isInteger(audit.resolved)
      && Number.isInteger(audit.unresolved) && audit.checked >= 0 && audit.resolved >= 0 && audit.unresolved >= 0
      && audit.checked === audit.resolved + audit.unresolved;
    if (!audit) heading.textContent = '引用来源核对：这条历史回复尚未核对';
    else if (!valid || audit.status === 'unavailable') heading.textContent = '引用来源核对：状态未知';
    else if (audit.unresolved) { heading.textContent = `⚠ 引用来源核对：${audit.unresolved} ${audit.version===2?'个编号':'处'}缺少可定位来源`; box.open = true; }
    else if (audit.status === 'not_checked') heading.textContent = audit.version===2?'引用来源核对：回复未写有效数字引用组':'引用来源核对：回复未写独立数字角标';
    else if (audit.coverage === 'partial' || audit.status === 'partial') heading.textContent = '引用来源核对：仅核对了部分回复';
    else if (audit.status === 'resolved' && audit.checked > 0) heading.textContent = `引用来源核对：${audit.resolved} ${audit.version===2?'个编号':'处'}可定位到本轮片段`;
    else heading.textContent = '引用来源核对：状态无法判读';
    box.appendChild(heading);
    const scope = document.createElement('p');
    scope.textContent = audit&&audit.version===2?'仅核对有效数字引用组中的编号与本轮来源；未核查论文真实性、论断支持或数值正确性。':'仅核对独立数字角标与本轮来源；未核查论文真实性、论断支持或数值正确性。';
    box.appendChild(scope);
    if (audit && audit.reason) { const reason = document.createElement('p'); reason.textContent = audit.reason; box.appendChild(reason); }
    if (valid && Array.isArray(audit.entries)) {
      const list = document.createElement('ul');
      for (const entry of audit.entries) {
        if (!entry || typeof entry !== 'object') continue;
        const item = document.createElement('li');
        const target=audit.version===2&&Number.isInteger(entry.n)?` → [${entry.n}]`:'';
        item.textContent = `${entry.marker || '?'}${target} ${entry.reason || '状态未知'}${entry.source && entry.source.title ? ' · ' + entry.source.title : ''}`;
        list.appendChild(item);
      }
      box.appendChild(list);
    }
    const quoteScope = document.createElement('p');
    quoteScope.textContent = '引句出处：仅比较本轮保存文字，不认证语义支持或科学正确性。';
    box.appendChild(quoteScope);
    if (!quoteReport) {
      const old = document.createElement('p'); old.textContent = '这条回复尚未进行引句出处核对。'; box.appendChild(old);
    } else if (quoteReport.version !== 1 || !Array.isArray(quoteReport.entries) || !['located', 'needs_review', 'not_checked'].includes(quoteReport.status)) {
      const unknown = document.createElement('p'); unknown.textContent = '引句出处核对不可用，状态未知。'; box.appendChild(unknown);
    } else {
      const warnings = quoteReport.entries.slice(0, 24).filter(e => e && e.state !== 'located');
      if (warnings.length) {
        heading.textContent = `⚠ 引用出处：${warnings.length} 段引句需要核对；编号定位另见下方`;
        box.open = true;
      }
      const list = document.createElement('ul');
      for (const entry of quoteReport.entries.slice(0, 24)) {
        if (!entry || typeof entry !== 'object') continue;
        const item = document.createElement('li');
        const quote = document.createElement('p'); quote.textContent = '引句：' + String(entry.quote || '').slice(0, 1000); item.appendChild(quote);
        const outcome = document.createElement('p');
        const checks = Array.isArray(entry.checks) ? entry.checks : [];
        outcome.textContent = checks.length ? checks.slice(0, 32).map(c => `[${c.n || '?'}] ${c.reason || '状态未知'}`).join('；') : (entry.reason || '状态未知');
        item.appendChild(outcome);
        const matches = Array.isArray(entry.matches) ? entry.matches : [];
        for (const match of matches.slice(0, 8)) {
          if (!match || typeof match !== 'object') continue;
          const found = document.createElement('p');
          const origin = match.origin === 'machine_transcription' ? '机器转写' : match.origin === 'pdf_caption' ? '保存的 PDF 标题' : '保存原文片段';
          found.textContent = `[${match.n || '?'}] ${origin}${Number.isInteger(match.page) ? ' · PDF 第 ' + match.page + ' 页' : ''}：` + String(match.raw_excerpt || '').slice(0, 1000);
          item.appendChild(found);
        }
        list.appendChild(item);
      }
      box.appendChild(list);
      if (quoteReport.coverage === 'partial' || quoteReport.short_quotes_omitted) {
        const coverage = document.createElement('p'); coverage.textContent = '引句核对有处理范围与预算限制；短引句及未处理部分未完成核查。'; box.appendChild(coverage);
      }
      if (quoteReport.pdf_page_reference_missing && Array.isArray(quoteReport.pdf_pages)) {
        const pages = document.createElement('p');
        pages.textContent = '回复未写 PDF 页码；本轮已提供的候选页：' + quoteReport.pdf_pages.slice(0, 64).map(p => `[${p.n || '?'}] PDF 第 ${p.page} 页`).join('、') + '。页候选不证明该句得到支持。';
        box.appendChild(pages);
      }
    }
    const fields = audit && audit.field_attribution;
    const fieldLine = value => { const p = document.createElement('p'); p.textContent = value; box.appendChild(p); };
    if (!fields) {
      fieldLine('这条回复尚未进行非引句 PDF 字段归属核对。');
    } else {
      const chars = typeof replyText === 'string' && replyText.length <= 1024 * 1024 ? Array.from(replyText) : [];
      const span = v => Array.isArray(v) && v.length === 2 && v.every(Number.isInteger) && v[0] >= 0 && v[1] > v[0] && v[1] <= chars.length;
      const finiteText = (v, max) => typeof v === 'string' && v.length > 0 && Array.from(v).length <= max;
      const number = v => typeof v === 'number' && Number.isInteger(v) && v > 0 && v <= 999;
      const sourceNumber = v => (typeof v === 'string' && /^[0-9]{1,9}$/.test(v)) ? Number(v) : v;
      const catalog = Array.isArray(fields.source_fields) ? fields.source_fields : [];
      const bindings = new Map();
      let fieldsValid = fields.version === 1 && ['needs_review', 'recorded_fields_only', 'not_checked'].includes(fields.status)
        && ['bounded', 'partial'].includes(fields.coverage) && Number.isInteger(fields.attention) && fields.attention >= 0
        && Array.isArray(fields.entries) && fields.entries.length <= 24 && Array.isArray(fields.source_fields) && catalog.length <= 16;
      for (const record of catalog) {
        if (!record || !number(record.n) || bindings.has(record.n) || !['recorded', 'not_recorded', 'unknown'].includes(record.state) || !Array.isArray(record.tables) || record.tables.length > 2) { fieldsValid = false; continue; }
        bindings.set(record.n, record);
        if (record.state === 'unknown') continue;
        const owners = Array.isArray(sources) ? sources.filter(s => s && sourceNumber(s.n) === record.n) : [];
        const owner = owners[0], identity = record.identity;
        if (owners.length !== 1 || !identity || !['paper_id', 'url'].includes(identity.key) || !owner || !((typeof identity.value === 'string' && identity.value.trim()) || (typeof identity.value === 'number' && Number.isInteger(identity.value))) || owner[identity.key] !== identity.value) { fieldsValid = false; continue; }
        const tables = owner.pdf_tables == null ? [] : owner.pdf_tables;
        if (!Array.isArray(tables) || tables.length !== record.tables.length || (record.state === 'not_recorded' && tables.length !== 0) || (record.state === 'recorded' && !tables.length)) { fieldsValid = false; continue; }
        for (const t of record.tables) {
          if (!t || typeof t !== 'object') { fieldsValid = false; continue; }
          const matches = tables.filter(v => v && v.state === 'coordinate_consistent' && v.page === t.page && v.table === t.table && v.caption === t.caption);
          const actual = matches[0];
          if (!number(t.page) || t.page > 80 || !number(t.table) || !finiteText(t.caption, 1600) || matches.length !== 1
            || !Array.isArray(actual.columns) || !actual.columns.length || actual.columns.length > 16
            || !Array.isArray(actual.rows) || !actual.rows.length || actual.rows.length > 60) fieldsValid = false;
          else {
            const ids = actual.columns.map(c => c && c.id);
            if (ids.some(id => !number(id) || id > 16) || new Set(ids).size !== ids.length
              || !actual.columns.every(c => Array.isArray(c.headers) && c.headers.length > 0 && c.headers.length <= 8 && c.headers.every(h => h && finiteText(h.text, 400)))
              || !actual.rows.every(r => r && r.label && finiteText(r.label.text, 600) && Array.isArray(r.cells) && r.cells.length > 0 && r.cells.length <= 16
                && r.cells.every(v => v && ids.includes(v.column)) && new Set(r.cells.map(v => v.column)).size === r.cells.length)) fieldsValid = false;
          }
        }
      }
      if (fieldsValid && fields.entries.length && fields.reply_chars !== chars.length) fieldsValid = false;
      for (const entry of (Array.isArray(fields.entries) ? fields.entries : [])) {
        if (!entry || !['pdf_coordinates', 'pdf_caption', 'pdf_page'].includes(entry.field)
          || !['recorded_fields_only', 'needs_review', 'uncited', 'not_assessed'].includes(entry.state)
          || !finiteText(entry.claim, 800) || !span(entry.span) || chars.slice(...entry.span).join('') !== entry.claim
          || !span(entry.field_span) || entry.field_span[0] < entry.span[0] || entry.field_span[1] > entry.span[1]
          || !Array.isArray(entry.checks) || entry.checks.length > 16) { fieldsValid = false; continue; }
        for (const check of entry.checks) {
          const record = check && bindings.get(check.n);
          if (!check || !number(check.n) || !['recorded', 'not_recorded', 'different_recorded_location', 'unknown'].includes(check.state) || !finiteText(check.reason, 200)) fieldsValid = false;
          if (check && ['recorded', 'different_recorded_location'].includes(check.state) && (!record || record.state !== 'recorded')) fieldsValid = false;
          if (check && check.state === 'not_recorded' && (!record || record.state !== 'not_recorded')) fieldsValid = false;
          if (check && record && record.state === 'recorded' && ['recorded', 'different_recorded_location'].includes(check.state)) {
            const match = record.tables.some(t => (entry.requested_page == null || t.page === entry.requested_page) && (entry.requested_table == null || t.table === entry.requested_table));
            if ((check.state === 'recorded') !== match) fieldsValid = false;
          }
        }
      }
      if (fieldsValid && fields.attention !== fields.entries.filter(e => ['needs_review', 'uncited'].includes(e.state)).length) fieldsValid = false;
      if (!fieldsValid) {
        fieldLine('非引句 PDF 字段核对不可用，或与本条原回复/保存来源不一致；状态未知。');
      } else {
        fieldLine('非引句 PDF 字段：仅检查明确字段与同行/紧邻编号的保存记录，字段存在不证明语义支持、原 PDF 或科学正确性。');
        const attention = fields.entries.filter(e => ['needs_review', 'uncited'].includes(e.state));
        if (attention.length) { heading.textContent += `；${attention.length} 处 PDF 字段归属需核对`; box.open = true; }
        if (!fields.entries.length) fieldLine('没有符合本规则的明确 PDF 字段声明，其它非引句未核查。');
        const names = {pdf_coordinates:'坐标候选', pdf_caption:'PDF 标题', pdf_page:'PDF 页码'};
        for (const entry of fields.entries) {
          fieldLine(`${names[entry.field]}线索原句：${entry.claim}`);
          fieldLine(entry.checks.length ? entry.checks.map(c => `[${c.n}] ${c.reason}`).join('；') : (entry.reason || '未确定归属'));
          for (const check of entry.checks) {
            const record = bindings.get(check.n);
            if (record && record.state === 'recorded') fieldLine(`[${check.n}] 实际保存位置：` + record.tables.map(t => `PDF 第 ${t.page} 页，表 ${t.table}`).join('；') + '。仅字段位置，未代填引用。');
          }
        }
        if (fields.coverage === 'partial') fieldLine('字段核对受处理预算限制；未处理部分不能视为已核实。');
      }
    }
    const quantity = audit && audit.table_quantities;
    const hasPdf = Array.isArray(sources) && sources.some(s => s && Array.isArray(s.pdf_tables) && s.pdf_tables.length);
    const line = text => { const p = document.createElement('p'); p.textContent = text; box.appendChild(p); };
    const shortText = (v, limit = 600) => typeof v === 'string' && v.length > 0 && v.length <= limit;
    const decimal = v => shortText(v, 128) && /^[+-]?\d+(?:\.\d+)?$/.test(v);
    let validQuantity = quantity && quantity.version === 1 && quantity.state === 'used'
      && Number.isInteger(quantity.source_n) && quantity.source_n > 0 && quantity.source_n < 1000
      && Number.isInteger(quantity.page) && quantity.page > 0 && quantity.page <= 80
      && Number.isInteger(quantity.table) && quantity.table > 0 && quantity.table < 1000
      && Array.isArray(quantity.row_labels) && quantity.row_labels.length === 2 && quantity.row_labels.every(v => shortText(v))
      && typeof quantity.difference_requested === 'boolean' && typeof quantity.relative_requested === 'boolean'
      && Array.isArray(quantity.entries) && quantity.entries.length > 0 && quantity.entries.length <= 4
      && quantity.entries.every(e => e && Number.isInteger(e.column_id) && e.column_id > 0 && e.column_id <= 16
        && Array.isArray(e.headers) && e.headers.length > 0 && e.headers.length <= 8 && e.headers.every(h => shortText(h, 400))
        && e.left && shortText(e.left.raw, 80) && e.right && shortText(e.right.raw, 80)
        && decimal(e.raw_difference) && (e.relative_to_right_percent === null || decimal(e.relative_to_right_percent))
        && ['explicit_percent_marker', 'not_explicit_in_selected_headers_or_cells'].includes(e.unit_state));
    if (validQuantity) {
      const owners = Array.isArray(sources) ? sources.filter(s => s && s.n === quantity.source_n) : [];
      const layouts = owners.length === 1 && Array.isArray(owners[0].pdf_tables)
        ? owners[0].pdf_tables.filter(t => t && t.page === quantity.page && t.table === quantity.table && t.state === 'coordinate_consistent') : [];
      const layout = layouts.length === 1 ? layouts[0] : null;
      validQuantity = Boolean(layout && Array.isArray(layout.rows) && Array.isArray(layout.columns));
      if (validQuantity) {
        const rows = quantity.row_labels.map(label => layout.rows.filter(r => r && r.label && r.label.text === label));
        validQuantity = rows.every(r => r.length === 1) && quantity.entries.every(e => {
          const columns = layout.columns.filter(c => c && c.id === e.column_id);
          if (columns.length !== 1 || !Array.isArray(columns[0].headers)
            || columns[0].headers.length !== e.headers.length
            || !columns[0].headers.every((h, i) => h && h.text === e.headers[i])) return false;
          return rows.every((r, i) => {
            if (!r[0] || !Array.isArray(r[0].cells)) return false;
            const cells = r[0].cells.filter(c => c && c.column === e.column_id);
            return cells.length === 1 && cells[0].text === (i === 0 ? e.left.raw : e.right.raw);
          });
        });
        const stats = quantity.statistics_declaration;
        if (validQuantity && stats) validQuantity = shortText(stats.raw, 1600)
          && Array.isArray(stats.caption_span) && stats.caption_span.length === 2
          && stats.caption_span.every(Number.isInteger) && stats.caption_span[0] >= 0 && stats.caption_span[1] > stats.caption_span[0]
          && typeof layout.caption === 'string' && Array.from(layout.caption).slice(...stats.caption_span).join('') === stats.raw;
      }
    }
    if (!quantity && hasPdf) {
      line('这条回复没有保存表格计算依据，不能把编号定位当成已核对数值。');
    } else if (quantity && quantity.state !== 'not_applicable') {
      line('表格计算依据：来自本轮保存的 PDF 机器坐标候选；不认证原 PDF、语义支持或正文数值正确。');
      if (!validQuantity) {
        line('表格计算未完成或报告无法判读，状态未知。');
        heading.textContent += '；表格计算受限'; box.open = true;
      } else {
        line(`[${quantity.source_n}] PDF 第 ${quantity.page} 页，表 ${quantity.table}。比较顺序依问题首次出现，只约定 A−B / 相对 B，不判断优劣。`);
        line(`A：${quantity.row_labels[0]}；B：${quantity.row_labels[1]}`);
        const table = document.createElement('table'); table.style.cssText = 'width:100%;font-size:12px;border-collapse:collapse;';
        const header = document.createElement('tr');
        for (const label of ['列组', 'A 原单元格', 'B 原单元格', '原中心值差', '相对 B']) {
          const cell = document.createElement('th'); cell.textContent = label; header.appendChild(cell);
        }
        table.appendChild(header);
        for (const e of quantity.entries) {
          const row = document.createElement('tr');
          const relative = !quantity.relative_requested ? '本题未请求' : e.relative_to_right_percent === null ? '基准为零，未定义' : e.relative_to_right_percent + '%';
          for (const value of [e.headers.join(' / ') + `（C${e.column_id}）`, e.left.raw, e.right.raw,
            quantity.difference_requested ? e.raw_difference : '本题未请求', relative]) {
            const cell = document.createElement('td'); cell.textContent = value;
            cell.style.cssText = 'padding:4px;vertical-align:top;overflow-wrap:anywhere;'; row.appendChild(cell);
          }
          table.appendChild(row);
        }
        const wrap = document.createElement('div'); wrap.style.cssText = 'max-width:100%;overflow-x:auto;'; wrap.appendChild(table); box.appendChild(wrap);
        const stats = quantity.statistics_declaration;
        if (stats && shortText(stats.raw, 1600)) line('标题的统计声明候选：' + stats.raw + '。保留 ± 后项，不据此计算差值标准差或显著性。');
        else if (quantity.entries.some(e => e.left.raw.includes('±') || e.right.raw.includes('±'))) line('± 后项保留原字；其统计含义尚未由本计算依据确认。');
        if (quantity.entries.some(e => e.unit_state === 'not_explicit_in_selected_headers_or_cells')) {
          line('所用列头和单元格未明确声明原值标度。表中差值是原数值差；只有假设原值为 0–100 百分数时才对应百分点。相对变化的百分号不证明原表单位，也不证明全文未说明。');
          heading.textContent += '；原值标度待核实'; box.open = true;
        } else line('所用表头或单元格含明确百分号；百分点按该标记计算，仍需核对指标及条件。');
      }
    }
    const method = audit && audit.method_review;
    if (method) {
      const chars = Array.from(typeof replyText==='string' ? replyText : '');
      const valid = method.version===1 && ['needs_review','not_checked'].includes(method.status)
        && ['bounded','partial'].includes(method.coverage) && Array.isArray(method.entries) && method.entries.length<=16
        && Number.isInteger(method.attention) && method.attention===method.entries.length
        && method.entries.every(e => e && ['sampling','solving','computing'].includes(e.topic)
          && Array.isArray(e.span) && e.span.length===2 && e.span.every(Number.isInteger)
          && e.span[0]>=0 && e.span[0]<e.span[1] && e.span[1]<=chars.length
          && typeof e.claim==='string' && chars.slice(...e.span).join('')===e.claim
          && Array.isArray(e.cited_numbers) && e.cited_numbers.length<=8 && e.cited_numbers.every(n=>Number.isInteger(n)&&n>0&&n<1e9)
          && Array.isArray(e.source_checks) && e.source_checks.length<=8);
      line('方法断言：只回看操作不可行字词与同句引用线索，不认证具体对象、条件或语义支持。');
      if (!valid) line('这条回复的方法断言报告无法判读，状态未知。');
      else {
        if (method.entries.length) { heading.textContent += `；${method.entries.length} 处可行性断言需核对`; box.open=true; }
        for (const entry of method.entries) {
          line('需核对的回复原字：'+entry.claim);
          if (!entry.source_checks.length) line('没有同句编号线索，未代填来源；请核对该断言的依据。');
          for (const check of entry.source_checks) {
            if (!check || !entry.cited_numbers.includes(check.n) || !['literal_candidate','not_located','unknown'].includes(check.state)) { line('来源线索状态未知。'); continue; }
            const labels={literal_candidate:'保存片段找到同类字面候选，具体对象与条件仍需核对',not_located:'保存片段未定位同类字面线索，不代表论文没有或论断已判错',unknown:'可读原文或编号不足，状态未知'};
            const rows = (Array.isArray(sources) ? sources : []).filter(s=>s && s.n===check.n);
            if (check.state==='literal_candidate') {
              const raw = rows.length===1 && rows[0].evidence_origin!=='summary_or_note' && typeof rows[0].snippet==='string' ? Array.from(rows[0].snippet) : null;
              const candidates = check.candidates;
              if (!raw || !Array.isArray(candidates) || !candidates.length || candidates.length>2 || !candidates.every(c=>c && Array.isArray(c.source_span) && c.source_span.length===2 && c.source_span.every(Number.isInteger) && c.source_span[0]>=0 && c.source_span[0]<c.source_span[1] && c.source_span[1]<=raw.length && typeof c.raw==='string' && raw.slice(...c.source_span).join('')===c.raw)) { line('来源字面候选与保存原文无法绑定，状态未知。'); continue; }
            }
            line(`[${check.n}] `+labels[check.state]);
          }
        }
        if (!method.entries.length) line('未触发这项有限规则，其它方法论断未核对。');
        if (method.coverage==='partial') line('方法回看受处理预算限制，未处理部分不是已核实。');
      }
      const length=method.length;
      if (valid && length && length.count_unit==='unicode_codepoints_in_saved_reply'
        && length.saved_characters===chars.length && length.generation_completeness_verified===false
        && Number.isInteger(length.requested_max) && length.requested_max>=50 && length.requested_max<=4000
        && ['over_limit','within_saved_limit'].includes(length.state)
        && (length.state==='over_limit')===(chars.length>length.requested_max)) {
        line(`保存文字 ${chars.length} 字符；用户上限 ${length.requested_max} 字符（含引用和标记）。`+'字数不证明答复完整或内容正确。');
        if (length.state==='over_limit') { heading.textContent+='；超出所要求篇幅'; box.open=true; }
      } else if (length && length.requested_max!=null) line('保存字数或篇幅要求无法核对，状态未知。');
    }
    // v1仍按独立角标重绑；v2保留完整编号组的原字/码点位置。
    function boundReadingCitations(entry, version, chars, span) {
      if (!audit || audit.version!==version || !Array.isArray(audit.entries)) return null;
      const rows=audit.entries.filter(r=>r&&r.n===entry.n&&r.state==='resolved');
      if (rows.length>256) return null;
      if (!rows.every(r=>{
        if (version===1) return span(chars,r.span,`[${entry.n}]`);
        if (typeof r.marker!=='string'||!span(chars,r.span,r.marker)||r.marker.length>130) return false;
        const body=r.marker.slice(1,-1).trim();
        if (!r.marker.startsWith('[')||!r.marker.endsWith(']')) return false;
        if (!/^[0-9]{1,9}(?:(?:[ \t]*[,，、][ \t]*|[ \t]+)[0-9]{1,9}){0,7}$/.test(body)) return false;
        const numbers=body.match(/[0-9]+/g).map(Number);
        const sourceRows=(Array.isArray(sources)?sources:[]).filter(x=>x&&x.n===entry.n);
        return numbers.every(n=>n>0&&n<1e9)&&numbers.includes(entry.n)&&sourceRows.length===1&&r.source
          &&['paper_id','chunk_id','url'].every(k=>r.source[k]===sourceRows[0][k] || (r.source[k]==null&&sourceRows[0][k]==null));
      })) return null;
      const actual=rows.map(r=>r.span);
      return JSON.stringify(actual)===JSON.stringify(entry.citation_spans)&&entry.source_cited===(actual.length>0);
    }
    const stateEvidence = audit && audit.reading_status_evidence;
    if (stateEvidence) {
      const chars=Array.from(typeof replyText==='string'?replyText:'');
      const srcs=Array.isArray(sources)?sources:[];
      const labels={measured_wording:'测量措辞原句',pending_wording:'占位或待完成措辞原句',planned_wording:'计划措辞原句',locked_wording:'外部数据锁定措辞原句'};
      const span=(raw,pair,value)=>Array.isArray(pair)&&pair.length===2&&pair.every(Number.isInteger)&&pair[0]>=0&&pair[0]<pair[1]&&pair[1]<=raw.length&&raw.slice(...pair).join('')===value;
      let ok=[1,2].includes(stateEvidence.version)&&['candidates','not_located'].includes(stateEvidence.status)&&['bounded','partial'].includes(stateEvidence.coverage)&&stateEvidence.meaning_verified===false&&stateEvidence.reply_chars===chars.length&&Array.isArray(stateEvidence.entries)&&stateEvidence.entries.length<=8&&Array.isArray(stateEvidence.uncited_sources);
      if(ok)ok=srcs.length>0&&srcs.length<=16&&srcs.every(s=>s&&Number.isInteger(s.n)&&s.n>0&&s.n<=16&&typeof s.paper_id==='string'&&s.paper_id===srcs[0].paper_id&&s.paper_id.length>0)&&new Set(srcs.map(s=>s.n)).size===srcs.length;
      if(ok) ok=stateEvidence.entries.every(e=>{
        if(!e||!Object.hasOwn(labels,e.kind)||e.meaning_verified!==false||typeof e.source_cited!=='boolean'||!Array.isArray(e.citation_spans)||e.citation_spans.length>256)return false;
        const rows=srcs.filter(s=>s&&s.n===e.n);if(rows.length!==1)return false;
        const src=rows[0],identity=e.source_identity;
        if(!identity||!Number.isInteger(e.n)||!Number.isInteger(src.chunk_id)||src.chunk_id<=0||((e.kind==='measured_wording'||e.kind==='pending_wording')?src.study_role!=='validation_scope':src.study_role!=='external_validation_scope')||!['validation_scope','external_validation_scope'].includes(src.study_role)||src.evidence_origin==='summary_or_note'||typeof src.snippet!=='string'||!['paper_id','chunk_id','study_role'].every(k=>identity[k]===src[k])||!span(Array.from(src.snippet),e.source_span,e.raw)||e.raw.length>900)return false;
        return boundReadingCitations(e,stateEvidence.version,chars,span)===true;
      });
      if(ok)ok=(stateEvidence.status==='candidates')===(stateEvidence.entries.length>0)&&JSON.stringify(stateEvidence.uncited_sources)===JSON.stringify([...new Set(stateEvidence.entries.filter(e=>!e.source_cited).map(e=>e.n))].sort((a,b)=>a-b));
      const citationLabel=stateEvidence.version===2?'数字引用组编号':'独立角标';
      line('结果状态与验证计划原文：字面候选和'+citationLabel+'定位，不判验证对象、完成状态或语义覆盖。');
      if(!ok)line('结果状态报告与保存原答/来源无法绑定，状态未知。');
      else {
        if(stateEvidence.uncited_sources.length){heading.textContent+=`；${stateEvidence.uncited_sources.length} 个状态来源未检测到${citationLabel}`;box.open=true;}
        for(const e of stateEvidence.entries){
          line(`[${e.n}] ${labels[e.kind]}：`+(e.source_cited?'回答含该来源'+citationLabel+'，不证明语义支持。':'回答未检测到该来源'+citationLabel+'，不证明内容已遗漏。'));
          const quote=document.createElement('blockquote');quote.textContent=e.raw;box.appendChild(quote);
          const link=document.createElement('a');link.href='#';link.textContent=`查看保存原文 [${e.n}]`;link.addEventListener('click',event=>{event.preventDefault();if(typeof showSourceDetail==='function')showSourceDetail(srcs.find(s=>s.n===e.n),srcs.length);});box.appendChild(link);
        }
        if(!stateEvidence.entries.length)line('本轮状态来源未定位完整候选句，不代表论文没有结果或验证。');
        if(stateEvidence.coverage==='partial')line('处理预算或来源不足，未处理部分未知。');
      }
    }
    const relationEvidence = audit && audit.method_relation_evidence;
    if (relationEvidence) {
      const chars=Array.from(typeof replyText==='string'?replyText:''),srcs=Array.isArray(sources)?sources:[];
      const labels={target_definition:'目标定义与密度范围',target_properties:'目标性质',fixed_scope:'单次更新固定范围',gradient_operand:'梯度阻断操作数',next_use:'更新后量的用途'};
      const patterns={
        target_definition:/\b(?:target|arg\s*min\w*)\b.{0,320}\bconditional\s+action\s+densit\w*\b|目标.{0,120}条件动作密度/is,
        target_properties:/\btarget\b.{0,120}\bhigh[- ]value\b.{0,100}\bproximity\b|目标.{0,100}高价值.{0,80}(?:接近|邻近)/is,
        fixed_scope:/\b(?:critic|rollout|weights?)\b.{0,180}\b(?:stay|held|remain)\s+fixed\b.{0,100}\b(?:within|during)\b.{0,60}\b(?:actor\s+)?update\b|(?:critic|rollout|权重).{0,80}固定.{0,50}更新/is,
        gradient_operand:/\b(?:weights?|entropy|gaps?)\b.{0,180}\bdetached\b|(?:权重|熵|差距).{0,80}(?:梯度阻断|停止梯度|stopgrad)/is,
        next_use:/\bupdated\b.{0,120}\b(?:used|construct)\b.{0,100}\bnext\b.{0,50}\b(?:weights?|targets?)\b|(?:更新后|新).{0,60}(?:用于|构建).{0,60}(?:下次|下一).{0,60}(?:权重|目标)/is,
      };
      const span=(raw,pair,value)=>Array.isArray(pair)&&pair.length===2&&pair.every(Number.isInteger)&&pair[0]>=0&&pair[0]<pair[1]&&pair[1]<=raw.length&&typeof value==='string'&&raw.slice(...pair).join('')===value;
      let ok=[1,2].includes(relationEvidence.version)&&['candidates','not_located'].includes(relationEvidence.status)&&['bounded','partial'].includes(relationEvidence.coverage)&&relationEvidence.meaning_verified===false&&relationEvidence.reply_chars===chars.length&&Array.isArray(relationEvidence.entries)&&relationEvidence.entries.length<=5&&Array.isArray(relationEvidence.wanted)&&relationEvidence.wanted.length>0&&relationEvidence.wanted.length<=5&&new Set(relationEvidence.wanted).size===relationEvidence.wanted.length&&relationEvidence.wanted.every(k=>Object.hasOwn(labels,k));
      if(ok)ok=srcs.length>0&&srcs.length<=16&&srcs.every(s=>s&&Number.isInteger(s.n)&&s.n>0&&s.n<=16&&typeof s.paper_id==='string'&&s.paper_id.trim()&&s.paper_id===srcs[0].paper_id)&&new Set(srcs.map(s=>s.n)).size===srcs.length;
      if(ok)ok=relationEvidence.entries.every(e=>{
        if(!e||e.meaning_verified!==false||typeof e.source_cited!=='boolean'||!Array.isArray(e.kinds)||!e.kinds.length||e.kinds.length>5||new Set(e.kinds).size!==e.kinds.length||!e.kinds.every(k=>relationEvidence.wanted.includes(k))||!Array.isArray(e.citation_spans)||e.citation_spans.length>256)return false;
        const rows=srcs.filter(s=>s.n===e.n);if(rows.length!==1)return false;const src=rows[0],id=e.source_identity;
        if(!id||!Number.isInteger(src.chunk_id)||src.chunk_id<=0||!['paper_id','chunk_id'].every(k=>id[k]===src[k])||!Array.isArray(src.method_roles)||!src.method_roles.includes('procedure')||src.evidence_origin==='summary_or_note'||/references|bibliography|参考文献/i.test(String(src.section||''))||typeof src.snippet!=='string'||!span(Array.from(src.snippet),e.source_span,e.raw)||Array.from(e.raw).length>900||!e.kinds.every(k=>patterns[k].test(e.raw.normalize('NFKC'))))return false;
        return boundReadingCitations(e,relationEvidence.version,chars,span)===true;
      });
      if(ok)ok=(relationEvidence.status==='candidates')===(relationEvidence.entries.length>0);
      if(ok)ok=new Set(relationEvidence.entries.map(e=>JSON.stringify([e.n,e.source_span]))).size===relationEvidence.entries.length&&new Set(relationEvidence.entries.flatMap(e=>e.kinds)).size===relationEvidence.entries.flatMap(e=>e.kinds).length;
      const citationLabel=relationEvidence.version===2?'数字引用组编号':'独立角标';
      line('方法关系原文回看：保留对象、条件和后续关系的原句候选；未核实回答完整性或科学支持。');
      if(!ok)line('方法关系报告与保存原答/来源无法绑定，状态未知。');
      else {
        if(relationEvidence.entries.length)heading.textContent+=`；${relationEvidence.entries.length} 条方法关系原文可回看`;
        for(const e of relationEvidence.entries){
          line(`[${e.n}] ${e.kinds.map(k=>labels[k]).join(' / ')}原句候选：`+(e.source_cited?'回答含该来源'+citationLabel+'，不证明语义支持。':'回答未检测到该来源'+citationLabel+'，不证明内容遗漏。'));
          const quote=document.createElement('blockquote');quote.textContent=e.raw;box.appendChild(quote);
          const link=document.createElement('a');link.href='#';link.textContent=`查看方法原文 [${e.n}]`;link.addEventListener('click',event=>{event.preventDefault();if(typeof showSourceDetail==='function')showSourceDetail(srcs.find(s=>s.n===e.n),srcs.length);});box.appendChild(link);
        }
        if(!relationEvidence.entries.length)line('本轮未定位完整方法关系原句，不能据此判断回答完整或论文没有该关系。');
        if(relationEvidence.coverage==='partial')line('处理预算或来源不足，未处理部分未知。');
      }
    }
    const qualifiers = audit && audit.qualifier_review;
    if (qualifiers) {
      const chars = Array.from(typeof replyText==='string' ? replyText : '');
      const span = (raw, pair, value, cap) => Array.isArray(pair) && pair.length===2 && pair.every(Number.isInteger)
        && pair[0]>=0 && pair[0]<pair[1] && pair[1]<=raw.length && pair[1]-pair[0]<=cap
        && typeof value==='string' && raw.slice(...pair).join('')===value;
      const sourceRows = Array.isArray(sources) ? sources : [];
      const ids=sourceRows.map(s=>s && s.paper_id);
      let ok=qualifiers.version===1 && ['needs_review','not_checked'].includes(qualifiers.status)
        && ['bounded','partial'].includes(qualifiers.coverage) && qualifiers.meaning_verified===false
        && qualifiers.reply_chars===chars.length && Array.isArray(qualifiers.entries) && qualifiers.entries.length<=16
        && Number.isInteger(qualifiers.attention) && qualifiers.attention===qualifiers.entries.length
        && (qualifiers.status==='needs_review')===(qualifiers.entries.length>0)
        && sourceRows.length>0 && sourceRows.length<=16 && ids.every(id=>typeof id==='string' && id.trim()) && new Set(ids).size===1;
      if (ok) ok=qualifiers.entries.every(e => {
        if (!e || !['task_gradient','learned_value'].includes(e.kind) || e.meaning_verified!==false
          || !span(chars,e.span,e.claim,1000) || !span(chars,e.context_span,e.context,1000)
          || e.context_span[0]>e.span[0] || e.span[1]>e.context_span[1]
          || !Array.isArray(e.cited_numbers) || !e.cited_numbers.length || e.cited_numbers.length>8
          || !e.cited_numbers.every(n=>Number.isInteger(n) && n>0 && n<1e9)
          || new Set(e.cited_numbers).size!==e.cited_numbers.length
          || !Array.isArray(e.source_checks) || e.source_checks.length!==e.cited_numbers.length) return false;
        const cited=Array.from(new Set(Array.from(e.context.matchAll(/\[([0-9]{1,9}(?:[ ,，、]+[0-9]{1,9}){0,7})\]/g)).flatMap(m=>m[1].match(/[0-9]+/g).map(Number)))).sort((a,b)=>a-b).slice(0,8);
        if (JSON.stringify(cited)!==JSON.stringify(e.cited_numbers)) return false;
        let found=false;
        for (let i=0;i<e.source_checks.length;i++) {
          const c=e.source_checks[i];
          if (!c || c.n!==e.cited_numbers[i] || !['literal_candidate','not_located','unknown'].includes(c.state)
            || !Array.isArray(c.candidates) || c.candidates.length>2) return false;
          if (c.state==='literal_candidate') {
            const rows=sourceRows.filter(s=>s && s.n===c.n);
            if (rows.length!==1 || rows[0].evidence_origin==='summary_or_note' || typeof rows[0].snippet!=='string' || !c.candidates.length) return false;
            if (!c.source_identity || c.source_identity.paper_id!==rows[0].paper_id || (c.source_identity.chunk_id ?? null)!==(rows[0].chunk_id ?? null)) return false;
            const raw=Array.from(rows[0].snippet);
            if (!c.candidates.every(v=>v && span(raw,v.source_span,v.raw,900))) return false;
            found=true;
          } else if (c.candidates.length) return false;
        }
        return found;
      });
      line('限定词回看：仅比较回复与所引原文的 task / learned 字词；可能未保留限定不证明语义错误，同义表述及适用范围仍需核对。');
      if (!ok) line('限定词报告与本条原答或保存来源无法绑定，状态未知。');
      else {
        if (qualifiers.entries.length) { heading.textContent+=`；${qualifiers.entries.length} 处限定词需核对`; box.open=true; }
        for (const entry of qualifiers.entries) {
          line('回复原字：'+entry.claim);
          const pointer=Array.from(entry.span);
          const single=document.createElement('button');single.type='button';single.textContent='单独核查这句';
          single.addEventListener('click', async () => {
            if (single.disabled) return;
            if (typeof host._reviewQualifierSpan!=='function') { line('本条回复核查入口尚未就绪，请重新打开会话。'); return; }
            single.disabled=true;
            try { await host._reviewQualifierSpan(Array.from(pointer)); }
            finally { single.disabled=false; }
          });
          box.appendChild(single);
          const draft=document.createElement('button');draft.type='button';draft.textContent='保留原文限定草稿';
          draft.addEventListener('click',async()=>{
            if (draft.disabled) return;
            if (typeof host._reviseQualifierSpan!=='function') { line('本条回复草稿入口尚未就绪，请重新打开会话。'); return; }
            draft.disabled=true;
            try { await host._reviseQualifierSpan(Array.from(pointer)); }
            finally { draft.disabled=false; }
          });box.appendChild(draft);
          for (const check of entry.source_checks) {
            if (check.state!=='literal_candidate') continue;
            const anchor=document.createElement('a');anchor.className='citation';anchor.href='#ref-'+check.n;
            anchor.textContent=`[${check.n}] 打开保存原文`;box.appendChild(anchor);
            for (const candidate of check.candidates) {
              const quote=document.createElement('blockquote');quote.textContent=candidate.raw;box.appendChild(quote);
            }
          }
        }
        if (qualifiers.entries.length) line('可在本条回复的“逐句核查证据”中选择“单独核查这句”，核对后再按证据修订；模型建议仍需人工核对。');
        if (!qualifiers.entries.length) line('未触发这项有限限定词规则；其它条件和语义未核对。');
        if (qualifiers.coverage==='partial') line('限定词回看受处理预算限制，未处理部分未核对。');
      }
    }
    host.appendChild(box);
  }

  // Edit 工具调用:diff 并排显示
  function renderEditTool({ file, diff, old, new: newText }) {
    const wrap = document.createElement('div');
    wrap.className = 'message-container tool';

    const block = document.createElement('div');
    block.className = 'diff-block';

    const header = document.createElement('div');
    header.className = 'diff-header';
    const added = (diff || []).filter(d => d.op === '+').length;
    const removed = (diff || []).filter(d => d.op === '-').length;
    const summary = [];
    if (removed) summary.push(`Removed ${removed} line${removed > 1 ? 's' : ''}`);
    if (added) summary.push(`+${added}`);
    header.innerHTML = `
      <span class="icon">✏️</span>
      <span>Edit</span>
      <span class="file-name">${escapeHtml(file)}</span>
      <span class="meta">${summary.join(' ')}</span>
    `;
    block.appendChild(header);

    const body = document.createElement('div');
    body.className = 'diff-body';

    const oldSide = document.createElement('div');
    oldSide.className = 'diff-side';
    const oldHeader = document.createElement('div');
    oldHeader.className = 'diff-side-header';
    oldHeader.textContent = '原代码';
    oldSide.appendChild(oldHeader);
    oldSide.innerHTML += renderDiffSide(diff || [], 'old');

    const newSide = document.createElement('div');
    newSide.className = 'diff-side';
    const newHeader = document.createElement('div');
    newHeader.className = 'diff-side-header';
    newHeader.textContent = '修改后';
    newSide.appendChild(newHeader);
    newSide.innerHTML += renderDiffSide(diff || [], 'new');

    body.appendChild(oldSide);
    body.appendChild(newSide);
    block.appendChild(body);
    wrap.appendChild(block);
    return wrap;
  }

  function renderDiffSide(lines, side) {
    if (!Array.isArray(lines)) return '';
    return lines
      .filter(d => side === 'old' ? d.op !== '+' : d.op !== '-')
      .map(d => {
        const cls = d.op === '+' ? 'added' : d.op === '-' ? 'removed' : 'context';
        const prefix = d.op === '+' ? '+' : d.op === '-' ? '-' : ' ';
        return `<div class="diff-line ${cls}">${escapeHtml(prefix + d.line)}</div>`;
      })
      .join('');
  }

  // Bash 工具调用:IN/OUT 折叠
  function renderBashTool({ command, output }) {
    const wrap = document.createElement('div');
    wrap.className = 'message-container tool';

    const card = document.createElement('div');
    card.className = 'tool-card';

    const header = document.createElement('div');
    header.className = 'tool-card-header';
    header.innerHTML = `
      <span class="icon">▶</span>
      <span>Bash</span>
      <span class="meta">${escapeHtml(truncate(command, 60))}</span>
      <span class="chevron">▾</span>
    `;
    card.appendChild(header);

    if (command) {
      const inSec = document.createElement('div');
      inSec.className = 'tool-section';
      inSec.innerHTML = `
        <div class="tool-section-header">IN</div>
        <div class="tool-section-body command">${escapeHtml(command)}</div>
      `;
      card.appendChild(inSec);
    }

    if (output !== undefined && output !== null) {
      const outSec = document.createElement('div');
      outSec.className = 'tool-section';
      outSec.innerHTML = `
        <div class="tool-section-header">OUT</div>
        <div class="tool-section-body output">${escapeHtml(output)}</div>
      `;
      card.appendChild(outSec);
    }

    wrap.appendChild(card);
    return wrap;
  }

  function truncate(s, n) {
    s = String(s || '').replace(/\n/g, ' ');
    return s.length > n ? s.slice(0, n) + '…' : s;
  }

  function formatTime(ts) {
    return formatRelativeTime(ts);
  }

  // ── 联网搜索 ──

  /** 本次是否要联网搜索：勾选框显式状态 > 设置里的默认值。 */
  function _webSearchEnabled() {
    const box = document.getElementById('web-search-toggle');
    if (box && box.dataset.touched === '1') return !!box.checked;
    return _webSearchDefault();
  }

  /** 用户本次是否明确点过这个开关（没点过就别覆盖后端的设置默认值）。 */
  function _webSearchTouched() {
    const box = document.getElementById('web-search-toggle');
    return !!(box && box.dataset.touched === '1');
  }

  let _webSearchDefaultCache = null;
  function _webSearchDefault() {
    if (_webSearchDefaultCache !== null) return _webSearchDefaultCache;
    _webSearchDefaultCache = false;   // 拿不到就默认不开，绝不擅自联网
    fetch('/api/settings/llm')
      .then(r => r.json())
      .then(d => {
        const v = d && (d.web_search_enabled !== undefined ? d.web_search_enabled : (d.settings || {}).web_search_enabled);
        // 设置默认值异步顶上来时，联网的真实状态刚变 ⇒ 同步一次 A 开关
        if (v !== undefined) {
          _webSearchDefaultCache = !!v;
          syncWebSearchToggle();
          syncCcfToggle();
        }
      })
      .catch(() => {});
    return false;
  }

  function syncWebSearchToggle() {
    const box = document.getElementById('web-search-toggle');
    if (!box) return;
    if (box.dataset.touched !== '1') box.checked = !!_webSearchDefaultCache;
    box.classList.toggle('on', !!box.checked);
    // ⚠ 2026-10-06：亮着 ≠ 用户要的。
    //   原来统一写「已开启：发送前会先联网搜索」——可这个 ON 有两个来源：
    //   用户本次点的，和**设置里的默认值顶上来**的（touched !== '1' 时
    //   `box.checked` 直接被 _webSearchDefaultCache 覆盖）。两者在界面上
    //   长得一模一样，于是用户看到「我没点过，它怎么自己联网了」而无处可查
    //   （实测：一句「你能做什么内容呢」白等 7.87s 捞回 5 条无关论文）。
    //   ⇒ 亮着的时候必须说清是**哪一个来源**。
    const mine = box.dataset.touched === '1';
    box.classList.toggle('from-settings', !!box.checked && !mine);
    box.title = !box.checked
      ? '已关闭：不联网（点一下开启，默认开启）'
      : (mine
        ? '你本次开启了搜索：发送前先查一遍资料（只覆盖下面「搜索源」里选的那个源）'
        : '搜索已被【设置里的默认】打开，不是你这次点的。点一下可关掉，'
          + '或到设置里改「搜索源」（出厂只有 arXiv 一条腿，只覆盖论文）');
    box.title += '。课题会话中的中文追问若缺少具体检索词，会自动参考生效关注方向。';
    box.ariaLabel = '联网。' + box.title;
    box.ariaPressed = String(!!box.checked);
  }

  function syncWebSearchFromSettings(enabled) {
    _webSearchDefaultCache = !!enabled;
    const box = document.getElementById('web-search-toggle');
    if (box) {
      delete box.dataset.touched;
      box.checked = !!enabled;
    }
    syncWebSearchToggle();
    syncCcfToggle();
  }

  /**
   * 「这次没联网」的提示行。
   *
   * 开关「找不到」的根本原因不是样式不够醒目，而是**用户发完消息才知道
   * 这次没联网** —— 而那时答案已经生成，回不去了。所以在结果块旁边
   * 挂一行可点的提示，把发现问题的时机提前到还能挽回的时候。
   */
  /** 把后端 perf 载荷格式化成一行字（纯函数）。 */
  function formatPerf(p) {
    p = p || {};
    if (p.live) {
      // 流式中：只有首字延迟是真的，其余还没测到
      const t = p.ttft_user_ms;
      const secs = (t == null) ? null : (t / 1000).toFixed(2);
      return {
        cls: 'perf-line perf-line--live',
        text: (secs == null ? '⏱ 首字 —' : '⏱ 首字 ' + secs + 's')
              + (p.chars ? ' · ' + p.chars + ' 字' : ''),
        title: '流式过程中还拿不到真实 token 计数（usage 只在结束时到），'
             + '所以这里只显示首字延迟',
      };
    }

    const parts = [];
    const u = p.ttft_user_ms;
    const l = p.ttft_llm_ms;
    if (u != null && l != null && u - l >= 50) {
      parts.push('首字 ' + (u / 1000).toFixed(2) + 's'
                 + '（其中检索 ' + ((u - l) / 1000).toFixed(2) + 's）');
    } else if (u != null) {
      parts.push('首字 ' + (u / 1000).toFixed(2) + 's');
    } else {
      parts.push('首字 —');
    }

    let degraded = false;
    if (p.gen_tok_s != null) {
      parts.unshift(p.gen_tok_s.toFixed(1) + ' tok/s');
      if (p.output_tokens != null) parts.push(p.output_tokens + ' tok');
    } else if (p.burst_delivery && p.e2e_tok_s != null) {
      parts.unshift(p.e2e_tok_s.toFixed(1) + ' tok/s（整包）');
      if (p.output_tokens != null) parts.push(p.output_tokens + ' tok');
    } else {
      // ⚠ 绝不用 char_s 冒充 tok/s。降级时明确说清「这是字符不是 token」。
      if (p.char_s != null) {
        parts.push(p.char_s.toFixed(1) + ' 字/秒（不是 tok/s）');
      }
      degraded = true;
    }
    if (p.total_ms != null) parts.push('共 ' + (p.total_ms / 1000).toFixed(2) + 's');

    const why = p.why ? ' · tok/s 未显示：' + p.why : '';
    return {
      cls: 'perf-line' + (degraded ? ' perf-line--degraded' : ''),
      text: parts.join(' · ') + why,
      title: p.gen_tok_s != null
        ? 'tok/s = 输出 token ÷ 生成耗时（不含首字）。首字含检索，括号里是与模型无关的那部分。'
        : (p.burst_delivery && p.e2e_tok_s != null
          ? '本次正文为整包/突发返回，无法单独测流式吐字速度，这里显示端到端速度（输出 token ÷ 总耗时）。'
          : '这一轮没有拿到真实 token 计数，所以不显示 tok/s。' + (p.why || '')),
    };
  }

  function renderPerfLine(payload) {
    const host = currentAiMsg;
    if (!host) return;
    const f = formatPerf(payload);
    let el = host.querySelector('.perf-line');
    if (!el) {
      el = document.createElement('div');
      el.className = f.cls;
      host.appendChild(el);
    }
    el.className = f.cls;
    el.textContent = f.text;
    el.title = f.title;
  }

  function renderWebSearchSkipped(payload) {
    const host = currentAiMsg;
    if (!host) return;
    const reasons = (payload && payload.reasons) || [];
    if (!reasons.length) return;
    const box = document.createElement('div');
    box.className = 'web-search-skip';
    const why = escapeHtml(reasons.join(' · '));
    const hint = escapeHtml((payload && payload.hint) || '可以开启联网');
    box.innerHTML =
      `<span class="web-search-skip-text">🌐 本次未联网（${why}）</span>` +
      `<button class="web-search-skip-btn" type="button">${hint}</button>`;
    const btn = box.querySelector('.web-search-skip-btn');
    if (btn) {
      btn.addEventListener('click', function () {
        const tg = document.getElementById('web-search-toggle');
        if (!tg) return;
        tg.checked = true;
        tg.dataset.touched = '1';
        syncWebSearchToggle();
        toast('已开启联网，下一条提问会先搜索');
      });
    }
    host.appendChild(box);
  }

  /**
   * 引用弹窗里的分数标签 —— **纯函数**，且**必须导出**。
   *
   * ## 为什么不能叫「相似度」（2026-10-03 实测）
   * `src.score` 来自 `chat.py` 透传的 `PaperRetriever` 结果，
   * 最终值是 **`rrf_fuse(...)` 的名次融合分**（`indexer/search.py`），
   * 不是相似度 —— **有没有向量腿都一样**。
   *
   * 向量腿内部确实算了余弦（`_cosine_scores`），但那个值在 `rrf_fuse`
   * 里被名次分覆盖掉了。所以「按有没有向量来决定标签」也是错的。
   *
   * 真库实测（`/api/papers/stats` 报 `embedded: 0`，一个向量都没有）：
   *
   *   retrieve('注意力机制', top_k=4) → 0.016393 / 0.016129 /
   *                                      0.015873 / 0.015625
   *   source 全部是 "fts"
   *
   * 那是 1/(k+rank) 形态的名次。**排第一的 0.016393 会被读成
   * 「只有 1.6% 相似」—— 而它其实是第一名。**
   *
   * 数字本身没被伪造，**谎报的是这个标签所声称的测量**。
   * 标签必须无条件说成「名次」，再补一句用了哪种检索路。
   *
   * ## ⚠ `overview` 那条路径根本没有名次（2026-10-03 补）
   *
   * 单篇作用域下问「这篇讲了什么 / 总结一下 / 核心贡献是什么」会退回
   * `PaperRetriever.paper_overview()`，而那里**硬编码** `"score": 0.0`
   * （`indexer/search.py`）。实测真库 2305.16291v1：
   *
   *     来源: score=0.0  match='overview'  source='chunks'
   *     ⇒ 旧标签：'排序分 0.0（关键词检索；这是名次不是相似度）'
   *
   * **两处都是假的**：
   *   ① 0.0 不是名次，是「这条路径不排序」的占位值 ——
   *      写成「排序分 0」是把「没有这个量」说成「这个量是 0」；
   *   ② `source='chunks'` 说明它**根本没走关键词检索**，
   *      标签却写「关键词检索」。`paper_overview` 是按小节直接取的。
   *
   * ⚠⚠⚠ **`references_section` 那条：上一轮的结论是「不用改」，本轮推翻。**
   *
   *   当时的理由是「score 是 `0.016667 = 1/60` 那套名次，是**有效的名次**，
   *   照常渲染就是诚实的」。**这个理由不成立**：
   *
   *   ① `1/(60+i)` 是名次的**变换函数**，界面上印出来的是 `0.0167`
   *      —— 用户看到的是一个小数，**不是名次**。
   *   ② 它与 RRF 融合分**并排出现在同一个列表里**，而 RRF 分恰好也落在
   *      0.013–0.017。⇒ 两套不同量纲看起来像一套。
   *   ③ 实测（2026-10-06，PMLR 补完 6546 篇摘要后）：
   *      `pmlr:larsen26a` 分数 **0.0167 是全场最高**，却排在 0.0137 的
   *      下面第 12 位 —— meta 腿是**追加**在融合结果之后的
   *      （`top = top + extra`，不按分数重排）。
   *      ⇒ 印一个跨量纲的裸数字，就是在**说谎**。
   *
   *   ⇒ 改为：后端给了 `meta_rank` 就说「第几位」（这条腿内真实成立的
   *     说法）；没给就**不显示分数**。宁可少说，不可说错。
   */
  function pdfTablePreview(src) {
    const tables=src && Array.isArray(src.pdf_tables) ? src.pdf_tables.slice(0,2) : [];
    return tables.filter(t => t && Number.isInteger(t.page) && t.page>0 && t.page<=80 &&
      Number.isInteger(t.table) && t.table>0 && t.table<1000 && typeof t.text==='string')
      .map(t => 'PDF 坐标组织候选（非原文串，语义仍需核对）\n'+t.text.slice(0,6000)).join('\n\n');
  }

  function scoreMeta(src) {
    const formulaWarning = src && src.formula_evidence && src.formula_evidence.state === 'needs_review'
      ? '公式抽取或片段有残缺迹象（原字符未修复，需核对原文）；' : '';
    if (src && Array.isArray(src.formula_candidates) && src.formula_candidates.length) {
      const mixed = Array.isArray(src.parameter_keys) && src.parameter_keys.length ? '；同时含参数候选，适用条件需核对' : '';
      return formulaWarning + '数学表达式附近的原文候选（包含未标记的表达式线索，未核实完整原式或推导）' + mixed;
    }
    if (src && Array.isArray(src.parameter_keys) && src.parameter_keys.length) {
      const parameterLabels = {agent_count:'智能体数量',task_steps:'任务步数',
        arena_dimensions:'场地尺寸',maximum_speed:'最大速度',tracking_probability:'追踪概率'};
      const keys = src.parameter_keys.filter(k => typeof k === 'string').slice(0, 8)
        .map(key => Object.prototype.hasOwnProperty.call(parameterLabels,key) ? parameterLabels[key] : key);
      const conditions = (Array.isArray(src.parameter_conditions) ? src.parameter_conditions : [])
        .filter(r => r && typeof r.key === 'string' && ['pretraining', 'fine_tuning'].includes(r.stage))
        .slice(0, 12).map(r => r.key + '/' + (r.stage === 'pretraining' ? '预训练' : '微调'));
      const boundary = src.parameter_section_boundary && src.parameter_section_boundary.reason ===
        'explicit_appendix_after_reference_label' ? '；原块标为参考文献，仅取明确附录设置区间' : '';
      return formulaWarning + '参数 ' + keys.join('、') + ' 的原文候选（需核对默认值及适用条件）' +
        (conditions.length ? '；阶段：' + [...new Set(conditions)].join('、') : '') + boundary;
    }
    if (src && src.evidence_origin === 'summary_or_note') {
      return formulaWarning + '摘要/笔记标记片段（不能代替已核实正文）';
    }
    if (formulaWarning) return formulaWarning + '不能据残片确认公式含义或推导。';
    if (src && Array.isArray(src.symbol_keys) && src.symbol_keys.length) {
      return '符号定义句式原文候选（含义、概率解释及适用条件仍需核对）';
    }
    if (src && String(src.score_basis) === 'validation_scope' && ['validation_scope','external_validation_scope'].includes(src.study_role)) {
      const boundary = src.study_section_boundary && src.study_section_boundary.reason ===
        'literal_study_after_stale_related_label' ? '；原块标为相关工作，仅取明确实验/结果正文区间' : '';
      return (src.study_role === 'external_validation_scope' ? '外部验证范围原文候选（真实对象与计划/完成仍需核对）' : '验证对象与完成状态原文候选（对象、占位或计划仍需核对）') + boundary;
    }
    if (src && String(src.score_basis) === 'study_allocation') {
      const labels = {table_caption:'指定表号标题附近原文（图表布局及列映射仍需核对）',adjacent_table_text:'相邻短行数字文本（表内归属与列映射未核实）',author_limitations:'作者局限原文候选（完整性与适用边界仍需核对）'};
      const boundary = src.study_section_boundary && src.study_section_boundary.reason === 'explicit_appendix_after_reference_label' ? '；原块标为参考文献，仅取明确设置附录区间' : '';
      return formulaWarning + (Object.prototype.hasOwnProperty.call(labels,src.study_role) ? labels[src.study_role] : '实验或局限原文候选（仍需核对）') + boundary;
    }
    if (src && String(src.score_basis) === 'method_allocation') {
      return '方法正文候选（仍需核对步骤、输入与适用条件是否完整）';
    }
    if (src && String(src.score_basis) === 'overview_allocation') {
      const names = { abstract: '摘要', contribution: '引言贡献段', opening: '开篇', limitations: '局限段', query: '问题检索补充' };
      return '概述选段 · ' + (Object.prototype.hasOwnProperty.call(names, src.overview_role) ? names[src.overview_role] : '原文候选') + '（仍需核对是否完整）';
    }
    if (src && String(src.score_basis) === 'question_coverage') {
      const indices = (Array.isArray(src.question_indices) ? src.question_indices : [])
        .filter(n => Number.isInteger(n) && n > 0).slice(0, 3);
      return indices.length ? '子问题 ' + indices.join('、') +
        ' 的候选原文（需核对是否回答问题）' : '整句检索补充（子问题选段，不比较分数）';
    }
    if (!src || src.score == null || src.score === '') return '';
    if (String(src.match) === 'overview') {
      return '这条不是按相关度排出来的（按文档顺序给的标题/摘要/引言）';
    }
    // ⚠ 摘要腿：只说名次，不印跨量纲的小数（理由见上面 docstring）
    if (String(src.score_basis) === 'meta_rank') {
      const r = Number(src.meta_rank);
      if (!Number.isFinite(r) || r < 1) return '';
      return '标题/摘要命中 · 第 ' + String(Math.round(r)) +
        ' 位（该腿内名次，跨腿不可与其它结果直接比较）';
    }
    const path = String(src.source || '');
    if (path.indexOf('vector') < 0) {
      return '排序分 ' + src.score + '（关键词检索；这是名次不是相似度）';
    }
    return '融合排序分 ' + src.score + '（名次融合值，不是相似度）';
  }

  /**
   * 「这次没查到本地论文库」的提示行。
   *
   * 和 renderWebSearchSkipped 同一套做法，但**文案必须分情况**：
   * 「库里没有这篇」是正常结果，「库根本不存在」是故障 ——
   * 两者对用户意味着完全不同的下一步，混成一句话等于没说。
   */
  /**
   * @param {object}  payload  后端 `local_search` / SSE `local_search_status`
   * @param {Element} [host]   挂载点。默认流式宿主 `currentAiMsg`。
   *
   * ⚠ 2026-10-03 加 `host` 参数：同步路径（保存并重新生成、历史回放）
   *   没有 `currentAiMsg` —— 那条路上的消息是从落盘数据重新渲染的。
   *   原来这个函数硬绑 `currentAiMsg`，于是**同步路径的检索状态
   *   就算算出来了也没有任何地方能显示**。host 由调用方给，
   *   「有没有话说」的判据仍然只在后端一份（chat.py:needs_local_search_notice）。
   */
  function renderLocalSearchStatus(payload, host) {
    host = host || currentAiMsg;
    if (!host || !payload) return;
    const st = payload.state;
    // ⚠ 2026-10-02 接通：state 仍是 'ok' 但检索**过泛**的情况。
    //
    // 后端 `app/backend/chat.py` 的 retrieve_sources_detailed() 认真判过这件事
    // （本次全部 source 的 match 都是 diffuse 时置 status.diffuse / exact_hits /
    // reason），经 chat.py 的消息流发到前端 —— 原来却被下面这行早退整条丢弃：
    //     if (st === 'ok' || st === 'skipped') return;
    //
    // 后果是用户搜一个极常见的词，命中几乎全库，后端知道这次检索没有区分度，
    // 界面上却只显示 5 条来源 —— 用户以为这 5 条是筛过的。
    //
    // 「过泛」**不是失败**：检索确实成功了，来源要照常展示。
    // 所以它必须在这个早退**之前**单独放行，且绝不能渲染成「没找到 / 检索出错」。
    if (st === 'ok') {
      if (payload.pdf_table_lookup && typeof payload.pdf_table_lookup === 'object') {
        const lookup=payload.pdf_table_lookup;
        const numbers=xs => (Array.isArray(xs) ? xs : []).filter(n=>Number.isInteger(n)&&n>0&&n<1000).slice(0,8);
        const found=numbers(lookup.candidate_tables),missing=numbers(lookup.missing_tables);
        let text='PDF 表格取证：';
        if (found.length) text+='表 '+found.join('、')+' 有 PDF 坐标组织候选；';
        if (missing.length) text+='表 '+missing.join('、')+' 尚未投递坐标；';
        if (lookup.stop || lookup.state==='unavailable') text+='PDF 获取或解析受限；';
        text+='机器一致性不代表列含义已核实，未定位不代表论文没有表格。';
        const box=document.createElement('div');box.className='web-search-skip';
        box.innerHTML=`<span class="web-search-skip-text">📄 ${escapeHtml(text)}</span>`;host.appendChild(box);
      }
      if (payload.symbol_lookup && typeof payload.symbol_lookup === 'object') {
        const lookup = payload.symbol_lookup;
        const keys = values => (Array.isArray(values) ? values : []).filter(k =>
          typeof k === 'string' && /^(?:[A-Zα-ωΑ-Ω]|[A-Za-zα-ωΑ-Ω]_[A-Za-z0-9]+)$/.test(k) && k.length<=24).slice(0,8);
        const found = keys(lookup.candidate_keys), missing = keys(lookup.missing_keys);
        let text = '符号解释取证：';
        if (found.length) text += found.join('、')+' 有定义句式原文候选；';
        if (missing.length) text += '本轮未投递 '+missing.join('、')+' 的定义句式候选；';
        if (lookup.stop || lookup.state === 'unavailable') text += '查找受限；';
        text += '候选关联不代表含义或概率解释已核实；未定位不代表整篇论文未定义。';
        const box=document.createElement('div');box.className='web-search-skip';
        box.innerHTML=`<span class="web-search-skip-text">📚 ${escapeHtml(text)}</span>`;host.appendChild(box);
      }
      if (payload.study_lookup && typeof payload.study_lookup === 'object') {
        const lookup = payload.study_lookup;
        const numbers = xs => (Array.isArray(xs) ? xs : []).filter(n => Number.isInteger(n) && n>0 && n<1000).slice(0,8);
        const found = numbers(lookup.caption_tables), missing = numbers(lookup.missing_tables);
        let text = '实验与局限取证：';
        if (found.length) text += '表 '+found.join('、')+' 有标题原文候选；';
        if (missing.length) text += '尚未定位表 '+missing.join('、')+' 的标题；';
        if (lookup.limitations_requested) text += lookup.limitations_candidate ? '有作者局限声明候选；' : '尚未定位作者局限声明；';
        if (lookup.stop || lookup.state === 'unavailable') text += '查找受限；';
        text += '相邻文本不证明表内归属，图表布局、列映射和证据完整性仍需核对；未定位不代表论文没有说明。';
        const box = document.createElement('div');box.className='web-search-skip';
        box.innerHTML=`<span class="web-search-skip-text">📚 ${escapeHtml(text)}</span>`;host.appendChild(box);
      }
      if (payload.validation_scope_lookup && typeof payload.validation_scope_lookup === 'object') {
        const scope = payload.validation_scope_lookup;
        const labels={completion_status:'完成/占位状态',validation_object:'验证对象',external_evaluation:'外部/现实验证范围'};
        let text=scope.state === 'used' ? '已补充验证范围原文候选' :
          scope.state === 'already_present' ? '现有原文含验证范围线索' : '本轮未补到验证范围原文';
        const missing=(Array.isArray(scope.missing_cues) ? scope.missing_cues : []).filter(key =>
          typeof key==='string' && Object.prototype.hasOwnProperty.call(labels,key)).slice(0,3).map(key=>labels[key]);
        if (missing.length) text += '；尚缺线索：'+missing.join('、');
        text += '；须区分验证对象和完成状态，计划或TBD不当作已完成结果。';
        const box=document.createElement('div');box.className='web-search-skip';
        box.innerHTML=`<span class="web-search-skip-text">📚 ${escapeHtml(text)}</span>`;host.appendChild(box);
      }
      if (payload.method_lookup && typeof payload.method_lookup === 'object') {
        const lookup = payload.method_lookup;
        const labels = {procedure:'方法步骤',input:'输入处理',training:'训练或固定',conditions:'适用条件'};
        const names = values => (Array.isArray(values) ? values : []).filter(role =>
          typeof role === 'string' && Object.prototype.hasOwnProperty.call(labels,role)).slice(0,4).map(role => labels[role]);
        const candidates = names(lookup.candidate_roles), missing = names(lookup.missing_roles);
        const training = lookup.mode === 'training_details';
        let text = lookup.state === 'used' ? (training ? '训练细节定位：' : '方法正文定位：') : (training ? '训练细节定位受限：' : '方法正文定位受限：');
        text += candidates.length ? candidates.join('、')+' 有候选线索' : '本轮未定位方法正文线索';
        if (missing.length) text += '；尚缺线索：'+missing.join('、');
        const flow = lookup.process_lookup;
        if (flow && flow.basis === 'bounded_literal_stems_and_flow_cues') {
          const labels={observation_action:'观测到行动',state_flow:'观测与状态',action_validation:'无效动作',forecast_commit:'预测与提交',credit_assignment:'奖励归因',target_density:'目标分布',forward_fit:'前向拟合',candidate_sampling:'候选采样',fixed_items:'固定对象',actor_update_context:'本次更新条件',update_sequence:'后续更新步骤',critic_derivatives:'导数路径',multipliers:'乘子'};
          const missing=(Array.isArray(flow.missing_topics) ? flow.missing_topics : []).filter(key => typeof key==='string' && Object.prototype.hasOwnProperty.call(labels,key)).slice(0,13).map(key=>labels[key]);
          if (missing.length) text += '；本轮尚缺过程线索：'+missing.join('、');
          text += '；过程字词不证明环节顺序、固定条件或完整方法已核实';
        }
        const topics = lookup.training_lookup;
        if (training && topics && topics.basis === 'literal_window_cues') {
          const labels = {stages:'阶段与初始化',objectives:'训练目标',updates:'参数更新',gradient_routing:'梯度路径',fixed_items:'固定对象',deployment:'推理或部署'};
          const names = values => (Array.isArray(values) ? values : []).filter(topic => typeof topic === 'string' && Object.prototype.hasOwnProperty.call(labels,topic)).slice(0,6).map(topic => labels[topic]);
          const missing = names(topics.missing_topics);
          if (missing.length) text += '；本轮片段尚缺细节线索：'+missing.join('、');
          text += '；字词线索不证明训练状态或梯度语义已核实';
        }
        if (lookup.stop) text += '；查找受限';
        text += '。以下片段仍需核对是否完整；未定位不代表论文没有说明。';
        const box = document.createElement('div');box.className='web-search-skip';
        box.innerHTML=`<span class="web-search-skip-text">📚 ${escapeHtml(text)}</span>`;host.appendChild(box);
      }
      if (payload.overview_allocation && typeof payload.overview_allocation === 'object') {
        const allocation = payload.overview_allocation;
        let text = allocation.state === 'used' ? '概述已选取论文开篇原文。' :
          '概述结构段落未能完整定位，已保留现有片段。';
        if (Array.isArray(allocation.provided_roles) && allocation.provided_roles.includes('contribution')) {
          text += '已补充引言贡献原文候选。';
        }
        if (Array.isArray(allocation.provided_roles) && allocation.provided_roles.includes('limitations')) {
          text += '已补充作者局限原文候选。';
        }
        if (Array.isArray(allocation.missing_roles) && allocation.missing_roles.includes('limitations')) {
          text += '尚未定位到局限原文，这不代表论文没有局限。';
        }
        text += '回答的完整性与适用条件仍需核对。';
        const box = document.createElement('div');
        box.className = 'web-search-skip';
        const span = document.createElement('span');
        span.className = 'web-search-skip-text';
        span.textContent = '📚 ' + text;
        box.appendChild(span);
        host.appendChild(box);
      }
      const focus=payload.request_focus;
      let currentFocus=false;
      if(focus){
        const valid=focus.version===1&&focus.meaning_verified===false&&focus.state==='current'
          &&typeof focus.request_text==='string'&&focus.request_text.trim()&&Array.from(focus.request_text).length<=6000
          &&typeof focus.context_used==='boolean'
          &&(!payload.question_coverage || payload.question_coverage.request_text===focus.request_text);
        currentFocus=Boolean(valid);
        const box=document.createElement('div');box.className='web-search-skip';
        const text=valid?'当前请求优先，保留历史主题；原文是否回答本轮仍需核对。':'当前请求选段状态未知；主题检索原文仍可查看，覆盖未确认。';
        box.innerHTML='<span class="web-search-skip-text">📚 '+escapeHtml(text)+'</span>';host.appendChild(box);
      }
      if (payload.question_coverage) {
        const coverage = payload.question_coverage;
        const lookup = coverage.parameter_lookup;
        if (lookup && typeof lookup === 'object') {
          const matched = (Array.isArray(lookup.matched_keys) ? lookup.matched_keys : [])
            .filter(k => typeof k === 'string').slice(0, 8);
          const missing = (Array.isArray(lookup.missing_keys) ? lookup.missing_keys : [])
            .filter(k => typeof k === 'string').slice(0, 8);
          const box = document.createElement('div');
          box.className = 'web-search-skip';
          const parameterLabels = {agent_count:'智能体数量',task_steps:'任务步数',
            arena_dimensions:'场地尺寸',maximum_speed:'最大速度',tracking_probability:'追踪概率'};
          const parameterLabel = key => Object.prototype.hasOwnProperty.call(parameterLabels,key) ? parameterLabels[key] : key;
          let text = '参数名称/符号查找：' + (matched.length ? matched.map(parameterLabel).join('、') + ' 有候选片段' : '未找到参数原文候选');
          if (missing.length) text += '；' + missing.map(parameterLabel).join('、') + ' 尚缺依据';
          const missingConditions = (Array.isArray(lookup.missing_conditions) ? lookup.missing_conditions : [])
            .filter(r => r && typeof r.key === 'string' && ['pretraining', 'fine_tuning', 'unspecified_comparison'].includes(r.stage))
            .slice(0, 12).map(r => r.key + '/' + (r.stage === 'pretraining' ? '预训练' :
              r.stage === 'fine_tuning' ? '微调' : '未明确的比较阶段'));
          if (missingConditions.length) text += '；尚缺阶段：' + [...new Set(missingConditions)].join('、');
          if (lookup.state !== 'complete') text += '；查找未完成，已保留现有片段';
          text += '。候选值的适用条件仍需核对。';
          box.innerHTML = `<span class="web-search-skip-text">📚 ${escapeHtml(text)}</span>`;
          host.appendChild(box);
        }
        const formula = coverage.formula_lookup;
        if (formula && typeof formula === 'object') {
          const matched = (Array.isArray(formula.candidate_questions) ? formula.candidate_questions : [])
            .filter(n => Number.isInteger(n) && n > 0).slice(0, 3);
          const missing = (Array.isArray(formula.missing_questions) ? formula.missing_questions : [])
            .filter(n => Number.isInteger(n) && n > 0).slice(0, 3);
          let text = '公式查找：' + (matched.length ? '子问题 ' + matched.join('、') + ' 有数学表达式候选' : '本轮未找到可展示的数学表达式候选');
          if (missing.length) text += '；子问题 ' + missing.join('、') + ' 尚缺公式候选';
          const numbering=formula.equation_lookup;
          if (numbering && typeof numbering === 'object') {
            const numbers=rows => [...new Set((Array.isArray(rows) ? rows.slice(0,3) : []).flatMap(row =>
              row && Array.isArray(row.numbers) ? row.numbers.slice(0,8).filter(n => Number.isInteger(n) && n>0 && n<1000) : []))].slice(0,8);
            const located=numbers(numbering.candidate), absent=numbers(numbering.missing);
            if (located.length) text += '；字面公式号候选：'+located.join('、');
            if (absent.length) text += '；尚缺公式号：'+absent.join('、');
          }
          if (formula.state !== 'complete') text += '；查找受限，已保留现有片段';
          text += '。仍需核对完整原式和适用上下文；未命中不表示论文没有公式。';
          const box = document.createElement('div');
          box.className = 'web-search-skip';
          box.innerHTML = `<span class="web-search-skip-text">📚 ${escapeHtml(text)}</span>`;
          host.appendChild(box);
        }
        const total = Number(coverage.questions);
        const searched = Number(coverage.searched);
        if (Number.isInteger(total) && total > 1 && Number.isInteger(searched) && searched >= 0) {
          const box = document.createElement('div');
          box.className = 'web-search-skip';
          const candidates = Array.isArray(coverage.candidate_questions)
            ? new Set(coverage.candidate_questions.filter(n => Number.isInteger(n) && n > 0 && n <= total)).size : 0;
          const text = coverage.state === 'partial'
            ? `子问题检索完成 ${searched}/${total}，已保留现有原文；其余需继续核查。`
            : `已检索 ${total} 个子问题，候选原文关联 ${candidates}/${total}；仍需核对是否回答问题。`;
          box.innerHTML = `<span class="web-search-skip-text">📚 ${escapeHtml(text)}</span>`;
          host.appendChild(box);
        }
        if (coverage.request_parts_version!==undefined || coverage.request_parts!==undefined) {
          const raw=typeof coverage.request_text==='string'?Array.from(coverage.request_text):null;
          const parts=coverage.request_parts, omitted=coverage.request_parts_omitted;
          let valid=coverage.request_parts_version===1&&coverage.answer_coverage_verified===false&&raw&&raw.length>0&&raw.length<=6000
            &&Number.isInteger(coverage.questions)&&total>0&&Array.isArray(parts)&&parts.length>0&&parts.length<=16
            &&Number.isInteger(omitted)&&omitted>=0&&parts.length+omitted===total;
          if(valid) valid=parts.every((part,i)=>part&&part.id===i+1&&['question','trailing_request','whole_request'].includes(part.kind)
            &&typeof part.text==='string'&&Array.isArray(part.span)&&part.span.length===2&&part.span.every(Number.isInteger)
            &&part.span[0]>=0&&part.span[0]<part.span[1]&&part.span[1]<=raw.length
            &&(!i||parts[i-1].span[1]<=part.span[0])&&raw.slice(...part.span).join('')===part.text);
          if(!valid || total>1) {
            const details=document.createElement(valid?'details':'div');
            details.className='web-search-skip reading-request-parts';
            if(!valid) details.innerHTML='<span class="web-search-skip-text">本轮请求拆分记录无法与检索输入绑定，状态未知。</span>';
            else {
              const linked=new Set((Array.isArray(coverage.candidate_questions)?coverage.candidate_questions:[]).filter(n=>Number.isInteger(n)&&n>0&&n<=total));
              details.innerHTML='<summary>本轮检索所用请求（'+total+'项）</summary><ol>'+parts.map(part=>
                '<li>'+escapeHtml(part.text)+'<br><small>'+(linked.has(part.id)?'有候选原文关联，仍需核对':'未记录逐项候选关联，需核对原文；不代表论文没有')+'</small></li>').join('')+'</ol>'
                +(omitted?'<p>另有'+omitted+'项未在此展开，未处理部分仍需核对。</p>':'')
                +(currentFocus?'<p>列表按当前请求拆分；候选不证明回答完整或正确。</p>':'<p>检索输入可能含追问上下文；这不是回答覆盖率或正确性结论。</p>');
            }
            host.appendChild(details);
          }
        }
      }
      if (payload.semantic_degraded) {
        const box = document.createElement('div');
        box.className = 'web-search-skip';
        box.innerHTML = `<span class="web-search-skip-text">📚 ${escapeHtml(
          String(payload.semantic_degraded))}</span>`;
        host.appendChild(box);
      }
      // ⚠⚠ D27（2026-10-22 补）：**向量腿剔了几个不可读的候选** —— 界面必须说得出。
      //
      // ⚖ 后端 `semantic_status` 里有 `dropped_unreadable`（剔了几条：标题碎片/空块）
      //   与 `gate_relaxed`（剔到空 ⇒ 放行了剔之前那份，否则整次检索会归零）。
      //   ⚠⚠ 只说「向量腿 ok」只说了**一半** ⇒ 用户以为拿到的全是筛过的正文
      //   ⇒ ⇒ 而 `gate_relaxed` 那一档更要说清楚：**给的是短块，不是筛过的正文**。
      // ⚖⚠ 不许把它说成「检索失败」⇒ 它**成功返回了**（state 仍是 used）。
      const sem = payload.semantic && typeof payload.semantic === 'object' ? payload.semantic : null;
      if (sem) {
        const dropped = Number(sem.dropped_unreadable);
        const relaxed = sem.gate_relaxed === true;
        let msg = '';
        if (relaxed) {
          msg = '向量腿的候选全是不可读的短块，已放行（否则会一条都不剩）';
        } else if (Number.isInteger(dropped) && dropped > 0) {
          msg = '向量腿剔掉了 ' + dropped + ' 个不可读的候选（小节标题碎片/空块）';
        }
        if (msg) {
          const box = document.createElement('div');
          box.className = 'web-search-skip';
          box.innerHTML = `<span class="web-search-skip-text">🔎 ${escapeHtml(msg)}</span>`;
          host.appendChild(box);
        }
      }
      // ★ 单篇作用域的降级（2026-10-03）：作用域内没定位到段落，
      //   退回该篇开篇。state 仍是 ok（结果确实返回了），所以它和 diffuse
      //   一样必须在这个早退**之前**单独放行 ——
      //   否则用户看到的就是"4 段原文"配一句自信的总结，
      //   而那 4 段是**按位置**取的、根本没回答他的问题。
      //   这是本项目第 5 次「载荷算对了但从没被投递」。
      if (payload.scoped_exhausted) {
        // 这一篇的可读片段已经全部走完了。state 仍是 ok，所以和上面那条
        // 一样必须在这个早退**之前**放行 —— 否则用户只看到"没有来源"。
        const box = document.createElement('div');
        box.className = 'web-search-skip';
        box.innerHTML =
          `<span class="web-search-skip-text">📄 ${escapeHtml(
            String(payload.reason || '这一篇的可读片段已经全部看过了。'))}</span>` +
          (payload.hint
            ? `<span class="web-search-skip-hint">${escapeHtml(payload.hint)}</span>`
            : '');
        host.appendChild(box);
      }
      if (payload.scoped_fallback) {
        const box = document.createElement('div');
        box.className = 'web-search-skip';
        const why = String(payload.reason || '').trim()
          || '在这一篇里没找到与问题对应的段落，下面给的是该论文的开篇';
        box.innerHTML =
          `<span class="web-search-skip-text">📄 ${escapeHtml(why)}</span>` +
          `<span class="web-search-skip-hint">` +
          `想定位到具体段落，可以在问题里带上论文里的原词` +
          `（方法名、模型名、章节名）</span>`;
        // ⚠⚠ 2026-10-03 补：把上面那句「章节名」**真的列出来**。
        //
        //   建议一直都在，却从不告诉用户那些词是什么 —— 用户被建议
        //   「带上章节名」，却得自己退出对话去翻目录。而
        //   「这篇的结论是什么」恰恰是读论文时最常问的一句。
        //
        //   ⚠ 这份列表与 `GET /api/papers/{id}` 的 `sections`、
        //     与「按小节浏览」导航**是同一份**（后端同用
        //     `core.sections.is_plausible_section_name` + `MIN(seq)` 顺序）。
        //     刻意**不**在这里再过一道自定义过滤：那样这张列表会与
        //     导航里的对不上，而用户分不清是「这里没列」还是
        //     「那一节真不存在」—— 那正是本项目在治的一类含糊。
        //     要改过滤就**同时**改两处（记在 `is_plausible_section_name`）。
        const secs = Array.isArray(payload.scoped_sections)
          ? payload.scoped_sections.filter(Boolean) : [];
        if (secs.length) {
          const total = Number(payload.scoped_sections_total) || secs.length;
          const more = total > secs.length
            ? `（还有 ${total - secs.length} 个没列出）` : '';
          const label = document.createElement('span');
          label.className = 'web-search-skip-hint';
          label.textContent =
            '这篇的小节（和「按小节浏览」是同一份）：';
          box.appendChild(label);
          appendSectionChips(box, secs, more, payload);
        }
        host.appendChild(box);
      }
      if (Array.isArray(payload.scope_papers) && payload.scope_papers.length > 1) {
        // ★ 多篇横向对比（2026-10-04）：系统在**问题里**认出了用户点的
        //   2~4 篇论文 id，于是把检索限定在那几篇。
        //
        //   ⚠ 这是**替用户做的判断**，哪怕有 100% 的把握（id 能不能在库里
        //   查到是确定的）。不渲染这一条，用户就无法区分
        //   「按我点的两篇找的」与「全库按相关度找的，恰好这两篇分高」——
        //   改之前正是后者：4 段全部来自另外 4 篇，界面显示「4 条来源」。
        const ids = payload.scope_papers.map(x => String(x || '')).filter(Boolean);
        const miss = (Array.isArray(payload.scope_papers_missed)
          ? payload.scope_papers_missed : []).map(x => String(x || '')).filter(Boolean);
        const pad = (Array.isArray(payload.scope_papers_padded)
          ? payload.scope_papers_padded : []).map(x => String(x || '')).filter(Boolean);
        const box = document.createElement('div');
        box.className = 'web-search-skip';
        let html =
          `<span class="web-search-skip-text">📚 这次只在你点的 ${ids.length} 篇里找` +
          escapeHtml(ids.join(' · ')) + '</span>';
        if (miss.length) {
          // ⚠ 哪几篇没找到、给的是不是它的开篇，必须说清。
          //   只说「其中某一篇没找到」而不说给的是什么 ⇒ 用户以为
          //   看到的就是那一篇的内容。
          html += `<span class="web-search-skip-hint">` +
            escapeHtml(miss.join('、')) + ' 这一轮没找到对应段落' +
            (pad.length
              ? '（已用它们各自的开篇补上，不是按问题定位的段落）'
              : '，下面没有它们的内容') + '</span>';
        }
        box.innerHTML = html;
        host.appendChild(box);
      }
      if (Array.isArray(payload.scope_papers_unknown)
          && payload.scope_papers_unknown.length) {
        // ⚠ 问题里点了、**库里根本没有**的 id。静默丢掉 =
        //   用户以为系统看过了。
        const box = document.createElement('div');
        box.className = 'web-search-skip';
        box.innerHTML =
          `<span class="web-search-skip-text">📚 你点到的 ${escapeHtml(
            payload.scope_papers_unknown.join('、'))} 不在本地论文库里</span>` +
          `<span class="web-search-skip-hint">` +
          `先导入这一篇才能就它提问；也可以把 id 从问题里去掉，改为全库检索</span>`;
        host.appendChild(box);
      }
      if (payload.scoped_section_fallback) {
        // ★ 小节级降级（2026-10-04）：你选的那一节里没匹配上，
        //   下面给的是**这一节**的开头（不是整篇开篇）。
        //   ⚠ 单独一条分支，不并进上面的 `scoped_fallback`：
        //   两者的内容不同（「这一节」vs「整篇」），合并渲染等于
        //   把「只搜了这一节」说成「搜了整篇」—— 用户会以为整篇都搜过了，
        //   包括他正在读的那一节。而他选小节正是为了只看那一节。
        //   ⚠ 同样**不加** local-status-broken：库是好的，
        //   检索也是成功的，只是没匹配上。
        const box = document.createElement('div');
        box.className = 'web-search-skip';
        box.innerHTML =
          `<span class="web-search-skip-text">📄 ${escapeHtml(
            String(payload.reason
              || '在你正在读的这一节里没找到与问题对应的段落，下面给的是这一节的开头。'))}</span>` +
          (payload.hint
            ? `<span class="web-search-skip-hint">${escapeHtml(payload.hint)}</span>`
            : '');
        host.appendChild(box);
      }
      if (payload.scoped_named_section) {
        // ★ 「按小节名定位到标准结构那一节」（2026-10-04）。
        //   后端对「这篇用了什么方法」这类问句，会在这一篇里找一个字面
        //   叫 Method/Approach 的小节，取**那一节的内容**。
        //   ⚠ 措辞必须说「定位到」而不是「找到了相关内容」——
        //     这不是检索命中，是按论文结构做的判断。不说出来就是在
        //     声称一次没有发生的检索。
        //   ⚠ 刻意**不加** local-status-broken 告警色：库一切正常。
        const box = document.createElement('div');
        box.className = 'web-search-skip';
        box.innerHTML =
          `<span class="web-search-skip-text">📖 ${escapeHtml(
            String(payload.reason
              || '下面给的是这一篇对应小节的内容。'))}</span>` +
          (payload.hint
            ? `<span class="web-search-skip-hint">${escapeHtml(payload.hint)}</span>`
            : '');
        host.appendChild(box);
      }
      if (payload.scoped_overview) {
        // ★ 「你问的就是整篇」——**不是**降级（2026-10-03）。
        //   后端对「这篇讲了什么 / 摘要 / 总结一下 / 这篇的贡献是什么」
        //   退回开篇时打的是这个标记，因为开篇**恰恰就是答案**
        //   （摘要和贡献本来就写在摘要和引言里）。
        //   实测旧行为：这些提问全部 fallback=True，界面反复告诉用户
        //   「没找到与问题对应的段落」—— 系统完全正常却被说成故障。
        //   ⚠ 刻意**不加** local-status-broken 告警色：那是给「库坏了」的。
        const box = document.createElement('div');
        box.className = 'web-search-skip';
        box.innerHTML =
          `<span class="web-search-skip-text">📄 ${escapeHtml(
            String(payload.reason || '下面给的是这篇的开篇（标题/摘要/引言）。'))}</span>` +
          (payload.hint
            ? `<span class="web-search-skip-hint">${escapeHtml(payload.hint)}</span>`
            : '');
        host.appendChild(box);
      }
      if (payload.diffuse) {
        // 主文案直接用后端给的 reason（精确命中数就在这句话里面）。
        // **不在前端自己拼「精确命中 N 块」** —— 那是后端的口径，
        // 前端再格式化一遍就多一处会跟后端漂移的地方。
        // reason 缺失时才用兜底文案，兜底里**不含任何数字**（没有就是没有，不编）。
        const why = String(payload.reason || '').trim()
          || '本次查询的词在库里过于常见，命中很多但不具区分度';
        const box = document.createElement('div');
        // 复用 web-search-skip 的样式，但**不加** local-status-broken ——
        // 那个告警色是给「库坏了」用的；这里检索是成功的，只是结果没筛选力，
        // 混成同一种红会让用户以为检索失败。
        box.className = 'web-search-skip';
        box.innerHTML =
          `<span class="web-search-skip-text">📚 本次检索没有筛选力（${escapeHtml(why)}）</span>` +
          `<span class="web-search-skip-hint">可以换更具体的关键词重试` +
          `（加上方法名、模型名、年份等限定词）</span>`;
        host.appendChild(box);
      }
      // ★ 中→英桥接（2026-10-06）。论文库几乎全是英文，用户用中文提问时
      //   检索器会把中文术语换成英文一起检索 —— 那是「悄悄替用户做了一件事」。
      //
      //   ⚠⚠ 改之前聊天这条路**根本没有这个字段**：payload 没有
      //   （`retrieve_sources_detailed` 的 status 只有 8 个键）、
      //   投递闸门没挂（`needs_local_search_notice`）、
      //   前端也没有这一支 —— 三处全缺。
      //   `/api/search` 那条路 2026-10-02 就补上了（`papers.js` 的
      //   `lib.zh_bridge` 角标），唯独聊天这条路没跟上。
      //   ⇒ 用户打中文、拿到一批英文论文、界面上零解释。
      //
      //   ⚠ 措辞**中性**：它不是降级、不是故障、也不是「放宽」。
      //     原查询仍然保留、中文支路也照发，英文只是**多**发了一条。
      //     所以复用 web-search-skip 的样式但**不加** local-status-broken
      //     —— 那个告警色是给「库坏了」用的。
      if (payload.zh_bridge) {
        const box = document.createElement('div');
        box.className = 'web-search-skip';
        box.innerHTML =
          `<span class="web-search-skip-text">📚 已按英文检索：${escapeHtml(
            String(payload.zh_bridge))}</span>` +
          `<span class="web-search-skip-hint">` +
          `论文库几乎全是英文，所以把你问题里的中文术语换成了英文一起搜` +
          `（你的原问题仍然保留）</span>`;
        host.appendChild(box);
      }
      return;
    }
    // skipped 是「这次压根没检索」，与「检索了但太泛」语义不同，不混
    if (st === 'skipped') return;
    // ⚠⚠ 2026-10-04：新增两个作用域状态，**每个都必须有自己的文案**。
    //   原来这个 map 查不到就落 `|| '本地论文库检索未成功'` ——
    //   后端加一个状态值而前端没跟上时，那句话**不算谎报但没用**：
    //   用户既不知道是「那篇不在库里」还是「那篇没有文字层」，
    //   也不知道下一步该干什么。⇒ 状态与文案必须**成对**加。
    //
    //   `scope_missing` / `scope_no_text` **刻意不进 broken**：
    //   库本身是好的，错的是「问的那一篇」。
    //   染成告警色会让用户去查自己的论文库 —— 而他的库完全正常。
    const broken = (st === 'no_db' || st === 'no_index' || st === 'error');
    const label = {
      no_db: '本地论文库不存在',
      no_index: '本地论文库是空的',
      error: '本地论文库检索出错',
      empty: '本地论文库已检索，没有命中',
      scope_missing: '你问的这一篇不在库里',
      scope_no_text: '这一篇读不出正文',
      // ⚠ 与上面两个同族但**更轻**：论文在、正文也在，
      //   错的只是「你指的那个小节名」（论文重导过 / 会话恢复的是旧名）。
      // ⇒ 同样不进 broken：去查论文库是白跑一趟，库完全正常。
      section_missing: '这一篇里没有这一节',
    }[st] || '本地论文库检索未成功';
    // ⚠ `empty` 的 label 与后端 `reason` **逐字相同**。
    //   原来两句都会渲染出来 ⇒ 界面上是
    //   「📚 本地论文库已检索，没有命中（本地论文库已检索，没有命中）」，
    //   同一句话说两遍。同文案时只留一遍。
    const detail = String(payload.reason || '').trim();
    const showDetail = detail && detail !== label;
    const box = document.createElement('div');
    box.className = 'web-search-skip' + (broken ? ' local-status-broken' : '');
    box.innerHTML =
      `<span class="web-search-skip-text">📚 ${escapeHtml(label)}` +
      `${showDetail ? '（' + escapeHtml(detail) + '）' : ''}</span>` +
      (payload.hint
        ? `<span class="web-search-skip-hint">${escapeHtml(payload.hint)}</span>`
        : '');
    host.appendChild(box);
  }

  /** 「只看 CCF A」是否开着（会话级，默认关）。 */
  function ccfOnlyEnabled() {
    return document.getElementById('ccf-only-toggle')?.dataset.on === '1';
  }

  /**
   * 一条结果的 CCF 徽章文案。**纯函数** —— 判据直接 node 执行它。
   *
   * ⚠ 措辞必须分清两件不同的事：
   *   · 依据是出版方/索引方登记（journal_ref / OpenAlex / Crossref）
   *     → 就是「发表于该刊/该会」
   *   · 依据是 arXiv 上作者自己写的 comment（多半是「已录用」）
   *     → **不能说「发表于」**，那是见刊之后才成立的事
   *   一律写成「发表于」就是把「已录用」说成「已发表」。
   *
   * ⚠ 没识别出（ccf 为 null）时返回空串，**不是**「非 A 类」——
   *   识别不出只说明没有依据，见 ccf_a_only 的 docstring。
   */
  function ccfBadgeText(ccf) {
    if (!ccf || !ccf.venue) return '';
    const kindLabel = ccf.kind === '期刊' ? '期刊' : '会议';
    let t = `CCF A 类${kindLabel} · ${ccf.venue}`;
    if (ccf.from_field === 'comment') t += '（依据：arXiv 作者自述已录用）';
    return t;
  }

  /** 徽章的 HTML（含转义）。没有徽章就返回空串，不留空标签。 */
  function ccfBadgeHtml(ccf) {
    const t = ccfBadgeText(ccf);
    if (!t) return '';
    const cls = ccf.from_field === 'comment' ? 'ccf-badge selfreported' : 'ccf-badge';
    return `<span class="${cls}">${escapeHtml(t)}</span>`;
  }

  /**
   * 结果块底部那一行「CCF 判定说明 / 过滤掉了多少」。
   * 纯函数。返回 '' 表示这一轮没什么要说的（没开过滤、也没法说清依据）。
   */
  function ccfFilterLine(payload) {
    const dropped = Number(payload && payload.ccf_filtered_out || 0);
    const parts = [];
    if (dropped > 0) {
      parts.push(`已过滤掉 ${dropped} 条未识别出 CCF A 类的结果` +
        `（识别不出不等于不是 A 类，只是没有依据）`);
    }
    const note = String((payload && payload.ccf_note) || '').trim();
    if (note) parts.push(note);
    return parts.join(' · ');
  }

  function syncCcfToggle() {
    const box = document.getElementById('ccf-only-toggle');
    if (!box) return;
    const on = ccfOnlyEnabled();
    box.classList.toggle('on', on);
    box.classList.toggle('from-settings', false);
    const wsOn = _webSearchEnabled();
    box.title = !wsOn
      ? '当前没开联网搜索，这个过滤无从谈起 —— 先打开 🌐 联网'
      : (on
        ? '只看 CCF A 类：结果里只保留能识别出 A 类会议/期刊的'
        : '未开启：结果里照常显示，并给能识别的条目打 CCF A 徽章');
  }

  function toggleCcfOnly() {
    const box = document.getElementById('ccf-only-toggle');
    if (!box) return;
    box.dataset.on = box.dataset.on === '1' ? '0' : '1';
    syncCcfToggle();
  }

  /** 在助手气泡上方插入联网搜索结果块 */
  function renderWebSearchBlock(payload, targetHost) {
    const host = targetHost || currentAiMsg;
    if (!host) return;
    const list = payload.results || [];
    if (!list.length) return;
    const box = document.createElement('div');
    box.className = 'web-search-block';
    const items = list.map((r, i) =>
      `<li><a href="${escapeHtml(r.url || '#')}" target="_blank" rel="noopener">` +
      `${escapeHtml(String(i + 1))}. ${escapeHtml(r.title || r.url || '')}</a>` +
      (r.source ? `<span class="web-search-tag">${escapeHtml(r.source)}</span>` : '') +
      ccfBadgeHtml(r.ccf) +
      `<div class="web-search-url">${escapeHtml(r.url || '')}</div>` +
      (r.snippet ? `<div class="web-search-snip">${escapeHtml(r.snippet)}</div>` : '') +
      `</li>`).join('');
    // 耗时一并显示：arXiv 冷启动可能要几秒，不标出来用户只会以为卡死了
    const ms = Number(payload.total_ms || 0);
    // 「10 条里只剩 2 条」如果不说，用户会以为只搜到 2 篇
    const dropped = Number(payload.ccf_filtered_out || 0);
    const filterLine = ccfFilterLine(payload);
    const blogOnly = payload.provider === 'blog_cache';
    const heading = blogOnly ? '本地科研博客' : '🌐 联网搜索';
    // 默认**折叠**：arXiv 一次能回 5 篇带长摘要，铺开会把模型正文挤出屏幕。
    // 用户点标题行才展开 —— 与思考块同一个交互心智。
    box.innerHTML =
      `<details class="web-search-details">` +
      `<summary>${heading} · ${escapeHtml(payload.query || '')}` +
      `${payload.provider && !blogOnly ? ` · 来源 ${escapeHtml(payload.provider)}` : ''}` +
      `${ms ? ` · ${ms}ms` : ''}` +
      `<span class="web-search-count">${list.length} 条` +
      `${dropped ? `（另有 ${dropped} 条未识别出 CCF A 类）` : ''}</span></summary>` +
      `<div class="web-search-body">` +
      (payload.query_note ? `<small>${escapeHtml(payload.query_note)}</small>` : '') +
      `<ol class="web-search-list">${items}</ol>` +
      (filterLine ? `<div class="web-search-ccfnote">${escapeHtml(filterLine)}</div>` : '') +
      `</div>` +
      `</details>`;
    host.insertBefore(box, host.firstChild);
    if (!targetHost) scrollToBottom();
  }

  /** 搜索失败：如实告诉用户，不静默 */
  function renderWebSearchWarning(payload) {
    const host = currentAiMsg;
    if (!host) return;
    const box = document.createElement('div');
    box.className = 'web-search-block warn';
    // hint 是后端已经准备好的修复指引（哪个 Key 没配、哪个环境变量没设）。
    // 它与 web_search_skipped 的 hint 是同个契约，两条失败路径得一致——
    // 只说「失败了」而不说怎么修，用户还要自己猜缺了什么。
    var hint = String((payload && payload.hint) || '').trim();
    var hintHtml = hint
      ? '<div class="web-search-hint">🛠️ ' + escapeHtml(hint) + '</div>'
      : '';
    box.innerHTML =
      '<details class="web-search-warn-details">' +
      '<summary class="web-search-head">🌐 联网搜索未成功<span class="web-search-warn-toggle">查看详情</span></summary>' +
      '<div class="web-search-err">' + escapeHtml((payload && payload.error) || '未知原因') + '</div>' +
      hintHtml + '</details>';
    // ⚠⚠ 2026-10-04 补：原来这里**到此为止** —— box 建好了、innerHTML 设好了，
    //   然后**从来没进过 DOM**。
    //
    //   ⇒ 联网搜索失败在界面上**一个字都不显示**：用户不知道搜失败了，
    //     也不知道缺哪个 Key，答案却照常生成。
    //     检索腿掉了而界面一片正常 —— 这正是本项目反复治的那族失效。
    //
    //   为什么一直没暴露：`web_search_started.test.mjs` 只断**分发分支存在**
    //   （`branchOf('web_search_warning').length > 0`），
    //   而那个分支确实调了这个函数 —— 断的是**投递**，判据查的是**分发**。
    //   ⇒ 本次补两条真装置判据，并把本函数导出（原先只有
    //     `renderWebSearchSkipped` 是导出的，判据连碰都碰不到它）。
    //
    //   位置对齐同族的 `renderWebSearchBlock`（:1644 `insertBefore(... firstChild)`）：
    //   搜索相关内容一律在气泡**顶部**，模型正文随后到达时排在它下面。
    //   ⚠ 不调 scrollToBottom() —— 那会把用户从刚出现的提示上拽走。
    host.insertBefore(box, host.firstChild);
  }

  // ── Ultra 档：工作流自动路由（可观察，不是黑盒） ──
  //
  // 为什么必须渲染出来：自动编排如果只在后台悄悄发生，用户既不知道为什么
  // 这次变慢了，也关不掉。所以"判了什么、为什么这么判"要写在气泡里。

  /** 路由判断结果：走 / 不走，都显示 */
  /** 参数来源的中文标签。key 与 workflows/compose.py 的 SRC_* 一一对应。 */
  const WF_PARAM_SOURCE = {
    model: '模型填写',
    default: '默认值',
    user: '你改的',
    missing: '未提供',
  };

  /** 渲染编排卡的参数区（可见性：后端算好的参数不该被丢在看不见的地方） */
  function renderWorkflowParams(items, opts) {
    if (!Array.isArray(items) || !items.length) return '';
    const editable = !!(opts && opts.editable);
    const rows = items.map(function (it) {
      const label = escapeHtml(String(it.label || it.key || ''));
      // 取值可能含尖括号（用户填的主题、路径），一律转义
      const raw = it.value == null ? '' : String(it.value);
      const value = escapeHtml(raw);
      const key = escapeHtml(String(it.key || ''));
      const src = WF_PARAM_SOURCE[it.source] || '默认值';
      // 待确认时给输入框：看得见还不够，用户得能改
      const cell = editable
        ? `<input class="wf-param-input" data-key="${key}" data-original="${value}" value="${value}" />`
        : `<span class="wf-param-value">${value}</span>`;
      return '<div class="wf-param-row">' +
        `<span class="wf-param-label">${label}</span>` +
        cell +
        `<span class="wf-param-src wf-param-src-${escapeHtml(String(it.source || 'default'))}">${escapeHtml(src)}</span>` +
        '</div>';
    }).join('');
    return '<div class="wf-param-list">' + rows + '</div>';
  }

  /** 工作流 API 端点。chat.js 没有自己的 API 对象，从这里单列一份。 */
  const API = window.__WF_API__ || {
    confirm: '/api/workflows/confirm',
  };

  /** 挂起中的计划：plan_id -> {root, overrides}。确认后清掉。 */
  const _wfPending = new Map();

  /**
   * 收集用户在参数区里改过的值。
   *
   * 刻意**只收集改过的**：没动过的字段不上报。让后端拿计划里的原值，
   * 避免"前端把原值回传一遍"和"用户真的改了"这两种情况无法区分 ——
   * 那会让来源标注（模型填的 / 默认值 / 你改的）说谎。
   */
  function collectWorkflowOverrides(root) {
    const out = {};
    if (!root) return out;
    root.querySelectorAll('.wf-param-input').forEach(function (el) {
      const key = el.getAttribute('data-key');
      if (!key) return;
      const original = el.getAttribute('data-original');
      const v = el.value;
      // 变了才上报；空值按"没填"处理，不覆盖成空串
      if (v !== '' && v !== original) out[key] = v;
    });
    return out;
  }

  /** 确认执行挂起的工作流计划 */
  async function confirmWorkflowPlan(planId, root) {
    const overrides = collectWorkflowOverrides(root);
    let resp;
    try {
      resp = await fetch(API.confirm, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ plan_id: planId, overrides: overrides, async: true,
          run_id: root && root.getAttribute('data-run-id') || undefined }),
      });
    } catch (e) {
      return { status: 'error', error: '确认请求失败：' + e };
    }
    let data = {};
    try { data = await resp.json(); } catch (e) { /* 非 JSON 响应 */ }
    // 确认即消费：无论成功失败都把这条计划从本地移除
    _wfPending.delete(planId);
    if (!resp.ok || !data || !data.status) return {
      status: 'error', error: data.error || data.detail || '确认响应无法判读',
    };
    return data;
  }

  /**
   * workflow_hold 的兜底渲染。
   *
   * 只在「挂起卡还不存在」时渲染一次：正常顺序下 workflow_routing 已经
   * 画过卡了（带参数 + 确认按钮），这里再画一遍会出现两张卡。
   */
  function renderWorkflowHold(payload) {
    const host = currentAiMsg;
    if (!host) return;
    const planId = String(payload.plan_id || '');
    if (!planId) return;
    // 已有同一 plan 的卡就不重复画
    if (host.querySelector('.wf-route-block[data-plan-id="' + planId + '"]')) {
      return;
    }
    // 若已有编排卡（只是缺 plan_id 标记），给它补上标记即可，不重画
    const existing = host.querySelector('.wf-route-block');
    if (existing) {
      existing.setAttribute('data-plan-id', planId);
      return;
    }
    const box = document.createElement('div');
    box.className = 'wf-route-block';
    box.setAttribute('data-plan-id', planId);
    const name = escapeHtml(String(payload.name || ''));
    const reason = escapeHtml(String(payload.reason || '参数需要确认'));
    box.innerHTML =
      '<div class="wf-route-head">⏸ 工作流待确认 · ' + name + '</div>' +
      '<div class="wf-route-why">' + reason + '</div>';
    host.insertBefore(box, host.firstChild);
  }

  function renderWorkflowRouting(payload, host = currentAiMsg) {
    if (!host) return;
    const old = host.querySelector('.wf-route-block');
    if (old && old.parentNode) old.parentNode.removeChild(old);

    const box = document.createElement('div');
    box.className = 'wf-route-block';
    // 打上 plan_id 标记：workflow_hold 事件靠它判断"是不是同一张卡"，
    // 没有它就会重画一张，出现两张重复的卡。
    if (payload.plan_id) box.setAttribute('data-plan-id', String(payload.plan_id));
    if (payload.run_id) box.setAttribute('data-run-id', String(payload.run_id));
    const head = payload.awaiting_confirm
      ? `⏸ 工作流待确认 · ${escapeHtml(payload.name || '')}`
      : payload.use_workflow
      ? `🧩 已编排工作流 · ${escapeHtml(payload.name || '')}`
      : '🧩 本次未走工作流编排';
    // 不走的原因比走的更重要 —— 那是用户问"为什么它没帮我检索"的答案
    let why = payload.use_workflow
      ? (payload.reason || '')
      : (payload.fallback || payload.reason || '');
    // 模型编了一个不存在的模板名时，名字只存在于这个字段。
    // 不显示的话「模型幻觉了」和「压根没匹配上」在界面上完全一样，
    // 排查时无从下手 —— 而这个名字恰恰是唯一线索。
    if (payload.hallucinated_name) {
      why += `（模型给的名字是「${payload.hallucinated_name}」，可手动换一个）`;
    }
    const conf = payload.confidence != null
      ? `置信度 ${Number(payload.confidence).toFixed(2)}` : '';
    // 低置信度时明确提示确认，别让用户以为跑完就一定对
    const awaiting = !!payload.awaiting_confirm;
    const confirm = awaiting
      ? '<div class="wf-route-warn">参数需要你确认，确认后才会执行</div>'
      : '';
    // 没走编排时绝不画参数区 —— 画了就是误导
    const params = payload.use_workflow || payload.items
      ? renderWorkflowParams(payload.items || [], { editable: awaiting })
      : '';
    if (!payload.use_workflow && !awaiting && !payload.hallucinated_name && !payload.hold_error) {
      box.className += ' wf-route-block--quiet';
      const detail = escapeHtml([why, conf].filter(Boolean).join(' · ')) || '没有提供编排依据';
      box.innerHTML = '<details class="wf-route-quiet">' +
        '<summary class="wf-route-head">本次未走工作流编排</summary>' +
        `<div class="wf-route-why">${detail}</div>${params}</details>`;
      host.insertBefore(box, host.firstChild);
      return;
    }
    // 确认按钮：挂起状态下才有。plan_id 缺失就不画 —— 画个点不动的
    // 按钮比不画更糟，用户会以为功能坏了。
    const confirmBtn = (awaiting && payload.plan_id)
      ? '<button class="wf-confirm-btn" data-plan-id="'
        + escapeHtml(String(payload.plan_id)) + '">用这些参数运行</button>'
      : '';
    box.innerHTML =
      `<div class="wf-route-head">${head}${conf ? ' · ' + conf : ''}</div>` +
      (why ? `<div class="wf-route-why">${escapeHtml(why)}</div>` : '') +
      (payload.hold_error ? `<div class="wf-route-warn">确认机制不可用：${escapeHtml(payload.hold_error)}</div>` : '') +
      confirm + params + confirmBtn;
    // 事件委托：卡片是 innerHTML 塞进去的，绑定要落在容器上
    const btn = box.querySelector('.wf-confirm-btn');
    if (btn) {
      _wfPending.set(String(payload.plan_id), {
        root: box, overrides: {},
      });
      btn.addEventListener('click', async function () {
        btn.disabled = true;
        btn.textContent = '运行中…';
        const r = await confirmWorkflowPlan(String(payload.plan_id), box);
        btn.textContent = r.status === 'error' ? '运行失败' : '已提交';
        if (!['accepted', 'ok', 'partial', 'failed', 'interrupted'].includes(r.status)) {
          // 失败原因必须显示，不能只把按钮变灰
          const err = document.createElement('div');
          err.className = 'wf-route-warn';
          err.textContent = r.error || '工作流未提交，响应无法判读';
          box.appendChild(err);
        } else {
          const snapshot = r.result || (r.status === 'accepted'
            ? { ...r, status: 'pending', steps: [] } : r);
          renderWorkflowResult({ name: payload.name, ...snapshot }, host);
          if (r.status === 'accepted' && r.run_id) watchWorkflowRun(r.run_id, host);
        }
      });
    }
    host.insertBefore(box, host.firstChild);
  }

  /** 工作流各步骤的执行结果 */
  function renderWorkflowResult(payload, host = currentAiMsg) {
    payload = payload.result || payload;
    if (!host || !Array.isArray(payload.steps)) return;
    if (!payload.steps.length && !payload.run_id && !payload.error) return;
    const runId = String(payload.run_id || '');
    const live = ['pending', 'running'].includes(payload.status);
    // SSE 和轮询可能交错；迟到的进行中快照不能覆盖已显示的终态。
    if (runId) {
      const state = host._workflowRun;
      if (state && state.id === runId && state.terminal && live) return;
      if (!state || state.id !== runId) host._workflowRun = { id: runId, terminal: false, watching: false };
      host._workflowRun.terminal = ['ok', 'partial', 'failed', 'interrupted'].includes(payload.status);
    }
    const old = host.querySelector('.wf-route-block');
    if (old && old.parentNode) old.parentNode.removeChild(old);

    const ICON = { ok: '✅', failed: '❌', skipped: '⏭️', running: '⏳',
                   partial: '⚠️', pending: '·', interrupted: '⏹️' };
    const items = payload.steps.map((s) => {
      // ⚠ 引擎对「部分成功」记的是 status="ok" + warning（产出是真的，只是附带
      //   出了问题，如论文拿到了但 BibTeX 写盘失败）。只认 status 就会把它画成
      //   ✅ 绿 —— 跟这个 bug 当初的表现一模一样。所以有 warning 一律按 partial 画。
      //   但 failed 优先级更高：失败步骤即便同时带 warning 也仍是失败，
      //   不能被 warning 降级成黄色。
      const st = s.status === 'failed' ? 'failed'
               : (s.warning || s.accept === 'failed' ? 'partial' : (s.status || 'pending'));
      const ic = ICON[st] || '·';
      const note = s.error || s.warning || '';
      // 产出落盘路径：prompt 步骤的产物（综述骨架、四维拆解）在这里。
      // 聊天框里的是被上下文预算掐过一遍的转述，用户要能自己打开全文。
      //
      // ⚠️ 原来这里渲染成纯 <span>，cursor.css 也只给了等宽字体，
      //    没有指针样式、没有点击绑定 —— 注释写的「给用户一个能直接去拿全文的
      //    抓手」实际上什么都不是，产出路径看得见拿不到。现在做成可点的：
      //    点击复制绝对路径（复用本文件已有的 _copyText，带 execCommand 兜底）。
      //    刻意**不做** file:// 跳转：pywebview 里 file:// 的外开行为没验过，
      //    不能拿一个没法验证的动作去替换另一个没法用的动作。
      //    真要在 Finder 里定位需要加 pywebview 桥接方法，那是另一件事。
      const out = s.output_path
        ? `<div class="wf-step-out">📄 <button type="button" class="wf-step-out-path" ` +
          `data-out-path="${escapeHtml(s.output_path)}" ` +
          `title="点击复制产物路径">${escapeHtml(s.output_path)}</button></div>`
        : '';
      return `<li class="wf-step wf-step--${escapeHtml(st)}">` +
             `${ic} ${escapeHtml(s.id || '')}` +
             `<span class="wf-step-status">${escapeHtml(st)}</span>` +
             (note ? `<div class="wf-step-err">${escapeHtml(note)}</div>` : '') +
             (s.accept === 'failed' ? `<div class="wf-step-err">验收未通过：${escapeHtml(Array.isArray(s.accept_detail) ? s.accept_detail.join('；') : (s.accept_detail || ''))}</div>` : '') +
             out +
             `</li>`;
    }).join('');
    const box = document.createElement('div');
    box.className = 'wf-route-block';
    const labels = { pending: '等待执行', running: '执行中', ok: '执行完成',
      partial: '部分完成', failed: '执行失败', interrupted: '已中断' };
    const status = payload.stop_reason === 'user' && payload.status === 'interrupted'
      ? '已按请求停止后续步骤' : (labels[payload.status] || '状态无法判读');
    const history = payload.history_status || {};
    const acceptance = payload.acceptance;
    box.innerHTML =
      `<div class="wf-route-head">🧩 工作流 · ${escapeHtml(payload.name || '')} · ${escapeHtml(status)}</div>` +
      (acceptance ? `<div class="wf-route-why">验收：通过 ${Number(acceptance.passed || 0)}，未通过 ${Number(acceptance.failed || 0)}；声明 ${Number(acceptance.declared || 0)}，未验 ${Number(acceptance.skipped_or_failed || 0)}</div>` : '') +
      (history.state && history.state !== 'ok' ? `<div class="wf-route-warn">运行历史不可用：${escapeHtml(history.reason || history.error || history.state)}</div>` : '') +
      `<ul class="wf-step-list">${items}</ul>` +
      (payload.error ? `<div class="wf-route-why">${escapeHtml(payload.error)}</div>` : '');
    if (runId) {
      box.setAttribute('data-run-id', runId);
      const controls = document.createElement('div'); controls.className = 'wf-chat-controls';
      const historyBtn = document.createElement('button'); historyBtn.type = 'button';
      historyBtn.textContent = '查看运行记录';
      historyBtn.addEventListener('click', () => {
        if (window.WorkflowClient && window.WorkflowClient.openRun) window.WorkflowClient.openRun(runId);
        else toast('工作流面板暂时不可用', 'error');
      });
      controls.appendChild(historyBtn);
      if (live) {
        const stop = document.createElement('button'); stop.type = 'button'; stop.className = 'wf-chat-stop';
        stop.disabled = !!payload.stop_requested || !!host._workflowRun.stopPending;
        stop.textContent = stop.disabled ? '等待当前步骤返回…' : '停止后续步骤';
        stop.addEventListener('click', async () => {
          host._workflowRun.stopPending = true;
          stop.disabled = true; stop.textContent = '正在请求停止…';
          try {
            const resp = await fetch('/api/workflows/runs/' + encodeURIComponent(runId) + '/stop', { method: 'POST' });
            const result = await resp.json();
            if (!resp.ok || !['stop_requested', 'already_finished'].includes(result.status)) throw new Error(result.detail || result.error || '停止响应无法判读');
            stop.textContent = result.status === 'stop_requested' ? '等待当前步骤返回…' : '运行已结束，请读取记录';
          } catch (e) {
            host._workflowRun.stopPending = false; stop.disabled = false; stop.textContent = '重试停止后续步骤';
            toast('停止请求失败：' + e.message, 'error');
          }
        });
        controls.appendChild(stop);
        const note = document.createElement('div'); note.className = 'wf-route-why';
        note.textContent = '停止请求会等待当前步骤返回，已完成产物保留。'; controls.appendChild(note);
      }
      box.appendChild(controls);
    }
    // 进度刷新时保留已经展开的原文，不让用户读到一半被收起。
    const previews = host._workflowPreviews || (host._workflowPreviews = new Map());
    // 用现有受限产物 API；文件正文只作为文本展示。
    box.querySelectorAll('.wf-step').forEach((row, index) => {
      const step = payload.steps[index];
      if (!step.output_path) return;
      const out = row.querySelector('.wf-step-out');
      const preview = document.createElement('button'); preview.type = 'button'; preview.className = 'wf-chat-preview';
      preview.textContent = '预览产物';
      const pre = document.createElement('pre'); pre.className = 'wf-out-body wf-chat-preview-body';
      pre.setAttribute('data-path', step.output_path);
      const savedPreview = previews.get(step.output_path);
      pre.hidden = !savedPreview || !savedPreview.open;
      if (savedPreview) pre.textContent = savedPreview.content;
      preview.addEventListener('click', async () => {
        if (!pre.hidden) { pre.hidden = true; const saved = previews.get(step.output_path); if (saved) saved.open = false; return; }
        preview.disabled = true;
        try {
          const resp = await fetch('/api/workflows/output?path=' + encodeURIComponent(step.output_path));
          const data = await resp.json();
          if (!resp.ok || data.status !== 'ok' || typeof data.content !== 'string') throw new Error(data.error || data.detail || '产物读取失败');
          const content = data.content + (data.truncated ? '\n（预览已截断，下载可获取完整文件）' : '');
          previews.set(step.output_path, { content: content, open: true });
          // 请求返回时卡片可能已被新的进度替换，更新当前卡片的同一文件。
          host.querySelectorAll('.wf-chat-preview-body').forEach(body => {
            if (body.getAttribute('data-path') === step.output_path) { body.textContent = content; body.hidden = false; }
          });
        } catch (e) { toast('预览失败：' + e.message, 'error'); }
        finally { preview.disabled = false; }
      });
      const download = document.createElement('a'); download.className = 'wf-chat-download';
      download.textContent = '下载产物'; download.href = '/api/workflows/output/download?path=' + encodeURIComponent(step.output_path);
      download.setAttribute('download', '');
      out.appendChild(preview); out.appendChild(download); out.appendChild(pre);
    });
    host.insertBefore(box, host.firstChild);
  }

  /** 轮询绑定原气泡；聊天结束/下一轮开始都不更换宿主。 */
  async function watchWorkflowRun(runId, host) {
    const state = host && host._workflowRun;
    if (!state || state.id !== runId || state.watching || state.terminal) return;
    state.watching = true;
    let failures = 0;
    try {
      while (!state.terminal && host.isConnected !== false) {
        try {
          const resp = await fetch('/api/workflows/runs/' + encodeURIComponent(runId));
          const data = await resp.json();
          if (!resp.ok || data.run_id !== runId || !['pending', 'running', 'ok', 'partial', 'failed', 'interrupted'].includes(data.status) || !Array.isArray(data.steps)) throw new Error(data.reason || data.detail || '运行状态无法判读');
          failures = 0;
          renderWorkflowResult(data, host);
        } catch (e) {
          // 无法读取不等于结束：给出刷新入口，绝不自动重跑。
          if (++failures >= 3) {
            const card = host.querySelector('.wf-route-block');
            if (card) {
              const note = document.createElement('div'); note.className = 'wf-route-warn'; note.textContent = '进度读取失败：' + e.message;
              const retry = document.createElement('button'); retry.type = 'button'; retry.textContent = '重新读取进度';
              retry.addEventListener('click', () => { note.remove(); retry.remove(); watchWorkflowRun(runId, host); });
              card.appendChild(note); card.appendChild(retry);
            }
            break;
          }
        }
        if (!state.terminal) await new Promise(resolve => setTimeout(resolve, 1000));
      }
    } finally { state.watching = false; }
  }

  async function restoreChatWorkflows(refs, host) {
    for (const ref of (Array.isArray(refs) ? refs : [])) {
      if (!ref.run_id) continue;
      if (ref.plan) renderWorkflowRouting(ref.plan, host);
      else renderWorkflowResult({ name: ref.name, run_id: ref.run_id, status: 'unknown', steps: [] }, host);
      try {
        const resp = await fetch('/api/workflows/runs/' + encodeURIComponent(ref.run_id));
        const data = await resp.json();
        if (resp.ok && data.run_id === ref.run_id && data.status === 'unknown' && ref.plan) continue;
        if (!resp.ok || data.run_id !== ref.run_id || !['pending', 'running', 'ok', 'partial', 'failed', 'interrupted'].includes(data.status) || !Array.isArray(data.steps)) throw new Error(data.reason || data.detail || '运行记录无法判读');
        renderWorkflowResult(data, host);
        watchWorkflowRun(ref.run_id, host);
      } catch (e) {
        const card = host.querySelector('.wf-route-block');
        if (card) {
          const note = document.createElement('div'); note.className = 'wf-route-warn'; note.textContent = '运行记录读取失败：' + e.message; card.appendChild(note);
        }
      }
    }
  }

  // ── 推理档位（6 档：default / low / medium / high / xhigh / max） ──
  //
  // 结构照抄联网开关：设置里的默认值 + 本次临时切换（点过就以显式状态为准）。
  // ⚠ 一定要把档位**显式**下发到后端，不能靠"不发参数"来表达 default 档：
  //   同一个模型在 /v1 端点省略 thinking 就是开的、/anthropic 端点默认关，
  //   两条协议"省略"的语义相反。
  //
  // 用原生 <select> 而不是六个按钮：输入框那一行已经塞了附件/设计/联网，
  // 六个分段按钮放不下；手搓弹层又要多写一套开合 + 焦点管理，容易出死按钮。

  const REASONING_MODES = ['default', 'low', 'medium', 'high', 'xhigh', 'max'];
  const CONFIG_CLI_LABELS = {
    codex_cli: 'OpenAI 账号', minimax_code: 'MiniMax Code',
    antigravity_cli: 'Antigravity CLI', pi_cli: 'Pi Agent', hermes_cli: 'Hermes Agent',
  };
  const REASONING_LABELS = {
    default: '默认', low: '低', medium: '中',
    high: '高', xhigh: '超高', max: '最高',
  };
  const REASONING_TITLES = {
    default: '默认档：直接作答，最快，输出上限用 LLM 设置里的值',
    low: '低档：先简单推理再作答，输出上限 ×2',
    medium: '中档：推理深度适中，输出上限 ×4',
    high: '高档：较深推理，输出上限 ×6（长任务推荐）',
    xhigh: '超高档：很深推理，输出上限 ×10，明显更慢',
    max: '最高档：最深推理 + 输出上限封顶 32768，最慢最贵',
  };
  let _reasoningDefault = null;
  // 我们最后一次写进下拉的值（用于判断用户是否改过，见 syncReasoningSeg）
  let _lastSynced = null;

  function _normalizeMode(m) {
    const v = String(m == null ? '' : m).trim().toLowerCase();
    if (REASONING_MODES.indexOf(v) !== -1) return v;
    // 旧三档（0.20）迁移
    if (v === 'off') return 'default';
    if (v === 'think') return 'high';
    if (v === 'ultra') return 'max';
    return (v === 'on' || v === 'true' || v === 'enabled') ? 'high' : 'default';
  }

  /** 本次用哪档。
   *
   * ⚠ 这里**故意不靠 change 事件**来记「用户改过」。2026-09-30 实测：
   *   某些 WebView / 自动化环境对原生 <select> 不派发 change ——
   *   同一个 DOMContentLoaded 块里紧挨着的联网按钮 click 正常工作，
   *   但 select 改了值、handler 一次都不跑。若把"是否点过"只存在
   *   change 里，界面明明选了「中」、发出去的还是设置默认档的 max 参数。
   *   那是"视觉变了、实际没变"，最难查的一类假象。
   *   所以：**下拉存在时，它的 value 就是有效值** —— boot 时已经用设置里的
   *   默认值填过一次，之后用户改的就是它。
   */
  function getReasoningMode() {
    const sel = document.getElementById('reasoning-select');
    if (sel && sel.value) return _normalizeMode(sel.value);
    return _loadReasoningDefault();
  }

  function _loadReasoningDefault() {
    if (_reasoningDefault !== null) return _reasoningDefault;
    _reasoningDefault = 'default';   // 拿不到就默认档
    fetch('/api/settings/llm')
      .then(r => r.json())
      .then(d => {
        let v = d && (d.reasoning_mode !== undefined
                        ? d.reasoning_mode
                        : (d.settings || {}).reasoning_mode);
        if ((v === undefined || v === null) && d && d.thinking_enabled) v = 'high';
        if (v !== undefined && v !== null) {
          _reasoningDefault = _normalizeMode(v);
          syncReasoningSeg();
        }
      })
      .catch(() => {});
    return _reasoningDefault;
  }

  function syncReasoningSeg() {
    const sel = document.getElementById('reasoning-select');
    if (!sel) return;
    // 判断「用户改过」用**两个信号**，缺一不可：
    //   ① dataset.touched —— change 事件派发时由监听器置位（最可靠）
    //   ② 当前值与我们上次写入的值不同 —— 有些环境**根本不派发 change**，
    //      只能靠这个兜底（见 getReasoningMode 的注释）
    // 只用 ① 会在不派发 change 的环境里静默用回设置默认值；
    // 只用 ② 也不行：change 派发后监听器会把用户值同步进 _lastSynced，
    // 之后两者又相等，下一次 sync 就把用户的选择覆盖掉了。
    const userChanged = sel.dataset.touched === '1'
      || (!!sel.value && _lastSynced !== null && sel.value !== _lastSynced);
    if (!userChanged) sel.value = _loadReasoningDefault();
    const cur = _normalizeMode(sel.value);
    sel.value = cur;
    _lastSynced = cur;          // 记住我们写过什么，下次好判断用户改没改
    // 非 default 档给点视觉提示，让人知道这次要多花时间/token
    sel.dataset.level = cur;
    sel.title = REASONING_TITLES[cur] || '';
    // ⚡ Ultra 按钮挂在收尾处，而不是散在各处各自调 —— 它是下拉的第二个视图，
    //   每条能改到 sel.value 的路径都必须经过这里，少一处就是一个"按钮不亮"的坑
    syncUltraBtn();
    // 配置 pill 上的档位小标签同理
    syncConfigPill();
  }

  /**
   * ⚡ Ultra 按钮：不是第七个档位，而是「一键切到 max 档」的快捷方式。
   *
   * 状态真源始终是 #reasoning-select 的 value（getReasoningMode 只认它），
   * 这个按钮只是第二个视图 —— 两边任何一边改动都要同步到另一边。
   *
   * ⚠ 点击后必须置 dataset.touched='1'：syncReasoningSeg 用「用户改过吗」
   *   两个信号判断要不要覆写回设置默认值，而 _lastSynced 被我一并更新成
   *   max 后，两信号都会认为"没改过"。若不置位，settings 请求稍晚返回时
   *   就会把用户刚点的 Ultra 悄悄冲回默认档 —— 点了没反应，
   *   正是之前 select 那个 bug 的同一类形状。
   */
  function toggleUltra() {
    const sel = document.getElementById('reasoning-select');
    if (!sel) return;
    const isOn = _normalizeMode(sel.value) === 'max';
    sel.value = isOn ? 'default' : 'max';
    sel.dataset.touched = '1';
    _lastSynced = sel.value;
    syncReasoningSeg();
    syncUltraBtn();
  }

  /** 让 ⚡ Ultra 按钮的开启态跟随档位下拉的当前值 */
  function syncUltraBtn() {
    const btn = document.getElementById('btn-ultra');
    if (!btn) return;
    const on = _normalizeMode(
      (document.getElementById('reasoning-select') || {}).value) === 'max';
    btn.dataset.on = on ? '1' : '0';
    btn.setAttribute('aria-pressed', on ? 'true' : 'false');
  }

  // ── 配置面板：档位 + 模型合并成一个 pill ──────────────────────
  //
  // 档位的真源仍是那个 hidden 的 #reasoning-select（见 index.html 里的说明），
  // 这里的档位按钮和 ⚡ Ultra 按钮一样，都只是它的第二个视图。
  // 统一真源的意义：getReasoningMode() 一行都不用改，三个入口也不可能失同步。
  //
  // Ollama、本地 CLI 和自定义 API 各自使用对应的模型来源。

  let _cfgModel = '';
  let _cfgStateVersion = 0;
  let _cfgProvider = '';
  let _cfgModelsCache = null;
  let _cfgRenderId = 0;
  let _cfgSaving = false;

  function invalidateConfigState(nextModel) {
    _cfgStateVersion += 1;
    _cfgProvider = '';
    _cfgModelsCache = null;
    _cfgRenderId += 1;
    if (typeof nextModel === 'string') {
      _cfgModel = nextModel.trim();
      const pillModel = el('config-pill-model');
      if (pillModel) {
        pillModel.textContent = _cfgModel ? `● ${_cfgModel}` : '● 未配置模型';
        pillModel.title = _cfgModel;
      }
      const statusModel = el('status-model');
      if (statusModel) statusModel.textContent = `model: ${_cfgModel || '-'}`;
    }
    if (typeof refreshHealth === 'function') return refreshHealth();
  }

  /** pill 上的档位小标签 */
  function syncConfigPill() {
    const tier = el('config-pill-tier');
    if (!tier) return;
    const cur = getReasoningMode();
    tier.textContent = REASONING_LABELS[cur] || cur;
    tier.dataset.level = cur;
  }

  function _setCfgNote(text, kind) {
    const n = el('config-note');
    if (!n) return;
    n.textContent = text || '';
    if (kind) n.dataset.kind = kind; else delete n.dataset.kind;
  }

  /** 面板打开时按需拉本地模型列表（缓存，避免每次开都打一次端点） */
  async function _loadLocalModels(renderId) {
    if (_cfgModelsCache) return _cfgModelsCache;
    let models;
    try {
      const r = await fetch('/api/llm/models');
      const d = await r.json();
      models = Array.isArray(d.models) ? d.models : [];
    } catch (e) {
      models = [];
    }
    if (renderId === _cfgRenderId) _cfgModelsCache = models;
    return models;
  }

  /** 面板判断「云端 / 本地」需要 provider，而 /api/llm/status 只给探测出的通道名，
   *  两者不是一回事（通道是 openai，配置可能是 anthropic）。这里读设置里的真值。 */
  async function _ensureCfgProvider(renderId) {
    if (_cfgProvider) return;
    try {
      const r = await fetch('/api/settings/llm');
      if (r.ok === false) return;
      const d = await r.json();
      if (renderId !== _cfgRenderId) return;
      _cfgProvider = String((d && d.provider) || '').trim().toLowerCase();
      const model = _cfgProvider === 'ollama' ? d?.ollama_model : d?.llm_model;
      if (typeof model === 'string') _cfgModel = model.trim();
    } catch (_) { /* 设置暂不可读时沿用当前模型显示。 */ }
  }

  async function renderConfigPanel() {
    const renderId = ++_cfgRenderId;
    renderConfigTiers();

    const host = el('config-model-list');
    if (!host) return;
    host.textContent = '正在读取模型…';
    _setCfgNote('');
    await _ensureCfgProvider(renderId);
    if (renderId !== _cfgRenderId) return;
    if (Object.hasOwn(CONFIG_CLI_LABELS, _cfgProvider)) {
      await _renderCliConfigModels(host, _cfgProvider, renderId);
      return;
    }
    const isOllama = (_cfgProvider || '') === 'ollama';

    if (!isOllama) {
      // 云端：只如实显示当前模型 + 指路去设置，不画假的选择器
      host.innerHTML =
        `<div class="config-item" aria-checked="true">` +
        `<span>${escapeHtml(_cfgModel || '（未配置）')}</span>` +
        `<span class="config-item-hint">当前模型</span></div>` +
        `<div class="config-item" data-act="open-settings">` +
        `<span>切换模型…</span><span class="config-item-hint">去设置</span></div>`;
      _setCfgNote('模型名在设置里填写。切档位立即生效；推理控制是否被采纳仍需服务端确认。');
      return;
    }

    const models = await _loadLocalModels(renderId);
    if (renderId !== _cfgRenderId) return;
    if (!models.length) {
      host.innerHTML = `<div class="config-item-hint">没查到本地模型，先在设置里装一个</div>`;
      _setCfgNote('', null);
      return;
    }
    host.innerHTML = models.map((m) => {
      const name = typeof m === 'string' ? m : (m.name || m.model || '');
      return `<button class="config-item" data-model="${escapeHtml(name)}" ` +
        `aria-checked="${name === _cfgModel}">` +
        `<span>${escapeHtml(name)}</span>` +
        `${name === _cfgModel ? '<span class="config-item-hint">使用中</span>' : ''}</button>`;
    }).join('');
    _setCfgNote(
      '推理控制依赖所选模型和端点支持，不能仅凭档位确认思考深度。' +
      '档位也改变输出上限；请同时核对服务端返回的推理内容。',
      'warn');
  }

  async function _renderCliConfigModels(host, provider, renderId) {
    const isOpenAI = provider === 'codex_cli';
    const label = CONFIG_CLI_LABELS[provider];
    let current = _cfgModel;
    let models = [];
    let plan = '';
    let signedIn = false;
    try {
      const response = await window.fetch(isOpenAI ? '/api/auth/openai/status' : '/api/cli-agents/status');
      if (response.ok) {
        const data = await response.json();
        if (isOpenAI && data?.signed_in) {
          signedIn = true;
          models = data.models;
          if (data.auth_type === 'chatgpt' && typeof data.plan_type === 'string' && data.plan_type) {
            plan = '（ChatGPT ' + data.plan_type[0].toUpperCase() + data.plan_type.slice(1) + '）';
          }
        } else if (!isOpenAI && Array.isArray(data?.agents)) {
          const agent = data.agents.find(entry => entry?.provider === provider);
          models = agent?.model_names;
          current ||= agent?.default_model || '';
        }
      }
    } catch (_) { /* 模型清单不可用时仍显示当前模型和设置入口。 */ }
    if (renderId !== _cfgRenderId) return;

    const names = Array.isArray(models)
      ? [...new Set(models.filter(name => typeof name === 'string').map(name => name.trim()).filter(Boolean))]
      : [];
    const items = names.map(name =>
      `<button type="button" class="config-item" data-model="${escapeHtml(name)}" data-provider="${provider}" ` +
      `role="radio" aria-checked="${name === current}"><span>${escapeHtml(name)}</span>` +
      (name === current ? '<span class="config-item-hint">使用中</span>' : '') + '</button>'
    ).join('');
    const fallback = `<div class="config-item"><span>${escapeHtml(current || '（CLI 默认模型）')}</span>` +
      '<span class="config-item-hint">当前模型</span></div>';
    const settingsLabel = isOpenAI
      ? (signedIn ? '管理 OpenAI 账号…' : '去设置登录 OpenAI 账号')
      : `管理 ${label}…`;
    host.innerHTML = (items ? `<div class="config-list" role="radiogroup" aria-label="${label}模型">${items}</div>` : fallback) +
      `<button type="button" class="config-item" data-act="open-settings"><span>${settingsLabel}</span>` +
      '<span class="config-item-hint">去设置</span></button>';
    _setCfgNote(label + plan + (items ? ' · 点击模型立即切换并保存' : ' · 暂时无法读取模型清单'));
  }

  function renderConfigTiers() {
    const host = el('config-tier-list');
    if (!host) return;
    const cur = getReasoningMode();
    host.innerHTML = REASONING_MODES.map((m) => {
      const mult = { default: '用设置值', low: '×2', medium: '×4', high: '×6', xhigh: '×10', max: '×16' }[m] || '';
      const name = m === 'max' ? '⚡ Ultra' : `推理 ${REASONING_LABELS[m]}`;
      return `<button class="config-item" data-tier="${m}" aria-checked="${m === cur}" ` +
        `title="${escapeHtml(REASONING_TITLES[m] || '')}">` +
        `<span>${escapeHtml(name)}</span>` +
        `<span class="config-item-hint">${escapeHtml(mult)}</span></button>`;
    }).join('');
  }

  function toggleConfigPanel(force) {
    const panel = el('config-panel');
    const pill = el('config-pill');
    if (!panel) return;
    const open = force === undefined ? panel.hidden : !!force;
    panel.hidden = !open;
    if (pill) pill.setAttribute('aria-expanded', open ? 'true' : 'false');
    if (open) {
      _cfgProvider = '';
      syncConfigPill();
      return renderConfigPanel();
    }
    _cfgRenderId++;
  }

  /** 面板里的点击：切档位 / 切 CLI 模型 / 去设置 */
  async function onConfigPanelClick(e) {
    const item = e.target.closest('.config-item');
    if (!item) return;
    if (item.dataset.act === 'open-settings') { toggleConfigPanel(false); openSettings(); return; }
    if (item.dataset.tier) {
      setReasoningMode(item.dataset.tier);
      renderConfigTiers();
      syncConfigPill();
      return;
    }
    if (item.dataset.model) {
      const { model, provider } = item.dataset;
      if (Object.hasOwn(CONFIG_CLI_LABELS, provider)) {
        if (_cfgSaving || provider !== _cfgProvider) return;
        _cfgSaving = true;
        item.disabled = true;
        try {
          const resp = await fetch('/settings', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ provider, llm_model: model }),
          });
          const data = await resp.json().catch(() => null);
          if (!resp.ok || !data || typeof data !== 'object' || Array.isArray(data) ||
              data.applied === false || data.applied === 0) {
            const reason = [data?.detail, data?.error, data?.message].find(value => typeof value === 'string' && value);
            throw new Error(reason || (resp.ok ? '后端未确认模型已保存' : `HTTP ${resp.status}`));
          }
        } catch (error) {
          window.Chat?.toast?.('模型切换失败：' + (error?.message || String(error)), 'warn');
          return;
        } finally {
          _cfgSaving = false;
          item.disabled = false;
        }
        invalidateConfigState(model);
        toggleConfigPanel(false);
        window.Chat?.toast?.('已切换模型：' + model);
        try {
          const hub = window.AgentHub;
          if (typeof hub?.refresh === 'function') await hub.refresh();
          else await hub?.refreshTopbar?.();
        } catch (_) { /* 顶栏刷新可由轮询补上。 */ }
        return;
      }
      toggleConfigPanel(false);
      // 切本地模型要落到设置里：provider/模型名是后端配置项，
      // 前端单独记一份会和设置页各说各话
      openSettings();
    }
  }

  function setReasoningMode(mode) {
    const sel = document.getElementById('reasoning-select');
    if (!sel) return;
    sel.dataset.touched = '1';
    sel.value = _normalizeMode(mode);
    _lastSynced = sel.value;
    _reasoningDefault = sel.value;
    syncReasoningSeg();
  }

  /** 点击联网开关。点过之后以显式状态为准，不再被设置默认值覆盖。 */
  function toggleWebSearch() {
    const box = document.getElementById('web-search-toggle');
    if (!box) return;
    box.dataset.touched = '1';
    box.checked = !box.checked;
    _webSearchDefaultCache = box.checked;   // 同步缓存，别让异步默认值打回来
    syncWebSearchToggle();
    // 🏅 「只看 A」的开销只在联网时才发生。联网状态一变就同步一次，
    //   否则开关会亮着而 title 还写着「先打开 🌐 联网」。
    syncCcfToggle();
  }

  function scrollToBottom() {
    const m = el('messages');
    if (m) m.scrollTop = m.scrollHeight;
  }

  // ============ Toast 提示(底部中央, 1.5s 消失) ============
  function toast(msg, kind = 'info') {
    let host = document.getElementById('toast-host');
    if (!host) {
      host = document.createElement('div');
      host.id = 'toast-host';
      host.className = 'toast-host';
      document.body.appendChild(host);
    }
    const el2 = document.createElement('div');
    el2.className = `toast toast-${kind}`;
    el2.textContent = msg;
    host.appendChild(el2);
    setTimeout(() => {
      el2.classList.add('toast-out');
      setTimeout(() => el2.remove(), 200);
    }, 1500);
  }

  const ACADEMIC_PLUGIN_FALLBACK = [
    {title: '个人科研范式', plugins: [
      ['指标冻结', '/metric_freeze title=鲁棒性对照 primary_metrics=准确率 seeds=3'],
      ['人工盲评包', '/human_eval_kit mode=generate title=对照盲评 methods=["Ours","Baseline"] n_items=20'],
      ['防撞车审计', '/scoop_audit idea_title=跨域检索 our_idea=稀疏与稠密检索结合'],
      ['工作区交接', '/workspace_handoff project_title=跨域检索 target_workspace=./repo compute_target=local'],
    ]},
    {title: '计算与文献', plugins: [
      ['符号求解', '/sympy_solve equation=x**2-4'],
      ['统计回归', '/statsmodels_analysis y=[1,3,2,5,4] x=[[1],[2],[3],[4],[5]]'],
      ['arXiv 检索', '/arxiv_search retrieval augmented generation'],
      ['引用核查', '/citation_check https://arxiv.org/abs/1706.03762'],
    ]},
  ].map(group => ({...group, plugins: group.plugins.map(([label, example_cmd]) => ({label, example_cmd}))}));

  function applyAcademicPluginCommand(currentValue, exampleCmd) {
    const draft = String(currentValue ?? '');
    const example = String(exampleCmd ?? '').trim();
    const command = example.match(/^\/[\w][\w.-]*(?=\s|$)/)?.[0];
    if (!command) return draft;
    if (/[\r\n]/.test(draft) || draft.trimStart().startsWith('/')) return draft;
    if (!draft.trim()) return example;
    return command + ' ' + draft;
  }

  function mountAcademicPlugins() {
    const input = el('chat-input') || el('input');
    const composer = input?.closest?.('.composer-wrap') || input?.closest?.('.chat-input-wrap')
      || input?.closest?.('.input-area');
    if (!composer || !input.before || el('chat-academic-plugins')) return;

    const bar = document.createElement('details');
    bar.id = 'chat-academic-plugins';
    bar.className = 'chat-academic-plugins';
    const toggle = document.createElement('summary');
    toggle.className = 'chat-plugin-toggle';
    toggle.textContent = '🧪 学术插件';
    const chips = document.createElement('div');
    chips.className = 'chat-plugin-chips';
    const note = document.createElement('p');
    note.className = 'chat-plugin-note';
    note.setAttribute('role', 'status');
    const header = document.createElement('div');
    header.className = 'ag-plugin-head';
    header.innerHTML = '<span>学术插件</span><button type="button" class="ag-plugin-close" aria-label="关闭学术插件">×</button>';
    header.querySelector('.ag-plugin-close').addEventListener('click', () => {
      bar.open = false;
      el('ag-composer-plus')?.focus();
    });
    bar.append(toggle, header, chips, note);
    input.before(bar);

    function insertCommand(example) {
      const draft = input.value;
      const command = applyAcademicPluginCommand(draft, example);
      input.focus();
      if (command === draft) {
        const message = draft.trimStart().startsWith('/')
          ? '已保留当前命令，可清空输入框后选用其他插件。'
          : '已保留多行草稿。插件命令支持单行输入。';
        if (window.ResearchShell?.toast) window.ResearchShell.toast(message);
        else toast(message);
        return;
      }
      input.value = command;
      input.setSelectionRange?.(command.length, command.length);
      input.dispatchEvent(new Event('input', {bubbles: true}));
      if (bar.closest('.ag-composer')) bar.open = false;
    }

    let catalogInFlight = false;
    let catalogLoaded = false;
    bar.addEventListener('toggle', async () => {
      if (!bar.open || catalogInFlight || catalogLoaded) return;
      catalogInFlight = true;
      note.textContent = '正在读取插件目录…';
      try {
        const {ok, data} = await fetchWithTimeout('/api/academic-plugins/catalog', {}, 5000);
        const groups = ok && data?.status === 'ok' && Array.isArray(data.groups)
          ? data.groups.flatMap(group => {
            const plugins = Array.isArray(group?.plugins) ? group.plugins.filter(plugin =>
              typeof plugin?.label === 'string' && typeof plugin.example_cmd === 'string') : [];
            return plugins.length ? [{...group, plugins}] : [];
          }) : [];
        chips.textContent = '';
        note.textContent = groups.length ? '' : '目录暂不可用 · 显示内置命令示例';
        for (const group of groups.length ? groups : ACADEMIC_PLUGIN_FALLBACK) {
          const row = document.createElement('div');
          row.className = 'chat-plugin-group';
          row.setAttribute('role', 'group');
          row.setAttribute('aria-label', group.title || group.label || '学术插件');
          for (const plugin of group.plugins) {
            const chip = document.createElement('button');
            chip.type = 'button';
            chip.className = 'chat-plugin-chip';
            chip.textContent = plugin.label;
            chip.disabled = plugin.available === false;
            chip.title = chip.disabled ? '当前不可用' : plugin.description || plugin.example_cmd;
            chip.addEventListener('click', () => insertCommand(plugin.example_cmd));
            row.appendChild(chip);
          }
          chips.appendChild(row);
        }
        catalogLoaded = groups.length > 0;
      } finally {
        catalogInFlight = false;
      }
    });
  }

  // 视图切换(chat / history / skills / files / workflows / proactive)
  //
  // 活动栏、快捷键与程序入口共用视图分发和数据加载。
  // 原则：点了必须看得见。目标面板不存在时不能把全部面板一起藏了事（那正是
  // 「点了跟没点一样」），要给出可见提示并退回聊天视图。
  const VIEW_LOADERS = {
    home: () => window.ResearchShell && window.ResearchShell.refresh(),
    projects: () => window.ProjectWorkbench && window.ProjectWorkbench.refresh(el('projects-list')),
    reading: () => window.ReadingWorkbench && window.ReadingWorkbench.refresh(el('reading-workbench')),
    ideas: () => window.IdeationWorkbench && window.IdeationWorkbench.refresh(el('ideation-workbench')),
    chat: () => (isHistoryPaneOpen() ? loadHistoryPanel({ reset: true }) : Promise.resolve()),
    history: () => loadHistoryPanel({ reset: true }),
    skills: loadSkillsPanel,
    files: loadFilesPanel,
    workflows: () => window.WorkflowClient && window.WorkflowClient.refresh(),
    proactive: () => window.ProactiveClient && window.ProactiveClient.refresh(),
  };

  const HISTORY_PANE_KEY = 'ra_chat_history_open_v1';
  let historyPaneOpen = false;
  try {
    const stored = localStorage.getItem(HISTORY_PANE_KEY);
    if (stored === 'true' || stored === 'false') historyPaneOpen = stored === 'true';
  } catch {}

  function isHistoryPaneOpen() {
    return historyPaneOpen;
  }

  function setHistoryPaneOpen(open) {
    historyPaneOpen = open;
    try { localStorage.setItem(HISTORY_PANE_KEY, String(open)); } catch {}
  }

  function syncHistoryPane() {
    const visible = currentView === 'history' || (currentView === 'chat' && isHistoryPaneOpen());
    el('view-history')?.classList.toggle('hidden', !visible);
    el('chat-history-collapse-btn')?.setAttribute('aria-expanded', String(visible));
    el('chat-history-expand-btn')?.setAttribute('aria-expanded', String(visible));
  }

  function toggleHistoryPane(forceOpen) {
    if (currentView === 'history' && forceOpen !== true) {
      return setActivity('chat');
    }
    const open = typeof forceOpen === 'boolean' ? forceOpen : !isHistoryPaneOpen();
    const restoreFocus = ['chat-history-collapse-btn', 'chat-history-expand-btn'].includes(document.activeElement?.id);
    setHistoryPaneOpen(open);
    syncHistoryPane();
    if (currentView !== 'chat') return;
    if (restoreFocus) el(open ? 'chat-history-collapse-btn' : 'chat-history-expand-btn')?.focus();
    if (open) return loadHistoryPanel({ reset: true });
  }

  function setActivity(name) {
    const target = qs(`[data-view-panel="${name}"]`);
    if (!target && name !== 'chat') {
      toast(`⚠ 视图「${name}」不存在，已退回聊天`, 'warn');
      return setActivity('chat');
    }
    currentView = name;
    qsa('.activity-btn').forEach(b => {
      b.classList.toggle('active', b.dataset.activity === name);
    });

    // 隐藏所有 view panel
    qsa('[data-view-panel]').forEach(p => p.classList.add('hidden'));
    // 显示目标 view
    if (target) target.classList.remove('hidden');
    // 切回 chat 时,把消息区恢复显示
    const msg = el('messages');
    if (msg) msg.classList.toggle('hidden', name !== 'chat');
    const composer = el('composer');
    if (composer) composer.classList.toggle('hidden', name !== 'chat');
    syncHistoryPane();
    // 内部快捷键、历史跳转和论文问答也同步导航状态。
    if (typeof CustomEvent === 'function') window.dispatchEvent?.(new CustomEvent('activity-changed', {detail: {name}}));

    // 触发 view 进入事件（loader 缺失也不该让切换失败,面板标题仍然可见）
    const loader = VIEW_LOADERS[name];
    if (loader) {
      try {
        const r = loader();
        if (r && typeof r.catch === 'function') {
          return r.catch(e => console.warn(`[activity] ${name} 面板加载失败:`, e));
        }
      } catch (e) {
        console.warn(`[activity] ${name} 面板加载异常:`, e);
        toast(`⚠ 「${name}」面板加载失败`, 'warn');
      }
    }
  }

  // ============ 主区全量历史管理 ============

  let _historySessions = [];
  const HISTORY_PAGE_SIZE = 40;
  let _historyTotal = 0;
  let _historyHasMore = false;
  let _historyEmptyCount = 0;
  let _historyOffset = 0;
  let _historyProjectFilter = '';
  let _historySelected = typeof Set === 'function' ? new Set() : null;
  let _historyClassifyItems = [];
  let _historyCleanupItems = [];
  let _historyBatchDeleteConfirm = false;
  let _historySearchTimer = null;

  function _historyWin() {
    return typeof window !== 'undefined' ? window : null;
  }

  function _historyOptEl(id) {
    const node = el(id);
    if (!node || node === el('history-list') || node === el('history-filter')) return null;
    return node;
  }

  function historyDateGroup(ts) {
    const date = new Date(ts);
    const today = new Date();
    today.setHours(0, 0, 0, 0);
    const week = new Date(today);
    week.setDate(week.getDate() - 6);
    if (date >= today) return '今天';
    if (date >= week) return '近 7 天';
    return '更早';
  }

  function _projectTitleMap() {
    const pc = _historyWin()?.ProjectContext;
    const all = pc?.getProjects?.() || pc?.getActiveProjects?.() || [];
    return new Map(all.map(p => [p.id, p.title || p.name || p.id]));
  }

  function _syncHistoryProjectSelect() {
    const sel = _historyOptEl('history-project-filter');
    if (!sel) return;
    const active = _historyWin()?.ProjectContext?.getActiveProjects?.() || [];
    sel.innerHTML = '<option value="">全部活跃对话</option><option value="__unassigned__">仅独立对话（未归类）</option><option value="__archived__">📦 已归档对话</option>'
      + active.map(p => `<option value="${escapeHtml(p.id)}">${p.pinned ? '📌 ' : ''}${escapeHtml(p.title)}</option>`).join('');
    sel.value = _historyProjectFilter;
  }

  function _syncHistoryBadges() {
    const totalEl = _historyOptEl('history-total-badge');
    if (totalEl) totalEl.textContent = _historyTotal ? `共 ${_historyTotal} 条` : '';
    const cleanBtn = _historyOptEl('history-cleanup-empty-btn');
    if (cleanBtn) {
      cleanBtn.textContent = _historyEmptyCount > 0 ? `🧹 清理空会话 (${_historyEmptyCount})` : '🧹 清理空会话';
    }
  }

  function _renderHistoryBatchBar() {
    const bar = _historyOptEl('history-batch-bar');
    if (!bar || !_historySelected) return;
    const count = _historySelected.size;
    if (!count) {
      _historyBatchDeleteConfirm = false;
      bar.hidden = true;
      bar.innerHTML = '';
      return;
    }
    const active = _historyWin()?.ProjectContext?.getActiveProjects?.() || [];
    const allChecked = _historySessions.length > 0 && _historySessions.every(s => _historySelected.has(s.id));
    bar.hidden = false;
    bar.innerHTML = `
      <label class="history-batch-all"><input type="checkbox" ${allChecked ? 'checked' : ''} onchange="Chat.toggleHistorySelectAll()"> 全选当前</label>
      <span class="history-batch-count">已选 <strong>${count}</strong> 条</span>
      <select id="history-batch-project" aria-label="批量移入目标项目">
        <option value="">移出项目（独立对话）</option>
        ${active.map(p => `<option value="${escapeHtml(p.id)}">${escapeHtml(p.title)}</option>`).join('')}
      </select>
      <button type="button" class="panel-btn" onclick="Chat.batchAssignHistory()">批量移入</button>
      ${_historyBatchDeleteConfirm
        ? `<button type="button" class="panel-btn history-btn-danger" onclick="Chat.batchDeleteHistory(true)">确认删除 ${count} 条</button>
           <button type="button" class="panel-btn" onclick="Chat.cancelBatchDelete()">取消</button>`
        : `<button type="button" class="panel-btn history-btn-danger" onclick="Chat.batchDeleteHistory(false)">批量删除</button>`}
      <button type="button" class="panel-btn" onclick="Chat.clearHistorySelection()">清空选择</button>`;
  }

  function _renderHistoryPagination() {
    const pager = _historyOptEl('history-pagination');
    if (!pager) return;
    if (!_historyHasMore) {
      pager.hidden = true;
      pager.innerHTML = '';
      return;
    }
    pager.hidden = false;
    pager.innerHTML = `<span>已加载 ${_historySessions.length} / 共 ${_historyTotal} 条</span>
      <button type="button" class="panel-btn" onclick="Chat.loadMoreHistory()">加载更多</button>`;
  }

  async function openHistoryManager({ projectId = '', autoClassify = false, archivedOnly = false } = {}) {
    _historyProjectFilter = archivedOnly ? '__archived__' : String(projectId || '');
    _historySelected?.clear();
    _historyBatchDeleteConfirm = false;
    _syncHistoryProjectSelect();
    await setActivity('history');
    if (autoClassify) await previewAutoClassifyInHistory();
  }

  async function loadHistoryPanel(options = {}) {
    const opts = typeof options === 'object' && options !== null ? options : {};
    const reset = opts.reset !== false;
    const list = el('history-list');
    if (!list) return;
    const filter = el('history-filter');
    if (filter && !filter.dataset.historyBound) {
      filter.addEventListener('input', () => {
        renderHistoryList(filter.value);
        if (typeof setTimeout === 'function' && typeof clearTimeout === 'function') {
          clearTimeout(_historySearchTimer);
          _historySearchTimer = setTimeout(() => loadHistoryPanel({ reset: true }), 180);
        }
      });
      filter.dataset.historyBound = 'true';
    }
    const projSel = _historyOptEl('history-project-filter');
    if (projSel && !projSel.dataset.historyBound) {
      projSel.addEventListener('change', () => {
        _historyProjectFilter = projSel.value;
        _historySelected?.clear();
        loadHistoryPanel({ reset: true });
      });
      projSel.dataset.historyBound = 'true';
    }
    _syncHistoryProjectSelect();
    if (reset) {
      _historyOffset = 0;
      _historySelected?.clear();
      list.innerHTML = '<div class="panel-loading">加载中…</div>';
    }
    const qsParts = [
      `limit=${encodeURIComponent(String(HISTORY_PAGE_SIZE))}`,
      `offset=${encodeURIComponent(String(_historyOffset))}`,
    ];
    const q = (filter?.value || '').trim();
    if (q) qsParts.push(`search=${encodeURIComponent(q)}`);
    if (_historyProjectFilter === '__archived__') {
      qsParts.push('archived_only=true');
    } else {
      qsParts.push('include_archived=false');
      if (_historyProjectFilter === '__unassigned__') qsParts.push('unassigned=true');
      else if (_historyProjectFilter) qsParts.push(`project_id=${encodeURIComponent(_historyProjectFilter)}`);
    }
    try {
      const resp = await fetch(`/api/chat/sessions?${qsParts.join('&')}`);
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const data = await resp.json();
      const page = Array.isArray(data.sessions) ? data.sessions : [];
      _historySessions = reset ? page : [..._historySessions, ...page];
      _historyTotal = typeof data.total === 'number' ? data.total : _historySessions.length;
      _historyHasMore = Boolean(data.has_more);
      _historyEmptyCount = typeof data.empty_count === 'number' ? data.empty_count : 0;
      _historyOffset = _historySessions.length;
      _syncHistoryBadges();
      renderHistoryList(q);
      _renderHistoryBatchBar();
      _renderHistoryPagination();
    } catch (e) {
      list.innerHTML = `<div class="panel-empty">加载失败: ${escapeHtml(e.message)}</div>`;
    }
  }

  function loadMoreHistory() {
    if (!_historyHasMore) return;
    return loadHistoryPanel({ reset: false });
  }

  function renderHistoryList(query = '') {
    const list = el('history-list');
    if (!list) return;
    const needle = query.trim().toLocaleLowerCase();
    const projectMap = _projectTitleMap();
    const sessions = _historySessions.filter(s =>
      !needle || `${s.title || ''} ${s.preview || ''}`.toLocaleLowerCase().includes(needle));
    const pinnedGroup = [];
    const groups = new Map(['今天', '近 7 天', '更早'].map(label => [label, []]));
    sessions.forEach(s => {
      if (s.pinned) pinnedGroup.push(s);
      else groups.get(historyDateGroup(s.updated_at || s.created_at)).push(s);
    });
    const orderedGroups = pinnedGroup.length ? [['📌 已置顶', pinnedGroup], ...groups] : [...groups];
    const renderRow = s => {
      const sid = escapeHtml(String(s.id));
      const title = s.title || s.preview || '未命名会话';
      const ts = escapeHtml(formatTime(s.updated_at || s.created_at));
      const isCurrent = s.id === currentSessionId;
      const isPinned = Boolean(s.pinned);
      const isArchived = Boolean(s.archived);
      const isChecked = _historySelected ? _historySelected.has(s.id) : false;
      const projLabel = s.project_id ? (projectMap.get(s.project_id) || '所属项目') : '独立对话';
      const count = Number(s.message_count) || 0;
      return `
        <div class="history-item${isCurrent ? ' current' : ''}${isPinned ? ' is-pinned' : ''}${isArchived ? ' is-archived' : ''}"
             data-sid="${sid}" title="${escapeHtml(title)}"
             onclick="Chat.loadSession('${sid}')">
          <input type="checkbox" class="history-select-cb" aria-label="选择对话：${escapeHtml(title)}"
                 ${isChecked ? 'checked' : ''}
                 onclick="event.stopPropagation(); Chat.toggleHistorySelect('${sid}')">
          <div class="history-item-main">
            <div class="history-title">${isPinned ? '<span class="shell-pin-mark" aria-hidden="true">📌</span>' : ''}${escapeHtml(title)}</div>
            <div class="history-meta">
              <span class="history-proj-pill${s.project_id ? ' is-project' : ''}">${escapeHtml(projLabel)}</span>
              ${isArchived ? '<span class="history-proj-pill">📦 已归档</span>' : ''}
              <span class="dot" aria-hidden="true">·</span>
              <span class="history-count">${count} 条</span>
              <span class="dot" aria-hidden="true">·</span>
              <span class="history-time">${ts}</span>
            </div>
          </div>
          <div class="history-actions">
            <button type="button" class="history-act${isPinned ? ' is-pinned' : ''}" title="${isPinned ? '取消置顶' : '置顶对话'}"
              onclick="event.stopPropagation(); Chat.toggleHistoryPin('${sid}', ${!isPinned})">📌</button>
            <button type="button" class="history-act" title="${isArchived ? '取消归档（恢复对话）' : '归档对话'}"
              onclick="event.stopPropagation(); Chat.toggleHistoryArchive('${sid}', ${!isArchived})">${isArchived ? '↶' : '📦'}</button>
            <button type="button" class="history-act" title="归类到项目"
              onclick="event.stopPropagation(); window.WorkspaceOverview?.openAssignPicker?.('${sid}', '${escapeHtml(s.project_id || '')}', this)">↗</button>
            <button type="button" class="history-act" title="导出为 Markdown"
              onclick="event.stopPropagation(); Chat.exportSession('${sid}','md')">MD</button>
            <button type="button" class="history-act" title="导出为 HTML"
              onclick="event.stopPropagation(); Chat.exportSession('${sid}','html')">HTML</button>
            <button type="button" class="history-del" title="删除会话"
              onclick="event.stopPropagation(); Chat.deleteSession('${sid}')">✕</button>
          </div>
        </div>`;
    };
    list.innerHTML = orderedGroups.map(([label, entries]) => entries.length
      ? `<div class="history-group-label">${label}</div>` + entries.map(renderRow).join('') : '').join('')
      || `<div class="panel-empty">${needle || _historyProjectFilter ? '没有匹配的对话' : '暂无历史会话'}</div>`;
  }

  function toggleHistorySelect(sid) {
    if (_historySelected.has(sid)) _historySelected.delete(sid);
    else _historySelected.add(sid);
    _historyBatchDeleteConfirm = false;
    _renderHistoryBatchBar();
  }

  function toggleHistorySelectAll() {
    const allSelected = _historySessions.length > 0 && _historySessions.every(s => _historySelected.has(s.id));
    if (allSelected) _historySelected.clear();
    else _historySessions.forEach(s => _historySelected.add(s.id));
    _historyBatchDeleteConfirm = false;
    renderHistoryList(el('history-filter')?.value || '');
    _renderHistoryBatchBar();
  }

  function clearHistorySelection() {
    _historySelected.clear();
    _historyBatchDeleteConfirm = false;
    renderHistoryList(el('history-filter')?.value || '');
    _renderHistoryBatchBar();
  }

  function cancelBatchDelete() {
    _historyBatchDeleteConfirm = false;
    _renderHistoryBatchBar();
  }

  async function toggleHistoryPin(sid, pinned) {
    try {
      const resp = await fetch(`/api/chat/sessions/${encodeURIComponent(sid)}/pin`, {
        method: 'PATCH', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ pinned: Boolean(pinned) }),
      });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      toast(pinned ? '已置顶对话' : '已取消置顶', 'success');
      await loadHistoryPanel({ reset: true });
      await window.WorkspaceOverview?.refreshConversations?.();
    } catch (e) {
      toast('置顶操作失败：' + e.message, 'warn');
    }
  }

  async function toggleHistoryArchive(sid, archived) {
    try {
      const resp = await fetch(`/api/chat/sessions/${encodeURIComponent(sid)}/archive`, {
        method: 'PATCH', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ archived: Boolean(archived) }),
      });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      toast(archived ? '已归档对话' : '已取消归档', 'success');
      await loadHistoryPanel({ reset: true });
      await window.WorkspaceOverview?.refreshConversations?.();
    } catch (e) {
      toast('归档操作失败：' + e.message, 'warn');
    }
  }

  async function batchAssignHistory() {
    const ids = [..._historySelected];
    if (!ids.length) return;
    const projectId = el('history-batch-project')?.value || '';
    try {
      const resp = await fetch('/api/chat/sessions/batch-assign', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ session_ids: ids, project_id: projectId }),
      });
      const data = await resp.json();
      if (!resp.ok) throw new Error(data?.detail || `HTTP ${resp.status}`);
      _historySelected.clear();
      toast(`已批量调整 ${data.updated_count || 0} 条对话归属`, 'success');
      await loadHistoryPanel({ reset: true });
      await window.WorkspaceOverview?.refreshConversations?.();
    } catch (e) {
      toast('批量归类失败：' + e.message, 'warn');
    }
  }

  async function batchDeleteHistory(confirmed = false) {
    const ids = [..._historySelected];
    if (!ids.length) return;
    if (!confirmed) {
      _historyBatchDeleteConfirm = true;
      _renderHistoryBatchBar();
      return;
    }
    try {
      const resp = await fetch('/api/chat/sessions/batch-delete', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ session_ids: ids }),
      });
      const data = await resp.json();
      if (!resp.ok) throw new Error(data?.detail || `HTTP ${resp.status}`);
      if (ids.includes(currentSessionId)) {
        currentSessionId = null;
        renderMessages([]);
      }
      _historySelected.clear();
      _historyBatchDeleteConfirm = false;
      toast(`已删除 ${data.deleted_count || 0} 条对话`, 'success');
      await loadHistoryPanel({ reset: true });
      await window.WorkspaceOverview?.refreshConversations?.();
    } catch (e) {
      toast('批量删除失败：' + e.message, 'warn');
    }
  }

  async function previewAutoClassifyInHistory() {
    const panel = el('history-classify-preview');
    if (!panel) return;
    panel.hidden = false;
    panel.innerHTML = '<div class="history-inline-head"><span>正在分析可归类的历史对话…</span></div>';
    try {
      const resp = await fetch('/api/chat/sessions/auto-classify', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ dry_run: true }),
      });
      const data = await resp.json();
      if (!resp.ok) throw new Error(data?.detail || `HTTP ${resp.status}`);
      const items = data.classified || data.assignments || [];
      _historyClassifyItems = items;
      if (!items.length) {
        panel.innerHTML = `<div class="history-inline-head"><span>未发现可自动归类的新对话（可勾选下方对话批量指定项目）</span><button type="button" class="panel-btn" onclick="Chat.cancelAutoClassifyPreview()">关闭</button></div>`;
        return;
      }
      panel.innerHTML = `
        <div class="history-inline-head">
          <strong>自动归类预览（共 ${items.length} 条，可取消勾选不想移动的条目）</strong>
          <div class="history-inline-actions">
            <button type="button" class="panel-btn history-btn-primary" onclick="Chat.applyAutoClassifySelection()">确认归类</button>
            <button type="button" class="panel-btn" onclick="Chat.cancelAutoClassifyPreview()">取消</button>
          </div>
        </div>
        <div class="history-preview-list">${items.map((row, idx) => `
          <label class="history-preview-row">
            <input type="checkbox" data-classify-idx="${idx}" checked>
            <span class="history-preview-title">${escapeHtml(row.title || row.session_title || row.session_id)}</span>
            <span class="history-preview-arrow">→</span>
            <span class="history-proj-pill is-project">${escapeHtml(row.project_title || row.project_name || row.project_id)}</span>
          </label>`).join('')}
        </div>`;
    } catch (e) {
      panel.innerHTML = `<div class="history-inline-head"><span>自动归类预览失败：${escapeHtml(e.message)}</span><button type="button" class="panel-btn" onclick="Chat.cancelAutoClassifyPreview()">关闭</button></div>`;
    }
  }

  function cancelAutoClassifyPreview() {
    const panel = el('history-classify-preview');
    if (panel) { panel.hidden = true; panel.innerHTML = ''; }
    _historyClassifyItems = [];
  }

  async function applyAutoClassifySelection() {
    const panel = el('history-classify-preview');
    if (!panel) return;
    const chosen = Array.from(panel.querySelectorAll('[data-classify-idx]'))
      .filter(cb => cb.checked)
      .map(cb => _historyClassifyItems[Number(cb.dataset.classifyIdx)])
      .filter(Boolean)
      .map(row => ({ session_id: row.session_id, project_id: row.project_id }));
    if (!chosen.length) {
      toast('请至少勾选一条要归类的对话', 'warn');
      return;
    }
    try {
      const resp = await fetch('/api/chat/sessions/batch-assign', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ assignments: chosen }),
      });
      const data = await resp.json();
      if (!resp.ok) throw new Error(data?.detail || `HTTP ${resp.status}`);
      cancelAutoClassifyPreview();
      toast(`已归类 ${data.updated_count || 0} 条对话到对应项目`, 'success');
      await loadHistoryPanel({ reset: true });
      await window.WorkspaceOverview?.refreshConversations?.();
    } catch (e) {
      toast('执行归类失败：' + e.message, 'warn');
    }
  }

  async function previewCleanupEmpty() {
    const panel = el('history-cleanup-confirm');
    if (!panel) return;
    panel.hidden = false;
    panel.innerHTML = '<div class="history-inline-head"><span>正在统计空白会话…</span></div>';
    try {
      const resp = await fetch('/api/chat/sessions/cleanup-empty', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ dry_run: true, exclude_ids: currentSessionId ? [currentSessionId] : [] }),
      });
      const data = await resp.json();
      if (!resp.ok) throw new Error(data?.detail || `HTTP ${resp.status}`);
      _historyCleanupItems = data.sessions || [];
      if (!data.empty_count) {
        panel.innerHTML = `<div class="history-inline-head"><span>当前没有可清理的 0 消息空白会话</span><button type="button" class="panel-btn" onclick="Chat.cancelCleanupEmpty()">关闭</button></div>`;
        return;
      }
      panel.innerHTML = `
        <div class="history-inline-head">
          <span>发现 <strong>${data.empty_count}</strong> 条 0 消息空白会话（已保护当前会话），确认一键清理？</span>
          <div class="history-inline-actions">
            <button type="button" class="panel-btn history-btn-danger" onclick="Chat.confirmCleanupEmpty()">确认清理 (${data.empty_count})</button>
            <button type="button" class="panel-btn" onclick="Chat.cancelCleanupEmpty()">取消</button>
          </div>
        </div>`;
    } catch (e) {
      panel.innerHTML = `<div class="history-inline-head"><span>统计空会话失败：${escapeHtml(e.message)}</span><button type="button" class="panel-btn" onclick="Chat.cancelCleanupEmpty()">关闭</button></div>`;
    }
  }

  function cancelCleanupEmpty() {
    const panel = el('history-cleanup-confirm');
    if (panel) { panel.hidden = true; panel.innerHTML = ''; }
    _historyCleanupItems = [];
  }

  async function confirmCleanupEmpty() {
    try {
      const resp = await fetch('/api/chat/sessions/cleanup-empty', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ dry_run: false, exclude_ids: currentSessionId ? [currentSessionId] : [] }),
      });
      const data = await resp.json();
      if (!resp.ok) throw new Error(data?.detail || `HTTP ${resp.status}`);
      cancelCleanupEmpty();
      toast(`已清理 ${data.deleted_count || 0} 条空白会话`, 'success');
      await loadHistoryPanel({ reset: true });
      await window.WorkspaceOverview?.refreshConversations?.();
    } catch (e) {
      toast('清理空会话失败：' + e.message, 'warn');
    }
  }


  /**
   * 导出会话（带出处）。
   *
   * ⚠ 这条路以前是**断的**（2026-10-02 修）：承载导出 UI 的 `chat-history.js`
   *   根本没被 `index.html` 加载，唯一的组件挂载白名单 `RA_MOUNT_ONLY`
   *   里也没有 `chat-sidebar`。后端 `/api/chat/sessions/{id}/export` 一直
   *   可用，但**全仓没有第二个调用方** —— 用户点不到。上一笔刚修好的
   *   「导出带出处」因此用户也看不到。
   *   入口挂在**现行 UI** 的会话列表上（不复活 A1~A3 那一代的旧组件：
   *   `chat-sidebar` 带 `id="history-list"`，挂上去会让历史面板永远空白）。
   *
   * 两条落盘路径，结果**分别如实说**：
   *   - 桌面端（pywebview）：走 `js_api.save_text_file`，拿到**绝对路径**。
   *     WKWebView 里 `<a download>` 不可靠，且 `create_file_dialog` 在
   *     macOS 上会跨线程弹面板（见 desktop_bridge.py 的说明），已弃用。
   *   - 浏览器（开发模式）：`<a download>`，由浏览器自己决定存哪。
   *     这条**拿不到回执**，所以只说「已交给浏览器」，不说「已保存」。
   */
  async function exportSession(sid, fmt) {
    const format = (fmt === 'html') ? 'html' : 'md';
    const url = `/api/chat/sessions/${encodeURIComponent(sid)}/export?format=${format}`;
    let payload;
    try {
      const resp = await fetch(url);
      payload = await resp.json().catch(() => ({}));
    } catch (e) {
      toast('导出请求没发出去：' + e.message, 'warn');
      return;
    }
    if (!resp_ok(payload)) {
      toast('导出失败：' + (payload && payload.error ? payload.error : '接口没给出原因'), 'warn');
      return;
    }
    const name = String(payload.filename || ('对话.' + (format === 'html' ? 'html' : 'md')));

    // 桌面端：交给桥接落盘，拿得到绝对路径就能如实告诉用户存在哪
    const bridge = window.pywebview && window.pywebview.api;
    if (bridge && typeof bridge.save_text_file === 'function') {
      let r = null;
      try {
        r = await bridge.save_text_file(name, String(payload.content || ''));
      } catch (e) {
        toast('桌面落盘失败：' + e.message, 'warn');
        return;
      }
      if (r && r.ok && r.path) {
        // 文案只说「已保存到 <路径>」—— 这是后端复查过文件真的在那儿
        _copyText(r.path).then(() => {
          toast('已保存，路径已复制：' + r.path, 'success');
        }).catch(() => {
          toast('已保存到：' + r.path, 'success');
        });
      } else {
        // 没拿到路径就是没成功。不写「已导出」。
        toast('没能保存：' + ((r && r.reason) || '桥接没给出原因'), 'warn');
      }
      return;
    }

    // 浏览器：`<a download>` 没有回执，**只能**说交给浏览器了
    try {
      const blob = new Blob([String(payload.content || '')],
        { type: payload.media_type || 'text/plain;charset=utf-8' });
      const a = document.createElement('a');
      a.href = URL.createObjectURL(blob);
      a.download = name;
      document.body.appendChild(a);
      a.click();
      setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 1000);
      toast('已交给浏览器处理（存到哪由浏览器决定）', 'success');
    } catch (e) {
      toast('浏览器里触发下载失败：' + e.message, 'warn');
    }
  }

  /** 后端导出端点的成功判据：真的 ok 才算成功。 */
  function resp_ok(payload) {
    return !!payload && payload.status === 'ok' && typeof payload.content === 'string';
  }

  async function deleteSession(sid) {
    if (!confirm('确定删除此会话?')) return;
    try {
      const response = await fetch(`/api/chat/sessions/${sid}`, { method: 'DELETE' });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      if (currentSessionId === sid) {
        currentSessionId = null;
        renderMessages([]);
        scheduleContextUsage();   // 当前会话被删 → 用量归零
      }
      loadHistoryPanel({ reset: true });
      loadSessions();
      window.WorkspaceOverview?.refreshConversations?.();
      window.ProjectContext?.refresh?.();
      if (typeof window !== 'undefined' && typeof window.dispatchEvent === 'function' && typeof CustomEvent === 'function') {
        window.dispatchEvent(new CustomEvent('ra:session-changed', { detail: { sessionId: currentSessionId } }));
      }
    } catch (e) {
      alert('删除失败: ' + e.message);
    }
  }

  // ============ 技能面板 ============

  async function loadSkillsPanel() {
    const list = el('skills-list');
    if (!list) return;
    // 先用静态清单渲染出来,面板永远不会是空白;再异步补上真实注册表。
    list.innerHTML = '<div class="panel-loading">⏳ 加载中...</div>';
    _renderSkills();
    // 真实注册表:静态清单里有一半是"写了但没注册"的,点「使用」会真的
    // 返回 not_found(斜杠命令上线之后)。以前斜杠命令是死的,错了也看不出来。
    _loadRealSkills()
      .catch(() => { /* 拿不到就维持静态清单,下面已经渲染过了 */ })
      .then(() => loadSkillsPanel_status());
  }

  // 拿后端真实注册的 skill 名,用来给静态清单打「可用/未注册」标记。
  // 5 分钟缓存 —— 面板不是高频入口,不值得每次都打后端。
  let _realSkillsCache = null;
  async function _loadRealSkills() {
    if (_realSkillsCache && Date.now() - _realSkillsCache.at < 300000) {
      return _realSkillsCache.names;
    }
    const resp = await fetch('/api/skills/list');
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const data = await resp.json();
    const names = new Set((data.skills || []).map(s => s.name));
    _realSkillsCache = { at: Date.now(), names };
    _renderSkills(_lastSkillsHint);
    return names;
  }

  async function loadSkillsPanel_status() {
    try {
      const resp = await fetch('/api/llm/status');
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const data = await resp.json();
      if (!data || typeof data !== 'object' || Array.isArray(data)) {
        throw new Error('模型状态响应无效');
      }
      const v = window.LLMRuntimeView?.view
        ? window.LLMRuntimeView.view(data)
        : {
          state: 'unknown',
          provider: data.configured_provider || data.provider || '-',
          model: data.model || '',
          label: '生成未验证',
          title: '尚未取得当前模型的生成观测',
        };
      const target = [v.provider && v.provider !== '-' ? v.provider : '', v.model].filter(Boolean).join(' · ');
      const scope = target ? `（${target}）` : '';
      let hint;
      if (v.state === 'ok') {
        hint = `✅ ${v.label}${scope} · 可直接调用技能`;
      } else if (v.state === 'unconfigured') {
        hint = `⚠ ${v.label}${scope}：技能清单仍可查看，实际调用需先在 ⚙ 设置中配置模型`;
      } else if (v.state === 'error') {
        hint = `⚠ ${v.label}${scope}：技能清单仍可查看，实际调用需先检查 ⚙ 模型配置或服务连接`;
      } else {
        hint = `ℹ ${v.label}${scope}：尚未验证当前通道生成能力，技能清单可查看`;
      }
      _lastSkillsHint = hint;
      _lastSkillsHintState = v.state;
      _lastSkillsHintTitle = v.title || '';
      _renderSkills(hint);
    } catch (e) {
      // 降级:接口挂了也把清单留着,只提示状态查不到
      _lastSkillsHint = `⚠ 无法获取模型状态(${e.message})：以下为内置技能清单`;
      _lastSkillsHintState = 'error';
      _lastSkillsHintTitle = '';
      _renderSkills(_lastSkillsHint);
    }
  }
  let _lastSkillsHint = '';
  let _lastSkillsHintState = 'unknown';
  let _lastSkillsHintTitle = '';

  function _renderSkills(hint) {
    const list = el('skills-list');
    if (!list) return;
    const skills = KNOWN_SKILLS || [];
    if (!skills.length) {
      list.innerHTML = '<div class="panel-empty">⚡ 暂无可用技能</div>';
      return;
    }
    // 注册表拿到了就给每条标「可用 / 未注册」。未注册的置灰且不给「使用」按钮 ——
    // 让用户点一下才收到 not_found 是在浪费他的时间。
    const reg = _realSkillsCache && _realSkillsCache.names;
    const hintColor = _lastSkillsHintState === 'ok'
      ? 'var(--success)'
      : _lastSkillsHintState === 'error'
        ? 'var(--error)'
        : _lastSkillsHintState === 'unconfigured'
          ? 'var(--warning)'
          : '';
    const hintStyle = `padding:0 0 8px${hintColor ? `;color:${hintColor}` : ''}`;
    const hintHtml = hint
      ? `<div class="panel-hint" data-state="${escapeHtml(_lastSkillsHintState)}"${_lastSkillsHintTitle ? ` title="${escapeHtml(_lastSkillsHintTitle)}"` : ''} style="${hintStyle}">${escapeHtml(hint)}</div>`
      : '';
    list.innerHTML = hintHtml + skills.map(s => {
      const on = !reg || reg.has(s.cmd);
      const badge = !reg ? '' : on ? '' :
        '<span class="skill-badge" style="opacity:.6">未注册</span>';
      const btn = on
        ? `<button class="skill-use" onclick="useSuggestion('/${escapeHtml(s.cmd)} ')">使用</button>`
        : `<button class="skill-use" disabled title="后端没有注册这个技能">不可用</button>`;
      return `
      <div class="skill-item"${on ? '' : ' style="opacity:.55"'}>
        <span class="skill-icon">${escapeHtml(s.icon)}</span>
        <div class="skill-info">
          <div class="skill-name">${escapeHtml(s.name)}${badge}</div>
          <div class="skill-desc">${escapeHtml(s.desc)}</div>
          <div class="skill-cmd">/${escapeHtml(s.cmd)}</div>
        </div>
        ${btn}
      </div>`;
    }).join('');
  }

  // 建议 skill 清单（**人工挑选**，非按频次）
  //
  // ⚠️ 原来标题写「常用 skill 清单（人工挑选的"科研高频"）」——
  //   「常用」「高频」都暗示频次统计，而括号里自己写着「人工挑选」，
  //   自相矛盾。⚠️ 而这份清单**曾经**被统计卡拿去算「常用 skill」的总数
  //   （2026-10-04 已改：统计卡改读 `/api/skills/list` 的真实 count）。
  //   ⇒ 本清单的**名字**也要与它的真实身份对齐：它是**建议**，不是**统计**。
  //
  // ⚠️ 这份清单是**手写的**，曾经和后端真实注册表差 7 个（github_search、
  // code_reproduce、experiment_compare、arxiv_daily、report_generator、
  // python_sandbox、semantic 根本没注册）。以前斜杠命令是死的，点了也只是
  // 把 "/github_search xxx" 当普通聊天发出去，所以没人发现。斜杠命令真正
  // 接上后端之后，点一下就会真的返回 not_found。
  // 现在 _renderSkills 会用 /api/skills/list 的结果给每条标「可用/未注册」，
  // 拿不到注册表时保持原样渲染（不阻塞）。**新增条目时记得两边都对得上。**
  const KNOWN_SKILLS = [
    { icon: '📚', name: 'arxiv_search', desc: '从 arXiv 搜索学术论文', cmd: 'arxiv_search' },
    { icon: '🐙', name: 'github_search', desc: '搜索 GitHub 仓库与代码', cmd: 'github_search' },
    { icon: '🔗', name: 'citation_network', desc: '构建论文引用图谱', cmd: 'citation_network' },
    { icon: '🧪', name: 'code_reproduce', desc: '复现论文实验代码', cmd: 'code_reproduce' },
    { icon: '📄', name: 'pdf_parser', desc: '解析 PDF 文献内容', cmd: 'pdf_parser' },
    { icon: '📊', name: 'experiment_compare', desc: '对比多组实验数据', cmd: 'experiment_compare' },
    { icon: '📝', name: 'paper_review', desc: '论文审稿与质量评估', cmd: 'paper_review' },
    { icon: '📦', name: 'arxiv_daily', desc: 'arXiv 每日新论文摘要', cmd: 'arxiv_daily' },
    { icon: '📑', name: 'bibtex_manager', desc: '管理 BibTeX 文献库', cmd: 'bibtex_manager' },
    { icon: '🔍', name: 'citation_check', desc: '核查文中引用与链接是否真实', cmd: 'citation_check' },
    { icon: '📝', name: 'paper_summarizer', desc: '解析并结构化论文（标题/作者/摘要/章节）', cmd: 'paper_summarizer' },
    { icon: '🔬', name: 'semantic_scholar', desc: 'Semantic Scholar 检索与引用图谱', cmd: 'semantic_scholar' },
    { icon: '📈', name: 'report_generator', desc: '生成调研报告', cmd: 'report_generator' },
    { icon: '🐍', name: 'python_sandbox', desc: '运行 Python 代码片段', cmd: 'python_sandbox' },
    { icon: '🎯', name: 'semantic', desc: '语义检索(论文/记忆)', cmd: 'semantic' },
  ];

  // ============ 文件面板 ============

  async function loadFilesPanel() {
    const list = el('files-list');
    if (!list) return;
    if (window.FilesIndex && window.FilesIndex.refresh) return window.FilesIndex.refresh(list);
    list.innerHTML = '<p class="panel-empty" role="status">文件索引面板未能加载，请重新打开应用。</p>';
  }

  // ============ 监控面板(模态) ============
  //
  // 显隐只由 class="open" 说了算(css/cursor.css 的 .mp-bg / .mp-bg.open)。
  //
  // 这里以前同时写 `modal.style.display = 'flex'` 和 `classList.add('open')`，
  // 而 .mp-bg 的基础规则是 `display: none !important` —— !important 压过内联样式，
  // 那行赋值是**死代码**，面板能否显示全看下一行 add('open')。两套机制并存时，
  // 任何一处失手都表现为「点了没反应、控制台零报错」的哑按钮。
  // 现在 JS 只动 class，一个机制说了算；index.html 也不再写内联 display。

  const MONITOR_MODAL_ID = 'monitor-modal';
  const MONITOR_BODY_ID = 'monitor-body';

  /**
   * 取监控面板的正文节点；外壳/正文缺失时就地补齐。
   * 以前这里是 `if (!body) return;` 静默退出 —— 页面结构一旦对不上，
   * 按钮就永久哑掉且不留任何痕迹。现在改成自愈 + 明确告警。
   * @returns {HTMLElement|null} #monitor-body
   */
  function ensureMonitorModal() {
    let modal = el(MONITOR_MODAL_ID);
    if (!modal) {
      console.warn('[monitor] #' + MONITOR_MODAL_ID + ' 不存在，动态补建面板外壳');
      modal = document.createElement('div');
      modal.id = MONITOR_MODAL_ID;
      modal.className = 'mp-bg';
      modal.innerHTML = `
        <div class="mp-modal">
          <div class="mp-header">
            <span>📊 运行时监控</span>
            <div>
              <button class="mp-btn" onclick="refreshMonitor()" title="刷新">↻</button>
              <button class="mp-close" onclick="closeMonitor()" title="关闭">✕</button>
            </div>
          </div>
        </div>`;
      document.body.appendChild(modal);
    }
    let body = el(MONITOR_BODY_ID);
    if (!body) {
      console.warn('[monitor] #' + MONITOR_BODY_ID + ' 不存在，动态补建正文容器');
      body = document.createElement('div');
      body.id = MONITOR_BODY_ID;
      body.className = 'mp-body';
      (modal.querySelector('.mp-modal') || modal).appendChild(body);
    }
    return body;
  }

  async function openMonitor() {
    ensureMonitorModal();
    const modal = el(MONITOR_MODAL_ID);
    if (!modal) return;                       // 补建后仍拿不到：只有这一处可静默
    modal.classList.add('open');              // 唯一显隐开关
    await refreshMonitor();
  }

  function closeMonitor() {
    const modal = el(MONITOR_MODAL_ID);
    if (!modal) return;
    modal.classList.remove('open');
  }

  async function refreshMonitor() {
    const body = ensureMonitorModal();
    if (!body) return;
    body.innerHTML = '<div class="panel-loading">⏳ 加载中...</div>';
    try {
      const [overview, health] = await Promise.all([
        fetch('/api/monitor/overview').then(r => r.json()),
        fetch('/health').then(r => r.json()),
      ]);
      body.innerHTML = renderMonitorOverview(overview, health);
    } catch (e) {
      body.innerHTML = `<div class="panel-empty">⚠ 加载失败: ${escapeHtml(e.message)}</div>`;
    }
  }

  function renderMonitorOverview(o, h) {
    const req = o.requests || {};
    return `
      <div class="mp-grid">
        <div class="mp-card">
          <div class="mp-card-label">运行时长</div>
          <div class="mp-card-value">${h.uptime_s}s</div>
        </div>
        <div class="mp-card">
          <div class="mp-card-label">总请求数</div>
          <div class="mp-card-value">${req.total || 0}</div>
        </div>
        <div class="mp-card">
          <div class="mp-card-label">错误率</div>
          <div class="mp-card-value ${req.error_rate > 0 ? 'mp-warn' : ''}">${(req.error_rate || 0).toFixed(2)}%</div>
        </div>
        <div class="mp-card">
          <div class="mp-card-label">P50 延迟</div>
          <div class="mp-card-value">${(req.p50_ms || 0).toFixed(1)} ms</div>
        </div>
        <div class="mp-card">
          <div class="mp-card-label">P95 延迟</div>
          <div class="mp-card-value">${(req.p95_ms || 0).toFixed(1)} ms</div>
        </div>
        <div class="mp-card">
          <div class="mp-card-label">已注册模块</div>
          <div class="mp-card-value">${(h.modules || []).length}</div>
        </div>
      </div>
      <h4 class="mp-subhead">已注册模块</h4>
      <div class="mp-modules">
        ${(h.modules || []).map(m => `<span class="mp-module">${escapeHtml(m)}</span>`).join('')}
      </div>
      <h4 class="mp-subhead">LLM 调用</h4>
      <div class="mp-modules">
        <span class="mp-module">调用 ${o.llm_calls_total || 0} 次</span>
        <span class="mp-module">错误 ${(o.llm && o.llm.errors) || 0} 次</span>
        <span class="mp-module">平均 ${((o.llm && o.llm.avg_ms) || 0).toFixed(0)} ms</span>
      </div>
      <h4 class="mp-subhead">健康检查 ${(o.health && o.health.ok) ? '✅' : '⚠'}</h4>
      <div class="mp-modules">
        ${Object.entries((o.health && o.health.checks) || {}).map(([k, v]) => `
          <span class="mp-module">${(v && v.ok) ? '✅' : '⚠'} ${escapeHtml(k)}: ${escapeHtml((v && v.detail) || '-')}</span>
        `).join('') || '<div class="panel-empty">无数据</div>'}
      </div>
      ${(o.alerts || []).length ? `
        <h4 class="mp-subhead">告警</h4>
        <div class="mp-recent">
          ${o.alerts.map(a => `<div class="mp-req-row"><span class="mp-warn">${escapeHtml(typeof a === 'string' ? a : JSON.stringify(a))}</span></div>`).join('')}
        </div>` : ''}
      <h4 class="mp-subhead">最近请求(最近 ${(req.recent || []).length} 条)</h4>
      <div class="mp-recent">
        ${(req.recent || []).slice(-12).reverse().map(r => `
          <div class="mp-req-row">
            <span class="mp-req-method ${(r.method||'').toLowerCase()}">${escapeHtml(r.method || '?')}</span>
            <span class="mp-req-path">${escapeHtml(r.path || '?')}</span>
            <span class="mp-req-status status-${Math.floor((r.status||0)/100)}xx">${r.status || '-'}</span>
            <span class="mp-req-ms">${(r.ms || 0).toFixed(1)}ms</span>
            <span class="mp-req-ts">${escapeHtml(r.ts || '')}</span>
          </div>
        `).join('') || '<div class="panel-empty">无记录</div>'}
      </div>
    `;
  }

  // ============ 历史加载 ============

  function renderMessages(messages) {
    const container = el('messages');
    container.innerHTML = '';
    // ⚠ 留下**当前显示的这一份**。消息存在服务端、闭包里没有 messages 数组，
    //   所以「index → 原文」这个映射只能来自这里；
    //   编辑态要拿原文回填 textarea，不留住就没得回填。
    //   slice() 是必要的：调用方可能复用/改写原数组。
    _viewMessages = Array.isArray(messages) ? messages.slice() : [];
    if (!_viewMessages.length) {
      container.innerHTML = defaultEmptyState;
      return;
    }
    for (let i = 0; i < _viewMessages.length; i++) {
      appendMessage(_viewMessages[i], i);
    }
    scrollToBottom();
  }

  function appendMessage(m, index) {
    const container = el('messages');
    const empty = container.querySelector('.empty-state');
    if (empty) empty.remove();

    let node;
    if (m.role === 'user') {
      node = renderUserMessage(m.content, m.ts);
      // ⚠ 只给**用户自己**的消息挂编辑入口 —— 后端的
      //   `edit_and_regenerate` 改的是「这条提问 + 它之后的全部回复」，
      //   拿去编辑助手自己的回复语义上就不成立。
      //   ⚠ index 是**整个消息数组**里的下标，而页面上的
      //     `.message-container.user` 只是用户消息的子序列
      //     （`tool_edit` / `tool_bash` 那些会插在中间）。
      //     两边序号对不上 ⇒ 用 `nth` 定位会指错人。
      //     ⇒ `startEditMessage` 里同样按**整个数组的下标**去取
      //       `_viewMessages[index]`，并在 role !== 'user' 时直接返回，
      //       不做「按子序列换算」那种看着聪明、实际对不上的映射。
      if (typeof index === 'number') injectEditAction(node, index);
    } else if (m.role === 'tool_edit') node = renderEditTool(m);
    else if (m.role === 'tool_bash') node = renderBashTool(m);
    else node = renderAssistantMessage(m.content, m.ts, false, m.sources, window.ChatTrace ? '' : m.thinking, m.citation_audit);
    container.appendChild(node);
    if (m.role === 'assistant') renderGenerationState(node, m.generation_status);
    if (m.role === 'assistant' && window.GenerationProvenance) window.GenerationProvenance.mount(node, m.generation_provenance);
    if (m.role === 'assistant' && window.PersonalMemory) window.PersonalMemory.mountStatus(node, m.personal_memory);
    if (m.role === 'assistant' && window.ProjectChat) window.ProjectChat.mountStatus(node, m.research_project);
    if (m.role === 'assistant' && m.workflows) restoreChatWorkflows(m.workflows, node);
    if (m.role === 'assistant' && window.ClaimReview) {
      window.ClaimReview.mount(node, { sessionId: currentSessionId, index, message: m });
    }
    // ★ 2026-10-03：回放/重新生成时把**落盘的**检索状态渲染出来。
    //   这一步是「同步路径丢状态」那个缺陷的另一半 —— 后端已经把
    //   `local_search` 随消息存下来了，前端不读就等于没存。
    //   走的是同一条 SSE 路径的渲染函数，所以两种入口看到的措辞一致。
    //
    //   ⚠ 必须真的执行：只改后端就收工 = 又一次「载荷算对了但从没被投递」。
    if (m.role === 'assistant' && window.ChatTrace) {
      window.ChatTrace.restore(node, m);
    } else {
      if (m.role === 'assistant' && m.web_search && Array.isArray(m.web_search.results) && m.web_search.results.length) {
        renderWebSearchBlock(m.web_search, node);
      }
      if (m.role === 'assistant' && m.local_search) {
        try { renderLocalSearchStatus(m.local_search, node); } catch (e) { console.warn('渲染检索状态失败', e); }
      }
      if (m.role === 'assistant' && Array.isArray(m.tool_trace) && m.tool_trace.length) {
        renderToolTrace(m.tool_trace, node);
      }
    }
    if (m.role === 'assistant' && Array.isArray(m.agent_todos) && m.agent_todos.length) {
      renderAgentTodos({ todos: m.agent_todos }, node);
    }
    if (m.role === 'assistant' && Array.isArray(m.agent_todos) && m.agent_todos.length) {
      renderAgentTodos({ todos: m.agent_todos }, node);
    }
    if (m.role === 'assistant' && window.GenerationFailure) {
      window.GenerationFailure.mount(node, {sessionId: currentSessionId, index, message: m,
        isLatest: index === _viewMessages.length - 1, onRetry: sendMessage});
    }
  }

  // ── 消息编辑 + 重新生成（A-036）────────────────────────────────
  //
  // ⚠⚠⚠ 为什么是「折进本文件」而不是「给 message-edit.js 加个 script 标签」
  //
  // 2026-10-07 实测：`message-edit.js` / `message-favorite.js` /
  // `message-feedback.js` 等 **8 个前端文件没有任何页面加载**
  // （枚举 `app/frontend/js` 下全部 26 个文件 × 全部 HTML，
  //   加载表只覆盖 20 个）。而它与本文件是**结构性不兼容**，不是加载一下就能用：
  //
  //   1. 它读全局 `messages` / `currentSessionId`，调全局 `renderMessages(false)`。
  //      而本文件是 IIFE，闭包里**根本不存在 `messages` 数组** ——
  //      消息在服务端，本文件只渲染「传进来的那个数组」。
  //      `renderMessages(messages)` 是**纯渲染器**，不是「从全局状态重画」。
  //      ⇒ 那句 `renderMessages(false)` 传进去的是 `false`，
  //        真跑到也是 `if (!messages || messages.length === 0)` 分支 ——
  //        **渲染成空态**。所以就算加标签，它也只会把聊天区清空。
  //
  //   2. 它依赖 `#msg-${index}` / `.message-body` / `.message-actions`。
  //      本文件的 `renderUserMessage` 产出的是
  //      `.message-container > .message-avatar + .message-content + .message-meta`
  //      —— 那三个节点全仓 0 处产出（`.message-actions` 只有那两份悬空文件自己写）。
  //
  // ⇒ 所以把能力**折进本文件**，与消息状态同处一个作用域。
  //    另两份（`message-favorite.js` 235 行 / `message-feedback.js` 123 行）
  //    已一并删除：同样悬空、依赖同一个不存在的 DOM 结构。
  //    ⚠ 但 `theme.css` 里的 `.msg-action-btn` / `.cm-edit-*` 样式**保留** ——
  //      它们本来就是给这套 UI 写的，删了将来重做还得重写一遍。
  //
  // ## 为什么「编辑内容要保留」（这条来自 1c7e8ec，搬过来时一并保留）
  //
  // 用户写的编辑内容**只存在于 DOM 的 textarea 里**：
  //   · 没有任何草稿/localStorage 兜底
  //   · 保存路径上从没写过 `messages[index].content`
  // ⇒ 所以**失败时绝不能重渲染**（重渲染会把 textarea 连同文字一起抹掉）。
  //   正确做法：把编辑框留在原地、回填、聚焦，让用户自己决定改不改、要不要重来。

  /** 当前**正在显示**的消息数组。index → 原文 的映射只能从这里来。 */
  let _viewMessages = [];
  /** 正在编辑的消息下标；null = 没在编辑。 */
  let _editingIndex = null;

  /**
   * 重新生成的最长等待（毫秒）。
   *
   * ⚠ 这个端点是**阻塞**的：后端要等 LLM 把整条回复生成完才返回
   *   （`edit_and_regenerate`，chat.py）。实测普通提问几十秒，
   *   长回复更久 ⇒ 3 分钟是给长回复留的余量。
   *
   * ⚠⚠ 超时**不等于失败**。abort 只让**前端不再等**，
   *   后端那个请求照样在跑、照样会落库。
   *   ⇒ 文案绝不能写「失败」—— 那会让用户以为白改了并立刻重试，
   *   于是**两次生成叠在一起**（这是 5267bb3 删掉那句
   *   「最多 8 秒」的同一个后果：承诺的时间比真实耗时短一个量级）。
   */
  const REGEN_TIMEOUT_MS = 180000;

  function _deriveDocTitle(rawText) {
    const text = String(rawText || '').trim();
    if (!text) return '对话回复';
    const heading = text.match(/^#{1,3}\s+(.+)$/m);
    const raw = heading ? heading[1] : (text.split(/\r?\n/).find(l => l.trim()) || '对话回复');
    const clean = raw.replace(/[`*_#>\[\]]/g, '').trim();
    return (clean || '对话回复').slice(0, 48);
  }

  /** 给助手回复挂载紧凑的「预览 / Word / LaTeX / PPT」快捷操作。 */
  function injectAssistantActions(node, rawText) {
    if (!node || !String(rawText || '').trim()) return;
    node.querySelectorAll?.('.dsh-assistant-actions')?.forEach?.(el => el.remove?.());
    const text = String(rawText || '');
    const title = _deriveDocTitle(text);
    const bar = document.createElement('div');
    bar.className = 'message-actions dsh-assistant-actions';
    bar.setAttribute?.('role', 'group');
    bar.setAttribute?.('aria-label', '回复快捷操作');
    const buttons = [
      ['预览', '在右侧栏并排预览', () => window.DshInspector?.openPreview?.({ title, trackLabel: '对话产物', body: text })],
      ['Word', '导出为 Word (.docx)', () => window.DshInspector?.exportDocument?.(title, text, 'docx', '对话导出')],
      ['LaTeX', '导出为 LaTeX (.tex)', () => window.DshInspector?.exportDocument?.(title, text, 'tex', '对话导出')],
      ['PPT', '导出为汇报 PPT (.pptx)', () => window.DshInspector?.exportDocument?.(title, text, 'pptx', '对话导出')],
    ];
    for (const [label, tip, handler] of buttons) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'msg-action-btn';
      btn.title = tip;
      btn.textContent = label;
      btn.addEventListener('click', (e) => {
        e.stopPropagation();
        handler();
      });
      bar.appendChild(btn);
    }
    node.appendChild(bar);
  }

  /** 给用户消息注入 ✏️ 按钮。 */
  function injectEditAction(node, index) {
    const content = node.querySelector('.message-content');
    if (!content) return;
    // ⚠⚠⚠ 必须记下**整个消息数组里的下标**。
    //   页面上的 `.message-container.user` 是用户消息的**子序列**
    //   （中间会插 `tool_edit` / `tool_bash`），两个序号**对不上**。
    //   所以不能靠 `querySelectorAll(...)[index]` 反查 —— 那样在有工具消息时
    //   会静默定位到**别人**的提问上，改错一条还以为是这个功能坏了。
    //   ⇒ 用属性把下标钉在节点上。
    node.dataset.msgIndex = String(index);
    const actions = document.createElement('div');
    actions.className = 'message-actions';
    const btn = document.createElement('button');
    btn.className = 'msg-action-btn cm-edit-trigger';
    btn.title = '编辑并重新生成';
    btn.textContent = '✏️';
    btn.addEventListener('click', (e) => {
      e.stopPropagation();
      startEditMessage(index);
    });
    actions.appendChild(btn);

    // ── A-035 收藏：同一组按钮里加 ⭐ ──────────────────────
    // ⚠ 后端 `/api/favorites` 三个端点早就在（`app/backend/favorite.py:148/152/174`）
    //   且侧边栏那颗 ⭐ 按钮 `onclick="cmOpenFavoritesPanel()"` 也一直挂在那儿
    //   —— 而那个函数**全仓没有定义** ⇒ 点一下就是 `ReferenceError`。
    //   CSS 也早写好了（`theme.css:297-390` 十个 `.cm-fav-*` 类）。
    //   ⇒ 这是又一处「代码在、界面里没有」，只是这次连入口都在、只差实现。
    const favBtn = document.createElement('button');
    favBtn.className = 'msg-action-btn cm-fav-trigger';
    favBtn.title = '收藏这条消息';
    favBtn.textContent = '⭐';
    // ⚠ `currentSessionId` 是**变量**不是函数（chat.js:12 `let currentSessionId`）
    //   —— 写成 `currentSessionId()` 会直接 TypeError。
    favBtn.dataset.favSession = currentSessionId || '';
    favBtn.addEventListener('click', (e) => {
      e.stopPropagation();
      const m = (_viewMessages || [])[index];
      toggleFavorite(favBtn.dataset.favSession, index,
        m ? String(m.content || '') : '', m ? String(m.role || '') : '');
    });
    actions.appendChild(favBtn);

    content.parentNode.insertBefore(actions, content.nextSibling);
  }

  /** 按 `data-msg-index` 找回那条消息的 DOM 节点。 */
  function _userNode(index) {
    return el('messages').querySelector(
      '.message-container.user[data-msg-index="' + index + '"]');
  }

  /**
   * 进入编辑态：把 `.message-content` **就地**换成 textarea。
   *
   * ⚠ 刻意**不**整列表重渲染 —— 那会把刚写的字抹掉（见上面那段）。
   */
  function startEditMessage(index) {
    if (isStreaming) {
      toast('正在生成回复，等这一条跑完再编辑', 'info');
      return;
    }
    const m = _viewMessages[index];
    if (!m || m.role !== 'user') return;

    const container = el('messages');
    // ⚠ 按 `data-msg-index` 定位，不用 `#msg-N`（renderUserMessage 根本不设 id，
    //   旧实现找的就是这个 id，所以它从来定位不到节点），
    //   也不用 `querySelectorAll(...)[index]`（那是子序列下标，会指错人）。
    const node = _userNode(index);
    if (!node) return;
    const content = node.querySelector('.message-content');
    if (!content) return;

    if (_editingIndex !== null && _editingIndex !== index) cancelEditMessage();

    _editingIndex = index;
    const original = String(m.content == null ? '' : m.content);
    content.innerHTML = '';

    const editor = document.createElement('textarea');
    editor.className = 'cm-edit-textarea';
    editor.value = original;
    editor.rows = Math.min(10, Math.max(2, original.split('\n').length));
    content.appendChild(editor);
    editor.focus();
    editor.setSelectionRange(editor.value.length, editor.value.length);

    const bar = document.createElement('div');
    bar.className = 'cm-edit-actions';
    const save = document.createElement('button');
    save.className = 'cm-edit-save';
    save.textContent = '保存并重新生成';
    save.addEventListener('click', () => saveEditMessage(index));
    const cancel = document.createElement('button');
    cancel.className = 'cm-edit-cancel';
    cancel.textContent = '取消';
    cancel.addEventListener('click', () => cancelEditMessage());
    bar.append(save, cancel);
    content.appendChild(bar);

    editor.addEventListener('keydown', (e) => {
      if (e.key === 'Escape') {
        e.preventDefault();
        cancelEditMessage();
      } else if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) {
        e.preventDefault();
        saveEditMessage(index);
      }
    });
  }

  /** 退出编辑态：这次**可以**整列表重渲染（用户主动放弃，内容不需要留）。 */
  function cancelEditMessage() {
    _editingIndex = null;
    const msgs = _viewMessages;
    renderMessages(msgs);
  }

  /**
   * 保存失败时的处置：**不重渲染**，把编辑框留在原地并回填。
   *
   * ⚠ 必须把 `_editingIndex` 恢复回来：`saveEditMessage` 在发请求**之前**
   *   就把它置成了 null（那是对的，请求期间不该再编辑同一条），
   *   失败后不恢复的话，状态停在「没人正在编辑」而页面上还挂着一个
   *   能继续改的 textarea —— 两边说法不一致。
   *
   * @param {number} index        正在编辑的消息下标
   * @param {HTMLElement} editor  编辑框（还挂在页面上时）
   * @param {string} newText      这次提交的内容（编辑框已被清掉时的兜底）
   * @param {string} reason       真实原因
   * @param {boolean} timedOut    是不是**超时**（超时不能说「失败」）
   */
  function keepEditAfterFailure(index, editor, newText, reason, timedOut) {
    const tip = timedOut
      // ⚠ 超时 ≠ 失败。后端那个请求还在跑、可能已经落库了。
      ? `${reason}。**后端可能仍在生成**（这次请求没有被取消），`
        + '稍后刷新会话能看到结果；你也可以改成更短的提问再试。'
        + '编辑内容已保留。'
      : `${reason}。编辑内容已保留，可修改后重试。`;
    if (editor && editor.isConnected) {
      _editingIndex = index;
      editor.removeAttribute('disabled');
      if (newText && editor.value !== newText) editor.value = newText;
      editor.focus();
      toast(tip, 'error');
    } else {
      // 编辑框已被清掉（切会话等）⇒ 至少把内容还回去，别凭空吞掉
      toast(tip + ' 你编辑的内容：' + newText, 'error');
    }
  }

  /** 保存 → 后端改内容 + 截断 + 重新生成 → 整列表按**后端返回**重画。 */
  async function saveEditMessage(index) {
    if(!sessionScopeReady){toast('会话范围尚未确认，请重新打开会话。','error');return;}
    const m = _viewMessages[index];
    if (!m) return;
    const node = _userNode(index);
    const editor = node ? node.querySelector('.cm-edit-textarea') : null;
    if (!editor) {
      // ⚠ 别在这里说「内容不能为空」—— 用户明明写了字，
      //   是**编辑框被别的渲染弄没了**（切会话、收到一条推送等）。
      //   告诉他实话：内容已经不在页面上了，重写一条更省事。
      toast('这条消息的编辑框已经不在页面上了（内容没保住）。'
        + '可以点 ✏️ 重新编辑，或直接把新内容发出去。', 'error');
      return;
    }
    const newText = String(editor.value || '').trim();
    if (!newText) {
      toast('内容不能为空', 'info');
      return;
    }
    if (newText === String(m.content == null ? '' : m.content)) {
      cancelEditMessage();      // 没改 → 直接退出
      return;
    }

    const ctl = (typeof AbortController !== 'undefined') ? new AbortController() : null;
    const timer = ctl ? setTimeout(() => ctl.abort(), REGEN_TIMEOUT_MS) : null;
    _editingIndex = null;
    toast('正在重新生成…（这一步要等模型把整条回复写完）', 'info');

    try {
      const init = {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          session_id: currentSessionId, index, content: newText,
        }),
      };
      if (ctl) init.signal = ctl.signal;
      const resp = await fetch('/api/chat/regenerate', init);
      const data = await resp.json().catch(() => null);
      if (timer) clearTimeout(timer);

      if (!data || data.status !== 'ok') {
        keepEditAfterFailure(index, editor, newText,
          '重新生成失败：' + ((data && data.error) || `HTTP ${resp.status}`), false);
        return;
      }

      // ⚠ 重画必须用**后端返回的**消息数组，而不是本地那份 ——
      //   后端截断了旧回复并写入了新回复，本地数组是旧的。
      const msgs = (data.session && data.session.messages) || null;
      if (msgs) {
        renderMessages(msgs);
        restoreScopeFromMessages(msgs);
        scheduleContextUsage();
      }
      if (data.error) {
        toast('回复未完成，消息已按你的改动保存：' + data.error, 'error');
      } else {
        toast('已重新生成', 'success');
      }
    } catch (e) {
      if (timer) clearTimeout(timer);
      const aborted = e && e.name === 'AbortError';
      keepEditAfterFailure(index, editor, newText,
        aborted
          ? `等了 ${Math.round(REGEN_TIMEOUT_MS / 1000)} 秒后端还没回`
          : '重新生成失败：' + (e && e.message ? e.message : e),
        aborted);
    }
  }

  async function loadSessions() {
    try {
      const resp = await fetch('/api/chat/sessions');
      const data = await resp.json();
      const tab = document.querySelector('#tabbar .tab.active');
      if (tab) {
        const sessions = data.sessions || data || [];
        tab.innerHTML = `<span>⚡</span><span>Composer</span><span style="opacity:0.6;font-size:11px">· ${sessions.length}</span><span class="close">×</span>`;
      }
    } catch (e) { console.warn(e); }
  }

  async function loadSession(id) {
    const token=++sessionLoad;sessionScopeReady=false;
    const controller=new AbortController(),timer=setTimeout(()=>controller.abort(),8000);
    if(window.ProjectChat) {
      window.ProjectChat.clearPending?.();
      window.ProjectChat.showScope(null,'loading');
    }
    currentSessionId = id;
    _resetInputHistory(true);   // 换会话 → 输入历史跟着换（范围限定为本会话）
    if (typeof clearSendQueue === 'function') clearSendQueue();
    // 新建会话可以保留停靠的工作区，历史入口仍切到聊天视图。
    const keepWorkspace = arguments[1] === true;
    if (!keepWorkspace) setActivity('chat');
    try {
      const resp = await fetch(`/api/chat/sessions/${id}`,{signal:controller.signal});
      const data = await resp.json();
      if(token!==sessionLoad||currentSessionId!==id)return false;
      if(resp.ok===false||data.status!=='ok'||!data.session||data.session.id!==id||!Array.isArray(data.session.messages))throw Error('会话读取未确认');
      // ⚠ 后端返回的是信封：`{"status":"ok","session":{...,"messages":[...]}}`，
      //   消息在 **session 下面**，不在顶层。早先写 `data.messages` 恒为 undefined
      //   → `|| []` 兜底成空数组 → **点任何一条历史会话，聊天区都是全白的**
      //   （看着像"历史坏了"）。同文件 createNewSession 里读 id 时用的是
      //   `data.session?.id || data.id`，这里按同一约定兜两层。
      const sess = data.session || data;
      const msgs = Array.isArray(sess.messages) ? sess.messages : [];
      if (!msgs.length) {
        console.warn('[loadSession] 会话没有消息可渲染:', id, data);
      }
      renderMessages(msgs);
      if (typeof renderCompactionBanner === 'function') renderCompactionBanner(sess.compaction);
      restoreScopeFromMessages(msgs);
      sessionScopeReady=true;
      if(window.ProjectChat)window.ProjectChat.showScope(sess);
      if (typeof window !== 'undefined' && typeof window.dispatchEvent === 'function' && typeof CustomEvent === 'function') {
        window.dispatchEvent(new CustomEvent('ra:session-changed', { detail: { sessionId: currentSessionId, title: sess.title || '新对话' } }));
      }
      scheduleContextUsage();   // 切会话 → 重算上下文用量
      return true;
    } catch (e) {
      if(token!==sessionLoad)return false;
      if(window.ProjectChat)window.ProjectChat.showScope(null,'unavailable');
      toast('会话读取失败，请重新打开后再发送。','error');console.warn(e);return false;
    } finally {clearTimeout(timer);}
  }

  /**
   * 从落盘消息里**重建单篇作用域**。
   *
   * ## 为什么必须有（2026-10-03 实测）
   *
   * `paperScope` 是纯内存变量（`let paperScope = null`），刷新或切会话就清零。
   * 而 sources 随消息落盘。
   * ⇒ 现象是**界面上看起来对的那一篇，下一次提问却不是**：
   *   用户点开一条「正在读 Voyager」的历史会话，聊天区里四张引用卡
   *   标题都是 Voyager，输入框上**却没有任何作用域提示**，
   *   下一句「继续」走的是**全库检索**（chat.py 里 `if scoped_paper` 才排除已读块）
   *   —— 那 8 段刚显示过的内容会**再出现一次**。
   *
   * ## ⚠ 为什么**不能**从「来源只有 1 篇」反推（这条被实测打脸过）
   *
   * 第一版就是这么写的（`pids.length === 1 → 恢复作用域`），看起来成立。
   * 但**全库检索去重后也常常只剩 1 篇**：实测 `AcoustoBots` 这种生僻专名，
   * 一次**普通全库提问**只命中 1 篇论文。
   * ⇒ 反推会把那次提问误判成「在问这一篇」，之后每一句都被下发 paper_id
   *   **锁死在这一篇**，跨篇问题永远召不回别的论文，
   *   而界面上根本看不出这个作用域是哪来的 —— 比「作用域丢了」更坏。
   *
   * 正确做法是**信落盘的标记**（后端 `extra["scoped"]`），
   * 那个字段是这一轮真实发生过的检索方式，不是推断。
   * 旧会话（标记缺失）**不猜** —— 宁可回到全库。
   */
  function restoreScopeFromMessages(messages) {
    const list = Array.isArray(messages) ? messages : [];
    for (let i = list.length - 1; i >= 0; i--) {
      const m = list[i];
      if (!m || m.role !== 'assistant') continue;
      // ⚠ 必须先看标记再碰 sources。标记缺失（老会话）就是「不知道」，
      //   不是「不是」也不是「是」—— 两种猜法都会错。
      if (m.scoped !== true) continue;
      const srcs = Array.isArray(m.sources) ? m.sources : [];
      if (!srcs.length) continue;
      const pids = [...new Set(srcs.map(s => String(s.paper_id || '').trim())
        .filter(Boolean))];
      if (pids.length !== 1) return clearPaperScope();   // 跨篇 → 不猜
      const title = srcs.find(s => s.title || s.title_en) || {};
      setPaperScope(pids[0], title.title || title.title_en || pids[0]);
      return;
    }
    clearPaperScope();
  }

  function enterProjectEmptyState(project) {
    currentSessionId = null;
    _resetInputHistory(true);
    clearPaperScope();
    sessionScopeReady = true;
    ++sessionLoad;
    renderMessages([]);
    const container = el('messages');
    const empty = container?.querySelector('#empty-state');
    if (empty && project) {
      const stagePrompt = window.ProjectChat?.promptForStage?.(project.stage) || '请基于当前项目目标，帮我梳理下一步和关键验证点。';
      const obj = String(project.objective || '').trim();
      const summary = obj ? obj.slice(0, 140) + (obj.length > 140 ? '…' : '') : '直接在下方输入消息，首条提问将自动归属到本项目。';
      empty.innerHTML = `
        <h2>这个项目下一步做什么？</h2>
        <p>${escapeHtml(summary)}</p>
        <div class="suggestion-chips">
          <button type="button" class="suggestion-chip" data-prompt="${escapeHtml(stagePrompt)}" onclick="useSuggestion(this.dataset.prompt)">梳理项目下一步</button>
          <button type="button" class="suggestion-chip" data-prompt="结合本项目当前进展，列出今天最值得优先完成的 3 件事" onclick="useSuggestion(this.dataset.prompt)">列出今日优先事项</button>
        </div>`;
    }
    scheduleContextUsage();
  }

  function _maybePrepareProjectNewSession(rawOpts) {
    const opts = (rawOpts && typeof rawOpts === 'object') ? rawOpts : {};
    const win = typeof window !== 'undefined' ? window : null;
    const freeTrigger = Boolean(
      opts.free
      || win?.event?.currentTarget?.dataset?.newSessionScope === 'free'
      || win?.event?.target?.closest?.('[data-new-session-scope="free"]')
    );
    if (!freeTrigger && typeof currentView !== 'undefined' && currentView === 'chat' && win?.ProjectChat?.prepare && win?.ProjectContext?.getActiveProjects) {
      const pendingProj = win.ProjectChat.getPendingProject?.();
      const activeList = win.ProjectContext.getActiveProjects() || [];
      const currentSess = win.WorkspaceOverview?.getState?.()?.sessions?.find(s => s.id === currentSessionId);
      const boundProject = pendingProj || (currentSess?.project_id ? activeList.find(p => p.id === currentSess.project_id) : null);
      if (boundProject) {
        win.ProjectChat.prepare(boundProject);
        toast(`✓ 已在项目「${boundProject.title}」下就绪新对话`, 'success');
        return true;
      }
    }
    win?.ProjectChat?.clearPending?.();
    return false;
  }

  async function createNewSession() {
    if (typeof _maybePrepareProjectNewSession === 'function' && _maybePrepareProjectNewSession(arguments[0])) return null;
    const preferredTitle = arguments[0]?.title;
    const title = typeof preferredTitle === 'string' && preferredTitle.trim() ? preferredTitle.trim() : '新会话';
    try {
      const resp = await fetch('/api/chat/sessions', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ title }),
      });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const data = await resp.json();
      const sessionId = data.session?.id || data.id || null;
      const keepWorkspace = !!globalThis.window?.CopilotDrawer?.isOpen?.();
      currentSessionId = sessionId;
      if (typeof clearSendQueue === 'function') clearSendQueue();
      const inputEl = typeof el === 'function' ? el('input') : null;
      if (inputEl && String(inputEl.value || '').trim() === '我想探索下面这个问题，请提出可验证的假设和备选方向：') {
        inputEl.value = '';
        if (inputEl.style) inputEl.style.height = 'auto';
      }
      if (sessionId) {
        if (!await loadSession(sessionId, keepWorkspace)) return;   // loadSession 里会清空输入历史
      } else {
        // 后端没回 id 也要有可见效果:回到空态,而不是"点了像没点"
        _resetInputHistory(true);
        if (!keepWorkspace) setActivity('chat');
        renderMessages([]);
        // ⚠ 这一支**绕过了 loadSession**，所以作用域不会被
        //   `restoreScopeFromMessages` 清掉 —— 新会话里却还挂着
        //   上一篇的「正在问：XXX」，下一句提问就打到那篇上去。
        clearPaperScope();
        sessionScopeReady=true;++sessionLoad;
        if(window.ProjectChat)window.ProjectChat.showScope(null);
        scheduleContextUsage();
      }
      loadSessions();
      if (typeof window !== 'undefined' && typeof window.dispatchEvent === 'function' && typeof CustomEvent === 'function') {
        window.dispatchEvent(new CustomEvent('ra:session-changed', { detail: { sessionId: currentSessionId, title: data.session?.title || '新对话' } }));
      }
      toast('✓ 已新建会话', 'success');
      return sessionId;
    } catch (e) {
      // 不用 alert():WKWebView 里原生对话框经常根本不弹,等于静默失败
      console.error('[createNewSession]', e);
      toast(`✕ 新建会话失败: ${e.message || e}`, 'error');
    }
  }

  async function openExploration() {
    const sessionId = await createNewSession({free: true, title: '自由探索'});
    if (sessionId) window.useSuggestion?.('我想探索下面这个问题，请提出可验证的假设和备选方向：\n');
    return sessionId;
  }

  // 兼容旧历史入口。
  function toggleHistory() {
    if (currentView === 'chat') return toggleHistoryPane();
    return setActivity('history');
  }

  // ============ 附件(📎)与引用(@) ============
  // 后端目前没有任何上传端点(app/backend 下无 /api/files/upload 之类),
  // 所以这里不假装能传文件内容:只把「文件名 + 大小」记成可见的附件条,
  // 发送时作为一行提示拼在正文前面 —— 用户和模型看到的都是同一句实话。
  const _attachments = [];   // [{ name, size }]

  function _fmtSize(bytes) {
    const b = Number(bytes) || 0;
    if (b < 1024) return `${b} B`;
    if (b < 1024 * 1024) return `${(b / 1024).toFixed(1)} KB`;
    return `${(b / 1024 / 1024).toFixed(1)} MB`;
  }

  /** 长一点的说明用 util.js 的 showToast(3.6s),退回 chat 自带 toast */
  function _notice(text) {
    if (typeof window.showToast === 'function') {
      window.showToast(text, { type: 'warn', duration: 3600 });
      return;
    }
    toast(text, 'info');
  }

  function _ensureFileInput() {
    const inp = el('composer-file-input');
    if (!inp || inp.dataset.bound === '1') return inp;
    inp.dataset.bound = '1';
    inp.addEventListener('change', () => {
      const files = Array.from(inp.files || []);
      inp.value = '';   // 清空,允许再次选同一个文件
      if (!files.length) return;
      for (const f of files) {
        if (_attachments.some(a => a.name === f.name && a.size === f.size)) continue;
        _attachments.push({ name: f.name, size: f.size });
      }
      _renderAttachments();
      _notice(`📎 已附加 ${files.length} 个文件（只记录文件名，内容未上传到后端）`);
    });
    return inp;
  }

  function attachFiles() {
    const inp = _ensureFileInput();
    if (!inp) { toast('附件选择器未就绪', 'error'); return; }
    inp.click();
  }

  function removeAttachment(idx) {
    _attachments.splice(Number(idx), 1);
    _renderAttachments();
  }

  function _renderAttachments() {
    const box = el('composer-attachments');
    if (!box) return;
    if (!_attachments.length) {
      box.innerHTML = '';
      box.style.display = 'none';
      box.hidden = true;
      return;
    }
    box.hidden = false;
    box.style.display = 'flex';
    box.innerHTML = _attachments.map((a, i) => `
      <span class="composer-hint"
            style="display:inline-flex;align-items:center;gap:4px;padding:2px 8px;
                   border:1px solid var(--border);border-radius:var(--radius-sm);
                   background:var(--bg-hover);">📎 ${escapeHtml(a.name)} · ${_fmtSize(a.size)}
        <button type="button" title="移除附件"
                style="border:none;background:none;cursor:pointer;color:var(--fg-dim);"
                onclick="Chat.removeAttachment(${i})">✕</button>
      </span>`).join('');
  }

  /** 附件提示行:拼在用户正文之前,消息气泡里可见 */
  function attachmentContext() {
    if (!_attachments.length) return '';
    const names = _attachments.map(a => a.name).join('、');
    return `（附件：${names} —— 仅文件名，文件内容未上传）`;
  }

  /** @ 按钮:把 @ 插到光标处,并说明当前能怎么用引用 */
  function insertMention() {
    const i = el('input');
    if (!i) { toast('输入框未就绪', 'error'); return; }
    const at = (i.selectionStart == null) ? i.value.length : i.selectionStart;
    const end = (i.selectionEnd == null) ? at : i.selectionEnd;
    i.value = i.value.slice(0, at) + '@' + i.value.slice(end);
    i.focus();
    i.selectionStart = i.selectionEnd = at + 1;
    i.dispatchEvent(new Event('input', { bubbles: true }));
    _notice('@ 引用补全尚未接入：先在「文件」(⌘4) 导入文献，再用 @ 点名；技能请直接输入 /命令');
  }

  // ============ 发送消息 ============

  // ============ 输入历史（↑ / ↓ 调出上次输入）============
  //
  // ⚠ 与斜杠命令补全抢同一个 ↑↓。papers.js 在**模块顶层**就绑了 #input 的 keydown
  //   （它必须那样绑，否则会输给 index.html 在 DOMContentLoaded 里挂的那份
  //   Enter→sendMessage），而它的 swallow() 只 stopPropagation、
  //   **不** stopImmediatePropagation —— 同节点上后注册的监听器照样会跑。
  //   所以这里必须自己判 _paletteOpen()，不能指望 papers.js 主动让路。
  //   加载顺序：index.html 里 chat.js 在前、papers.js 在后，两者都 defer
  //   → papers.js 先绑先跑，本监听器后跑。
  //
  // 范围：只记**本次会话**（切会话即清空）。跨会话翻历史容易手滑误发很早的旧问法。
  //
  // 多行文本里 ↑↓ 仍要能移光标，所以只在光标位于首行/末行时才接管。

  const INPUT_HISTORY_MAX = 100;
  let _inputHistory = [];   // 发过的原文，末尾最新
  let _historyIdx = -1;     // -1 = 正在编辑新内容，不在历史里
  let _historyDraft = '';   // 第一次 ↑ 时的草稿，↓ 到底时原样还回
  let _suppressNavReset = false;  // 程序化填值时别把导航状态一起重置

  function _resetInputHistory(clear) {
    if (clear) _inputHistory = [];
    _historyIdx = -1;
    _historyDraft = '';
  }

  function _pushInputHistory(text) {
    if (!text) return;
    // 连着发同一条不要记两遍
    if (_inputHistory[_inputHistory.length - 1] === text) {
      _resetInputHistory(false);
      return;
    }
    _inputHistory.push(text);
    if (_inputHistory.length > INPUT_HISTORY_MAX) _inputHistory.shift();
    _resetInputHistory(false);
  }

  function _paletteOpen() {
    try {
      return !!(window.Papers && window.Papers.state && window.Papers.state.open);
    } catch (e) { return false; }
  }

  function _onHistoryKey(e) {
    const input = el('input');
    if (!input) return;
    // 中文输入法组字过程中，上下键是候选词选择，不是翻历史
    if (e.isComposing || e.keyCode === 229) return;
    if (_paletteOpen()) return;
    if (e.altKey || e.ctrlKey || e.metaKey) return;

    const up = e.key === 'ArrowUp';
    const down = e.key === 'ArrowDown';
    if (!up && !down) return;

    // 光标在多行文本的中间时，上下键归光标，不动历史
    const caretLine = input.value.slice(0, input.selectionStart).split('\n').length;
    if (up && caretLine > 1) return;
    if (down && caretLine < input.value.split('\n').length) return;

    if (up && !_inputHistory.length) return;   // 没历史 → 交给光标
    if (down && _historyIdx === -1) return;    // 不在历史里 → ↓ 归光标

    e.preventDefault();

    if (up) {
      if (_historyIdx === -1) {                 // 第一次进历史：先存草稿
        _historyDraft = input.value;
        _historyIdx = _inputHistory.length - 1;
      } else if (_historyIdx > 0) {
        _historyIdx -= 1;
      }
      // 已在最早一条：停住，值不变
    } else {
      _historyIdx = _historyIdx < _inputHistory.length - 1 ? _historyIdx + 1 : -1;
    }

    input.value = _historyIdx === -1 ? _historyDraft : _inputHistory[_historyIdx];
    input.selectionStart = input.selectionEnd = input.value.length;
    // 派发 input：让 index.html 那份 resize 监听把高度调回来（历史里有换行时会变高）
    _suppressNavReset = true;
    try { input.dispatchEvent(new Event('input', { bubbles: true })); }
    finally { _suppressNavReset = false; }
  }

  function getSendDuringStreamMode() {
    return _sendDuringStreamMode === 'steer' ? 'steer' : 'queue';
  }

  function _syncStreamSubmitVisibility() {
    const sub = el('btn-stream-submit');
    if (!sub) return;
    const hasText = Boolean((el('input')?.value || '').trim());
    sub.hidden = !(isStreaming && hasText);
    const steer = getSendDuringStreamMode() === 'steer';
    sub.textContent = steer ? '引导 ↪' : '排队 ↑';
    sub.title = steer ? '立即中断当前回复并按新指令继续' : '加入发送队列，等当前回复完成后自动发送';
  }

  function setSendDuringStreamMode(mode, { persist = true } = {}) {
    const next = mode === 'steer' ? 'steer' : 'queue';
    _sendDuringStreamMode = next;
    try { localStorage.setItem(SEND_MODE_KEY, next); } catch (_) {}
    const pill = el('composer-stream-mode-btn');
    if (pill) {
      pill.dataset.mode = next;
      pill.textContent = next === 'steer' ? '引导' : '排队';
      pill.title = next === 'steer'
        ? '生成中发送：引导模式（点击切换为排队）'
        : '生成中发送：排队模式（点击切换为引导）';
      pill.setAttribute('aria-pressed', String(next === 'steer'));
    }
    _syncStreamSubmitVisibility();
    if (typeof window !== 'undefined' && typeof window.dispatchEvent === 'function' && typeof CustomEvent === 'function') {
      window.dispatchEvent(new CustomEvent('ra:send-mode-changed', { detail: { mode: next } }));
    }
    if (persist && typeof fetch === 'function') {
      try {
        fetch('/settings', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ chat_send_during_stream: next }),
        }).catch(() => {});
      } catch (_) {}
    }
    return next;
  }

  function renderSendQueue() {
    const wrap = el('composer')?.querySelector?.('.composer-wrap')
      || document.querySelector?.('#composer .composer-wrap');
    const input = el('input');
    if (!wrap || !input || typeof document.createElement !== 'function') return;
    let host = el('chat-send-queue');
    if (!host) {
      host = document.createElement('div');
      host.id = 'chat-send-queue';
      host.className = 'chat-send-queue';
      host.setAttribute('aria-live', 'polite');
      if (wrap.insertBefore) wrap.insertBefore(host, input);
      else wrap.appendChild?.(host);
      host.addEventListener('click', (e) => {
        const steerBtn = e.target?.closest?.('[data-queue-steer]');
        if (steerBtn) {
          steerNow(steerBtn.dataset.queueSteer);
          return;
        }
        const rmBtn = e.target?.closest?.('[data-queue-remove]');
        if (rmBtn) {
          const rmId = rmBtn.dataset.queueRemove;
          _pendingSendQueue = _pendingSendQueue.filter(item => item.id !== rmId);
          renderSendQueue();
        }
      });
    }
    if (!_pendingSendQueue.length) {
      host.hidden = true;
      host.innerHTML = '';
      return;
    }
    host.hidden = false;
    host.innerHTML = `
      <div class="chat-send-queue-head">排队中 (${_pendingSendQueue.length})</div>
      <div class="chat-send-queue-list">
        ${_pendingSendQueue.map(item => `
          <div class="chat-send-queue-item" data-queue-id="${escapeHtml(item.id)}">
            <span class="chat-send-queue-text" title="${escapeHtml(item.raw)}">${escapeHtml(item.raw)}</span>
            <button type="button" class="chat-send-queue-act" data-queue-steer="${escapeHtml(item.id)}" title="立即中断当前回复并发送此消息">立即引导</button>
            <button type="button" class="chat-send-queue-rm" data-queue-remove="${escapeHtml(item.id)}" aria-label="移出队列" title="移出队列">×</button>
          </div>
        `).join('')}
      </div>
    `;
  }

  function clearSendQueue() {
    if (!_pendingSendQueue.length && !el('chat-send-queue')) return;
    _pendingSendQueue = [];
    renderSendQueue();
  }

  function _abortForSteer() {
    if (!isStreaming) return;
    _steeredRunTokens.add(_streamRunSeq);
    if (abortController) abortController.abort();
    isStreaming = false;
    if (currentAiMsg) {
      currentAiMsg.classList.remove('thinking');
      if (!currentAiMsg.querySelector?.('.message-steered')) {
        const meta = document.createElement('div');
        meta.className = 'message-meta message-steered';
        meta.textContent = '↪ 已中途引导 · 转向新指令';
        currentAiMsg.appendChild(meta);
      }
    }
  }

  function _handleInStreamSend(raw) {
    const attachLine = attachmentContext();
    const text = !attachLine ? raw : /^\/skill\s/.test(raw) ? `${raw}\n${attachLine}` : `${attachLine}\n${raw}`;
    const mode = getSendDuringStreamMode();
    if (mode === 'steer') {
      _abortForSteer();
      return { proceed: true, text };
    }
    const item = {
      id: 'q_' + Date.now() + '_' + Math.random().toString(16).slice(2, 8),
      raw,
      text,
      attachLine,
      sessionId: currentSessionId || null,
    };
    _pendingSendQueue.push(item);
    const input = el('input');
    if (input) { input.value = ''; input.style.height = 'auto'; }
    if (_attachments.length) { _attachments.length = 0; _renderAttachments(); }
    renderSendQueue();
    _syncStreamSubmitVisibility();
    toast(`已加入发送队列（第 ${_pendingSendQueue.length} 条）`, 'info');
    return { proceed: false };
  }

  function _drainPendingQueue() {
    if (_manualStopFlag || !_pendingSendQueue.length) return;
    const next = _pendingSendQueue[0];
    if (next.sessionId && currentSessionId && next.sessionId !== currentSessionId) return;
    _pendingSendQueue.shift();
    renderSendQueue();
    setTimeout(() => sendMessage(null, next), 0);
  }

  function steerNow(itemIdOrText) {
    if (!itemIdOrText) return false;
    let payload = null;
    const idx = _pendingSendQueue.findIndex(item => item.id === itemIdOrText);
    if (idx >= 0) {
      payload = _pendingSendQueue.splice(idx, 1)[0];
      renderSendQueue();
    } else if (typeof itemIdOrText === 'string' && itemIdOrText.trim()) {
      const raw = itemIdOrText.trim();
      payload = { id: 'steer_now', raw, text: raw, attachLine: '', sessionId: currentSessionId || null };
    }
    if (!payload) return false;
    if (isStreaming) _abortForSteer();
    return sendMessage(null, payload);
  }

  function mountStreamModeControls() {
    if (typeof document.createElement !== 'function') return;
    const sendBtn = el('btn-send');
    if (sendBtn?.parentNode && !el('btn-stream-submit')) {
      const sub = document.createElement('button');
      sub.type = 'button';
      sub.id = 'btn-stream-submit';
      sub.className = 'composer-stream-submit';
      sub.hidden = true;
      sub.addEventListener('click', () => sendMessage());
      if (sendBtn.parentNode.insertBefore) sendBtn.parentNode.insertBefore(sub, sendBtn);
      else sendBtn.parentNode.appendChild?.(sub);
    }
    const input = el('input');
    if (input && !input._streamSubmitBound) {
      input._streamSubmitBound = true;
      input.addEventListener('input', _syncStreamSubmitVisibility);
    }
    setSendDuringStreamMode(getSendDuringStreamMode(), { persist: false });
  }

  async function sendMessage(retryRequest = null, queuedPayload = null) {
    const input = el('input');
    if (!input) { toast('输入框未就绪', 'error'); return; }
    if(!sessionScopeReady){toast('会话范围尚未确认，请重新打开会话。','error');return false;}
    if (retryRequest && (retryRequest.session_id !== currentSessionId
        || retryRequest.retry.index !== _viewMessages.length - 1)) {
      toast('会话已改变，请重新打开最新回复', 'error'); return false;
    }
    if (retryRequest && isStreaming) return false;
    const raw = retryRequest
      ? retryRequest.message
      : queuedPayload
        ? queuedPayload.raw
        : (input.value || '').trim();
    if (!raw) return;
    _pushInputHistory(raw);   // 存的是用户原文，不含附件提示行
    const compactMatch = !retryRequest && !queuedPayload && !isStreaming
      ? raw.match(/^\/compact(?:\s+([^\n]*))?$/i)
      : null;
    if (compactMatch) {
      input.value = '';
      input.style.height = 'auto';
      if (!currentSessionId) {
        toast('请先打开或创建会话后再压缩上下文', 'info');
        return false;
      }
      const res = await compactCurrentSession((compactMatch[1] || '').trim());
      if (res?.compacted) {
        toast(`已折叠前 ${res.checkpoint?.shadowed_count || 0} 条历史（节省约 ${fmtCtxTokens(res.checkpoint?.saved_tokens || 0)} tokens）`, 'info');
      } else if (res) {
        toast(res.reason || res.error || '当前暂无需压缩', 'info');
      }
      return false;
    }
    if (!retryRequest && !queuedPayload && isStreaming) {
      if (typeof _handleInStreamSend === 'function') {
        const res = _handleInStreamSend(raw);
        if (!res?.proceed) return false;
      } else {
        return;
      }
    }
    // 附件提示行拼在正文前面:消息气泡里能看到"这次到底带上了什么"
    const attachLine = retryRequest ? '' : (queuedPayload ? (queuedPayload.attachLine || '') : attachmentContext());
    const text = queuedPayload
      ? queuedPayload.text
      : (!attachLine ? raw : /^\/skill\s/.test(raw) ? `${raw}\n${attachLine}` : `${attachLine}\n${raw}`);

    if (currentView !== 'chat' && !globalThis.window?.CopilotDrawer?.isOpen?.()) setActivity('chat');

    if (!retryRequest && !currentSessionId && window.ProjectChat?.getPendingProject?.()) {
      try {
        const created = await window.ProjectChat.materializePending();
        if (created?.id) {
          currentSessionId = created.id;
          if (typeof window !== 'undefined' && typeof window.dispatchEvent === 'function' && typeof CustomEvent === 'function') {
            window.dispatchEvent(new CustomEvent('ra:session-changed', { detail: { sessionId: currentSessionId, title: created.title || '新对话' } }));
          }
          window.WorkspaceOverview?.refreshConversations?.();
          window.ProjectContext?.refresh?.();
        }
      } catch (err) {
        toast('创建项目对话失败：' + (err?.message || err), 'error');
        return false;
      }
    }

    if (!retryRequest) {
      appendMessage({ role: 'user', content: text, ts: new Date() });
      if (!queuedPayload) {
        input.value = ''; input.style.height = 'auto';
        if (_attachments.length) { _attachments.length = 0; _renderAttachments(); }
      }
    }

    const myRunToken = (typeof _streamRunSeq === 'number') ? (++_streamRunSeq) : 0;
    if (typeof _manualStopFlag === 'boolean') _manualStopFlag = false;
    currentAiMsg = renderAssistantMessage('', new Date(), true);
    el('messages').appendChild(currentAiMsg);
    scrollToBottom();
    isStreaming = true;
    showStopButton();
    if (typeof _syncStreamSubmitVisibility === 'function') _syncStreamSubmitVisibility();

    // 选路由:统一走 /api/chat/stream(SSE) — 流式逐段渲染,体验是 ChatGPT 那种打字机
    // 不再使用旧的 /api/chat/sessions/{id}/messages(那个端点现在只追加消息,不会生成回复)
    const url = '/api/chat/stream';
    const body = { message: text };
    if (currentSessionId) body.session_id = currentSessionId;
    // 联网搜索开关：只发**用户明确点过**的覆盖值，没点过就让后端用设置里的默认值。
    // ⚠ 原来无条件发 `body.web_search = _webSearchEnabled()`，而
    //   _webSearchDefault() 首次调用要等 fetch 回来才准 —— 页面刚加载就发消息时
    //   它返回 false，于是开关明明是亮的、这次却**静默不联网**。
    if (_webSearchTouched()) body.web_search = _webSearchEnabled();
    // 🏅 只看 CCF A：后端只认真布尔，字符串 "false" 在那里是 truthy，
    //   会被当成「开了」。所以这里一律发真布尔。
    body.ccf_only = ccfOnlyEnabled();
    // 推理档位：总是显式下发（两条协议对"省略"的默认行为相反）
    body.thinking = getReasoningMode();
    if (window.AgentPermissions?.getMode) {
      body.permission_mode = window.AgentPermissions.getMode();
    }
    // ★ 单篇作用域。**只在有作用域时下发**：后端把"缺这个键"当全库检索，
    //   发了空串也是同一个意思，但显式带一个空值会让"到底有没有作用域"
    //   在日志里看不出来。
    if (paperScope && paperScope.id) {
      body.paper_id = paperScope.id;
      // ⚠ 小节**只在真的有值时**才下发。发空串与不发是同一个意思，
      //   但显式带一个空值会让日志里「到底限没限小节」看不出来 ——
      //   与 `paper_id` 那个处理同一个理由。
      if (String(paperScope.section || '').trim()) {
        body.section = String(paperScope.section).trim();
      }
    }

    if (retryRequest) {
      // 后端从绑定报告读取原参数，不借当前输入、附件或另一论文范围。
      Object.keys(body).forEach(key => delete body[key]);
      Object.assign(body, retryRequest);
    }

    abortController = new AbortController();

    let fullText = '';
    // ⚠ 2026-10-03 加：等待期**在做什么**的说明。
    // 实测（真 LLM + 真库 837 篇）：`start` 到第一条 delta 之间有 **10.9 秒**，
    // 而那 10.9 秒里只有一个闪烁光标 —— 用户看不出是在等模型还是在等网络。
    // 查下来大头不是 LLM（首条增量实测 0.89s），是**联网搜索**：
    // arxiv 源对长中文查询会撞满 8 秒超时（实测 8.01s 后返回 error）。
    // ⇒ 后端在那个阻塞步骤**之前**先发一条 web_search_started，
    //   这里把它显示出来。静默的等待和卡死，在界面上长得一模一样。
    let streamStage = '';
    let streamSources = [];
    let streamCitationAudit = null;
    let streamFinalMessage = null;
    let streamFinalIndex = null;
    let streamFinalSessionId = null;
    let streamThinking = '';
    let streamError = null;
    let streamWeb = null;
    // 性能行（2026-10-06）。首字延迟在**第一个 delta 到达**时就报，
    // 整条结束后由后端的 perf 事件补齐 tok/s 等真值。
    // streamStartAt 用 performance.now()，和 firstChunkAt 同一时间基准。
    const streamStartAt = performance.now();
    let liveTtftShown = false;
    let retryAccepted = false;
    let receivedDone = false;

    try {
      const resp = await fetch(url, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
        signal: abortController.signal,
      });
      if (!resp.ok || !resp.body) {
        // 优先用后端 JSON 错误(普通 4xx/5xx 都返回 JSON,只有 200+SSE 是流)
        let errText = '';
        try {
          const j = await resp.json();
          errText = (j && (j.detail || j.error || j.message)) || '';
        } catch (_) {
          errText = await resp.text().catch(() => '');
        }
        throw new Error(errText || `HTTP ${resp.status}`);
      }

      // SSE 解析:SSE 帧之间用 "\n\n" 分隔。每帧是 "data: {...json...}"
      const reader = resp.body.getReader();
      const decoder = new TextDecoder('utf-8');
      let buf = '';
      const messageContentEl = currentAiMsg?.querySelector('.message-content');
      let contentEl = messageContentEl;

      // eslint-disable-next-line no-constant-condition
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buf += decoder.decode(value, { stream: true });

        // 按空行分帧;最后一段可能是不完整的下行,留到下轮
        const frames = buf.split('\n\n');
        buf = frames.pop() || '';

        for (const frameRaw of frames) {
          const frame = frameRaw.trim();
          if (!frame) continue;
          // 一帧可能多行(comments/heartbeats),只读 data: 行
          const dataLine = frame.split('\n')
            .map(l => l.trim())
            .find(l => l.startsWith('data:'));
          if (!dataLine) continue;
          const payload = dataLine.slice(5).trim();
          if (!payload) continue;
          let msg;
          try { msg = JSON.parse(payload); } catch (_) { continue; }

          if (msg.type === 'start') {
            // 服务端给了真 session_id 时接住(无 session 走首次开新会话)
            if (!currentSessionId && msg.session_id) {
              currentSessionId = msg.session_id;
            }
            if (retryRequest && !retryAccepted) {
              retryAccepted = true;
              el('messages').insertBefore(renderUserMessage(text, new Date()), currentAiMsg);
            }
          } else if (msg.type === 'generation_provenance') {
            if (window.GenerationProvenance) window.GenerationProvenance.mount(currentAiMsg, msg.generation_provenance);
          } else if (msg.type === 'execution_step') {
            window.ChatTrace?.upsertStep(currentAiMsg, msg);
          } else if (msg.type === 'tool_event') {
            if (window.ChatTrace) window.ChatTrace.upsertStep(currentAiMsg, { id: msg.call_id, kind: 'tool', label: msg.label || msg.tool, detail: msg.arguments_preview, summary: msg.summary, duration_ms: msg.duration_ms, status: msg.phase === 'start' ? 'running' : (msg.ok === true ? 'ok' : 'error') });
            else renderToolEvent(msg);
          } else if (msg.type === 'permission_approval_required') {
            window.AgentPermissions?.mountApprovalCard?.(currentAiMsg, msg);
            scrollToBottom();
          } else if (msg.type === 'permission_approval_resolved') {
            window.AgentPermissions?.updateApprovalCard?.(msg);
          } else if (msg.type === 'agent_todos') {
            renderAgentTodos(msg);
          } else if (msg.type === 'web_search') {
            // 联网搜索命中：先把参考资料渲染出来，模型正文随后到达
            streamWeb = msg;
            renderWebSearchBlock(msg);
          } else if (msg.type === 'web_search_warning') {
            if (window.ChatTrace) window.ChatTrace.upsertStep(currentAiMsg, { id: 'web_search', kind: 'web_search', label: '联网检索', status: 'error', summary: msg.error || '联网搜索未成功', hint: msg.hint || '' });
            else renderWebSearchWarning(msg);
          } else if (msg.type === 'local_search_status') {
            renderLocalSearchStatus(msg);
          } else if (msg.type === 'personal_memory') {
            if (window.PersonalMemory) window.PersonalMemory.mountStatus(currentAiMsg, msg);
          } else if (msg.type === 'research_project') {
            if (window.ProjectChat) window.ProjectChat.mountStatus(currentAiMsg, msg);
          } else if (msg.type === 'web_search_skipped') {
            renderWebSearchSkipped(msg);
          } else if (msg.type === 'workflow_routing') {
            // Ultra 档自动路由的判断结果：渲染出来，不做黑盒
            renderWorkflowRouting(msg);
          } else if (msg.type === 'workflow_hold') {
            // 工作流已挂起、**尚未执行**。
            //
            // 不能只靠 workflow_routing 里的 awaiting_confirm 顺带渲染 ——
            // 那是隐式顺序依赖：两个事件谁先到、SSE 断在中间，都会让
            // 「待确认」的 UI 凭空消失，而用户以为工作流已经在跑了。
            // 所以这里显式兜一次。
            renderWorkflowHold(msg);
          } else if (msg.type === 'workflow_progress') {
            const host = currentAiMsg;
            renderWorkflowResult(msg, host);
            if (msg.run_id) watchWorkflowRun(msg.run_id, host);
          } else if (msg.type === 'workflow_result') {
            renderWorkflowResult(msg);
          } else if (msg.type === 'web_search_started') {
            // 「这一步会等」必须提前说，而不是等 8 秒后报失败。
            // 显示完就由下面第一块 delta 覆盖掉（那时候光标就够了）。
            streamStage = '正在联网检索…（这一步可能要等几秒）';
            if (msg.query_note) {
              streamStage = `正在联网检索（${msg.query_note}）：${msg.query || ''}`;
            }
            if (contentEl) {
              contentEl.innerHTML =
                '<span class="stream-stage">' + escapeHtml(streamStage) + '</span>'
                + '<span class="typing-cursor"></span>';
            }
          } else if (msg.type === 'thinking_delta') {
            streamThinking += String(msg.text || '');
            if (window.ChatTrace) {
              if (window.ChatTrace.updateThinking(currentAiMsg, streamThinking, { live: !liveTtftShown }) && !liveTtftShown && streamStage) {
                if (contentEl) contentEl.innerHTML = '<span class="typing-cursor"></span>';
                streamStage = '';
              }
            } else {
              // 思考块和流式正文用独立节点，每次刷新正文时保留折叠状态。
              if (contentEl && contentEl === messageContentEl && streamThinking.trim()) {
                contentEl.innerHTML = '<span class="stream-reply">' + contentEl.innerHTML + '</span>';
                contentEl = messageContentEl.querySelector('.stream-reply');
              }
              if (renderLiveThinking(currentAiMsg, streamThinking, { live: !liveTtftShown }) && !liveTtftShown && streamStage) {
                if (contentEl) contentEl.innerHTML = '<span class="typing-cursor"></span>';
                streamStage = '';
              }
            }
          } else if (msg.type === 'delta') {
            const piece = String(msg.text || '');
            if (!piece) continue;
            fullText += piece;
            // 首字延迟在**第一个 delta 到达时**就能报了，不必等整条结束 ——
            // 用户此刻正盯着屏幕等，这是他唯一真正在等的那个数。
            if (!liveTtftShown) {
              const firstChunkAt = performance.now();
              liveTtftShown = true;
              if (window.ChatTrace) window.ChatTrace.updateThinking(currentAiMsg, streamThinking, { live: false });
              else if (currentAiMsg?.querySelector('.thinking-live')) {
                renderLiveThinking(currentAiMsg, streamThinking, { live: false });
              }
              renderPerfLine({
                live: true,
                ttft_user_ms: (firstChunkAt - streamStartAt),
                chars: fullText.length,
              });
            }
            if (contentEl) {
              // 流式中先按 escapeHtml + \n→<br> 追加,打字阶段不做 Markdown AST
              // 体验上接近真实 ChatGPT:字符直接出现,而不是每段都重建 DOM
              contentEl.innerHTML =
                (fullText ? escapeHtml(fullText).replace(/\n/g, '<br>') : '')
                + '<span class="typing-cursor"></span>';
            }
            scrollToBottom();
          } else if (msg.type === 'compaction_done') {
            if (msg.session && msg.session.compaction) renderCompactionBanner(msg.session.compaction);
            else if (msg.checkpoint) renderCompactionBanner(msg.checkpoint);
            scheduleContextUsage();
          } else if (msg.type === 'perf') {
            renderPerfLine(msg);
          } else if (msg.type === 'done') {
            receivedDone = true;
            if (typeof msg.reply === 'string') fullText = msg.reply;
            streamSources = msg.sources || [];
            const finalMessages = msg.session && msg.session.messages;
            const finalMessage = Array.isArray(finalMessages) ? finalMessages[finalMessages.length - 1] : null;
            streamCitationAudit = finalMessage && finalMessage.role === 'assistant' ? finalMessage.citation_audit : null;
            if (finalMessage && finalMessage.role === 'assistant') {
              streamFinalMessage = finalMessage;
              streamFinalIndex = finalMessages.length - 1;
              streamFinalSessionId = msg.session.id;
              if (currentSessionId === msg.session.id) _viewMessages = finalMessages.slice();
            }
            // 深度思考：后端三条协议都会把思考拆成独立字段带回来
            streamThinking = msg.thinking || streamThinking;
            streamError = msg.error || null;
          } else if (msg.type === 'error') {
            throw new Error(msg.error || 'stream error');
          }
        }
      }

      if (!receivedDone) throw new Error('连接在回答完成前中断，请重新打开会话确认保存状态。');
      // 流结束:用 Markdown 完整重渲染,并挂上引用/复制按钮
      const parsed = parseResponse(fullText);
      if (currentAiMsg) currentAiMsg.classList.remove('thinking');
      if (messageContentEl) {
        messageContentEl.innerHTML = md(parsed.text || fullText || '(空响应)', { citations: true });
      }
      // ⚠ 2026-10-04 新增消费点：`parsed.tools` 原来**从来没有消费点**，
      //   而 parseResponse 原来会把这些块从正文里删掉 ⇒ 凭空丢字
      //   （实测丢 61~87 字，见 parseResponse 的注释）。
      //   现在正文原样保留，这一条负责说清「它不会被执行」——
      //   没有它，一个长得像执行回执的块会让用户以为文件真被改了。
      if (currentAiMsg && parsed.tools.length) {
        currentAiMsg.appendChild(renderToolBlockNotice(parsed.tools));
      }
      if (currentAiMsg) _highlightCodeBlocks(currentAiMsg);
      if (currentAiMsg && fullText && typeof injectAssistantActions === 'function') injectAssistantActions(currentAiMsg, fullText);
      // 深度思考块（插正文最前）。思考不在正文里，正则那条路看不到它。
      if (window.ChatTrace && currentAiMsg) {
        if (streamThinking) window.ChatTrace.updateThinking(currentAiMsg, streamThinking, { live: false });
        window.ChatTrace.settle(currentAiMsg, { durationMs: streamFinalMessage?.duration_ms ?? (performance.now() - streamStartAt) });
      } else if (streamThinking && currentAiMsg) renderThinking(currentAiMsg, streamThinking);
      // G-016 来源卡。
      // ⚠ 2026-09-30 修：原来只认 `window.ChatRenderSources`，而那个符号
      // **全项目从未被定义过** —— 正文里的 [1][2] 底下从来没有任何出处卡，
      // 用户既不知道 [1] 指哪篇也点不进去。现在走 papers.js 的命名空间 API
      // （项目约定：公开函数一律挂 window.Papers，不放裸全局）。
      // 旧 hook 保留作 fallback，万一外部注入过同名实现不至于失效。
      if (streamSources.length && currentAiMsg) {
        try {
          var P = window.Papers;
          if (P && typeof P.renderSources === 'function') {
            P.renderSources(currentAiMsg, streamSources);
          } else if (typeof window.ChatRenderSources === 'function') {
            window.ChatRenderSources(currentAiMsg, streamSources);
          }
        }
        catch (_) { /* sources 渲染失败不能阻塞对话 */ }
      }
      renderCitationAudit(currentAiMsg, streamCitationAudit, streamSources, fullText);
      if (streamFinalMessage) {
        if (!window.ChatTrace && streamFinalMessage.tool_trace?.length) renderToolTrace(streamFinalMessage.tool_trace, currentAiMsg);
        renderGenerationState(currentAiMsg, streamFinalMessage.generation_status);
        if (window.GenerationProvenance) window.GenerationProvenance.mount(currentAiMsg, streamFinalMessage.generation_provenance);
        if (window.GenerationFailure) window.GenerationFailure.mount(currentAiMsg,
          {sessionId: streamFinalSessionId, index: streamFinalIndex, message: streamFinalMessage,
            isLatest: true, onRetry: sendMessage});
      }
      if (currentAiMsg && streamFinalMessage && window.ClaimReview) {
        window.ClaimReview.mount(currentAiMsg, { sessionId: streamFinalSessionId,
          index: streamFinalIndex, message: streamFinalMessage });
      }
      scrollToBottom();
      loadSessions();
      window.WorkspaceOverview?.refreshConversations?.();
      window.ProjectContext?.refresh?.();
      scheduleContextUsage();   // 一轮对话结束 → 用量已变,重算两处指示器
      // ⚠ 原来这里算了个 `ttfbMs` 然后 `void ttfbMs` 掉（注释写「预留:调试用」）。
      //   那是个**死测量**：算了、存了、扔了 —— 下一个人看到它会以为首字延迟
      //   已经 somewhere 被用上了。2026-10-06 改成用后端 perf 事件的真值
      //   （口径更全：用户感知 + 纯 LLM 两个首字，加 tok/s），
      //   这个占位连同它的 void 一起删掉。
      // 后端把"没有 LLM"也走成一条正常 SSE(bubble 里已有说明),
      // 这里不能再弹"✓ 已收到回复" —— 那是在骗人。降级原因要原样说出来。
      if (streamError) {
        toast(`⚠ 服务端降级: ${streamError}`, 'error');
      } else {
        toast('✓ 已收到回复', 'success');
      }
      return retryAccepted;
    } catch (e) {
      if (typeof _steeredRunTokens !== 'undefined' && _steeredRunTokens.has(myRunToken)) {
        _steeredRunTokens.delete(myRunToken);
        return typeof retryAccepted !== 'undefined' && retryAccepted;
      }
      if (isUserAbort(e)) {
        // ⚠ 用户**主动**停止，不是故障。三件事一件都不做：
        //   ① **不覆写 `.message-content`** —— 已经流出来的正文是用户
        //      **已经拿到**的内容，覆写等于替用户把答案删了。
        //      这是本条最重的一处：报错本身只是难看，删答案是**丢数据**。
        //   ② **不弹红色 toast**「✕ 发送失败」—— 那是把主动行为说成故障，
        //      下一步提示还指向「重试」。
        //   ③ 不再补一句「已停止」—— `stopMessage` 已经在同一条气泡上
        //      写了「⏹ 已停止 · HH:MM」，重复写是噪音。
        // 只需要去掉 thinking 光标（内容会停在那里，不再有动画）。
        if (currentAiMsg) currentAiMsg.classList.remove('thinking');
      } else {
        if (currentAiMsg) {
          currentAiMsg.classList.remove('thinking');
          const contentEl = currentAiMsg.querySelector('.stream-reply') || currentAiMsg.querySelector('.message-content');
          if (contentEl) {
            contentEl.innerHTML =
              (fullText ? md(fullText, {citations: true}) + '<hr>' : '') +
              `<span style="color:var(--error)">⚠ 请求失败: ${escapeHtml(e.message || String(e))}</span>`;
          }
        } else {
          console.error('[Chat.sendMessage]', e);
        }
        toast('✕ 发送失败', 'error');
      }
      return typeof retryAccepted !== 'undefined' && retryAccepted;
    } finally {
      if (typeof _streamRunSeq !== 'number' || myRunToken === _streamRunSeq) {
        if (currentAiMsg?.querySelector('.thinking-live')) {
          renderLiveThinking(currentAiMsg, streamThinking, { live: false });
        }
        if (currentAiMsg?.querySelector('.harness-trace')) settleInterruptedToolTrace(currentAiMsg);
        isStreaming = false;
        currentAiMsg = null;
        abortController = null;
        showSendButton();
        if (typeof _syncStreamSubmitVisibility === 'function') _syncStreamSubmitVisibility();
        refreshHealth();  // 回复结束后立即读取生成观测，不等下一次轮询。
        if (typeof _drainPendingQueue === 'function') _drainPendingQueue();
      }
    }
  }

  function parseResponse(text) {
    // ⚠⚠ 2026-10-04 改：**只识别、不剥离**。
    //
    // 原来这里是 `out = out.replace(m[0], '').trim()` —— 把 tool 块从正文里
    // 删掉，塞进 `tools` 数组。而 `parsed.tools` 在 `sendMessage` 里
    // **从来没有消费点**（只用 `parsed.text`）⇒ 删掉的东西谁也没接走。
    //
    // 实测（`.cache/probe/mvs_probe_toolblocks.py`，真执行本函数）：
    //     夹一段 tool:edit          112 字 → 25 字   丢 87 字
    //     夹一段 tool:bash           75 字 → 14 字   丢 61 字
    //     教用户写 tool 块（问用法）   87 字 → 23 字   丢 64 字
    // 最扎眼的是第三个：用户问「这个 tool 块格式怎么写」，模型给了示例，
    // **示例被静默删掉**，回答变成「格式长这样：」然后什么都没有 ——
    // 一个看起来答完了、实际什么内容都没有的回答。
    //
    // 为什么这**不是**本项目的工具协议（已逐处查实，不是推测）：
    //     app/backend/ prompts/ agents/ skills/ core/ workflows/ 全部 0 处
    //     `DEFAULT_SYSTEM_PROMPT`（app/backend/chat.py:42）不教任何 tool 格式
    // ⇒ 命中的都是模型**自发输出**的别的东西，而界面替用户把它收了。
    //
    // ⚠ 为什么**不**改成「把 renderEditTool / renderBashTool 接上」
    //   （那两个函数是完整实现，只因 `m.role` 取不到值而零调用方）：
    //   它们画的是「✏️ 修改了文件 X，+3 -5」「▶ Bash · pytest -q」这样的卡片
    //   —— 而**文件根本没被改、命令根本没跑**。
    //   那等于把模型的**意图**说成**已发生的事实**，
    //   是本项目治得最多的那一族假绿灯。
    //   宁可让用户看到一段他用不上的原文，也不要给他一张假的执行回执。
    //
    // ⚠ JSON 解析失败时**不改** out（`catch {}`）——
    //   那是这个 bug 唯一没出错的地方：坏块留在正文里当代码块显示。
    //   现在统一「一律不动正文」，这条自然并入。
    const tools = [];
    let m;
    const editRe = /```tool:edit\s*([\s\S]*?)```/g;
    while ((m = editRe.exec(text)) !== null) {
      try {
        tools.push({ type: 'edit', data: JSON.parse(m[1]) });
      } catch {}
    }
    const bashRe = /```tool:bash\s*([\s\S]*?)```/g;
    while ((m = bashRe.exec(text)) !== null) {
      try {
        tools.push({ type: 'bash', data: JSON.parse(m[1]) });
      } catch {}
    }
    // 正文原样返回。tools 只用于「提醒用户这不会被执行」，不改内容。
    return { text, tools };
  }

  /**
   * 正文里出现了 tool 协议块 —— 说清它**不会**被执行。
   *
   * ⚠ 为什么必须说：`renderEditTool` / `renderBashTool` 长得极像执行回执，
   *   而正文里的 ` ```tool:edit {...} ```` 长得极像一次真的工具调用。
   *   两样都不动的话，用户会以为「点一下就改了文件」——
   *   **界面不能把人指到一条不存在的路上**。
   */
  function renderToolBlockNotice(tools) {
    const wrap = document.createElement('div');
    wrap.className = 'tool-block-notice';
    const kinds = [...new Set(tools.map(t => t.type))].join(' / ');
    wrap.innerHTML = `⚠ 正文里有 <code>${escapeHtml(kinds)}</code> 协议块` +
      `（${tools.length} 处）。<b>本项目不执行工具调用</b>，` +
      `这些块已按原文保留，没有改动任何文件、也没有运行任何命令。`;
    return wrap;
  }


  function showStopButton() {
    const btn = el('btn-send');
    if (!btn) return;
    btn.className = 'stop-btn';
    btn.textContent = '■';
    btn.title = btn.ariaLabel = '停止生成';
    btn.onclick = stopMessage;
  }

  function showSendButton() {
    const btn = el('btn-send');
    if (!btn) return;
    btn.className = 'send-btn';
    btn.textContent = '↑';
    btn.title = btn.ariaLabel = '发送';
    // 点击事件不能传进 retryRequest；普通发送与失败重试有不同的绑定。
    btn.onclick = () => sendMessage();
  }

  /**
   * 这次 catch 到的是**用户主动停止**还是**真故障**？
   *
   * ⚠⚠ 2026-10-04 补。`stopMessage()` 调 `abortController.abort()` 之后，
   *   `fetch` 会带着 `DOMException{name:'AbortError'}` 拒绝
   *   —— 而 `sendMessage` 的 catch 原来**不区分它**，于是：
   *
   *     ① `contentEl.innerHTML` 被**整个覆写**成红色「⚠ 请求失败: …」
   *        ⇒ 已经流出来的那半截答案**被删掉**。用户已经拿到手的东西，
   *          界面替他收了回去。
   *     ② 弹红色 toast「✕ 发送失败」
   *     ③ 而 `stopMessage` 刚刚在同一条气泡上写了「⏹ 已停止 · HH:MM」
   *
   *   ⇒ 同一屏两个互相矛盾的结论，而且下一步提示指向「重试」——
   *     用户**主动**做的一件事被说成系统故障。**零故障即可触发**：
   *     流式输出中点一下 ■ 就必现。
   *
   * ## 为什么不按 `e.message` 猜
   *
   * 早期版本写过 `/abort/i.test(e.message)`。不行：网络错误文本里
   * 也可能出现 "abort"（代理层的 `ECONNABORTED` 之类），
   * 那是**真故障**，判成用户取消就等于把故障藏起来 ——
   * 而「故障不能渲染成肯定结论」与「取消不能渲染成故障」是同一个原则的两面。
   *
   * 判据：`name === 'AbortError'`（浏览器 fetch + signal 的标准形状）
   * 或 `code === 20`（`DOMException.ABORT_ERR`）。
   *
   * @param {*} e 捕获到的异常
   * @returns {boolean}
   */
  function isUserAbort(e) {
    if (!e) return false;
    if (e.name === 'AbortError') return true;
    // DOMException.ABORT_ERR —— 老浏览器的常量写法
    if (e.code === 20) return true;
    return false;
  }

  /** 「已停止」时该显示什么。与真故障**明确不同**，但也不是红字。 */
  function abortedText() {
    return '⏹ 已停止';
  }

  function renderGenerationState(host, state) {
    if (!host || state !== 'stopped' || host.querySelector('.message-stopped')) return;
    const meta = document.createElement('div');
    meta.className = 'message-meta message-stopped';
    meta.textContent = '⏹ 已停止 · 内容未完成';
    host.appendChild(meta);
  }

  function stopMessage() {
    _manualStopFlag = true;
    if (abortController) abortController.abort();
    isStreaming = false;
    if (currentAiMsg) {
      currentAiMsg.classList.remove('thinking');
      const meta = document.createElement('div');
      meta.className = 'message-meta';
      // 文案只有一个来源（`abortedText`）—— 同一个字符串两处各写一遍，
      // 改了一处忘了另一处，界面上就会出现两种「已停止」说法。
      meta.textContent = abortedText() + ' · ' + formatTime(new Date());
      currentAiMsg.appendChild(meta);
    }
    showSendButton();
    _syncStreamSubmitVisibility();
  }

  // ============ 状态栏 ============

  let _healthProbeSeq = 0;

  async function refreshHealth() {
    const probeSeq = ++_healthProbeSeq;
    const cfgVer = _cfgStateVersion;
    const isStale = () => probeSeq !== _healthProbeSeq || cfgVer !== _cfgStateVersion;
    let uptime;
    try {
      // HTTP 状态与 payload 都须可读；后端进程健康不代替模型生成观测。
      const resp = await fetch('/health');
      if (isStale()) return;
      if (!resp.ok) throw new Error('后端健康状态读取失败');
      const data = await resp.json();
      if (isStale()) return;
      uptime = data.uptime_s;
      const llmResp = await fetch('/api/llm/status');
      if (isStale()) return;
      if (!llmResp.ok) throw new Error('模型状态读取失败');
      const llmData = await llmResp.json();
      if (isStale()) return;
      if (!llmData || typeof llmData !== 'object' || Array.isArray(llmData)) throw new Error('模型状态无法解析');
      const v = window.LLMRuntimeView.view(llmData);
      const dot = el('status-dot');
      if (dot) dot.className = 'status-dot' + (v.state === 'ok' ? ' is-ok' : v.state === 'error' ? ' is-error' : v.state === 'unconfigured' ? ' is-warn' : '');
      const llm = el('status-llm');
      if (llm) {
        llm.textContent = v.label;
        llm.title = v.title;
        llm.style.color = v.state === 'error' ? 'var(--error, #ef4444)' : '';
      }
      const provider = el('status-provider');
      const model = el('status-model');
      if (provider) provider.textContent = `provider: ${v.provider}`;
      if (model) model.textContent = `model: ${v.model || '-'}`;
      const pillModel = el('config-pill-model');
      if (pillModel) {
        pillModel.textContent = v.model ? `● ${v.model}` : '● 未配置模型';
        pillModel.title = v.title;
      }
      _cfgModel = v.model || '';
    } catch (e) {
      if (isStale()) return;
      const dot = el('status-dot');
      if (dot) dot.className = 'status-dot is-error';
      const llm = el('status-llm');
      if (llm) {
        llm.textContent = '状态读取失败';
        llm.title = '暂时读不到后端状态，当前模型的生成能力未知';
        llm.style.color = 'var(--warning, #f0a020)';
      }
      const pillModel = el('config-pill-model');
      if (pillModel) {
        pillModel.textContent = '● 探测失败';
        pillModel.title = '没能问到后端的模型状态（后端可能刚重启）';
      }
    }
    // 整次探测完成后再提交 uptime，避免过期探测只更新一部分界面。
    const up = el('status-uptime');
    if (up && uptime !== undefined) up.textContent = `uptime: ${uptime}s`;
  }

  // ============ 暴露 API ============

  return {
    // chat
    loadSessions, loadSession, loadMessages: renderMessages,
    sendMessage, stopMessage, refreshHealth, invalidateConfigState,
    getSendDuringStreamMode, setSendDuringStreamMode,
    getSendQueue: () => _pendingSendQueue.slice(),
    clearSendQueue, steerNow, mountStreamModeControls,
    createNewSession, openExploration, toggleHistory,
    deleteSession, appendMessage, renderMessages,
    // A-036 消息编辑。导出而不是只留内部：papers.js 与 chat.js 是两个 IIFE，
    // 跨文件只能走 window（与 setPaperScope 同一个理由）。
    // 索引是**整个消息数组**的下标，与页面上 `.message-container.user` 的序号无关。
    editMessage: startEditMessage,
    cancelEdit: cancelEditMessage,
    // 当前正在显示的消息数组（只读副本）：外部要判「第 N 条是谁」时用，
    // 不要自己去抠 DOM —— DOM 里的顺序和数组下标对不上（见 injectEditAction）。
    getViewMessages: () => _viewMessages.slice(),
    // ⚠⚠ 2026-10-07 补：`currentSessionId` 是本 IIFE 内的 `let`（:12），
    //   **跨文件读不到** —— 而 `chat-search.js:24` 直接读它 ⇒ 每次搜索都
    //   `ReferenceError: currentSessionId is not defined`
    //   ⇒ **会话内搜索（A-033）从未成功过**，而它自己的注释写着
    //   「依赖：chat.js 的 currentSessionId」（那一行是骗人的）。
    // ⇒ 只能通过这里读。跨文件唯一合法的路。
    currentSession: () => currentSessionId,
    jumpToMessage,
    // 输入历史 ↑/↓（isProgrammaticInput / resetHistoryNav 是接线时要用的两个小口）
    onHistoryKey: _onHistoryKey,
    isProgrammaticInput: () => _suppressNavReset,
    resetHistoryNav: () => { _historyIdx = -1; },
    // 深度思考
    renderAssistantMessage, renderThinking, renderLiveThinking, thinkingBlockHtml,
    renderToolEvent, renderToolTrace,
    // composer 附件 / 引用
    attachFiles, removeAttachment, insertMention,
    mountAcademicPlugins, applyAcademicPluginCommand,
    // view
    setActivity, openMonitor, closeMonitor, refreshMonitor,
    loadHistoryPanel, loadSkillsPanel, loadFilesPanel, toggleHistoryPane, isHistoryPaneOpen,
    // ★ 单篇作用域。论文详情页「问这一篇」按钮通过
    //   `window.Chat.setPaperScope(id, title)` 设置，
    //   `clearPaperScope()` 取消。必须挂到 Chat 对象上：
    //   papers.js 与 chat.js 是两个 IIFE，跨文件只能走 window。
    setPaperScope, clearPaperScope, clearPaperSection,
    getPaperScope: () => paperScope,
    // 从落盘消息重建作用域 —— 导出来是为了可测（外部读历史会话后
    // 想知道「界面认为在问哪篇」时也能问，不必去抠 DOM）。
    restoreScopeFromMessages,
    // 工作区运行统计
    loadWorkspaceStats,
    // 执行清单
    renderAgentTodos,
    // 上下文用量
    renderContextUsage, refreshContextUsage,
    // 联网搜索
    syncWebSearchToggle, syncWebSearchFromSettings, toggleWebSearch, renderWebSearchSkipped,
    // ⚠ 2026-10-06 新增导出：formatPerf 是**纯函数**，node 能直接测它输出什么，
    //   不必依赖那个点不动的浏览器装置；renderPerfLine 供真 DOM 断言。
    formatPerf, renderPerfLine,
    // ⚠ 2026-10-04 新增导出：这个函数原先**根本没导出**，
    //   而 `web_search_started.test.mjs` 只断分发分支存在 ——
    //   于是「它从没进过 DOM」这件事对判据完全不可见。
    //   导出之后判据才能**真调用**它并检查产物是不是真的挂进了 host。
    renderWebSearchWarning,
    // ⚠ 2026-10-04 新增导出：`parseResponse` 原来会**把 tool 块从正文里删掉**，
    //   而 `parsed.tools` 在 sendMessage 里从无消费点 ⇒ 凭空丢字
    //   （实测 61~87 字）。现在只识别、不剥离。
    //   导出来是为了让判据能**真执行**它，而不是对源码做正则匹配。
    //   `renderToolBlockNotice` 同理：它说清「不执行工具调用」，
    //   判据要能真调用并检查产物真的挂进了气泡。
    parseResponse, renderToolBlockNotice,
    // ⚠ 2026-10-04 新增导出：判据要能**真调用**它们，
    //   而不是对 catch 那段做源码正则（邻近匹配守不住「删掉分支」这种变异）。
    //   `isUserAbort` 是纯判定、`abortedText` 是纯文案。
    isUserAbort, abortedText,
    renderLocalSearchStatus,
    // 🏅 CCF A 类：徽章文案与过滤说明。**必须导出** ——
    //   这两处措辞承载的是「已录用 ≠ 已发表」和「识别不出 ≠ 不是 A 类」
    //   两条硬约定，只能靠判据**真执行**守住，正则锚点守不住。
    ccfBadgeText, ccfBadgeHtml, ccfFilterLine,
    ccfOnlyEnabled, toggleCcfOnly, syncCcfToggle,
    // 引用弹窗的分数标签。**必须导出**：它要回答「这个数到底是什么意思」，
    // 内联在渲染里就只能对源码做正则匹配，而本项目已经被正则锚点咬过两次。
    scoreMeta,
    pdfTablePreview,
    renderWorkflowRouting, renderWorkflowResult, renderWorkflowHold,
    collectWorkflowOverrides, confirmWorkflowPlan, restoreChatWorkflows,
    // 推理档位
    syncReasoningSeg, setReasoningMode, getReasoningMode,
    // ⚡ Ultra 快捷按钮（档位的第二个视图）
    toggleUltra, syncUltraBtn,
    // 配置面板（档位 + 模型）
    toggleConfigPanel, syncConfigPill, onConfigPanelClick,
    // Markdown 渲染器。papers.js 等模块要渲染后端推来的 skill 结果块，
    // 但它们读不到 chat.js 内部的 IIFE 作用域 —— 之前这里没导出，
    // 导致技能块只能降级成纯文本（2026-09-30 复现）。
    md,
    // C8 任务提醒等模块复用非阻塞提示，不能回落到阻塞的 alert。
    toast,
    toggleContextPopover: _toggleCtxPop, closeContextPopover: _hideCtxPop,
    refreshContextUsage, compactCurrentSession, clearCurrentCompaction, renderCompactionBanner,
    exportSession, enterProjectEmptyState, openHistoryManager, loadMoreHistory, toggleHistoryPin, toggleHistoryArchive,
    toggleHistorySelect, toggleHistorySelectAll, clearHistorySelection, cancelBatchDelete,
    batchAssignHistory, batchDeleteHistory, previewAutoClassifyInHistory,
    cancelAutoClassifyPreview, applyAutoClassifySelection, previewCleanupEmpty,
    cancelCleanupEmpty, confirmCleanupEmpty,
    // state
    get isStreaming() { return isStreaming; },
    get currentSessionId() { return currentSessionId; },
    get currentView() { return currentView; },
  };
})();

// 全局别名(供 inline onclick 调用)
// md 也在这里挂一个 window 别名：模块化脚本(defer)读 Chat.md 之外，
// 有的地方还会按 window.md 找。缺了它，技能结果块只能按纯文本显示。
window.md = Chat.md;
async function sendMessage() { return Chat.sendMessage(); }
async function stopMessage() { return Chat.stopMessage(); }
async function refreshHealth() { return Chat.refreshHealth(); }
async function loadSessions() { return Chat.loadSessions(); }
async function loadSession(id) { return Chat.loadSession(id); }
async function createNewSession() { return Chat.createNewSession(arguments[0]); }
async function toggleHistory() { return Chat.toggleHistory(); }
function attachFiles() { return Chat.attachFiles(); }
function removeAttachment(idx) { return Chat.removeAttachment(idx); }
function insertMention() { return Chat.insertMention(); }
function toggleCcfOnly() { return Chat.toggleCcfOnly(); }
async function openMonitor() { return Chat.openMonitor(); }
async function closeMonitor() { return Chat.closeMonitor(); }
async function refreshMonitor() { return Chat.refreshMonitor(); }

function setActivity(btn, name) {
  // 兼容 HTML 旧写法:setActivity(this, 'history')
  if (typeof name === 'undefined' && typeof btn === 'string') {
    name = btn;
  }
  return Chat.setActivity(name || 'chat');
}

window.sendMessage = sendMessage;
window.stopMessage = stopMessage;
window.refreshHealth = refreshHealth;
window.loadSessions = loadSessions;
window.loadSession = loadSession;
window.createNewSession = createNewSession;
window.toggleHistory = toggleHistory;
window.attachFiles = attachFiles;
window.removeAttachment = removeAttachment;
window.insertMention = insertMention;
window.toggleCcfOnly = toggleCcfOnly;
window.openMonitor = openMonitor;
window.closeMonitor = closeMonitor;
window.refreshMonitor = refreshMonitor;
window.setActivity = setActivity;
window.Chat = Chat;

  // ── A-035 收藏面板 ──────────────────────────────────────
  //
  // ⚠⚠ 这里为什么是一整块实现而不是一行 `window.cmOpenFavoritesPanel = ...`：
  //   侧边栏那颗 ⭐ 按钮 `onclick="cmOpenFavoritesPanel()"`（`chat-sidebar.html:215`）
  //   **早就在**，后端三个 `/api/favorites` 端点也**早就在**
  //   （`app/backend/favorite.py:148/152/174`），CSS 十个 `.cm-fav-*` 类也
  //   **早就在**（`theme.css:297-390`）—— 而这个函数**全仓没有定义**。
  //   ⇒ 用户点那颗 ⭐ 得到一个 `ReferenceError`，而界面上没有任何解释。
  //
  //   这与 A-036（消息编辑）是同一族，但更隐蔽：A-036 缺的是**入口**，
  //   这一条**入口在、CSS 在、后端在**，只差中间那一小段 JS ——
  //   所以它躲过了「前端文件没人加载」那类检查（文件是加载的）。
  //
  //   ⇒ 必须挂在 **window** 上：按钮是内联 `onclick`，走全局作用域查找。
  const FAV_TIMEOUT_MS = 15000;

  async function _favFetch(path, opts) {
    // ⚠ 与 util.js 那份 fetchWithTimeout 同源问题：这里刻意不引入跨文件依赖
    //   （chat.js 是被单独加载的单文件），自己实现一份极简版。
    const ctl = new AbortController();
    const timer = setTimeout(() => ctl.abort(), FAV_TIMEOUT_MS);
    try {
      const r = await fetch(path, Object.assign({ signal: ctl.signal }, opts || {}));
      if (!r.ok) throw new Error('HTTP ' + r.status);
      return await r.json();
    } finally {
      clearTimeout(timer);
    }
  }

  async function toggleFavorite(sessionId, index, content, role) {
    if (!sessionId) {
      toast('还没有会话，先发一条消息', 'info');
      return;
    }
    try {
      const r = await _favFetch('/api/favorites', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          session_id: sessionId, index: index,
          content: content, role: role,
          // ⚠ `session_title` **故意留空**：chat.js 里没有会话标题的现成来源，
          //   而为了一个展示字段去新增状态会引入与并发会话改动的耦合。
          //   后端容忍它为空（`favorite.py:170` 是 `str(body.get(...) or "")`），
          //   面板会显示「未命名会话」。**宁可少说，不要编。**
          session_title: '',
        }),
      });
      if (r && r.status === 'error') { toast(r.error || '收藏失败', 'error'); return; }
      const now = !!(r && r.favorited);
      // 按钮态：同一个按钮再点一次就是取消（后端是 toggle）
      document.querySelectorAll('.cm-fav-trigger[data-fav-index="' + index + '"]')
        .forEach(b => { b.textContent = now ? '⭐' : '☆'; b.title = now ? '取消收藏' : '收藏这条消息'; });
      toast(now ? '已收藏' : '已取消收藏', 'success');
    } catch (e) {
      // ⚠ 超时 ≠ 失败：abort 只让前端不再等，后端那个 toggle 照样生效
      //   （与 designer 反馈那次同源）。⇒ 文案不写「失败」。
      toast('收藏请求超时，后端可能已生效，等一下看收藏夹', 'info');
    }
  }

  async function cmOpenFavoritesPanel() {
    const old = document.getElementById('cm-fav-overlay');
    if (old) old.remove();

    const overlay = document.createElement('div');
    overlay.className = 'cm-fav-overlay';
    overlay.id = 'cm-fav-overlay';
    overlay.innerHTML =
      '<div class="cm-fav-panel" role="dialog" aria-label="收藏夹">' +
      '<div class="cm-fav-header"><span>⭐ 收藏夹</span>' +
      '<button class="cm-fav-close" title="关闭">✕</button></div>' +
      '<div class="cm-fav-body"><div class="cm-fav-empty">读取中…</div></div></div>';
    document.body.appendChild(overlay);

    const body = overlay.querySelector('.cm-fav-body');
    const close = () => overlay.remove();
    overlay.querySelector('.cm-fav-close').addEventListener('click', close);
    // 点遮罩关闭，但点面板内部不关
    overlay.addEventListener('click', (e) => { if (e.target === overlay) close(); });
    document.addEventListener('keydown', function escH(e) {
      if (e.key === 'Escape') { close(); document.removeEventListener('keydown', escH); }
    });

    let items = [];
    try {
      const r = await _favFetch('/api/favorites');
      items = (r && Array.isArray(r.favorites)) ? r.favorites : [];
    } catch (e) {
      body.innerHTML = '<div class="cm-fav-empty">读不出来：' +
        escapeHtml(String(e && e.message || e)) + '</div>';
      return;
    }

    if (!items.length) {
      body.innerHTML = '<div class="cm-fav-empty">还没有收藏。' +
        '在任意一条消息上点 ⭐ 就能加进来。</div>';
      return;
    }

    body.innerHTML = items.map(function row(f, i) {
      const sid = escapeHtml(String(f.session_id || ''));
      const title = escapeHtml(String(f.session_title || '未命名会话'));
      const when = escapeHtml(String((f.ts || '').replace('T', ' ')));
      const role = f.role === 'user' ? '我' : (f.role === 'assistant' ? '助手' : '');
      return '<div class="cm-fav-item" data-i="' + i + '">' +
        '<button class="cm-fav-del" title="删除这条收藏">🗑</button>' +
        '<div class="cm-fav-meta">' + title + ' · ' + (role ? role + ' · ' : '') + when + '</div>' +
        '<div class="cm-fav-text">' + escapeHtml(String(f.content || '')) + '</div>' +
        '</div>';
    }).join('');

    body.addEventListener('click', async function onClick(e) {
      const del = e.target.closest('.cm-fav-del');
      if (del) {
        e.stopPropagation();
        const row = del.closest('.cm-fav-item');
        const f = items[Number(row.dataset.i)];
        if (!f) return;
        try {
          await _favFetch('/api/favorites/' + encodeURIComponent(f.session_id) +
                           '/' + encodeURIComponent(f.index), { method: 'DELETE' });
        } catch (err) {
          toast('删除超时，后端可能已生效', 'info');
          return;
        }
        cmOpenFavoritesPanel();       // 重开以刷新列表
        return;
      }
      // 点条目 = 跳到那条消息所在会话。
      // ⚠ 索引会因编辑/删除而漂移（后端存的是**内容快照**，跳转只保证
      //   「至少能看到这条内容」，所以文案与失败提示都要按这个写）。
      const item = e.target.closest('.cm-fav-item');
      if (!item) return;
      const f = items[Number(item.dataset.i)];
      if (!f) return;
      close();
      try {
        await Chat.loadSession(f.session_id);
        toast('已跳到该会话。若消息已被编辑或删除，位置可能对不上', 'info');
      } catch (err) {
        toast('跳不过去：' + (err && err.message || err), 'error');
      }
    });
  }

// ⚠⚠ 内联 `onclick="cmOpenFavoritesPanel()"` 走的是**全局作用域查找**
//   （侧边栏那颗 ⭐ 按钮在 `chat-sidebar.html:215`）。
//   ⇒ 上面那个实现写在 IIFE 里，若不同步挂到 window，那个按钮依旧
//   ReferenceError —— 而这正是这个缺陷当初的样子。判据会钉住这一行。
  /**
   * 跳到第 `index` 条消息并高亮一下。返回**是否真的跳了**。
   *
   * ⚠⚠ 2026-10-07 补：`chat-search.js` 的 `cmJumpToResult` 一直在调它
   *   （还写着「复用 chat.js 的 jumpToMessage」），而它**全仓没有定义**
   *   ⇒ 那句守卫 `typeof jumpToMessage === 'function'` 恒为 false
   *   ⇒ 点搜索结果**永远不跳转**，下拉也不收起。
   *   CSS 那边 `.cm-jump-highlight`（`chat-search.html:100`）也一直等着。
   *
   * @param {number} index 整个消息数组里的下标（与 `getViewMessages()` 一致）
   * @returns {boolean} true = 找到并跳了；false = 没渲染/越界
   */
  function jumpToMessage(index) {
    if (typeof index !== 'number' || index < 0) return false;
    const node = _messageNodeByIndex(index);
    if (!node) return false;      // 该条还没渲染（如会话刚切），说清楚而不是假装跳了
    node.scrollIntoView({ behavior: 'smooth', block: 'center' });
    // 高亮：先清掉上一次，避免连点两个结果时高亮停在前一个
    document.querySelectorAll('.cm-jump-highlight').forEach(n =>
      n.classList.remove('cm-jump-highlight'));
    node.classList.add('cm-jump-highlight');
    return true;
  }

  /**
   * 按**整个消息数组**的下标找消息节点。
   *
   * ⚠⚠ 不能用 `querySelectorAll('.message-container')[index]`：
   *   页面上渲染的是消息数组的**子序列**（工具消息另有一套容器），
   *   两个序号对不上 ⇒ 会跳到别人那条。
   *   用户消息上钉了 `data-msg-index`（见 `injectEditAction`），
   *   助手消息这边按内容顺序兜底。
   */
  function _messageNodeByIndex(index) {
    const nodes = el('messages').querySelectorAll('.message-container');
    // ① 先走钉住下标的（用户消息）
    const pinned = el('messages').querySelector(
      '.message-container[data-msg-index="' + index + '"]');
    if (pinned) return pinned;
    // ② 助手消息没有钉下标：按渲染顺序第 index 个（近似，
    //    但**宁可跳不到也不要跳错**—— 找不到就返回 null）
    return nodes[index] || null;
  }

  window.cmOpenFavoritesPanel = cmOpenFavoritesPanel;
window.ChatFavorites = { toggle: toggleFavorite, open: cmOpenFavoritesPanel };
// ⚠ chat-search.js 的 `cmJumpToResult` 调的就是它（同名裸调用 ⇒ 全局作用域）。
//   它曾经**只有调用方没有定义方**，那句 `typeof` 守卫恒假 ⇒ 点结果永远不跳。
window.jumpToMessage = jumpToMessage;

// 启动
document.addEventListener('DOMContentLoaded', () => {
  Chat.mountAcademicPlugins();
  Chat.loadSessions();
  Chat.refreshHealth();
  const diagnostics = document.getElementById('workspace-diagnostics');
  diagnostics?.addEventListener('toggle', () => {
    if (diagnostics.open) Chat.loadWorkspaceStats();
  });
  setInterval(() => Chat.refreshHealth(), 15000);

  // 联网开关
  // ⚠️ 必须走 Chat. 前缀：toggleWebSearch 和 Chat 对象在同一个作用域里，
  // 而下面这个 DOMContentLoaded 块位于顶层，直接写裸函数名会抛
  // "ReferenceError: toggleWebSearch is not defined"（2026-09-30 浏览器实测抓到的）。
  // 症状极具迷惑性：监听器明明挂上了、点击也确实派发了，但按钮状态纹丝不动，
  // 而且因为异常发生在 handler 内，UI 上完全没有任何报错提示。
  // 下一行的 Chat.syncWebSearchToggle() 正是有前缀的，所以它能正常工作 ——
  // 这种"一行漏前缀、旁边一行正常"的情况只能靠实际点击发现。
  const _wsBox = document.getElementById('web-search-toggle');
  if (_wsBox) {
    _wsBox.addEventListener('click', (e) => { e.preventDefault(); Chat.toggleWebSearch(); });
  }
  Chat.syncWebSearchToggle();

  // 推理档位下拉（同样必须带 Chat. 前缀，理由见上一段）
  //
  // ⚠ 2026-09-30 浏览器实测抓到的 bug：换成 <select> 之后，这里曾经还挂着
  //   旧 #reasoning-seg 按钮组的 click 监听，**select 自己一个监听都没有**。
  //   后果是 dataset.touched 永远是 undefined → getReasoningMode() 每次都
  //   回落到设置默认值。症状极具迷惑性：下拉里明明选了「中」、
  //   界面也显示「推理 中」，但发出去的请求用的是 max 档的参数。
  //   —— 视觉变了、实际没变，只能靠看录下来的请求体发现。
  const _effSel = document.getElementById('reasoning-select');
  if (_effSel) {
    _effSel.addEventListener('change', () => {
      // 走 setReasoningMode：它会置 touched、记录 _lastSynced 并刷新视觉提示。
      Chat.setReasoningMode(_effSel.value);
    });
  }

  // ⚡ Ultra 按钮。同样必须带 Chat. 前缀 —— 漏了不会报错，按钮只是永远没反应。
  const _ultraBtn = document.getElementById('btn-ultra');
  if (_ultraBtn) {
    _ultraBtn.addEventListener('click', (e) => { e.preventDefault(); Chat.toggleUltra(); });
  }

  // 配置面板（档位 + 模型合并入口）
  const _cfgPill = document.getElementById('config-pill');
  if (_cfgPill) {
    _cfgPill.addEventListener('click', (e) => {
      e.preventDefault();
      e.stopPropagation();     // 别让下面的「点空白处关闭」立刻把它关掉
      Chat.toggleConfigPanel();
    });
  }
  const _cfgPanel = document.getElementById('config-panel');
  if (_cfgPanel) {
    _cfgPanel.addEventListener('click', (e) => {
      e.preventDefault();
      e.stopPropagation();
      Chat.onConfigPanelClick(e);
    });
  }
  // 点面板外关闭。放在捕获阶段：面板自己的 handler 用了 stopPropagation，
  // 不然它刚打开的这一下就会被这里的 document 监听立刻关掉。
  document.addEventListener('click', (e) => {
    const panel = document.getElementById('config-panel');
    if (!panel || panel.hidden) return;
    if (panel.contains(e.target)) return;
    Chat.toggleConfigPanel(false);
  });

  Chat.syncReasoningSeg();
  Chat.syncUltraBtn();
  Chat.syncConfigPill();
  Chat.mountStreamModeControls?.();
  document.addEventListener?.('ra:assembled', () => Chat.mountStreamModeControls?.());

  // 输入历史 ↑/↓
  // 同样必须带 Chat. 前缀（理由见上面那段注释）。
  // papers.js 的 keydown 先注册先执行，它 stopPropagation 挡不住同节点的我们，
  // 所以 _onHistoryKey 内部会自己判 _paletteOpen()。
  const _histInput = document.getElementById('input');
  if (_histInput) {
    _histInput.addEventListener('keydown', (e) => { Chat.onHistoryKey(e); });
    // 用户一动手改就把导航退回"不在历史里"：接着按 ↑ 会从最新一条重新开始，
    // 并用当前内容当新草稿（否则会拿着半路改过的旧值继续往上翻）。
    // 但要放过我们自己程序化填值时派发的那次 input。
    _histInput.addEventListener('input', () => {
      if (Chat.isProgrammaticInput()) return;
      Chat.resetHistoryNav();
    });
  }
});
