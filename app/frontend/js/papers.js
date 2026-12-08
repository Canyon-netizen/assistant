/* app/frontend/js/papers.js — 论文能力前端层
 * ============================================================================
 * 三块职责：
 *   A. 斜杠命令补全面板   —— 输入框打 `/` 弹候选，↑↓ 选 / Enter·Tab 补全 / Esc 关
 *   B. 技能执行块         —— 接住 SSE 的 skill_invoked / skill_result，渲染进助手气泡
 *   C. 论文库面板         —— 接真后端 /api/papers：搜索 / facets / 排序 / 分页 /
 *                           详情 / 看全文
 *   D. 技能面板           —— **按真实注册表**渲染的技能入口：分类切换 / 搜索 /
 *                           说明 / 入参提示 / 点一下填入斜杠命令。
 *                           ⚠ 2026-09-30 起不再有"前端自带 8 张卡片"：理由见下面
 *                             「技能端点」契约 —— 后端 info 接口已能给出**全部**
 *                             skill 的 description 与 input_schema，
 *                             前端再抄一份就必然过期（实测抄一份 = 8 张卡里
 *                             4 个后端根本没注册，另上百个真 skill 一个都搜不到）。
 *
 * 全局约定（这个项目踩过的坑，这里逐条遵守）：
 *   1. 所有公开函数挂在 `window.Papers` 命名空间下。index.html 上的 inline onclick
 *      一律写 `Papers.foo()`，**绝不写裸函数名** —— 裸名会被 chat.js 的
 *      `window.X = X` 覆盖掉（2026-09-30「联网开关点报 ReferenceError」事故）。
 *   2. 本文件**不定义任何全局函数/变量**，全部关在 IIFE 里，只往 window.Papers 挂一个键。
 *      escapeHtml 也用本地的 `esc()`，不去碰 window.escapeHtml。
 *   3. 命令面板的显隐走**行内 style.display**，不靠 CSS class：
 *      本项目有 "display:none 被父级 grid/flex 复活、!important 也救不回" 的前科。
 *   4. 命令面板的数据全部走缓存：列表 5 分钟、单个 skill 的 info 1 小时，
 *      避免"每敲一个字打一次后端"。
 *   5. 拿不到就如实说拿不到，不 mock 假数据、不画假进度。
 *
 * ---------------------------------------------------------------------------
 * ★ 本文件调的后端 API（2026-09-30 起全部真实存在，见 app/backend/library.py）
 * ---------------------------------------------------------------------------
 * 论文库读路径已由后端补齐，本文件第 4 节按下面的契约接入。**本文件只打这几个端点**，
 * 静态校验（.runtime/check_papers_js.mjs）会逐条比对，出现契约外端点即失败。
 *
 *   GET    /api/papers        ?q=&year=&category=&source=&sort=&limit=&offset=
 *        → { status, papers: [PaperSummary], count, total, offset, limit,
 *            facets: { year: {…}, category: {…}, source: {…} },
 *            degraded, degraded_reason, db_exists }
 *        sort ∈ date|relevance|score|title；无 q 按 added_at DESC，有 q 默认按 bm25 相关性。
 *        ⚠ facets 算某一维时**跳过它自己**的过滤，所以点完"2025"后其它年份计数仍在。
 *
 *   GET    /api/papers/stats
 *        → { status, papers, chunks, embedded, with_fulltext, body_grades,
 *            sources, year_range, db_exists, db_size_bytes, degraded, degraded_reason }
 *        库不存在 / 损坏时也是 200 + status ok + 全 0 + degraded:true。
 *        ⚖ 2026-10-21 第十九轮加 `body_grades` = {body, abstract_only, none}
 *          （**与卡片徽章同源**：`core/research_rank.body_grade_of`，唯一一份）
 *          ⇒ 统计行与徽章说的是同一件事，不会再互相打架。
 *          ⛔ 量不到时是 null（前端显示「—」），不是 0。
 *
 *   GET    /api/papers/{id}          → PaperSummary & { meta, tldr, motivation, method,
 *                                        result, conclusion, figures, chunk_count }
 *   GET    /api/papers/{id}/fulltext → { status, paper_id, title, text, chars,
 *                                        total_chars, source_path, truncated }
 *   DELETE /api/papers/{id}          → { status, deleted: true }
 *                                        ⚠ 本文件**故意不给删除按钮**：该端点无鉴权、
 *                                        不可逆、没有二次确认；一键删除的 UI 风险大于
 *                                        收益。要删走 scripts/ 或直接删库。
 *
 *   PaperSummary = { id, title, title_zh, authors: [str], year, abstract(中文 tldr),
 *                    url, source, score, categories: [str], has_fulltext, added_at }
 *
 *   两条**写入**路径（2026-10-06 起显式分开，它们不是同一件事）：
 *
 *   A. 导入 PDF（本地文件夹）
 *      POST /onboarding/index            {folder} → {status:"ok",total} | {status:"error",error}
 *      GET  /onboarding/index-progress   → {status,total,done,indexed,errors,failures,…}
 *      POST /onboarding/index-cancel
 *      ⚠ 走 `indexer.pipeline.index_pdf`，写 `source='manual'`。
 *
 *   B. 拉 arXiv 新论文（按订阅名，2026-10-06 新增）
 *      POST /api/arxiv/pull/start   {name, fulltext_limit?, embed?}
 *      GET  /api/arxiv/pull/status  → {status, done, ingested, with_fulltext,
 *                                     abstract_only, errors, failures, notice,…}
 *      POST /api/arxiv/pull/cancel
 *      ⚠ 走 `db.arxiv_pull.run_pull` → `db.arxiv_source.ingest_arxiv`，
 *        写 `source='arxiv'`。**这条链路早就实现**（784 篇实证），
 *        此前只有 CLI (`scripts/papers/arxiv_pull.py`) 能调，本轮才补上面板入口。
 *      ⚠ B **刻意没有**改去调 `index_pdf`：那技术上也走得通，但会变成
 *        第二套写入路径（`source='manual'` + `chunk_by_section`），
 *        同一份库两套口径。能力已存在时正确答案是加触发口，不是重写。
 *
 *   ⚠ 全部是 **HTTP 200 + 响应体里的 status**（与 POST /settings 同一族），
 *     所以判据一律看 body 的 status，**不能只看 resp.ok**。
 *   ⚠ B 的轮询**刻意不用 fetchJson**：`fetchJson` 有一句
 *     「status 是 error 就 throw」，而这里的 status 是**作业状态**，
 *     失败时它恰恰就是 'error'，真实原因在 `error`/`failures` 里
 *     —— 走 fetchJson 会把响应在读到原因**之前**扔掉。
 *
 *   ⚠ id 里可能有斜杠：bioRxiv 的 DOI 形如 `10.1101/2025.11.14.688412v3`，
 *     后端用 `{paper_id:path}` 贪婪匹配，所以**拼 URL 必须 encodeURIComponent(id)**，
 *     否则路径被拆开直接 404。见 paperUrl() / fulltextUrl()，并有用例钉死。
 *
 * ---------------------------------------------------------------------------
 * ★ 技能端点（技能面板与斜杠命令面板共用同一份缓存）
 * ---------------------------------------------------------------------------
 *
 *   GET /api/skills/list
 *        → { skills: [{ name, category }], count }
 *        category ∈ office/data/code/network/media/math/finance/research
 *        （skills/router_registry.py 的 CATEGORY_MAP；未命中回落
 *         DEFAULT_CATEGORY = "research"）。
 *        ⚠ 下面是**带日期的实测快照**，不是会一直成立的契约：
 *          2026-09-30 实测 115 个（research 54 / data 13 / media 10 / finance 10 /
 *          math 9 / code 7 / office 6 / network 6）；
 *          2026-10-03 实测 116 个（research 55，其余同上）。
 *          事实来源永远是 GET /api/skills/list，不是这段注释 —— 本轮修掉的
 *          那个缺陷（分类切换条的 tooltip 写死「54/115」）就是这么来的。
 *
 *   GET /api/skills/info/{name}
 *        → { version, description, description_source, inputs, outputs, category,
 *            dependencies, required_params, required_params_source, … }
 *
 *        ⚠ **必填参数以 `required_params` 为准，不要看 yaml 的 required。**
 *          2026-09-30 实测：88 个有 yaml 的 skill 里 **40 个** yaml.required 与
 *          真实函数签名对不上（20 个漏报 + 20 个多报）。按 yaml 渲染的话，
 *          用户照着面板调用就会拿到「缺少必填参数: html_text」。所以：
 *            required_params        必填参数名数组
 *            required_params_source = signature（函数签名，权威）
 *                                | yaml（签名推不出时的次优，仍可用）
 *                                | none（确实没有必填）
 *          实测分布：signature 70 / yaml 18 / none 27 —— 后 27 个连
 *          required_params 键都没有，只能靠 source=none 才知道"确实无必填"。
 *
 *        description / inputs 现在 115/115 都有（此前 52/115，63 个会渲染成空卡），
 *        但仍按"没有就是没有"渲染：info 拉取失败照样显示"暂无说明"。
 *        description 是各 skill 自己的多行块（**中英混排**，最长的 800+ 字符）。
 *        inputs 有两种形状，都见过：
 *          ① JSON-Schema：{ type:"object", properties:{…} }
 *          ② 扁平 dict：  { query:{type,required,description}, … }
 *        取参数名必须走 paramNames()，两种形状都认。
 * ============================================================================ */

(function (global) {
  'use strict';

  // ==================================================================
  // 0. 常量
  // ==================================================================

  var LIST_TTL_MS = 5 * 60 * 1000;    // /api/skills/list 缓存 5 分钟
  var INFO_TTL_MS = 60 * 60 * 1000;   // /api/skills/info/{name} 缓存 1 小时
  // 「/」候选面板一次最多显示几条。
  // 原来写死 8 —— 那是"注册表里只有 8 个论文 skill"时代的前提。2026-09-30 实测
  // 注册表已有 115 个（2026-10-03 实测 116），用户敲个 "/" 只看得到 8 条，
  // 其余上百个等于不存在。
  // 抬到 20：#papers-cmd-list 本来就是滚动区，且 info 是懒加载的
  // （MAX_INFO_FETCH 控制一次补拉几条），不会因为多显示就打爆后端。
  var MAX_SUGGESTIONS = 20;           // 面板最多显示几条
  var MAX_INFO_FETCH = 8;             // 一次最多补拉几条 info（避免打字时打爆后端）

  // ---- 技能面板常量 ----
  //
  // 分类顺序 = 卡片默认排序 + 分类切换条的顺序。**research 排第一**是有依据的，
  // 不是审美偏好：skills/router_registry.py 里 DEFAULT_CATEGORY 就是 "research"，
  // 而实测注册表里 research 占了一半以上（2026-10-03：55/116），
  // 是科研用户的主战场。
  // ⚠ 这份表只管**显示顺序与中文标签**，不是 skill 的事实来源 ——
  //   分类值与计数本身来自 /api/skills/list；出现表里没有的新分类时 categoryLabel()
  //   回落成原值（不吞、不编）。比例也**不许写进界面** ——
  //   renderSkillCatsHtml 的 tooltip 现算，写死过一次（见那里）。
  var CATEGORY_ORDER = ['research', 'code', 'data', 'math', 'office', 'finance', 'media', 'network'];
  var CATEGORY_LABEL = {
    tool: '快捷工具', local_skill: '本地技能',
    research: '科研', code: '代码', data: '数据', math: '数学',
    office: '办公', finance: '金融', media: '影音', network: '网络'
  };
  var SKILL_CHUNK = 30;            // 一次画多少张卡（上百个全铺会把侧栏撑到没法用）
  var SKILL_INFO_CONCURRENCY = 6;  // 同时在途的 info 请求数
  var NO_DESC_TEXT = '暂无说明';
  var REQ_SOURCE_TEXT = {
    signature: '必填来自真实函数签名',
    yaml: '必填来自 yaml 声明（函数签名推不出）'
  };

  var STATUS_TEXT = {
    running: '执行中',
    ok: '完成',
    error: '失败',
    not_found: '未找到'
  };

  // ==================================================================
  // 1. 纯函数（无 DOM 依赖，node 测试直接打这里）
  // ==================================================================

  /** HTML 转义。本地实现，**不碰 window.escapeHtml**（避免同名覆盖事故）。 */
  const esc = value => escapeHtml(value);
  /**
   * 模糊打分。分档互不重叠，保证排序语义稳定：
   *   1000  完全相等
   *    800  前缀命中（越短越靠前）
   *    600  子串命中（越靠前越靠前）
   *    300  子序列命中（arx → arxiv_search），按间隔扣分
   *      0  未命中（用 -1 表达，调用方据此剔除）
   * 描述字段另有一套更低的分档（120~180），保证"按说明搜"排在"按名字搜"后面。
   */
  function fuzzyScore(query, target) {
    var q = String(query == null ? '' : query).trim().toLowerCase();
    var t = String(target == null ? '' : target).trim().toLowerCase();
    if (!q) return 1;             // 空查询 = 不过滤（给个正数让调用方都保留）
    if (!t) return -1;

    if (t === q) return 1000;
    if (t.indexOf(q) === 0) return 800 - Math.min(t.length - q.length, 50);
    var at = t.indexOf(q);
    if (at > 0) return 600 - Math.min(at, 50) - Math.min(t.length - q.length, 20) * 0.5;

    // 子序列：如 'axs' → arxiv_search
    var ti = 0, gaps = 0, first = -1;
    for (var i = 0; i < q.length; i++) {
      var found = t.indexOf(q.charAt(i), ti);
      if (found === -1) return -1;
      if (first === -1) first = found;
      else gaps += found - ti;
      ti = found + 1;
    }
    return 300 - Math.min(gaps, 60) * 4 - Math.min(first, 20);
  }

  /**
   * 在技能列表里做模糊筛选。输入项形如 {name, category, desc?}。
   * 返回 [{item, score}]，已按分数降序、分数相同时按 name 升序排好。
   * 纯函数：不碰缓存、不打后端。
   */
  function filterSkills(list, query, limit) {
    var items = Array.isArray(list) ? list : [];
    var q = String(query == null ? '' : query).trim();
    var cap = (typeof limit === 'number' && limit > 0) ? limit : MAX_SUGGESTIONS;
    var scored = [];

    for (var i = 0; i < items.length; i++) {
      var it = items[i] || {};
      var name = it.name == null ? '' : String(it.name);
      if (!name) continue;
      var byName = fuzzyScore(q, name);
      var byDesc = it.desc ? fuzzyScore(q, it.desc) : -1;
      // 名字命中永远压过描述命中
      var score = byName >= 0 ? byName : (byDesc >= 0 ? 120 + Math.min(byDesc, 60) * 1 : -1);
      if (score < 0) continue;
      scored.push({ item: it, score: score });
    }

    scored.sort(function (a, b) {
      if (b.score !== a.score) return b.score - a.score;
      return String(a.item.name).localeCompare(String(b.item.name));
    });
    return cap > 0 ? scored.slice(0, cap) : scored;
  }

  // --------------------------------------------------------------------
  // 1.1 技能面板的纯函数（无 DOM / 无缓存，node 测试直接打这里）
  // --------------------------------------------------------------------

  /** 分类值 → 中文标签。表里没有就**原样返回分类值**：不吞、不猜、不编。 */
  function categoryLabel(v) {
    var k = String(v == null ? '' : v).trim();
    if (!k || k === '(none)') return '未分类';   // '(none)' 是**前端自己**给"后端没给分类"起的档名
    return CATEGORY_LABEL[k] || k;
  }

  /**
   * 分类计数。返回 [{v, label, count, primary}]，顺序 = CATEGORY_ORDER，
   * 表外的新分类**追加在后面**（按名字排，保证顺序稳定）。
   * primary 只给 research —— 注册表自己的 DEFAULT_CATEGORY，主战场。
   * 纯函数：直接数传入的 list，不读任何缓存。
   */
  function skillCategoryStats(list) {
    var items = Array.isArray(list) ? list : [];
    var counts = {};
    var order = [];
    for (var i = 0; i < items.length; i++) {
      var it = items[i] || {};
      var c = String(it.category == null ? '' : it.category).trim();
      if (!c) c = '(none)';               // 后端没给分类：单开一档，不并进 research
      if (!(c in counts)) { counts[c] = 0; order.push(c); }
      counts[c] += 1;
    }
    var known = [];
    var unknown = [];
    for (var k = 0; k < CATEGORY_ORDER.length; k++) {
      if (order.indexOf(CATEGORY_ORDER[k]) !== -1) known.push(CATEGORY_ORDER[k]);
    }
    order.forEach(function (c) { if (known.indexOf(c) === -1) unknown.push(c); });
    unknown.sort();
    var out = [];
    known.concat(unknown).forEach(function (c) {
      out.push({ v: c, label: categoryLabel(c), count: counts[c], primary: c === 'research' });
    });
    return out;
  }

  /**
   * 卡片排序：分类顺序（research 在前）→ 名字升序。
   * 默认视图因此**先落在科研那一档**，而不是按字母排到 audio/budget 这类
   * 科研用户用不到的 skill 上。
   */
  function sortSkillPanel(items) {
    var arr = (Array.isArray(items) ? items.slice() : []);
    function rank(c) {
      var i = CATEGORY_ORDER.indexOf(c);
      return i === -1 ? CATEGORY_ORDER.length : i;
    }
    arr.sort(function (a, b) {
      var d = rank(String((a && a.category) || '')) - rank(String((b && b.category) || ''));
      if (d) return d;
      return String((a && a.name) || '').localeCompare(String((b && b.name) || ''));
    });
    return arr;
  }

  /**
   * 技能面板的过滤：**纯本地**（候选池已在内存里），所以输入即过滤、不防抖。
   * 论文库搜索要防抖是因为每次都要打后端 BM25；这里没有网络，
   * 套一个 300ms 只会白给用户 300ms 延迟。打分仍用 fuzzyScore，
   * 两个面板的搜索手感必须一致。
   */
  function filterSkillPanel(items, query, category) {
    var list = Array.isArray(items) ? items : [];
    var cat = String(category == null ? '' : category).trim();
    var pool = cat ? list.filter(function (it) { return String((it && it.category) || '') === cat; }) : list;
    var q = String(query == null ? '' : query).trim();
    if (!q) return sortSkillPanel(pool);
    return filterSkills(pool, q, 0).map(function (h) { return h.item; });
  }

  /**
   * 从后端 inputs 里取**参数名**。两种形状都认（见顶部契约）：
   *   ① { type:"object", properties:{…} }   → 取 properties 的键
   *   ② { query:{…}, max_results:{…} }      → 取自身的键
   * 返回 {names, known}。**这里不碰 required** —— 必填一律以 info 的
   * required_params 为准（yaml 的 required 有 40/88 与真实签名对不上）。
   */
  function paramNames(inputs) {
    var out = { names: [], known: false };
    if (!inputs || typeof inputs !== 'object' || Array.isArray(inputs)) return out;
    var props = (inputs.properties && typeof inputs.properties === 'object' && !Array.isArray(inputs.properties))
      ? inputs.properties
      : inputs;
    var keys = Object.keys(props).filter(function (k) {
      // ① 形状里 properties 之外的键（type/required/$schema）不是参数
      return !(k === 'properties' || k === 'type' || k === 'required' || k === '$schema');
    });
    if (!keys.length) return out;
    out.names = keys;
    out.known = true;
    return out;
  }

  /**
   * 卡片"参数"行要显示的一切。**必填来源是后端的 required_params**，
   * 三种状态必须分开，否则用户会照着错的面板去调用：
   *   requiredKnown=true   → 有 required_params（signature/yaml），按它标 *
   *   source='none'        → 后端明确说"确实没有必填"，可以写"无必填参数"
   *   其余                  → 不知道，就写"必填项后端未提供"，**不能**写"无需参数"
   *
   * required 里可能出现 yaml properties 根本没有的名字（本机实测 5 个，
   * 如 portfolio.risk_metrics 的 returns_matrix —— 签名要它、yaml 没写）。
   * 这种必须补进参数名列表：漏掉 = 用户照着面板调必然报"缺少必填参数"。
   */
  function skillParams(item) {
    var it = item || {};
    var p = paramNames(it.inputs);
    var names = p.names.slice();
    var raw = Array.isArray(it.requiredParams) ? it.requiredParams : null;
    var source = String(it.requiredParamsSource == null ? '' : it.requiredParamsSource);
    var required = raw ? raw.map(function (n) { return String(n); }) : [];
    if (raw) {
      required.forEach(function (n) { if (names.indexOf(n) === -1) names.push(n); });
    }
    return {
      names: names,
      known: names.length > 0,
      required: required,
      // 拿得到数组，或者后端明确说 none，才算"知道哪些必填"
      requiredKnown: !!raw || source === 'none',
      source: source,
      descSource: String(it.descriptionSource == null ? '' : it.descriptionSource)
    };
  }

  /**
   * 一句说明的**诚实**取值。三种状态必须分开，不能都退化成留白：
   *   idle   info 还没回来               → "说明加载中…"
   *   error  info 接口 404 / 报错        → "暂无说明（说明接口未返回）"
   *   empty  info 回来了但没 description → "暂无说明（后端未提供）"
   * 前端**不写任何兜底文案**：宁可写"暂无说明"，也不编一句看起来像说明的话。
   */
  function skillDescText(item) {
    var it = item || {};
    var d = it.infoDesc == null ? '' : String(it.infoDesc).trim();
    if (d) return d;
    if (!it.infoState || it.infoState === 'idle') return '说明加载中…';
    if (it.infoState === 'error') return NO_DESC_TEXT + '（说明接口未返回）';
    return NO_DESC_TEXT + '（后端未提供）';
  }

  /** 卡片上的"参数"行。参数名原样来自后端 inputs，必填的（按 required_params）加 *。 */
  function renderParamsHtml(item) {
    var p = skillParams(item);
    if (!p.known) {
      return '<span class="papers-card-params papers-card-params-none">参数：后端未提供</span>';
    }
    var parts = p.names.map(function (n) {
      return '<span class="papers-param' + (p.required.indexOf(n) !== -1 ? ' req' : '') + '">' +
        esc(n) + (p.required.indexOf(n) !== -1 ? '*' : '') + '</span>';
    });
    var tail = '';
    if (!p.requiredKnown) {
      tail = '<span class="papers-card-params-unknown">必填项后端未提供</span>';
    } else if (!p.required.length) {
      tail = '<span class="papers-card-params-unknown">无必填参数</span>';
    }
    var tip = REQ_SOURCE_TEXT[p.source] || '';
    return '<span class="papers-card-params"' + (tip ? ' title="' + esc(tip) + '"' : '') + '>' +
      '参数：' + parts.join('') + (tail ? tail : '') + '</span>';
  }

  /**
   * 一张技能卡。**一条一块**、绝不塞进表格或多列网格 —— 侧栏只有 232px，
   * 横向分栏 + 中文多行说明会被压成一个字一个字（与技能执行块
   * "摘要 > 60 字不塞表格"同源：窄容器里分栏必然失控）。
   * 多行说明的处理：`white-space: pre-line` 保留 yaml 块里的换行，
   * CSS 3 行截断（-webkit-line-clamp）+ overflow-wrap: anywhere 兜底不撑破，
   * 全文放进 title 属性（esc 过）供 hover 查看 —— **不在 HTML 里截断**，
   * 截了就等于替后端把话改短了。
   */
  function renderSkillCardHtml(item) {
    var it = item || {};
    var name = String(it.name == null ? '' : it.name);
    var cat = String(it.category == null ? '' : it.category);
    var primary = cat === 'research';
    var desc = skillDescText(it);
    var isPlaceholder = (desc.indexOf(NO_DESC_TEXT) === 0 || desc === '说明加载中…');
    var p = skillParams(it);
    var srcNote = p.descSource ? (' · 说明来源：' + p.descSource) : '';
    return '<button class="papers-card papers-card-skill' + (primary ? ' papers-card-primary' : '') + '"' +
      ' type="button" data-skill="' + esc(name) + '" data-cat="' + esc(cat) + '"' +
      ' data-act="skill" title="填入 /' + esc(name) + '">' +
      '<span class="papers-card-body">' +
      '<span class="papers-card-name">/' + esc(name) + '</span>' +
      '<span class="papers-card-cat">' + esc(categoryLabel(cat)) + '</span>' +
      '<span class="papers-card-desc' + (isPlaceholder ? ' papers-card-desc-none' : ' papers-card-desc-clamp') + '"' +
      ' title="' + esc(desc + srcNote) + '">' + esc(desc) + '</span>' +
      renderParamsHtml(it) +
      '</span>' +
      '<span class="papers-card-go">填入 →</span>' +
      '</button>';
  }

  /**
   * 分类切换条。「全部」永远第一项，research 紧随其后并带 ★ 与
   * "主战场"字样（视觉权重：主分类不能和 finance 挤成一样大）。
   *
   * ⚠ tooltip 里的「X/Y」必须**现算**（`s.count` / `total`），不许写死。
   *   原来写的是「注册表里 54/115 个 skill 属这一档」，而 2026-10-03 实测
   *   本机注册表已经是 **55/116** —— 两个数都过期了。
   *   同一份 `54/115` 在三处注释里也各抄了一份（文件头、端点契约、
   *   MAX_SUGGESTIONS 旁），那些是注释、过期不影响用户；
   *   **只有这个 title 是用户能看见的字**。
   *   分子分母都取自**未筛选**的 skillList()（见调用点），
   *   所以搜索状态下这个比值仍然是注册表的事实，不会被当前筛选带偏。
   */
  function renderSkillCatsHtml(stats, active, total) {
    var n = total == null ? 0 : total;
    var html = '<button type="button" class="papers-skills-cat' + (active ? ' on' : '') + '"' +
      ' data-act="skills-cat" data-value="" aria-pressed="' + (active ? 'true' : 'false') + '">' +
      '全部 <span class="papers-skills-cat-n">' + esc(String(n)) + '</span></button>';
    var arr = Array.isArray(stats) ? stats : [];
    for (var i = 0; i < arr.length; i++) {
      var s = arr[i];
      var on = String(active) === String(s.v);
      html += '<button type="button" class="papers-skills-cat' + (on ? ' on' : '') +
        (s.primary ? ' papers-skills-cat-primary' : '') + '"' +
        ' data-act="skills-cat" data-value="' + esc(s.v) + '"' +
        ' aria-pressed="' + (on ? 'true' : 'false') + '"' +
        ' title="' + esc(s.primary
          ? '科研主战场：注册表里 ' + String(s.count) + '/' + n + ' 个 skill 属这一档'
          : '') + '">' +
        (s.primary ? '★ ' : '') + esc(s.label) +
        ' <span class="papers-skills-cat-n">' + esc(String(s.count)) + '</span></button>';
    }
    return html;
  }

  /**
   * 面板计数行。**说明加载进度也要说出来**（已加载 x/y）——
   * 否则用户看到一片"说明加载中"会以为后端真的没写，而不是前端还没拉到。
   */
  function renderSkillsMetaHtml(state) {
    var s = state || {};
    // 出错时不在这里再抄一遍错误全文：卡片区已经带原因和「重试」按钮了
    if (s.error) return '';
    var vis = Array.isArray(s.visible) ? s.visible : [];
    var shown = vis.length;
    var total = Number(s.total) || 0;
    var withDesc = 0;
    for (var i = 0; i < vis.length; i++) {
      if (String((vis[i] || {}).infoDesc || '').trim()) withDesc += 1;
    }
    var bits = ['显示 ' + shown + ' / ' + total + ' 个'];
    if (shown) bits.push('说明已加载 ' + withDesc + '/' + shown);
    if (s.q || s.category) bits.push('（筛选中：点「清空」看全部）');
    return '<span class="papers-skills-meta">' + esc(bits.join(' · ')) + '</span>';
  }

  /**
   * 卡片区。四种空态**不能合并**（沿用论文库那条纪律）：
   *   error  注册表拉不到 → 如实报错 + 重试按钮
   *   empty  **注册表本身** 0 个 → 明确说后端返回 0 个（不是含糊的"没有数据"）
   *   no-hit 筛选后 0 命中 → 报出当前筛选条件
   *   more   还没画完     → 「再显示 N 个」按钮（115 个全铺会把侧栏撑爆）
   *
   * ⚠ empty 与 no-hit 靠 `registryTotal`（未筛选的总数）区分，不能只看 total：
   *   搜"贷款"0 命中时 total 也是 0，用 total 判断就会把"没搜到"说成
   *   "后端注册表返回 0 个技能" —— 这是把筛选结果误报成后端故障。
   */
  function renderSkillCardsHtml(items, state) {
    var s = state || {};
    if (s.error) {
      return '<div class="papers-empty papers-empty-err">' +
        '<div class="papers-empty-title">技能注册表加载失败</div>' +
        '<div class="papers-empty-body">后端 <code>/api/skills/list</code> 返回失败：' +
        esc(String(s.error)) + '</div>' +
        '<button class="papers-btn" data-act="skills-retry" type="button">重试</button></div>';
    }
    var list = Array.isArray(items) ? items : [];
    var total = Number(s.total) || 0;
    // registryTotal 没给（纯函数直调）时退回 total —— 那时"0"就按"后端 0 个"理解
    var registryTotal = s.registryTotal == null ? total : Number(s.registryTotal) || 0;
    if (!list.length) {
      if (!registryTotal) {
        return '<div class="papers-empty papers-empty-warn">' +
          '<div class="papers-empty-title">后端注册表返回 0 个技能</div>' +
          '<div class="papers-empty-body">不是前端筛掉了 —— <code>/api/skills/list</code> ' +
          '这次就是空的。</div></div>';
      }
      return '<div class="papers-empty papers-empty-plain">' +
        '<div class="papers-empty-title">没有匹配的技能</div>' +
        '<div class="papers-empty-body">当前条件：' +
        (s.q ? '关键词 <code>' + esc(String(s.q)) + '</code>' : '') +
        (s.q && s.category ? ' + ' : '') +
        (s.category ? '分类 <code>' + esc(categoryLabel(s.category)) + '</code>' : '') +
        '。注册表里共 ' + registryTotal + ' 个。</div>' +
        '<button class="papers-btn" data-act="skills-clear" type="button">清空筛选</button></div>';
    }
    var html = '';
    for (var i = 0; i < list.length; i++) html += renderSkillCardHtml(list[i]);
    if (total > list.length) {
      html += '<button class="papers-btn papers-skills-more" data-act="skills-more" type="button">' +
        '再显示 ' + Math.min(SKILL_CHUNK, total - list.length) + ' 个（共 ' +
        esc(String(total)) + ' 个）</button>';
    }
    return html;
  }

  /**
   * 解析输入框内容。判定"是不是在打斜杠命令"用三个条件（缺一不可）：
   *   1. 去掉首尾空白后以 `/` 开头 —— 命令必须在行首，否则 / 开头的路径会误触发
   *   2. `/` 之后不换行 —— 多行输入时不弹面板
   *   3. 名字段（第一个空格之前）不含空白 —— 保证 token 完整
   * 返回 {isCommand, raw, name, args, inArgs, unknown}
   *   inArgs=true 表示已经敲了空格在填参数，此时面板应当收起、把 Enter 让给"发送"
   */
  function parseSlashCommand(text) {
    var raw = String(text == null ? '' : text);
    var v = raw.trim();
    if (!v || v.charAt(0) !== '/' || /[\n\r]/.test(v)) {
      return { isCommand: false, raw: raw, name: '', args: '', inArgs: false, unknown: false };
    }
    var body = v.slice(1);
    var sp = body.search(/\s/);
    var name = sp === -1 ? body : body.slice(0, sp);
    var args = sp === -1 ? '' : body.slice(sp + 1).trim();
    return {
      isCommand: true,
      raw: raw,
      name: name,
      args: args,
      inArgs: sp !== -1,
      unknown: false
    };
  }

  /** 毫秒 → "4.38s" / "820ms" */
  function formatMs(ms) {
    var n = Number(ms);
    if (!isFinite(n) || n < 0) return '';
    if (n < 1000) return Math.round(n) + 'ms';
    return (n / 1000).toFixed(2) + 's';
  }

  function statusLabel(status) {
    return STATUS_TEXT[String(status || '')] || '未知';
  }

  /**
   * 渲染「技能执行块」的 HTML。**纯字符串函数**（不碰 DOM），node 测试直接断言它。
   *
   * payload = {
   *   name, args, ms, status,        // status: running|ok|error|not_found
   *   summary, markdown,             // markdown 为后端已转好的 Markdown 字符串
   *   md                             // Markdown 渲染器（由调用方从 window.Chat.md 解析，
   *                                  //   测试里可注入桩）—— 不传则退化为转义纯文本
   * }
   * 返回值是一整段可以直接 innerHTML 的 HTML。
   * XSS 防线：技能名/参数/耗时全部 esc()；markdown 段**必须**走渲染器
   *   （渲染器内部先 escapeHtml，chat.js 的 md() 就是这么做的）；
   *   渲染器不可用时走 esc() 兜底，绝不把原文直接拼进 innerHTML。
   */
  function renderSkillBlockHtml(payload, md) {
    var p = payload || {};
    var name = p.name == null ? '' : String(p.name);
    var status = String(p.status || 'running');
    var args = p.args == null ? '' : String(p.args);
    var ms = formatMs(p.ms);

    var head =
      '<span class="papers-skill-name">' + esc(name) + '</span>' +
      '<span class="papers-skill-badge">' + esc(statusLabel(status)) + '</span>' +
      // 耗时缺失(后端没报)时**不留空节点** —— 空的 "0ms" 壳比没有更误导
      (ms ? '<span class="papers-skill-ms">' + esc(ms) + '</span>' : '');
    var argLine = args
      ? '<div class="papers-skill-args">参数：' + esc(args) + '</div>'
      : '';
    var summaryLine = p.summary
      ? '<div class="papers-skill-summary">' + esc(String(p.summary)) + '</div>'
      : '';

    // ---- 失败原因 ----
    //
    // ⚠⚠ 2026-10-04 修：原来这一段**根本不存在**。
    //   `run_slash_command` 的**四条失败分支全部**是
    //   `markdown:"" + summary:"" + error:<原因>`（`chat.py:511-584`），
    //   `chat.py:2802-2810` 也把 `error` 发了出去，
    //   而 `handleSkillEvent` 构造 payload 时**只取 summary / markdown**。
    //   ⇒ 前端拿到的失败块**只有状态徽章**，原因被整段丢掉。
    //
    //   实测渲染输出（node:vm 真执行 renderSkillBlockHtml）：
    //     citation_check 失败 812ms 参数：paper=2608.14877v1
    //   —— 零原因。而后端那些原因文本质量其实很高：
    //     「没有这个技能：/cit。你是不是想找：`/citation_check`…」
    //     「你输入的内容没有用上：/git_log 没有可接受的 repo 这一栏…」
    //   用户本可以照着改，界面上一个字都没有。
    //
    // ⚠ 为什么不能只靠 summary/markdown 带原因：那两条在失败时**按契约就是空**，
    //   否则会被 status='ok' 的路径当成成功内容渲染出去。
    var errText = String(p.error == null ? '' : p.error).trim();
    var errorLine = '';
    if (errText) {
      errorLine = '<div class="papers-skill-error">' + esc(errText) + '</div>';
    } else if (status === 'error' || status === 'not_found') {
      // 徽章说了「失败」却零原因 —— 那不是简洁，是**没查到就说没有**。
      // 老后端 / 未来新增的失败路径都可能落到这里，所以留一句诚实的占位。
      errorLine = '<div class="papers-skill-error">' +
        '（这次失败没有带原因：后端只报了状态，没给可行动的说明）</div>';
    }

    // ---- markdown 段 ----
    var body = '';
    var src = p.markdown == null ? '' : String(p.markdown);
    if (src) {
      var rendered = '';
      var usedMd = false;
      if (typeof md === 'function') {
        try {
          rendered = String(md(src) || '');
          usedMd = true;
        } catch (e) {
          rendered = '';
        }
      }
      if (usedMd) {
        // 走了项目自己的渲染器：直接用它的输出
        body = '<div class="papers-skill-body">' + rendered + '</div>';
      } else {
        // 渲染器没就绪 → 宁可显示纯文本，也不把后端字符串当 HTML 塞进去
        body =
          '<div class="papers-skill-body">' + esc(src).replace(/\n/g, '<br>') + '</div>' +
          '<div class="papers-skill-fallback">⚠ Markdown 渲染器未就绪（window.Chat.md 不可用），以上为纯文本。</div>';
      }
    }

    return '<div class="papers-skill-block" data-skill="' + esc(name) + '"' +
      ' data-status="' + esc(status) + '">' +
      '<div class="papers-skill-head">' + head + '</div>' +
      argLine + summaryLine + errorLine + body +
      '</div>';
  }

  // ==================================================================
  // 2. 缓存层（列表 5min / info 1h，带 in-flight 去重与失败退避）
  // ==================================================================

  var _listCache = null;        // { at, data }
  var _listInflight = null;
  var _infoCache = {};          // name -> { at, data }
  var _infoInflight = {};       // name -> Promise

  function now() { return Date.now(); }

  function isFresh(entry, ttl) {
    return !!entry && typeof entry.at === 'number' && (now() - entry.at) < ttl;
  }

  /**
   * 拉 /api/skills/list。返回 [{name, category}]（挂上 name 供后续合并）。
   * 失败不缓存（每次重试都真打一次），但 in-flight 去重保证并发只打一次。
   * ⚠ 失败时**把后端给的原因带上**（{error} / {detail}，与 fetchJson 同款）：
   *   只抛一个 "HTTP 500" 的话，用户看到的是"加载失败：HTTP 500"，
   *   完全不知道是注册表炸了还是代理挡了 —— 面板的诚实降级要求带上真原因。
   */
  function fetchSkills(force) {
    if (!force && isFresh(_listCache, LIST_TTL_MS)) return Promise.resolve(_listCache.data);
    if (_listInflight) return _listInflight;

    _listInflight = fetch('/api/skills/list')
      .then(function (r) {
        return r.json().catch(function () { return {}; }).then(function (d) {
          if (!r.ok) {
            var msg = (d && (d.error || d.detail)) || ('HTTP ' + r.status);
            throw new Error(typeof msg === 'string' ? msg : JSON.stringify(msg));
          }
          return d;
        });
      })
      .then(function (d) {
        var arr = (d && Array.isArray(d.skills)) ? d.skills : [];
        _listCache = { at: now(), data: arr.map(function (s) { return { name: s.name, category: s.category }; }) };
        return _listCache.data;
      })
      .catch(function (e) {
        // 拿不到就明确失败，不用内存里的陈旧数据冒充最新的
        throw e;
      })
      .finally(function () { _listInflight = null; });

    return _listInflight;
  }

  /**
   * 拉 /api/skills/info/{name}（含 description / inputs）。
   * 404 也缓存成 null（负缓存）—— 用户连着敲同一个错名字时不该反复打后端。
   * 其余错误不缓存。
   */
  function fetchSkillInfo(name) {
    var key = String(name || '');
    if (!key) return Promise.resolve(null);
    if (isFresh(_infoCache[key], INFO_TTL_MS)) return Promise.resolve(_infoCache[key].data);
    if (_infoInflight[key]) return _infoInflight[key];

    _infoInflight[key] = fetch('/api/skills/info/' + encodeURIComponent(key))
      .then(function (r) {
        if (r.status === 404) { _infoCache[key] = { at: now(), data: null }; return null; }
        if (!r.ok) throw new Error('HTTP ' + r.status);
        return r.json();
      })
      .then(function (d) {
        if (!_infoCache[key]) _infoCache[key] = { at: now(), data: d };
        return d;
      })
      .catch(function (e) {
        // 接口挂了就当"没说明"，面板仍然出候选，只是少一句解释
        console.warn('[Papers] skill info 拉取失败:', key, e && e.message);
        return null;
      })
      .finally(function () { _infoInflight[key] = null; });

    return _infoInflight[key];
  }

  // ==================================================================
  // 3. 命令面板 UI
  // ==================================================================

  var _el = {};          // 缓存的 DOM 引用
  var _state = {
    open: false,
    items: [],           // 当前展示的 [{item, desc}]
    index: 0,
    query: '',
    ready: false,        // skills/list 是否已拿到
    error: '',           // skills/list 拉取失败时的真实原因（不静默转圈）
    catalog: null,       // 合并后的候选池（= 后端注册表，说明懒加载）
    localSkills: [],     // 已发布并授权的本地 /skill 资产
    localLoaded: false
  };

  var SLASH_ICON_PATHS = {
    attach: '<path d="m16.5 7.5-7.6 7.6a2.3 2.3 0 0 0 3.3 3.3l8-8a4.2 4.2 0 0 0-6-6l-8.2 8.2a6 6 0 0 0 8.5 8.5l6.5-6.5"/>',
    web: '<circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3a13 13 0 0 1 0 18M12 3a13 13 0 0 0 0 18"/>',
    ccf: '<circle cx="12" cy="8.8" r="5.3"/><path d="M8.7 13.2 7.5 21l4.5-2.3 4.5 2.3-1.2-7.8"/>',
    ultra: '<path d="M12 3l1.7 5.3L19 10l-5.3 1.7L12 17l-1.7-5.3L5 10l5.3-1.7Z"/>',
    academic: '<path d="M9 3h6M10 3v6l-5 9a2 2 0 0 0 2 3h10a2 2 0 0 0 2-3l-5-9V3M8 14h8"/>',
    multi: '<circle cx="6.5" cy="6" r="2.2"/><circle cx="17.5" cy="8" r="2.2"/><circle cx="6.5" cy="18" r="2.2"/><path d="M6.5 8.2v7.6M17.5 10.2c0 3.2-2.2 5.3-8.8 5.6"/>',
    skills: '<path d="M13.2 2.8 4.8 13.2h6.3L10 21.2l9.2-11h-6.4Z"/>',
    research: '<path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20"/><path d="M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2Z"/>',
    code: '<path d="m8 9-4 3 4 3M16 9l4 3-4 3M13 6l-2 12"/>',
    data: '<ellipse cx="12" cy="5" rx="8" ry="3"/><path d="M4 5v14c0 1.7 3.6 3 8 3s8-1.3 8-3V5M4 12c0 1.7 3.6 3 8 3s8-1.3 8-3"/>',
    math: '<path d="M4 12h4l3 7 4-14h5"/>',
    office: '<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><path d="M14 2v6h6"/>',
    media: '<rect x="3" y="4" width="18" height="16" rx="2"/><circle cx="8.5" cy="9.5" r="1.5"/><path d="m21 15-5-5L5 20"/>',
    network: '<circle cx="12" cy="12" r="9"/><path d="M3 12h18"/>',
    finance: '<path d="M3 17l6-6 4 4 8-8M17 7h4v4"/>',
    local_skill: '<path d="M13.2 2.8 4.8 13.2h6.3L10 21.2l9.2-11h-6.4Z"/>',
    tool: '<path d="M14.7 6.3a4 4 0 0 0-5.4 5.4l-5.6 5.6a1.5 1.5 0 1 0 2.1 2.1l5.6-5.6a4 4 0 0 0 5.4-5.4l-2.3 2.3-2.1-2.1z"/>'
  };

  function slashIconSvg(item) {
    var key = (item && item.icon) || (item && item.kind === 'composer_tool' && item.name) || (item && item.category) || 'research';
    var paths = SLASH_ICON_PATHS[key] || SLASH_ICON_PATHS.research;
    return '<svg class="papers-cmd-svg" viewBox="0 0 24 24" aria-hidden="true">' + paths + '</svg>';
  }

  function buildBuiltinCommands() {
    return [
      {
        kind: 'builtin_cmd',
        name: 'compact',
        category: 'tool',
        desc: '非破坏性压缩前序上下文（可附聚焦说明）',
        infoDesc: '非破坏性压缩前序上下文（可附聚焦说明，如 /compact 聚焦实验结论）',
        infoState: 'ok',
        icon: 'research',
      },
    ];
  }

  function buildComposerTools() {
    if (typeof document === 'undefined' || !document || !document.getElementById) return buildBuiltinCommands();
    var tools = buildBuiltinCommands();
    var attachBtn = document.getElementById('btn-attach');
    if (attachBtn) {
      tools.push({
        name: 'attach', category: 'tool', kind: 'composer_tool', icon: 'attach',
        desc: '上传本地附件（PDF / 代码 / 文档）', infoState: 'ok', infoDesc: '上传本地附件（PDF / 代码 / 文档）',
        run: function () { if (typeof window.attachFiles === 'function') window.attachFiles(); else attachBtn.click(); }
      });
    }
    var webBtn = document.getElementById('web-search-toggle');
    if (webBtn) {
      var webOn = Boolean(webBtn.checked) || webBtn.getAttribute?.('aria-checked') === 'true' || webBtn.classList?.contains?.('mode-active');
      var webDesc = '开关联网检索（当前：' + (webOn ? '已开启' : '未开启') + '）';
      tools.push({
        name: 'web', category: 'tool', kind: 'composer_tool', icon: 'web',
        desc: webDesc, infoState: 'ok', infoDesc: webDesc,
        run: function () { webBtn.click(); }
      });
    }
    var ccfBtn = document.getElementById('ccf-only-toggle');
    if (ccfBtn) {
      var ccfOn = ccfBtn.dataset?.on === '1' || ccfBtn.getAttribute?.('aria-checked') === 'true';
      var ccfDesc = '开关只看 CCF A 类顶会顶刊（当前：' + (ccfOn ? '已开启' : '未开启') + '）';
      tools.push({
        name: 'ccf', category: 'tool', kind: 'composer_tool', icon: 'ccf',
        desc: ccfDesc, infoState: 'ok', infoDesc: ccfDesc,
        run: function () { if (typeof window.toggleCcfOnly === 'function') window.toggleCcfOnly(); else ccfBtn.click(); }
      });
    }
    var ultraBtn = document.getElementById('btn-ultra');
    if (ultraBtn) {
      var ultraOn = ultraBtn.dataset?.on === '1' || ultraBtn.getAttribute?.('aria-checked') === 'true';
      var ultraDesc = '开关 Ultra 深度推理模式（当前：' + (ultraOn ? '已开启' : '未开启') + '）';
      tools.push({
        name: 'ultra', category: 'tool', kind: 'composer_tool', icon: 'ultra',
        desc: ultraDesc, infoState: 'ok', infoDesc: ultraDesc,
        run: function () { ultraBtn.click(); }
      });
    }
    var acadEl = document.getElementById('chat-academic-plugins');
    if (acadEl) {
      tools.push({
        name: 'academic', category: 'tool', kind: 'composer_tool', icon: 'academic',
        desc: '打开学术插件指令集（审稿 / 引用 / 润色）', infoState: 'ok', infoDesc: '打开学术插件指令集（审稿 / 引用 / 润色）',
        run: function () { acadEl.open = true; }
      });
    }
    var multiBtn = document.getElementById('btn-multi-option');
    if (multiBtn && typeof window.MultiOptionStudio?.open === 'function') {
      tools.push({
        name: 'multi', category: 'tool', kind: 'composer_tool', icon: 'multi',
        desc: '打开多方案生成与对比选择工作台', infoState: 'ok', infoDesc: '打开多方案生成与对比选择工作台',
        run: function () { window.MultiOptionStudio.open(); }
      });
    }
    var skillsBtn = document.getElementById('act-skills');
    if (skillsBtn && typeof window.setActivity === 'function') {
      tools.push({
        name: 'skills', category: 'tool', kind: 'composer_tool', icon: 'skills',
        desc: '打开能力中心查看全部技能与资产', infoState: 'ok', infoDesc: '打开能力中心查看全部技能与资产',
        run: function () { window.setActivity('skills'); }
      });
    }
    return tools;
  }

  function loadLocalSkillAssets() {
    if (typeof window === 'undefined') return;
    try {
      var assets = window.AssetStudio?.getState?.()?.assets;
      if (!Array.isArray(assets)) return;
      _state.localSkills = assets
        .filter(function (a) {
          return a && a.kind === 'skill' && a.lifecycle_state === 'published' && a.enabled === true && a.authorized === true;
        })
        .map(function (a) {
          var desc = String(a.description || a.name || a.asset_id);
          return {
            name: 'skill ' + a.asset_id,
            category: 'local_skill',
            kind: 'local_skill',
            icon: 'local_skill',
            desc: desc,
            infoDesc: desc,
            infoState: 'ok',
            inputs: null,
            requiredParams: null
          };
        });
    } catch (_) {}
  }

  function dom() {
    if (_el.ready) return _el;
    // 无 DOM 环境（node 单测会把 document 传成 undefined）：返回空的元素表，
    // 纯函数那一半照样能用，UI 那一半自然也不会被调用。
    if (typeof document === 'undefined' || !document || !document.getElementById) return _el;
    _el.palette = document.getElementById('papers-cmd');
    _el.list = document.getElementById('papers-cmd-list');
    _el.input = document.getElementById('input');
    _el.panelBody = document.getElementById('papers-list');
    _el.ready = true;
    return _el;
  }

  /**
   * 把「后端注册表」变成候选池。
   *
   * ⚠ 2026-09-30 起**这里不再有任何前端自带清单**。
   *   旧实现有一份 8 项的 PAPER_SKILLS（name/icon/desc/usage 全写死在前端），
   *   理由是"list 接口只返回 name+category、没有说明"。这个前提已经没了：
   *   /api/skills/info/{name} 现在能给出**全部 115 个** skill 的 description
   *   与 input_schema，说明由 hydrateInfo() 懒加载补进来。
   *   继续自带一份的代价是实测过的：注册表 71→115 之后那份清单有 4 个名字
   *   后端根本没注册，另 107 个真 skill 一个都搜不到。
   *
   * 每项 = {name, category, desc, infoDesc, infoState, inputs,
   *         requiredParams, requiredParamsSource, descriptionSource}
   *   infoState: idle（没拉）→ ok（有说明）→ empty（有 info 但没 description）
   *              → error（info 接口挂了/404，负缓存）
   */
  function buildCatalog(list) {
    var out = [];
    var src = Array.isArray(list) ? list : [];
    for (var i = 0; i < src.length; i++) {
      var s = src[i] || {};
      var name = String(s.name == null ? '' : s.name).trim();
      if (!name) continue;
      out.push({
        name: name,
        category: String(s.category == null ? '' : s.category),
        desc: '',            // 后端 info 的 description（懒加载后回填）
        infoDesc: '',
        infoState: 'idle',
        inputs: null,
        requiredParams: null,
        requiredParamsSource: '',
        descriptionSource: ''
      });
    }
    return out;
  }

  function catalog() {
    return _state.catalog || buildCatalog([]);
  }

  function openPalette() {
    var d = dom();
    if (!d.palette) return;
    _state.open = true;
    d.palette.style.display = 'flex';       // 行内 display，不靠 class
    refreshSuggestions();
  }

  function closePalette() {
    var d = dom();
    if (!_state.open) return;
    _state.open = false;
    _state.items = [];
    if (d.palette) d.palette.style.display = 'none';
  }

  /** 输入框内容变了 → 判断要不要开/关面板，并重算候选 */
  function onInputChange() {
    var d = dom();
    if (!d.input) return;
    var parsed = parseSlashCommand(d.input.value);
    if (!parsed.isCommand) { closePalette(); return; }
    if (parsed.inArgs) { closePalette(); return; }   // 已经在填参数 → 收起，把 Enter 让给发送
    _state.query = parsed.name;
    openPalette();
  }

  function refreshSuggestions() {
    var d = dom();
    if (!d.list) return;
    if (!_state.ready) {
      d.list.innerHTML = _state.error
        ? '<li class="papers-cmd-item papers-cmd-err">⚠ 技能清单加载失败：' + esc(_state.error) + '</li>'
        : '<li class="papers-cmd-item papers-cmd-err">技能清单加载中…</li>';
      loadCatalogIntoState();
      return;
    }
    var tools = buildComposerTools();
    var local = Array.isArray(_state.localSkills) ? _state.localSkills : [];
    var hits;
    if (!String(_state.query || '').trim()) {
      var remain = Math.max(0, MAX_SUGGESTIONS - tools.length - local.length);
      var skillHits = remain > 0 ? filterSkills(catalog(), '', remain) : [];
      hits = tools.concat(local).map(function (it) { return { item: it, score: 900 }; }).concat(skillHits);
    } else {
      hits = filterSkills(tools.concat(local, catalog()), _state.query, MAX_SUGGESTIONS);
    }
    _state.items = hits.map(function (h) { return h.item; });
    if (_state.index >= _state.items.length) _state.index = 0;
    paint();
    hydrateInfo(hits);
  }

  /**
   * 斜杠命令面板的候选池 = 技能面板的注册表（同一个 _state.catalog）。
   * 统一走 loadSkills()，避免两处各拉一次、各自算一遍 catalog。
   */
  function loadCatalogIntoState() {
    loadLocalSkillAssets();
    loadSkills(false);
  }

  /** 面板画出来。说明先走后端 info（没到就是"说明加载中…"），info 回来后再 patch 一次。 */
  function paint() {
    var d = dom();
    if (!d.list) return;
    if (!_state.items.length) {
      d.list.innerHTML = '<li class="papers-cmd-item papers-cmd-empty">' +
        (!_state.ready
          ? (_state.error
            ? '⚠ 技能清单加载失败：' + esc(_state.error) + '（后端 /api/skills/list 未就绪）'
            : '技能清单加载中…')
          : '没有匹配 <b>' + esc(_state.query) + '</b> 的技能。回车会按普通消息发送。') + '</li>';
      return;
    }
    var html = '';
    for (var i = 0; i < _state.items.length; i++) {
      var it = _state.items[i];
      // 说明一律来自后端：没有就写"暂无说明"，不用前端文案顶替
      var desc = skillDescText(it);
      // 必填参数直接跟在说明后面。用户看到 /sympy_solve 时就该知道要写什么，
      // 而不是先填进对话框、被后端弹一句「缺少必填参数: equation」才发现。
      // 只认后端的 required_params（signature/yaml 由后端判定），前端不另算一套。
      var rp = (Array.isArray(it.requiredParams) && it.requiredParams.length)
        ? ' · 必填 ' + it.requiredParams.join(' / ') : '';
      html += '<li class="papers-cmd-item' + (i === _state.index ? ' sel' : '') + '"' +
        ' data-i="' + i + '" role="option" aria-selected="' + (i === _state.index ? 'true' : 'false') + '">' +
        '<span class="papers-cmd-icon" aria-hidden="true">' + slashIconSvg(it) + '</span>' +
        '<span class="papers-cmd-name">/' + esc(it.name) + '</span>' +
        '<span class="papers-cmd-desc">' + esc(desc) + esc(rp) + '</span>' +
        '<span class="papers-cmd-cat">' + esc(categoryLabel(it.category)) + '</span>' +
        '</li>';
    }
    d.list.innerHTML = html;
  }

  /**
   * 只给**当前可见**的前 N 条补拉 info —— 不给全部技能打接口，也不每敲一字打一次。
   * 拉回来的内容写回**同一个对象**（desc 也同步一份，让 filterSkills 的
   * "按说明搜"在第二次筛选时立刻可用）。
   */
  function hydrateInfo(hits) {
    var todo = hits.slice(0, MAX_INFO_FETCH)
      .map(function (h) { return h.item; })
      .filter(function (it) { return it && it.name && !it.infoDesc && !_infoCache[it.name]; });
    if (!todo.length) return;
    todo.forEach(function (it) {
      fetchSkillInfo(it.name).then(function (info) {
        applyInfoToItem(it, info);
        if (_state.open) paint();
      });
    });
  }

  /**
   * 把一份 info 响应写回候选项。**这是"说明 / 参数 / 必填"来源唯一的收口处**：
   * 斜杠命令面板和技能面板都走它，两个面板不可能显示不一样的参数名。
   * 404 与网络失败在 fetchSkillInfo 里都已归一成 null → infoState='error'。
   *
   * 必填只认 required_params（signature/yaml/none），**不读 yaml 的 required**：
   * 实测 88 个有 yaml 的 skill 里 40 个 yaml.required 与真实签名对不上。
   */
  function applyInfoToItem(item, info) {
    if (!item) return null;
    if (!info || typeof info !== 'object') {
      item.infoState = 'error';
      return item;
    }
    item.inputs = (info.inputs && typeof info.inputs === 'object') ? info.inputs : null;
    item.requiredParams = Array.isArray(info.required_params) ? info.required_params.slice() : null;
    item.requiredParamsSource = String(info.required_params_source == null ? '' : info.required_params_source);
    item.descriptionSource = String(info.description_source == null ? '' : info.description_source);
    var d = String(info.description == null ? (info.desc || '') : info.description).trim();
    item.infoDesc = d;
    item.desc = d;
    // 有 info 但没 description ≠ 没拉到：分开标，面板文案才说得准
    item.infoState = d ? 'ok' : 'empty';
    return item;
  }

  function moveSelection(delta) {
    if (!_state.items.length) return;
    var n = _state.items.length;
    _state.index = ((_state.index + delta) % n + n) % n;
    paint();
    var d = dom();
    if (d.list) {
      var sel = d.list.querySelector('.papers-cmd-item.sel');
      if (sel && sel.scrollIntoView) sel.scrollIntoView({ block: 'nearest' });
    }
  }

  /** Enter / Tab / 点击：执行快捷工具或把 `/partial` 换成 `/name `，光标停在末尾。 */
  function applySelection() {
    var d = dom();
    var it = _state.items[_state.index];
    if (!d.input || !it) return false;
    var v = d.input.value;
    var at = v.indexOf('/');
    if (at === -1) return false;
    if (it.kind === 'composer_tool' && typeof it.run === 'function') {
      d.input.value = v.slice(0, at).trimEnd();
      d.input.dispatchEvent(new Event('input', { bubbles: true }));
      closePalette();
      try { it.run(); } catch (_) {}
      d.input.focus();
      return true;
    }
    d.input.value = v.slice(0, at) + '/' + it.name + ' ';
    d.input.dispatchEvent(new Event('input', { bubbles: true }));
    d.input.focus();
    closePalette();
    return true;
  }

  function onListMousedown(e) {
    var li = e.target && e.target.closest ? e.target.closest('.papers-cmd-item') : null;
    if (!li) return;
    var i = Number(li.getAttribute('data-i'));
    if (!isFinite(i)) return;
    e.preventDefault();
    _state.index = i;
    applySelection();
  }

  /**
   * 输入框 keydown。
   *
   * ⚠️ 两个必须做对的地方，少一个都是**静默失效**（不报错、用户只看到"没补全"）：
   *
   *  1. 注册时机：见 bindComposer() 的注释 —— 必须在脚本执行期绑，早于
   *     index.html 在 DOMContentLoaded 里挂的那份 Enter→sendMessage。
   *
   *  2. 拦截方式：**必须用 stopImmediatePropagation，不能只用 stopPropagation**。
   *     同一个节点上的多个监听器属于同一个事件路径，stopPropagation 只阻止
   *     "继续往父节点走"，**不会**阻止本节点上后注册的监听器
   *     （index.html 的注释里已经记过这个坑）。所以只调 stopPropagation 的话，
   *     index.html 那份 Enter→sendMessage 照样会跑，消息直接发出去。
   *     stopImmediatePropagation() 才会把注册在我之后的同节点监听器一起掐掉。
   */
  function swallow(e) {
    e.preventDefault();
    if (typeof e.stopImmediatePropagation === 'function') e.stopImmediatePropagation();
    else e.stopPropagation();
  }

  function onKeydown(e) {
    if (!_state.open) return;   // 面板没开就完全不插手，Enter 照常发给 sendMessage
    if (e.key === 'ArrowDown') { swallow(e); moveSelection(1); return; }
    if (e.key === 'ArrowUp') { swallow(e); moveSelection(-1); return; }
    if (e.key === 'Enter' || e.key === 'Tab') {
      if (_state.items.length) { swallow(e); applySelection(); }
      return;
    }
    if (e.key === 'Escape') {
      swallow(e);
      closePalette();
    }
  }

  /** 鼠标 hover 同步键盘高亮（事件委托，避免给每行单独绑） */
  function onListMouseover(e) {
    var li = e.target && e.target.closest ? e.target.closest('.papers-cmd-item') : null;
    if (!li) return;
    var i = Number(li.getAttribute('data-i'));
    if (!isFinite(i) || i === _state.index) return;
    _state.index = i;
    paint();
  }

  // ==================================================================
  // 3.5 技能面板：按真实注册表渲染（分类 / 搜索 / 说明 / 入参）
  // ==================================================================
  //
  // 与斜杠命令面板**共用** _state.catalog 与 info 缓存（LIST_TTL_MS / INFO_TTL_MS），
  // 所以两个面板显示的说明、参数、必填必然一致。
  //
  // 为什么 115 个 skill 不能像以前那样直接铺 8 张卡：
  //   侧栏只有 232px（.papers-side）。115 张卡 = 上万像素滚动高度，
  //   会把上方的 facets 顶到几千像素之外。所以分三层收口：
  //     ① 分类切换条（8 档，research 打头带 ★）把 115 拆成可导航的块
  //     ② 搜索框按 name + description 本地过滤，输入即过滤
  //     ③ 卡片分批画（SKILL_CHUNK=30），后面跟「再显示 N 个」
  // 三层都在的前提下，115 个仍然是"随时找得到"，而不是一张巨长列表。

  var _skills = {
    ready: false,
    error: '',
    q: '',            // 搜索词
    category: '',     // 选中的分类（'' = 全部）
    shown: SKILL_CHUNK,
    total: 0,         // 筛选后命中数
    registryTotal: 0, // 未筛选的注册表条数（用来区分"后端 0 个"与"筛没了"）
    visible: [],      // 当前该画出来的那些（含分批截断）
    stats: []         // 分类计数
  };
  var _skillsPaintTimer = null;

  function skillList() {
    return _state.catalog || [];
  }

  /** 重算可见集合（纯计算，无副作用；结果写进 _skills 供渲染函数读） */
  function recomputeSkills() {
    var all = skillList();
    var hits = filterSkillPanel(all, _skills.q, _skills.category);
    _skills.registryTotal = all.length;
    _skills.total = hits.length;
    _skills.stats = skillCategoryStats(all);
    _skills.shown = Math.max(SKILL_CHUNK, _skills.shown);   // 别让"显示更多"的结果被缩小
    _skills.visible = hits.slice(0, _skills.shown);
    return _skills.visible;
  }

  /**
   * 画技能面板。**只重画三个子容器**（分类条 / 计数行 / 卡片区），
   * 搜索框是 shellHtml 建好后就不动的 —— 重建 input 会把用户的
   * 光标与焦点冲掉（论文库那边早就为同一条理由踩过）。
   */
  function paintSkills() {
    recomputeSkills();
    setHtml(sub('skills-cats'), renderSkillCatLine());
    setHtml(sub('skills-meta'), renderSkillsMetaHtml(_skills));
    setHtml(sub('skills-cards'), renderSkillCardsHtml(_skills.visible, _skills));
    syncSkillsControls();
    hydrateSkillsInfo(_skills.visible);
  }

  function renderSkillCatLine() {
    // 出错时**不画分类条**：一排"全部 0"的 chip 会被读成"后端只有 0 个 skill"，
    // 而真相是注册表没加载成功。原因与重试由卡片区承担，这里只说状态。
    if (_skills.error) {
      return '<div class="papers-note">分类切换不可用：注册表没加载成功（原因见下方）。</div>';
    }
    if (!_skills.ready) {
      return '<div class="papers-note">技能清单加载中…</div>';
    }
    return renderSkillCatsHtml(_skills.stats, _skills.category, skillList().length) +
      '<button class="papers-skills-clear" type="button" data-act="skills-clear"' +
      ' title="清空搜索词与分类">清空</button>';
  }

  function syncSkillsControls() {
    var box = sub('skills-search');
    // 只在**真的不一样**时写回：无条件赋值会让光标跳到末尾
    if (box && String(box.value) !== String(_skills.q)) box.value = String(_skills.q);
  }

  /**
   * 合并重绘：一次 hydrate 可能同时回十几个 info，逐个重画几十张卡是白烧 CPU。
   * 用一个 0ms 定时器把同一批里的多次回包合成一次重绘。
   */
  function scheduleSkillsPaint() {
    if (_skillsPaintTimer) return;
    _skillsPaintTimer = setTimeout(function () {
      _skillsPaintTimer = null;
      paintSkills();
    }, 0);
  }

  /**
   * 给可见的技能补拉 info，**限流**（SKILL_INFO_CONCURRENCY 个在途）。
   * 为什么不全拉也不全不拉：115 个 skill 一次性并发打过去，本地后端也会卡；
   * 而卡片的价值恰恰是"这句话说了什么"，一片"说明加载中"等于没做。
   * 所以是**限速地全拉**，并把进度写进计数行（说明已加载 x/y）。
   */
  function hydrateSkillsInfo(items) {
    var list = (Array.isArray(items) ? items : []).filter(function (it) {
      return it && it.name && it.infoState === 'idle' && !_infoCache[it.name];
    });
    if (!list.length) return;
    var n = 0;
    function pump() {
      if (n >= list.length) return;
      var batch = list.slice(n, n + SKILL_INFO_CONCURRENCY);
      n += batch.length;
      Promise.all(batch.map(function (it) {
        return fetchSkillInfo(it.name).then(function (info) {
          applyInfoToItem(it, info);
        });
      })).then(function () {
        scheduleSkillsPaint();
        pump();          // 还有下一批就接着拉（翻页后新进入可见区的也会走这里）
      });
    }
    pump();
  }

  /** 拉注册表 → 合并进 catalog → 画面板。force=true 时绕过 5 分钟缓存。 */
  function loadSkills(force) {
    if (!force) { _skills.error = ''; _state.error = ''; }
    return fetchSkills(force).then(function (list) {
      _state.catalog = buildCatalog(list);
      _state.ready = true;
      _state.error = '';
      _skills.ready = true;
      _skills.error = '';
      paintSkills();
      if (_state.open) refreshSuggestions();     // 命令面板与技能面板共用这份注册表
      return _state.catalog;
    }).catch(function (e) {
      _state.ready = false;
      _skills.ready = false;
      _state.error = (e && e.message) ? String(e.message) : String(e);
      _skills.error = failText('读取技能注册表', e);
      // 面板壳可能还没建（面板没打开过），那就等壳建好再画
      if (sub('skills-cats')) paintSkills();
      if (_state.open) paint();
      return null;
    });
  }

  function setSkillCategory(v) {
    var c = String(v == null ? '' : v);
    _skills.category = (_skills.category === c) ? '' : c;   // 再点一次 = 取消
    _skills.shown = SKILL_CHUNK;
    paintSkills();
  }

  function setSkillsQuery(q) {
    _skills.q = String(q == null ? '' : q);
    _skills.shown = SKILL_CHUNK;
    paintSkills();
  }

  /** 搜索框 → 输入即过滤（纯本地，不防抖；理由见 filterSkillPanel 的注释） */
  function onSkillsInput(value) {
    return setSkillsQuery(value);
  }

  function clearSkills() {
    _skills.q = '';
    _skills.category = '';
    _skills.shown = SKILL_CHUNK;
    paintSkills();
  }

  function showMoreSkills() {
    _skills.shown += SKILL_CHUNK;
    paintSkills();
  }

  // ==================================================================
  // 4. 论文库：搜索 / facets / 排序 / 分页 / 详情 / 全文
  // ==================================================================

  // ---- 4.1 常量 ---------------------------------------------------------

  var DEBOUNCE_MS = 300;        // 搜索防抖：每敲一个字打一次后端是不可接受的
  var PAGE_SIZES = [20, 50, 100];
  var FACET_TOP_N = 10;         // facets 每维先显示几个（分类实测 66 个，不能全铺）
  var TLDR_CLAMP = 150;         // 列表里中文 tldr 截断长度
  var AUTHOR_MAX = 4;           // 列表里最多显示几个作者
  var FT_CHUNK_CHARS = 40000;   // 全文单次渲染上限，再长就"继续显示"
  var SORTS = [
    { v: 'date', label: '时间' },
    { v: 'relevance', label: '相关性' },
    // ⚠ 「语义相关性」与上面的「相关性」**不是一回事**：
    //   · 相关性 = FTS 的 BM25 名次，找「含这些词的论文」；
    //   · 语义相关性 = 向量余弦，找「讲这件事的论文」。
    //   库 95% 正文是英文，中文提问先要靠桥接，近义/跨语言那一面
    //   （中文「多智能体」↔ 英文 multi-agent）BM25 看不见。
    //   真库实测同一查询：sort=date 前 5 条 5/5 无关，sort=interest 前 5 条全对。
    { v: 'interest', label: '语义相关性' },
    { v: 'score', label: '评分' },
    // ⚠ 2026-10-19 新增：「研究相关名次」—— 排在「评分」后面。
    //   它与上面四档**不是一回事**，别混：
    //     相关性 / 语义相关性 = 相对**这句查询**的相关（都要有查询词）；
    //     评分               = 库里的历史 DPR 分（**两套量纲**，跨档不可比）；
    //     研究相关名次       = 相对**我的研究方向**的名次。
    //   ⚖ 这一档**不需要查询词**（它排的不是「与查询的相关」）
    //   ⇒ 下拉框里**不许** disabled（那两档才要）。
    //   ⚖ 口径写死在 `core/research_rank.py`（CLI 打分榜与论文库共用一份）。
    { v: 'research', label: '研究相关名次' },
    { v: 'title', label: '标题' }
  ];
  var SOURCE_LABEL = {           // 来源徽标：arxiv / biorxiv 必须能一眼分开
    arxiv: 'arXiv', biorxiv: 'bioRxiv', dpr: 'DPR', manual: '手动'
  };
  var INGEST_CMD = 'python3 scripts/papers/ingest_dpr.py';
  var INGEST_DRY_CMD = 'python3 scripts/papers/ingest_dpr.py --dry-run';
  // 导入规模来自 `python3 scripts/papers/ingest_dpr.py --dry-run` 的本机实测
  // （1152 个 .md → 去重后 834 篇，1 篇 1 个 chunk）。**只是提示，不是承诺**，
  // 所以句子里同时给出 --dry-run 让用户自己核。
  var INGEST_SCALE = '本机实测：1152 个 .md 去重后约 834 篇（1 篇 1 个 chunk），确切数量以 --dry-run 为准';

  // ---- 4.2 竞态闸门 -----------------------------------------------------
  //
  // 快速连续输入时"后发先至"是常态（BM25 检索慢的那次可能后到）。
  // 自增 id + 丢弃过期响应，是唯一可靠的做法 —— AbortController 在
  // 「响应已经回来了但还没来得及渲染」的窗口里救不了，而这里正是那个窗口。
  function createGate() {
    var n = 0;
    return {
      begin: function () { n += 1; return n; },
      isCurrent: function (id) { return id === n; },
      invalidate: function () { n += 1; }      // 作废所有在途请求
    };
  }

  var _listGate = createGate();
  var _detailGate = createGate();
  var _readingHost = null;
  var _ftGate = createGate();
  // 论文解读：生成可能几十秒，切篇/关面板后回来的响应必须作废，
  // 否则会把 A 篇的解读渲染在 B 篇的详情页上（与全文/插图同族的错）。
  var _digestGate = createGate();
  // 论文整合：生成可能几十秒，清空/重跑后回来的响应必须作废。
  var _synthGate = createGate();
  var _statsGate = createGate();
  var _searchTimer = null;

  // ---- 4.3 状态 ---------------------------------------------------------

  // ⚠ 这里同时是"哪些 key 会被 copyFilters 复制"和"哪些 facet 维度可点"的白名单。
  // 之前只列了 q/year/category/source/page，后加的四个维度如果只改渲染不改这里，
  // 卡片会画出来但点击被 toggleFacet 静默丢弃 —— 正是"死按钮"那一类。
  // ⚠ 筛选维度与「可复制的键」分开，因为 `page` 是前者不是后者。
  //   以前只有 FILTER_KEYS 一份，`hasFilters` 靠**手写四个**来问
  //   「有没有在筛选」⇒ 后加的 task/method/ptype/venue 漏掉了。
  //   后果实测（2026-10-03）：按这四维任一个筛选后 0 命中时，空态被判成
  //   `empty-library`，界面写「**论文库里没有论文**」并给出「去导入 DPR 库」
  //   的命令 —— 库里明明有 837 篇，是筛选把它们全滤掉了。
  //   同一族毛病（白名单只列了一部分 ⇒ 后加的维度没人认）。
  var FILTER_DIMS = ['q', 'year', 'category', 'source',
    'task', 'method', 'ptype', 'venue',
    // ⚖ 2026-10-20：「**正文档**」这一维（库里有没有正文）。
    //   ⚠⚠ 白名单**漏一个 = 死按钮**：卡片画得出来、点下去被 toggleFacet
    //   静默丢弃（本文件上面的注释就写着这条同款坑）。
    'body_grade',
    // ⚖ 2026-10-20：「**入库日期**」这一维（界面四件事第 ③ 件
    //   「今天新来了什么」的入口）⇒ 点某一天就只看到那批入库的论文。
    'added'];
  var FILTER_KEYS = FILTER_DIMS.concat(['page']);

  var _lib = {
    // 筛选（同时也是 query 串的来源）
    q: '', year: '', category: '', source: '',
    // 后端把 venue/type/task/method 拆成了四个独立维度（facets.cats），
    // 这里跟着拆：点了 method 就只发 method=，不发 category=（后者是四维合并袋）
    task: '', method: '', ptype: '', venue: '',
    // ⚖ 「正文档」这一维：读了正文 / 只有摘要 / 无正文（后端给档位，前端只显示）
    body_grade: '',
    // ⚖ 「入库日期」这一维：`YYYY-MM-DD`（**本地日**，后端按本地日分组）
    added: '',
    sort: 'date', limit: 20, page: 0,
    // ★ 用户是否**主动**选过排序（2026-10-03）。没选过时，有查询就按相关性排 ——
    //   见下面 effectiveSort() 的实测依据。选过之后一律尊重用户的选择。
    sortTouched: false,
    // 列表响应
    listData: null, papers: [], count: 0, total: 0, facets: null, match: null,
    // ⚠ 2026-10-03：`zh_bridge` 也是列表响应里的键（本次把哪些中文词换成了
    //   英文去检索）。**原来这一行整个不存在** —— 渲染器和 CSS 都在，
    //   就是没人往状态里投递，所以「已按英文检索」提示条**一次都没出现过**
    //   （真库实测：搜「注意力机制」回 38 篇英文标题论文，界面零解释）。
    //   默认必须是 null（=「没桥接过」），不能默认成空串或 true。
    zh_bridge: null,
    // ⚠ 2026-10-06：`zh_unbridged` = 这次查询**一个拉丁词都没进 FTS**，
    //   整条表达式只有逐字短语（"怎 么 复 现 这 个 结 果"）。后端给。
    //   与 `zh_bridge` 分开：`zh_bridge === null` **可能**还留着英文词
    //   （"attention 怎么调" 桥接为空但能搜），拿它顶替会误报。
    //   缺字段当 false（老后端）—— 少说一句真话，好过把老后端说成新的。
    zhUnbridged: false,
    // ⚠ `degradedRemedy` 必须与 `degradedReason` 一起投递。
    //   2026-10-03 加的补救字段，若只渲染不投递 =「字段写好了没人消费」，
    //   而症状是「界面没给出任何指示」，与「压根没这个字段」完全同形。
    degraded: false, degradedReason: '', degradedRemedy: '',
    loading: false, error: '',
    // 按维度独立记录"是否展开全部取值"（原来只有一个布尔，category 一展开
    // 就把整页都铺开了）
    showAllCategories: { category: false, task: false, method: false,
                         ptype: false, venue: false },
    // 统计
    stats: null, statsError: '',
    // 欠账盘点（2026-10-20）：界面四件事的第 ④ 件
    debts: null, debtsError: '',
    // 导入（常驻入口，后端是 /onboarding/index 那套既有作业）
    importOpen: false, importFolder: '', importRunning: false,
    importStatus: '', importError: '', importWatch: null,
    // 单篇/多文件 PDF 上传（2026-10-18）。与上面的文件夹索引是两条路：
    // 这条逐文件上传、逐文件报告，撞库先问再 force。
    uploadRunning: false, uploadStatus: '', uploadError: false,
    // 跨源重复检测（2026-10-18）：只读、仅提示、不自动删除。
    dupesOpen: false, dupesLoading: false, dupesError: '', dupesData: null,
    // 拉取 arXiv 新论文（2026-10-06）。后端三个端点
    // （status / start / cancel）都在 /api/arxiv/pull 下面。
    // 业务是 db.arxiv_pull.run_pull（784 篇实证），这层只是触发口。
    // 独立于上面的「导入 PDF」：那走本地文件夹 + index_pdf，
    // 这条走 arXiv 订阅 + ingest_arxiv，**两条写入路径不同**，
    // 所以不该塞进同一个面板里假装是同一件事。
    //
    // ⚠⚠ 注释里**不要出现块注释的起止符**（哪怕是在讲 URL 路径）。
    //   `papers_or_badge.test.mjs` 的 `stripComments` 有一条
    //   「成对块注释一律删掉」的规则 —— 它不认「这是注释」，
    //   只会从**第一个**起符一直删到**下一个**止符。
    //   我在这里写了带起符的 arXiv 路径 ⇒ 那个起符和全文里**任意**
    //   一处止符配对 ⇒ 中间约 8 万字符被当注释删掉
    //   ⇒ `_lib` 字面量没闭合 ⇒ 判据报
    //   `SyntaxError: Unexpected identifier 'toggleFacet'`。
    //   那个报错离病根很远：既不像 `_lib`，也不像我改的 `pull*`。
    //   ⇒ 写讲正则/注释规则的注释时，只能用「起止符」这种**词**来指代。
    pullOpen: false, pullSub: '', pullRunning: false,
    pullStatus: '', pullError: '', pullNotice: '', pullWatch: null,
    // 详情 + 全文
    detailId: '', detail: null, detailLoading: false, detailError: '',
    fulltext: null, fulltextLoading: false, fulltextError: '',
    // 论文解读（2026-10-17）。按 paper_id 生成/读取结构化解读；
    // null = 还没读过（不是「没有解读」），必须与「读过、后端说没有」分开。
    digest: null, digestLoading: false, digestError: '',
    // ⚠ stale 是**后端算的**：论文正文变化后旧解读仍在，但标成旧正文。
    // 前端不能自己拿 detailId 判断新鲜度。
    digestStale: false, digestStaleReason: '',
    // 论文整合（2026-10-18）。selected = {paper_id: true}，跨翻页保留；
    // synth 是当前展示的整合记录（null = 还没生成过）。
    selected: {}, synth: null, synthLoading: false, synthError: '',
    synthStale: false, synthStaleReason: '',
    // 插图（2026-10-03）。懒加载：点「看插图」才去请求 ——
    // 一篇论文中位 6 张、最多 106 张，全塞进详情页会拖慢打开。
    figs: null, figsOpen: false, figsLoading: false, figsError: '',
    ftSection: 0, ftChunk: FT_CHUNK_CHARS,
    // 当前正在看的**服务端小节名**（空 = 看整篇）。
    // 与 ftSection（下标）是两套：ftSection 用于 markdown 全文的前端切分，
    // ftName 用于「小节由后端切好、前端只负责请求」这条路径。
    ftName: '',
    // 小节导航是否展开全部（默认只显示前 FACET_TOP_N 个）。
    // ⚠ 只影响导航那排按钮的渲染，**不参与** `?section=` 请求 ——
    //   展开/收起不重新拉全文。
    ftNavAll: false,
    // 摘录（2026-10-03）。锚点默认取**当前正在看的小节** ——
    // 用户读到哪一节，摘录就记在哪一节，不必手填。
    excerpts: null, excerptsLoading: false, excerptsError: '',
    // 「我的摘录」全局流（2026-10-04）。
    //
    // ⚠ 原来摘录**只在一篇论文的详情面板里**看得到，而那个面板的 URL
    //   恒带 `paper_id`（`excerptNotesUrl`）。于是「我读过 5 篇、
    //   记了 8 条」这件事在产品里**没有任何入口能看** ——
    //   后端 `GET /api/memory/notes` 不带 paper_id 的那条分支早就写好了
    //   （ts 降序的笔记流），**零消费方**。
    //   这是「端点通了、界面到不了」那族，本项目吃过四次。
    //
    // ⚠ `allNotes: null` 是「**还没加载 / 加载失败**」，与 `[]`
    //   「加载了、真的没有」是**两件事**：前者不能渲染成空态，
    //   否则用户会以为「我记的摘录全没了」。
    notesView: false, allNotes: null, allNotesLoading: false,
    allNotesError: '', allNotesTotal: null,
    // ⚠ 2026-10-03：null = **读不到**，不是 0。读不到就不能渲染成「一共 0 条」。
    excerptsTotal: null,
    excerptDraft: '', excerptSaving: false, excerptSaved: '',
    // 从引用跳进来时要落到的**小节名**（2026-10-03）。用完即清。
    // 留在状态里是为了让 openPaper 之后的详情加载完成后还能读到它。
    jumpSection: ''
  };

  function hasFilters(s) {
    var st = s || _lib;
    for (var i = 0; i < FILTER_DIMS.length; i++) {
      var k = FILTER_DIMS[i];
      if (String(st[k] == null ? '' : st[k]).trim()) return true;
    }
    return false;
  }

  function copyFilters(state) {
    var out = {};
    for (var i = 0; i < FILTER_KEYS.length; i++) out[FILTER_KEYS[i]] = state[FILTER_KEYS[i]];
    return out;
  }

  /**
   * 点 facets 里的一个值 → 返回**新的**筛选对象（纯函数，不改传入对象）。
   * 语义：同一维度是单选（后端 year/category/source 各只吃一个值），
   * 再点已选中的那个 = 取消该筛选。改筛选一律回到第 1 页。
   */
  function toggleFacet(state, dim, value) {
    var out = copyFilters(state || _lib);
    if (FILTER_KEYS.indexOf(dim) === -1) return out;      // 未知维度：原样返回，不乱改
    var v = String(value == null ? '' : value);
    out[dim] = (String(out[dim] == null ? '' : out[dim]) === v) ? '' : v;
    out.page = 0;
    return out;
  }

  /** 清空全部筛选（保留排序与每页条数 —— 用户一般只想清条件）。 */
  function clearFilters(state) {
    var out = copyFilters(state || _lib);
    // 用白名单清，别一个个手写 —— 漏一个就等于"清除筛选"清不干净
    for (var i = 0; i < FILTER_KEYS.length; i++) {
      if (FILTER_KEYS[i] === 'page') continue;
      out[FILTER_KEYS[i]] = '';
    }
    out.page = 0;
    return out;
  }

  // ---- 4.4 URL 拼装（纯函数）-------------------------------------------

  function qsAdd(parts, key, val) {
    if (val == null || val === '') return;
    parts.push(encodeURIComponent(key) + '=' + encodeURIComponent(String(val)));
  }

  /** 把**全部**筛选维度写进 query 串。列表与导出共用（见 bibQuery 里的理由）。 */
  function addFilterParams(parts, s) {
    for (var i = 0; i < FILTER_DIMS.length; i++) {
      qsAdd(parts, FILTER_DIMS[i], s[FILTER_DIMS[i]]);
    }
    return parts;
  }

  /**
   * 实际发出去的排序。
   *
   * ⚠ 2026-10-03 修：原来**永远**发 `sort=date`，于是用户在这个搜索框
   *   打了查询、结果却按时间排。实测真库 437 篇里搜 `steering vector`：
   *     sort=date       前 4：iARCS(3D 场景生成) / Online Security /
   *                        Neural ODE —— **没有一条**讲 steering vector
   *     sort=relevance  前 4：Harnessing the Latent Space: From Steering
   *                        Vectors… / Inverted Detection and Control in
   *                        Steering Vectors / On the Limits of Steering Vectors
   *   搜 `检索增强生成` 同样：date 给的是 multi-agent 论文，
   *   relevance 给的是 "RING: Retrieval-Internalized Generation" /
   *   "GRASP: …Agentic RAG"。
   *
   *   搜索框"能用"（返回 437 条），但排序让它看起来像坏了 ——
   *   而用户不会去怀疑排序，只会以为这个库搜不准。
   *
   * 本文件第 38 行早就写着「有 q 默认按 bm25 相关性」，
   * 契约是对的、代码是错的，**文档与实现分家**。
   *
   * 选过之后一律尊重用户的选择（`sortTouched`）。
   * 没有查询时按时间是合理的 —— 论文库没查询时本来就是在浏览。
   *
   * ⚠⚠ 2026-10-19 补一道门：**「相关性」必须有查询词**。
   *   原来 `sortTouched` 一旦为真就原样返回 `s.sort`，
   *   于是「用户选过相关性 → 又清空了搜索框」这条路会发出
   *   `sort=relevance` 而**没有 q** ⇒ 后端给的是**时间序**
   *   ⇒ 而下拉框仍显示「相关性」⇒ **界面在说假话**。
   *   ⚖ 没有查询词就没有相关性可排 ⇒ 这里落回「时间」，
   *   而下拉框读的就是本函数（`shown = effectiveSort(_lib)`）
   *   ⇒ **指示器与实际行为仍然一致**。
   *   ⚖ 用户的选择**没丢**：`_lib.sort` 仍是 'relevance'，
   *   下次有查询词时又自动回到相关性。
   */
  function effectiveSort(state) {
    var s = state || _lib;
    var hasQ = !!(s.q && String(s.q).trim());
    var want = s.sortTouched ? (s.sort || 'date') : (hasQ ? 'relevance' : (s.sort || 'date'));
    // ⚠ 「相关性」是**相对于查询**的 ⇒ 没有查询词就**默认**不给它。
    // ⚠⚠ 2026-10-22 修：**不许覆盖用户的显式选择**。
    //   原来这句无条件生效 ⇒ 用户主动选了「相关性」、只是这一轮还没输查询词
    //   ⇒ 界面就悄悄改成「时间」⇒ ⇒ 用户的选择被**改写**了，
    //   而下拉框还显示着他选的那一项 ⇒ 界面在**说一件不成立的话**。
    //   ⚖ 判据写明的规格：「用户选过『相关性』后，无查询时也照他选的走
    //     （后端会退回时间序）」⇒ ⇒ **显式选择优先**，自动推导的那一档才受此限。
    //   ⚖ 没有查询词时后端本来就会退回时间序 ⇒ 尊重选择没有副作用。
    if (want === 'relevance' && !hasQ && !s.sortTouched) return 'date';
    return want;
  }


  /** 列表 query 串。空值一律不带（不带 year= 比带 year= 更能命中 facets）。 */
  function listQuery(state) {
    var s = state || _lib;
    var limit = Number(s.limit) || 20;
    var parts = [];
    addFilterParams(parts, s);
    // ⚠⚠ **请求层**（2026-10-22）：没有查询词时**不许**发 `sort=relevance`。
    //   ⇒ 「相关性」是**相对于查询**的 ⇒ 没有查询词时后端会**退回时间序**
    //   ⇒ ⇒ 发过去等于「假装按相关性排」，而实际拿到的是时间序
    //   ⇒ ⇒ 那是**说了一句不成立的话** ⇒ 必须发 `date`。
    // ⚖ **显示层**（`effectiveSort`）仍然尊重用户显式选过的那一档
    //   ⇒ 「显示的」与「发的」是两个值 ⇒ 这是**故意的**，不是分家：
    //   · 显示层：用户选过「相关性」⇒ 下拉框照他选的显示（界面不改写用户的选择）
    //   · 请求层：无查询词 ⇒ 不发 `relevance`（后端回时间序 ⇒ 别假装按相关性）
    // ⚖⚠ 这里**只能用** `effectiveSort`（不许另起一个函数名）⇒
    //   判据 `tests/frontend/library_search_sort.test.mjs` 把
    //   `effectiveSort` **注入**进切出来的 `listQuery` 去执行 ⇒
    //   换成一个新函数名 ⇒ 那个判据会**直接报未定义**。
    var eff = effectiveSort(s);
    if (eff === 'relevance' && !(s.q && String(s.q).trim())) eff = 'date';
    qsAdd(parts, 'sort', eff);
    qsAdd(parts, 'limit', limit);
    qsAdd(parts, 'offset', (Number(s.page) || 0) * limit);
    return parts.join('&');
  }

  function listUrl(state) {
    var q = listQuery(state);
    return '/api/papers' + (q ? '?' + q : '');
  }

  /**
   * 导出用的 query 串：**只带筛选维度**，不带 sort/limit/offset。
   *
   * 筛选维度必须和 `listQuery` 完全一致 —— 否则用户筛了 Nature 导出
   * 出来却是整库，那是最难发现的一种错。分页与排序对导出无意义
   * （导出的是整个筛选结果，不是当前这一页），上限由端点的 `cap` 管。
   */
  function bibQuery(state) {
    var s = state || _lib;
    var parts = [];
    // ⚠ 与 listQuery **共用同一个出口**。这两条曾经各手写一遍 8 个维度：
    //   列表那条漏了 4 个（hasFilters 照抄漏的那份 ⇒ 上面那个空态谎报），
    //   导出这条当时是对的，但同一份清单写两遍必然有一处先漂。
    addFilterParams(parts, s);
    return parts.join('&');
  }

  /**
   * 把当前筛选结果导出成 BibTeX。
   *
   * ⚠ 措辞纪律（与 `chat.js` 的导出会话同一条）：
   *   - 后端回了 `truncated` 就**必须**说清「只导出了 N/M 篇」。
   *     悄悄给一份不完整的 .bib，用户拿去写论文才发现少了几篇。
   *   - 桌面端走 bridge 拿得到绝对路径 ⇒ 可以说「已保存」；
   *     浏览器 `<a download>` 没有回执 ⇒ 只能说「已交给浏览器」。
   */
  /**
   * BibTeX 导出的**条数说明**。
   *
   * ## 为什么抽成纯函数（而不是留在这 40 行 async 里）
   *
   * `exportBibtex` 依赖 `fetch` / `toast` / `window.pywebview`，没法单测。
   * 而这段措辞恰恰是**义务最重**的地方 —— 它是用户拿到 `.bib` 之后
   * 唯一能看到的「我们对你做了什么」的说明。
   * 抽成纯函数后守卫能直接跑它（`papers_zh_bridge.test.mjs`）。
   * 同文件里 `renderCountHtml` / `renderPagerHtml` / `renderStatsLineHtml`
   * 本来就是这个形状，这里保持一致。
   *
   * ## 措辞纪律（与列表计数行 `renderCountHtml` 同一条，不许各写各的）
   *
   *   - `truncated` → 说不全（用户拿一份不完整的 .bib 去写论文才发现少了几篇）
   *   - `zh_bridge` → 说「已按英文检索」（后端把中文词换成英文了）
   *   - `match==='relaxed'` → 说「已放宽」
   *   - `match==='or'` → 说「每个词分别命中」（2026-10-04 加，与上一条不同源）
   *   - `incomplete>0` → 说「N 条缺作者或年份」（2026-10-04 加）
   *
   * 后两条**以前一条都没有**：实测 `export_papers_bibtex(q='注意力机制')`
   * 返回 `{'match': 'exact', 'zh_bridge': '注意力机制', 'count': 5, 'total': 38}`，
   * 而前端只读 `status` / `content` / `count` / `total` / `truncated`。
   * ⇒ 用户导出的 5 篇是被**桥接过**的 5 篇，`.bib` 里零痕迹。
   *
   * ⚠ `incomplete` 与 .bib 顶部的说明块**同源**（同一个 gaps 列表），
   *   两个时刻都要说：这里是**下载之前**，说明块是**打开文件之后**。
   *   只写一处就有一处静默 —— 实测真库 837 篇里有 3 条被导成
   *   无作者无年份的 `@misc`，LaTeX 里渲染成 `[?]`、Zotero 里显示 Anonymous，
   *   而 837 条的 .bib 是一堵墙，用户看不出是哪 3 条。
   */
  function exportHeadText(payload) {
    var p = payload || {};
    var head = Number(p.count || 0) + ' 篇';
    if (p.truncated) head += '（共 ' + (Number(p.total) || 0) + ' 篇，超出上限只导了这些）';
    if (p.zh_bridge) head += '（已按英文检索：' + p.zh_bridge + '）';
    if (p.match === 'relaxed') head += '（已放宽为相关结果）';
    // ⚠ 2026-10-04：导出的 .bib 是要直接写进论文的，比界面上那行更要紧 ——
    //   一份 796 篇的 .bib 看上去和一份 33 篇的毫无区别。
    if (p.match === 'or') {
      head += '（每个词分别命中，没有一篇写全你的全部关键词）';
    }
    if (Number(p.incomplete) > 0) {
      head += '（其中 ' + Number(p.incomplete) +
        ' 条缺作者或年份，粘进稿子会显示成 [?] 或 Anonymous）';
    }
    return head;
  }

  async function exportBibtex() {
    var q = bibQuery(_lib);
    var url = '/api/papers/export.bib' + (q ? '?' + q : '');
    var payload;
    try {
      var resp = await fetch(url);
      payload = await resp.json().catch(function () { return {}; });
    } catch (e) {
      toast('导出请求没发出去：' + e.message, 'warn');
      return;
    }
    if (!payload || payload.status !== 'ok' || typeof payload.content !== 'string') {
      toast('导出失败：' + ((payload && payload.error) || '接口没给出原因'), 'warn');
      return;
    }
    // 条数必须说出来：用户点之前以为导出的是筛选结果，拿到手要知道是几篇。
    // 措辞由 exportHeadText 统一出（截断 / 桥接 / 放宽三件事都要说）。
    var head = exportHeadText(payload);
    if (!payload.count) {
      toast('当前筛选下 0 篇，没有可导出的。', 'warn');
      return;
    }
    var name = 'papers-' + (payload.count) + '.bib';
    var bridge = window.pywebview && window.pywebview.api;
    if (bridge && typeof bridge.save_text_file === 'function') {
      var r = null;
      try {
        r = await bridge.save_text_file(name, payload.content);
      } catch (e) {
        toast('桌面落盘失败：' + e.message, 'warn');
        return;
      }
      if (r && r.ok && r.path) {
        toast('已保存 ' + head + '：' + r.path, 'success');
      } else {
        toast('没能保存：' + ((r && r.reason) || '桥接没给出原因'), 'warn');
      }
      return;
    }
    try {
      var blob = new Blob([payload.content], { type: 'application/x-bibtex;charset=utf-8' });
      var a = document.createElement('a');
      a.href = URL.createObjectURL(blob);
      a.download = name;
      document.body.appendChild(a);
      a.click();
      setTimeout(function () { URL.revokeObjectURL(a.href); a.remove(); }, 1000);
      toast('已交给浏览器处理（' + head + '，存到哪由浏览器决定）', 'success');
    } catch (e) {
      toast('浏览器里触发下载失败：' + e.message, 'warn');
    }
  }

  /**
   * 论文详情 URL。**必须 encodeURIComponent(id)**：bioRxiv 的 id 是 DOI，
   * 形如 `10.1101/2025.11.14.688412v3`，带斜杠；后端用 `{paper_id:path}`
   * 贪婪匹配，斜杠不转义就会把路径拆成多段 → 404。
   */
  function paperUrl(id) {
    return '/api/papers/' + encodeURIComponent(String(id == null ? '' : id));
  }

  // ⚠ 2026-10-02 才真的把 `?section=` 拼进来。
  //   这个函数存在了整整一个 commit 周期却**从不带任何 query** ——
  //   后端 `GET /api/papers/{id}/fulltext?section=X` 的过滤早就实现了，
  //   前端却永远请求整篇，于是「按小节查看」在后端可做、界面上做不到。
  //   配套：后端同 commit 补了 `sections` 字段作为选项数据源
  //   （此前**没有任何端点**返回小节名列表）。
  function fulltextUrl(id, section) {
    var u = paperUrl(id) + '/fulltext';
    var s = (section == null ? '' : String(section)).trim();
    return s ? u + '?section=' + encodeURIComponent(s) : u;
  }

  /** 插图清单。id 要 encodeURIComponent —— 真实 id 里有 bioRxiv 的 DOI（含斜杠）。 */
  function figureListUrl(id) {
    return paperUrl(id) + '/figures';
  }

  // ---- 4.5 文本工具（纯函数）-------------------------------------------

  function clampText(s, n) {
    var v = String(s == null ? '' : s).replace(/\s+/g, ' ').trim();
    var cap = Number(n) || TLDR_CLAMP;
    if (v.length <= cap) return v;
    return v.slice(0, cap) + '…';
  }

  /**
   * 作者数组 → 字符串。**绝不能直接插数组**（`String(['a','b'])` 得到 "a,b"，
   * 中文语境下还容易被读成一个奇怪的名字）。这里用 '、' 连接，超出上限补
   * "等 N 人"。非数组（后端偶尔给字符串）按原样返回，不制造假作者。
   */
  function formatAuthors(list, max) {
    if (list == null) return '';
    if (typeof list === 'string') return list.trim();
    if (!Array.isArray(list)) return '';
    var arr = [];
    for (var i = 0; i < list.length; i++) {
      var name = String(list[i] == null ? '' : list[i]).trim();
      if (name) arr.push(name);
    }
    if (!arr.length) return '';
    var cap = Number(max) || AUTHOR_MAX;
    var head = arr.slice(0, cap).join('、');
    return arr.length > cap ? head + ' 等 ' + arr.length + ' 人' : head;
  }

  /** 列表项的中文 tldr：详情端点有 tldr 字段，列表端点只有 abstract。 */
  function paperTldr(p) {
    if (!p) return '';
    return String(p.tldr || p.abstract || '');
  }

  function sourceLabel(src) {
    var k = String(src == null ? '' : src);
    return SOURCE_LABEL[k] || (k || '未知来源');
  }

  function numOrNull(v) {
    if (v == null || v === '') return null;
    var n = Number(v);
    return isFinite(n) ? n : null;
  }

  /**
   * `score` 这个字段的标签。
   *
   * ⚠⚠ 2026-10-06 真库实测：786 篇里 `score` **全部非空**，但**量纲要分两种**：
   *     0-1 分制 356 篇（DPR 知识卡的评测分）
   *     1-10 分制 430 篇
   *   原来这里统一渲染成「评分 0.95」与「评分 9」——
   *   同一列里两个**分制不同**的数并排，用户无从比较，
   *   而「9 比 0.95 高」这个直觉是错的。
   *
   * 后端同批加了 `score_scale`（`ratio` / `ten` / `unknown`），
   * 这里只负责**把量纲说出来**：
   *   ratio → 「相关度 0.95」
   *   ten   → 「评分 9 / 10」
   *   unknown / 缺失 → 原样「评分 N」+ 不加任何分母
   *     ⚠ 判不出量纲时**不许**默认按 0-1 渲染 —— 那就是在编一个量纲。
   */
  function scoreLabel(score, scale, basis, rank) {
    // ⚠ 不许让 numOrNull 的强制转换**编出一个分数**：
    //   Number([]) === 0 且 Number(false) === 0 ⇒ 空数组 / false 会被
    //   渲染成「相关度 0」。那是把「不知道」渲染成「0 分」——
    //   在断言一个库里根本不存在的值。
    //   （numOrNull 是共享函数，别为了这里去动它 —— 在本函数里就地挡掉。）
    if (typeof score === 'boolean' || Array.isArray(score)) return '';
    // ⚠⚠⚠ 摘要腿（`score_basis='meta_rank'`）的分数**不是同一把尺子**。
    //
    //   它是 `1/(60+i)`，落在 0.0167→0.0139；而 RRF 融合分也恰好在这个区间
    //   ⇒ 两套量纲看起来像一套。实测（2026-10-06）：`pmlr:larsen26a`
    //   分数 0.0167 全场最高，却排在 0.0137 的下面第 12 位。
    //   而 meta 腿是**追加**在融合结果之后的（不按分数重排）。
    //
    //   ⇒ 渲染成裸数字会让徽章**说谎**（看起来像头部结果，实际沉在末尾）。
    //   ⇒ 这里改说名次：「第几位」是这条腿内**真实成立**的说法。
    if (basis === 'meta_rank') {
      var r = numOrNull(rank);
      // ⚠⚠⚠ 名次**从 1 起**：0 不是合法名次（判据抓到过这个 ——
      //   第一版只判 `!== null`，于是 `rank=0` 渲染成「第 0 位」，
      //   那是在编一个不存在的名次）。
      // ⚠ 名次读不到 ⇒ 宁可**不显示分数**，也不显示一个跨量纲的裸数字
      if (r === null || r < 1) return '';
      return '标题/摘要第 ' + String(Math.round(r)) + ' 位';
    }
    var n = numOrNull(score);
    if (n === null) return '';
    if (scale === 'ratio') return '相关度 ' + String(n);
    if (scale === 'ten') return '评分 ' + String(n) + ' / 10';
    // 没有 scale（老后端）：照旧，但**不编分母**
    return '评分 ' + String(n);
  }

  // ---- 统计行里的计数：缺失渲染成「—」，不是 0 ----------------------------
  //
  // ⚠ 2026-10-03 修。原来统计行写的是 `stats.chunks || 0` /
  //   `stats.with_fulltext || 0` —— 后端没给这个字段时会渲染出「0 块」「0 篇有全文」，
  //   那是**在断言库里没有**。而**同一个函数**里：
  //     embedded 缺失   → '检索 —'        （还专门写了注释说「不知道就别猜」）
  //     sources 缺失    → '—'
  //     year_range 缺失 → '—'
  //   只有这两个字段回落成 0，把「读不到」渲染成「没有」。
  //
  // 为什么这个区别要紧：`renderStatsLineHtml` 上游就防着形状不完整的响应
  // （见函数开头的 `degraded` / `typeof stats.papers !== 'number'` 两条），
  // 也就是说「字段缺失」是这条路上**设计上会发生**的状态，不是假想。
  // 同族：`/api/papers/stats` 的 `index_legs` 缺失时给 `unknown` 而不是 `missing`。
  function statCount(v) {
    return (typeof v === 'number' && isFinite(v)) ? esc(String(v)) : '—';
  }

  // ---- 4.6 空态判定（纯函数，三态见 emptyStateCopy）--------------------

  /**
   * 决定"该显示什么"。**三态不能合并成一句"暂无数据"**：
   *   no-db         库文件不存在      → 教用户怎么导入
   *   empty-library 库文件在但 0 篇    → 同上（附带库路径/大小）
   *   degraded      库文件在但打不开  → **如实显示 degraded_reason**，这是故障不是空
   *   no-results    有查询条件且 0 命中 → 正常的"没搜到"
   *   ok / unknown  有数据 / 响应不认得
   *
   * ⚠ `degraded:true` + `db_exists:false` 是**"还没导入"**而不是"库坏了"：
   *   后端对不存在的库也会返回 degraded:true（它统一走降级信封），
   *   所以必须用 db_exists 把这两种情况分开，否则新装用户会看到一句吓人的故障文案。
   *
   * ⚠ 2026-10-06 新增第五种：`zh-unbridged`。
   *   判据是 `data.zh_unbridged === true` **且** `total === 0`。
   *   两者缺一不可：
   *     - 少了 `total === 0` ⇒ 「超参数是怎么搜的」也会落进来，而它**有 5 篇**，
   *       实测（真实库）那 5 篇是随机 RL 论文 —— 说它「没被检索」是另一种谎报。
   *     - 少了 `data.zh_unbridged` ⇒ 英文查询、桥接成功的查询全被拖进来。
   *   **从 `data` 读而不是 `s`**：这是后端的陈述，响应是权威；
   *   `_lib.zhUnbridged` 只是它投递进状态的一份拷贝，两处可能不同步。
   */
  function emptyStateKind(data, state) {
    var s = state || _lib;
    if (!data || typeof data !== 'object') return 'unknown';
    // 响应里连 db_exists / total / papers 都没有 = 这不是列表接口的响应
    // （代理返回了别的页面 / 路由接错 / 字段改名）。这时候判成"库里没论文"
    // 就是在编，必须留一个"看不懂"的出口。
    if (!('db_exists' in data) && !('total' in data) && !Array.isArray(data.papers)) return 'unknown';
    if (data.degraded) return data.db_exists ? 'degraded' : 'no-db';
    if (data.db_exists === false) return 'no-db';
    if (Number(data.total) > 0) return 'ok';
    if (data.zh_unbridged === true && hasFilters(s)) return 'zh-unbridged';
    return hasFilters(s) ? 'no-results' : 'empty-library';
  }

  /** 把当前生效的筛选条件列成 `关键词 <code>x</code> + 年份 <code>2024</code>`。
   *
   * ⚠ 抽出来是因为 `no-results` 与 `zh-unbridged` 都要用，而**各写一份必然漂**：
   *   后加的 task/method/ptype/venue 四个维度曾经只加进其中一份（见上面
   *   FILTER_DIMS 的注释），漂过去的那一份让用户看着「当前条件：（空）」。
   */
  function filterBits(state) {
    var LABEL = { q: '关键词', year: '年份', category: '分类', source: '来源',
                  task: '任务', method: '方法', ptype: '类型', venue: '会议/期刊' };
    var bits = [];
    for (var i = 0; i < FILTER_DIMS.length; i++) {
      var k = FILTER_DIMS[i];
      var v = String(state[k] == null ? '' : state[k]).trim();
      if (v) bits.push((LABEL[k] || k) + ' <code>' + esc(v) + '</code>');
    }
    return bits;
  }

  /** 把 kind 翻成一段**可执行**的文案（含真实命令），而不是一句空话。 */
  function emptyStateCopy(kind, opts) {
    var o = opts || {};
    var state = o.state || _lib;
    if (kind === 'no-db' || kind === 'empty-library') {
      // 命令必须带 --db 指向**后端实际在读的那个文件**。
      //
      // 为什么不能只写 `python3 scripts/papers/ingest_dpr.py`：那个命令在项目根跑，
      // 默认写 memory_store/papers.db；而打包成 .app 后 data_root() 变成
      // ~/Library/Application Support/ResearchAssistant/ —— **不是同一个文件**。
      // 不带 --db 的话，打包版用户导入完会看到"已入库 834 篇"，app 却依然
      // 显示空库，然后开始怀疑是不是自己操作错了。
      var target = String((o.data && o.data.db_path) || '').trim();
      var cmd = target
        ? 'python3 scripts/papers/ingest_dpr.py --db "' + target + '"'
        : INGEST_CMD;
      var dry = target
        ? 'python3 scripts/papers/ingest_dpr.py --dry-run --db "' + target + '"'
        : INGEST_DRY_CMD;
      return {
        cls: 'papers-empty-warn',
        icon: kind === 'no-db' ? '📥' : '📭',
        title: kind === 'no-db' ? '论文库还没建' : '论文库里没有论文',
        body: (target
            ? '本应用当前读的库是 <code>' + esc(target) + '</code>。<br>在项目根目录执行：'
            : '在项目根目录执行下面这条命令导入 DPR 论文库（本地全文 + 中文结构化摘要）：') +
          '<span class="papers-note">' + esc(INGEST_SCALE) + '。</span>',
        cmd: cmd,
        cmd2: '先看会导入什么（只统计不写库）：' + dry
      };
    }
    if (kind === 'degraded') {
      // ⚠⚠ 2026-10-03 删掉了一句**笼统的猜测**。
      //
      // 原文（逐字）：
      //   「库文件在磁盘上，但 sqlite 打不开或 schema 对不上。修好文件
      //    （或换个 PAPERS_DB 指向正常库）后点上面的「重试」。」
      //
      // 而后端 `_Degraded` 抛出的原因**至少有 6 种、彼此互斥**
      // （`app/backend/library.py` 的 DEGRADED_KINDS）：
      //     no_db / unreadable / bad_schema / **no_fts** / no_papers / query_failed
      //
      // 典型后果（`no_fts`，真库可复现）：后端如实说
      //   「库里有论文但没有全文索引表（chunks_fts），无法检索」
      // 紧接着这里却说
      //   「sqlite 打不开或 schema 对不上」
      // ⇒ **把「缺一张索引表」说成「库文件坏了」**。用户会去修一个
      //   根本没坏的数据库文件，而点「重试」不会有任何变化。
      //   而同一面板的统计行（`LEG_BODY`）已经给出了正确答案：
      //   「本项目没有重建这条索引的命令 ⇒ 重新导入论文」。
      //   ⇒ 三条指示同屏，一条正确、一条引向错误的修复方向。
      //
      // 修法不是在前端再猜一次，而是**用后端给的原因**：
      // 后端知道是哪一种，就把补救一起给（`degraded_remedy`）。
      // 拿不到就**什么都不说** —— 宁可少说一句，也不能再编一个原因。
      const remedy = String(o.degradedRemedy || '').trim();
      return {
        cls: 'papers-empty-err',
        icon: '⚠️',
        title: '本次论文查询未完成（这是故障，不是空库）',
        // 原因逐字显示：这是后端 library.py 的降级信封给的真实原因，
        // 换成"暂无数据"就是把故障伪装成空库。
        body: '后端如实报告的降级原因：<b class="papers-degraded-reason">' +
          esc(String(o.degradedReason || '（后端没给原因，只有 degraded:true）')) + '</b>' +
          // ⚠ 只在**后端确实给了**补救时才显示。
          //   以前这里是硬编码的一句，与真实原因无关。
          (remedy ? '<br>' + esc(remedy) : ''),
        cmd: ''
      };
    }
    if (kind === 'zh-unbridged') {
      // ⚠ 2026-10-06 新增。实测 31 句真实中文科研问句里 20 句落在这里
      //   （口径：打产品真路径 `/api/papers`，见 .cache/probe/measure_zh_unbridged.py）。
      //
      // **为什么不能沿用 no-results 的「换个说法再试」**：
      //   中文在这个库里只有一条检索路 —— 术语表换成英文。
      //   这句里一个能换的词都没有，于是它被逐字拆成
      //   `"怎 么 复 现 这 个 结 果"` 去要求这 8 个字**连续**出现；
      //   库里是英文论文，整句原样出现的概率约等于 0。
      //   ⇒ 怎么「换个说法」都还是同一个逐字短语，**那条建议对纯中文无效**。
      //   而 no-results 里的「中文按字分段」**本身是对的**（实测 `"超 参 数"`
      //   命中 5 块、不插空格的 `"超参数"` 命中 0 块），漏掉的正是上面那个后果。
      var zbits = filterBits(state);
      return {
        cls: 'papers-empty-warn',
        icon: '🈳',
        title: '没搜到 —— 但很可能不是库里没有',
        body: '库里是英文论文。中文提问靠一张**中英术语表**换成英文去检索，' +
          '而这一句里**一个能换的词都没有**，于是它被逐字拆开、' +
          '要求整串字在论文里连续出现。<br>' +
          '当前条件：' + (zbits.length ? zbits.join(' + ') : '（无）') + '。<br>' +
          '所以：<b>换个说法只有在能换出术语时才有用</b>（例如带「过拟合」' +
          '「数据泄漏」这类术语），否则怎么改都是同一个逐字短语。' +
          '最稳的是直接用论文标题里的英文关键词。',
        cmd: ''
      };
    }
    if (kind === 'no-results') {
      // ⚠ 必须**逐个维度**列全。只列 4 个的话，用户按 task/method/ptype/venue
      //   筛完看到的是「当前条件：（空）」+「换个说法」—— 条件都没显示出来，
      //   等于让用户猜自己刚才筛了什么。清单见上面的 `filterBits`。
      var bits = filterBits(state);
      return {
        cls: 'papers-empty-plain',
        icon: '🔍',
        title: '没搜到',
        body: '当前条件：' + (bits.length ? bits.join(' + ') : '（无）') +
          '。检索走的是 BM25 全文索引（中文按字分段，' +
          '且要求分出来的字连续出现），换个说法或去掉一两个条件再试。',
        cmd: ''
      };
    }
    return { cls: 'papers-empty-plain', icon: '❓', title: '后端响应看不懂', body: '没有 papers 字段。', cmd: '' };
  }

  function renderEmptyStateHtml(kind, opts) {
    var c = emptyStateCopy(kind, opts);
    return '<div class="papers-empty ' + c.cls + '">' +
      '<div class="papers-empty-icon">' + esc(c.icon) + '</div>' +
      '<div class="papers-empty-title">' + esc(c.title) + '</div>' +
      '<div class="papers-empty-body">' + c.body + '</div>' +
      (c.cmd ? '<div class="papers-empty-cmd"><code>' + esc(c.cmd) + '</code></div>' : '') +
      (c.cmd2 ? '<div class="papers-note">' + esc(c.cmd2) + '</div>' : '') +
      '<button class="papers-btn" data-act="retry" type="button">重试</button>' +
      '</div>';
  }

  // ---- 4.7 渲染（纯字符串函数，node 测试直接打这些）--------------------

  function renderStatsLineHtml(stats, err) {
    if (err) {
      return '<span class="papers-stats papers-stats-err">⚠ 统计接口失败：' + esc(err) + '</span>';
    }
    // ⚠ `degraded` 必须**先于**形状检查判。
    //   原来的顺序是「先看有没有 papers 字段、没有就显示『库统计：—』」，
    //   于是**一个形状不完整的降级响应会被渲染成「没有数据」** ——
    //   把故障说成阴性结论，正是本项目明令消灭的那一类。
    //   真降级响应确实带 papers=0（`_degraded_envelope` 保证），但那是
    //   今天恰好成立；顺序摆对就不依赖这个前提。
    if (stats && stats.degraded) {
      return '<span class="papers-stats papers-stats-err">⚠ 论文库降级：' +
        esc(String(stats.degraded_reason || '(后端没给原因)')) + '</span>';
    }
    // ⚠ 「还没拿到」与「拿到了但形状不对」必须分开说。
    //   走到这里 err 已经是空的了，于是 `stats === null` 只剩一种成因：
    //   **请求还在路上**（loadStats 的 promise 没 resolve）。
    //   真机上就见过那个 fetch 服务器回了 200 也不 settle
    //   （与 571fbcd 那次组件挂载停住同一形态），
    //   那时这一行长期显示「库统计：—」—— 而「—」读起来就是「库里没数据」。
    //   **把「还没测」说成「没有」，是把故障渲染成阴性结论。**
    //   所以在途就说人话；失败由上游 statsError 那条分支说「⚠ 统计接口失败」。
    if (stats === null) {
      return '<span class="papers-stats">库统计：读取中…</span>';
    }
    // 后端没给 papers 字段（例如响应不是预期形状）→ 不编一个 0 出来
    if (typeof stats.papers !== 'number') return '<span class="papers-stats">库统计：—</span>';
    var src = stats.sources && typeof stats.sources === 'object' ? stats.sources : {};
    var srcTxt = Object.keys(src).map(function (k) {
      return esc(sourceLabel(k)) + ' ' + esc(String(src[k]));
    }).join(' / ') || '—';
    var yr = Array.isArray(stats.year_range) ? stats.year_range : [];
    var yrTxt = (yr[0] != null || yr[1] != null) ? (esc(String(yr[0] == null ? '?' : yr[0])) + '–' +
      esc(String(yr[1] == null ? '?' : yr[1]))) : '—';

    // 检索模式：后端 `embedded` 是「库里有多少块带了向量」的实数，
    // 之前算了没人读（审计里的 A5），于是界面上从不告知检索到底是什么。
    // 实测这个库 embedded=0 / chunks=51958 ⇒ 纯 BM25 关键词。
    //
    // 为什么要说：同义改写、概念级检索在纯关键词下都不行，
    // 用户搜不到会以为库里没有那篇论文。中文召回曾经差 138 倍那件事，
    // 用户完全看不到。**这是事实披露，不是建议。**
    //
    // 三种状态要分开，不能一律显示「关键词检索」：
    //   embedded 缺失      → 不知道（后端没给这个字段），显示 — 而不是猜
    //   embedded === 0     → 确实没有向量，显示「关键词检索」
    //   embedded > 0       → 有向量，显示「混合检索（向量 N）」，**不能省略** ——
    //                        省略就等于把「已经有向量了」这条好消息也藏起来了
    var modeTxt;
    if (typeof stats.embedded !== 'number') {
      modeTxt = '检索 —';
    } else if (stats.embedded === 0) {
      // ⚠ 2026-10-06 补：**光说「关键词检索」是没用的**。
      //   实测真库：papers=786 / chunks=46881 / **embedded=0**，
      //   而界面只给一个 `title` 悬浮提示，没有任何可执行的下一步。
      //   ⇒ 用户知道「现在搜不到概念」，却不知道**怎么才能搜到**。
      //
      //   与同屏的 `index_legs` 是同一个形状的洞，但**只有那条腿有补救命令**
      //   （`python3 -m scripts.papers.rebuild_meta_fts`）。同一块面板里
      //   一条腿给路径、另一条不给 ⇒ 用户会以为整个面板都坏了。
      //
      //   补救脚本**确实存在**（`scripts/papers/backfill_embeddings.py`，
      //   默认 dry-run、装置自检不通过就拒写），实测会如实报：
      //       ✗ 装置不通过，**没有写入任何字节**
      //       块 46881 · 已有 bge-m3 向量 0 条 · 待补 46881 条
      //       装置自证：试打一条失败：HTTPError: HTTP Error 500
      //   ⇒ 前提是**本地 ollama 起着且能加载 bge-m3**。
      //   照 `index_legs` 的做法给一条可照抄的命令，不给空头支票。
      modeTxt = '<span class="papers-stats-mode warn" title="库里没有任何向量索引，' +
        '检索走 BM25 全文关键词：同义改写、概念级检索都不行">🔍 关键词检索</span>'
        + '<span class="papers-stats-hint">同义改写搜不到 · 补向量：'
        + '<code>python3 -m scripts.papers.backfill_embeddings</code>'
        + '（需本地 ollama 跑着 bge-m3；默认 dry-run，加 --apply 才写库）</span>';
    } else {
      // 库存与本次检索不同；默认BM25，用户显式选择语义排序才请求向量打分。
      modeTxt = '<span class="papers-stats-mode" title="' + esc(
        '默认关键词模式使用 BM25；选择语义相关性后才请求向量打分，' +
        '成功与否见查询结果。库存计数不代表实际检索成功。') +
        '">🔍 关键词检索（BM25）为默认模式 · 库内向量 ' + esc(String(stats.embedded)) +
        ' 条（默认模式下本面板不走向量腿）；语义相关性需选择排序验证。</span>';
    }

    // ⚖⚠ 2026-10-21 第十九轮：**「N 篇有全文」与卡片徽章撞口径**。
    //   · `with_fulltext` 数的是**本机磁盘上的 .txt 抽取件**（文件在 + 不是残骸）；
    //   · 徽章「读了正文 / 只有摘要」数的是**库里有多少块**（`body_grade_of`，≥4 块）。
    //   ⚖ 实测（副本 · 18,962 篇）：徽章说「读了正文」**15,963** 篇，
    //     这一行却说「**0** 篇有全文」⇒ 同一块屏幕上自相矛盾
    //     （两句话各自都真，读者只会记住打架的那一对）。
    //   ⇒ 改法：① 正文这件事改用**与徽章同源**的档位数（后端 `body_grades`）；
    //          ② `with_fulltext` 保留，但**改名成「全文文件」**并写清它是什么。
    //   ⚖⚠ 顺带一条实测事实：**没有 .txt 也能读全文** ——
    //     `/api/papers/{id}/fulltext` 会从 chunks 重建
    //     （副本实测：`source=chunks` · 1,922 字符真正文）
    //     ⇒ 「全文文件 0 篇」**不等于**「读不到全文」，话不能那么说。
    var bg = (stats.body_grades && typeof stats.body_grades === 'object')
      ? stats.body_grades : null;
    var bodyTxt = bg
      ? (statCount(bg.body) + ' 篇读了正文 · ' + statCount(bg.abstract_only) +
         ' 篇只有摘要' +
         (Number(bg.none) > 0 ? ' · ' + statCount(bg.none) + ' 篇无正文' : ''))
      : '正文档档位 —';
    return '<span class="papers-stats">库：' + esc(String(stats.papers)) + ' 篇 · ' +
      statCount(stats.chunks) + ' 块 · ' + bodyTxt + ' · ' +
      '<span class="papers-stats-hint" title="' + esc(
        '本机磁盘上的 .txt 全文文件（数的是**文件**）；' +
        '没有它也能从库里重建正文块读全文 ⇒ 这个数不是「读不到全文」的篇数') +
        '">' + statCount(stats.with_fulltext) + ' 篇有全文文件</span> · ' +
      modeTxt + ' · ' +
      fmtBytes(stats.db_size_bytes) + ' · 年份 ' + yrTxt + ' · 来源 ' + srcTxt + '</span>' +
      indexLegsHtml(stats.index_legs, stats.unsearchable);
  }

  /**
   * **欠账盘点**：库里还有什么问题（界面四件事的第 ④ 件）。
   *
   * ## 为什么要有这块（2026-10-20）
   * ⚠ 面板上原有的统计行给的是**规模**（多少篇 / 多少块 / 库多大），
   * ⚠ 而**欠账**是另一件事：不是「有多少」，是「**哪里不完整**」。
   * ⚖ 真库 6.1 GB 实测，四笔账都实打实存在：
   *   引用未核实 3,752 篇 · 碎块 54,703 块 · 向量缺口 129,253 块 / 10,593 篇 ·
   *   空间 6.1 GB（**全文索引 2.1 GB 比正文块 1.5 GB 还大**）
   * ⚖ 而这四笔以前**只有跑脚本的人知道** ⇒ 界面看起来一切正常。
   *
   * ## 三条不许（与本文件其它渲染函数同一套口径）
   * 1. ⚠ **「量不到」不许渲染成 0** —— 后端给 `null` 就写「量不到」，
   *    ⛔ 不许写「0」（没有向量腿 ≠ 有向量腿但没有缺口）。
   * 2. ⚠ **在途不许渲染成「没有欠账」** —— 请求还在路上就写「正在盘点」。
   * 3. ⚠ **口径不许前端自己编** —— `what` / `basis` 都是后端给的，原样显示；
   *    前端**不**自己算百分比、不自己重新归类空间。
   *
   * @param {object} lib  面板状态（取 `lib.debts` / `lib.debtsError`）
   */
  function renderDebtsHtml(lib) {
    var err = (lib && lib.debtsError) ? String(lib.debtsError) : '';
    if (err) {
      return '<div class="papers-debts papers-debts-err">⚠ 欠账盘点失败：' + esc(err) + '</div>';
    }
    var d = (lib && lib.debts) ? lib.debts : null;
    if (!d) {
      // ⚠ 在途 ≠ 没有欠账。这句必须是「正在盘点」，不能是「一切正常」。
      // ⚖⚠ 等待时间**带口径**（2026-10-21 第十九轮实测）：冷 **6.77 s** / 热 **2.64 s**
      //   （副本 4.96 GB · 1,091,555 块）⇒ 用户第一次点要等的是**冷**那一趟，
      //   写成「几秒」会让人以为 2～3 s ⇒ ⇒ 把实测的冷启动时间写出来。
      return '<div class="papers-debts papers-debts-loading">正在盘点欠账…'
        + '<span class="papers-debts-hint">要扫全库的块（约 100 万），'
        + '第一次要几秒（实测冷启动约 7 s，之后 5 分钟内走缓存）；'
        + '算完会缓存 5 分钟</span></div>';
    }
    if (d.degraded) {
      return '<div class="papers-debts papers-debts-err">⚠ 欠账算不出来：'
        + esc(String(d.degraded_reason || '(后端没给原因)'))
        + '<span class="papers-debts-hint">读不到库 ⇒ 这些数是「量不到」，不是「没有欠账」</span></div>';
    }
    var debts = d.debts;
    if (!debts || typeof debts !== 'object') {
      return '<div class="papers-debts papers-debts-err">⚠ 欠账算不出来：'
        + '后端没给欠账明细<span class="papers-debts-hint">'
        + '「量不到」与「没有欠账」是两件事，这里不编一个 0 出来</span></div>';
    }

    var rows = '';

    // ① 引用未核实
    var cit = debts.citations_unverified || {};
    rows += debtRow(cit, cit.papers == null ? '量不到'
      : researchNum(cit.papers) + ' / ' + researchNum(cit.of_papers) + ' 篇');

    // ② 正文残缺（块级）
    var body = debts.body_incomplete || {};
    rows += debtRow(body, body.short_blocks == null ? '量不到'
      : '碎块 ' + researchNum(body.short_blocks)
        + ' · 空块 ' + researchNum(body.empty_blocks)
        + ' · 无小节名 ' + researchNum(body.no_section_blocks)
        + '（共 ' + researchNum(body.of_blocks) + ' 块）');

    // ③ 向量缺口
    // ⚖⚠ 2026-10-22（第十六轮）：**分档报** —— 一个总数说不了「后果」。
    //   真库实测：**329 篇一条向量都没有**（⇒ 完全召不回，优先级最高）
    //   vs **10,267 篇缺一部分**（⇒ 只召不回那几块）⇒ 两者处理方式完全不同。
    //   ⇒ 档位与口径**都由后端给**（`states`）⇒ 前端不自己数、不自己归类。
    //   ⚖ 文案在**纯函数** `vectorGapText` 里（判据能真执行它）。
    var vec = debts.vector_gap || {};
    rows += debtRow(vec, vectorGapText(vec));

    // ④ 空间占用（**用后端给的分组**，前端不自己归类）
    // ⚖⚠ 2026-10-23：**库族实占**才是「磁盘被占住多少」的答案。
    //   `total_bytes` 只是**主库文件**的大小 ⇒ 而同目录下的历史快照
    //   （本机真库实测 **26.00 GiB / 11 份**）**同样在占磁盘**
    //   ⇒ ⇒ 只报主库 ⇒ 真实占用被**少报 7.06 倍** ⇒ ⇒ 那笔账被藏起来了。
    // ⚖ 两个数**都要说**（不许拿一个冒充另一个），并说清**可回收多少**。
    var space = debts.space || {};
    var spaceTxt = '量不到';
    if (space.groups && space.groups.length) {
      var gs = space.groups.map(function (g) {
        return esc(String(g.label || '')) + ' ' + esc(fmtBytes(g.bytes));
      }).join(' · ');
      spaceTxt = esc(fmtBytes(space.total_bytes)) + '（' + gs + '）';
      // ⚖⚠ **量不到 ⇒ 不许编一个 0 出来**（本文件第 1 条硬约束）。
      if (typeof space.footprint_bytes === 'number') {
        spaceTxt += esc('　磁盘实占 ') + esc(fmtBytes(space.footprint_bytes));
        if (typeof space.reclaimable_bytes === 'number' && space.reclaimable_bytes > 0) {
          spaceTxt += esc('（历史快照 ' + researchNum((space.snapshots || []).length)
            + ' 份，可回收 ' + fmtBytes(space.reclaimable_bytes) + '）');
        }
      }
    }
    rows += debtRow(space, spaceTxt);

    var when = d.measured_at ? String(d.measured_at) : '';
    var age = (typeof d.age_seconds === 'number') ? d.age_seconds : null;
    var tail = when
      ? '算于 ' + esc(when.replace('T', ' ').replace('+08:00', ''))
        + (age == null ? '' : '（' + esc(String(age)) + ' 秒前'
          + (d.cached ? '，缓存' : '') + '）')
      : '';
    return '<div class="papers-debts">' +
      '<div class="papers-debts-title">库里还有什么问题' + (tail ? ' · ' + tail : '') + '</div>' +
      rows + '</div>';
  }

  /** 一行欠账：标签 · 数字 · 这是什么 · 怎么算的 · 补救命令。 */
  function debtRow(item, valueText) {
    var it = item || {};
    // ⚠⚠ **raw 与 escaped 必须分开**（实测踩到）：
    //   原来写的是「先 esc(what) / esc(basis)，再把**已经转义过的**串塞进 title
    //   里 esc 一次」⇒ **双重转义**。
    //   后果：后端的 basis 里有 `length(text) < 40` ⇒ 转义后是 `&lt;`，
    //   再转义一次变成 `&amp;lt;` ⇒ 浏览器里 tooltip **显示字面量「&lt;」**，
    //   用户看到的是 `length(text) &lt; 40` 而不是 `length(text) < 40`。
    //   ⇒ title 从 **raw** 拼、转义一次；正文各段各自转义一次。
    var what = it.what ? String(it.what) : '';
    var basis = it.basis ? String(it.basis) : '';
    var remedy = it.remedy ? String(it.remedy) : '';
    var label = esc(String(it.label || '（未命名）'));
    var titleRaw = what + (basis ? (what ? '｜口径：' : '口径：') + basis : '');
    var title = titleRaw ? ' title="' + esc(titleRaw) + '"' : '';
    return '<div class="papers-debt"' + title + '>' +
      '<span class="papers-debt-label">' + label + '</span>' +
      '<span class="papers-debt-value">' + valueText + '</span>' +
      (what ? '<span class="papers-debt-what">' + esc(what) + '</span>' : '') +
      (basis ? '<span class="papers-debt-basis">口径：' + esc(basis) + '</span>' : '') +
      (remedy ? '<span class="papers-debt-remedy">补救：' + esc(remedy) + '</span>' : '') +
      '</div>';
  }

  /**
   * 取欠账盘点。
   *
   * ⚠ 后端全量盘点要扫 100 万块 ⇒ 这里**只在打开面板时取一次**，
   * ⚖⚠ **代价带口径**（2026-10-21 第十九轮实测更正）：同一进程连算两次
   *   ⇒ **冷 6.77 s / 热 2.64 s**（副本 4.96 GB · 1,091,555 块 · 本机）
   *   ⇒ ⇒ 界面上「第一次要几秒」得说清是**冷**的那一趟（本机 6.8～8.3 s），
   *   **不是**热缓存的 2.5 s（那是第二次起、缓存命中时的数）。
   * ⚠ 后端自己缓存 300 s ⇒ 第二次起是 0 ms。
   */
  function loadDebts() {
    return fetchJson('/api/papers/debts').then(function (data) {
      _lib.debts = (data && typeof data === 'object') ? data : null;
      _lib.debtsError = '';
      paintLibrary();
      return data;
    }).catch(function (e) {
      _lib.debts = null;
      _lib.debtsError = failText('读取欠账盘点', e);
      paintLibrary();
      return null;
    });
  }

  /**
   * 标题/摘要那条检索腿的状态 —— **缺失时必须说出来，并给出补救命令**。
   *
   * ## 为什么这不是过度披露
   * 实测（真库 837 篇 / 51958 块）：同一查询「attention mechanism」，
   *   只有正文那条腿 ⇒ top1 是 RING（检索内部化，正文里顺带提了一次）
   *   加上标题那条腿 ⇒ top1 是 **Attention Is All You Need**
   * 也就是说这条腿决定**用户最先看到哪篇**。它关着的时候，界面看起来
   * 一切正常（库在、能搜、有结果），而用户拿到的是错的那一篇，
   * **且没有任何地方告诉他原因在这**。
   *
   * 后端从 `index_legs` 给出（`missing` / `stale` / `ok` / `unknown`），
   * 这里只负责说人话。`unknown`（后端降级、读不到）必须与 `missing` 分开：
   * 「不知道」不能渲染成「缺」，那是把故障说成结论。
   *
   * ## ⚠ 2026-10-03 修两处（实测依据见下）
   *
   * **① 原来只读 `legs.meta`，`legs.body` 一个字都不说。**
   * 而正文腿坏掉的后果比标题腿更重：实测把 `chunks_fts` 表整个删掉，
   * `index_legs` 给出 `body: missing`，而统计行照旧渲染
   * 「库：837 篇 · 51958 块 · 🔍 关键词检索」——**面板看起来完全健康**，
   * 可**每一次搜索都 degraded**（实测
   * `degraded_reason='库里有论文但没有 chunks_fts 全文索引表，无法检索'`、
   * `count=0`）。用户拿不到任何预警，必须自己撞到搜索失败才知道。
   * 这与 `_index_legs` 自己的 docstring 批评的失效形态逐字相同。
   *
   * **② `missing` 与 `stale` 的可见文案逐字相同，且 `stale` 那句是假结论。**
   * 真执行生产纯函数实测（`node:vm`）：
   *
   *     ok       | （空 — 一个字都不显示）
   *     missing  | ⚠ 标题/摘要索引未建 重建：python3 -m scripts.papers.rebuild_meta_fts
   *     stale    | ⚠ 标题/摘要索引未建 重建：python3 -m scripts.papers.rebuild_meta_fts
   *
   * `stale` 的正确诊断**本来就算出来了**（下面 `why` 那个分支），
   * 却只塞进 hover 的 `title`，可见文案不区分 ——
   * 把「落后」说成「没建」是假结论。而 `stale` 有真实可达路径：
   * `delete_paper` 漏删 `papers_fts` ⇒ 删一篇就留下一行孤儿 ⇒ 行数对不上
   * ⇒ `stale`（那一笔的修复见 `library.py::delete_paper`）。
   */
  var LEG_META = {
    key: 'meta',
    name: '标题/摘要索引',
    // 它决定「哪篇论文讲这个主题」——关着时 top1 就会是错的那篇
    impact: '这条腿决定「哪篇论文讲这个主题」，关着时检索会退化成只查正文。',
    fixCmd: 'python3 -m scripts.papers.rebuild_meta_fts',
  };
  var LEG_BODY = {
    key: 'body',
    name: '全文索引',
    impact: '这条腿是关键词检索**唯一**的入口，坏掉时每一次搜索都返回 0 条。',
    // ⚠ **故意不给命令**。项目里只有 `scripts/papers/rebuild_meta_fts.py`，
    //   而它只重建 `papers_fts`（`paper_schema.py` 里也只有
    //   `rebuild_papers_fts`，没有 chunks_fts 的对应物）。
    //   ⇒ 没有能修 `chunks_fts` 的命令，就不给命令。
    //   本项目有过一条判据专门治这个：「截断提示不许把人指到一个
    //   不存在的控件上」—— 指到不存在的命令是同一族的错。
    //   真实的恢复路径是**重新导入论文**（面板右上角「导入 PDF」），
    //   那是既有控件，用文字提一句即可，不需要再造一个。
    fixCmd: '',
  };
  var LEG_VECTOR = {
    key: 'vector',
    name: '向量索引',
    impact: '这条腿让检索能按语义找（换个说法也能命中），' +
      '关着时只剩 BM25 关键词，同义改写与概念级检索都不行。',
    // ⚠ **故意不给命令**：向量腿要重建得用嵌入模型重新算一遍，
    //   而这个项目**没有**一条能补建现有块向量的命令
    //   （`indexer/pipeline.py --rebuild` 扫的是 PDF 目录，
    //    与库里这些 arXiv `.txt` 块不是同一套）。
    //   指一个不存在的命令是本项目治过的那族错（见 LEG_BODY 注释）。
    //   真正要做的两件事由 `mismatch` 分支逐字给出，不在这里编。
    fixCmd: '',
    // 向量腿独有的两个状态，需要专门文案（见下面 legHtml 的 mismatch 分支）：
    //   none     当前模型一条向量都没有 —— **不是故障**，不需要指示器，
    //           统计行那侧已经如实写着「🔍 关键词检索」。此处静默。
    //   mismatch 库里有向量、但都不是当前配置这个模型 ⇒ 聊天那条路
    //           静默退化成纯 FTS，而面板那行只报库存计数，看不出来。
    quiet: ['none'],
  };

  function indexLegsHtml(legs, unsearchable) {
    // ⚠⚠ `unsearchable` 是 `stats.unsearchable`（后端 2026-10-06 新增）：
    //   **无论重建哪条腿都搜不到**的论文数。
    //   它必须一路传进 `legHtml`，因为那正是「重建命令治不了你」这句话
    //   唯一能站得住的依据 —— 没有这个数，下面那句提醒就是在编。
    return legHtml(legs, LEG_META, unsearchable) +
      legHtml(legs, LEG_BODY, unsearchable) +
      legHtml(legs, LEG_VECTOR, unsearchable);
  }

  function legHtml(legs, spec, unsearchable) {
    var m = legs && legs[spec.key] ? legs[spec.key] : null;
    if (!m || m.state === 'ok') return '';
    // ⚠ `quiet` 里的状态**不是故障**，不该显示成指示器。
    //   向量腿的 `none`（当前模型一条向量都没有）就属于这一类：
    //   统计行那侧已经如实写着「🔍 关键词检索」，再挂一个
    //   「⚠ 向量索引未建」就是把**正常状态**渲染成故障 ——
    //   本项目反复治的那族。真正要报的是 `mismatch`（下面）。
    if (spec.quiet && spec.quiet.indexOf(m.state) !== -1) return '';
    // ⚠ 这里拼的是**原文**，转义只发生在下面那个 esc() 上。
    //   第一版在 `why` 里先 esc 了一次、拼进 title 后又 esc 一次 ⇒ 双转义，
    //   tooltip 里会显示字面的 `&lt;img` 而不是 `<img`。
    //   是判据「后端值必须转义」那条把它照出来的：输出里出现了 `&amp;lt;`。
    var why, visible;
    if (m.state === 'mismatch') {
      // ⚠⚠ `mismatch` 是向量腿独有的状态，**不能**落进下面的通用分支。
      //   通用分支对非 `stale` 一律说「未建」+「重新导入论文」——
      //   而这里的问题恰恰是**索引建得好好的**，只是模型名对不上。
      //   把用户指去重新导入论文：既治不好（导入仍会写同一个模型的向量），
      //   又白扔一次几十分钟 —— 而真正该做的只是改一个配置项。
      //   这是本项目那族「故障不能渲染成另一个原因」的又一例。
      var have = (m.models || []).join('、') || '（库里读不出模型名）';
      var want = m.configured || '（配置读不到）';
      why = spec.name + '里存的是 ' + have + ' 的向量，' +
        '而当前配置用的是 ' + want + ' —— 两者对不上，' +
        '聊天那条路的检索会静默退化成纯关键词（向量一条都用不上）';
      visible = '⚠ ' + spec.name + '与当前配置对不上';
      return '<span class="papers-stats-mode warn" title="' +
        esc(why + '。' + spec.impact) + '">' + esc(visible) + '</span>' +
        '<span class="papers-note papers-index-leg-fix">把设置里的嵌入模型改成 ' +
        esc(have) + '（与库里存的一致）；本项目**没有**重算向量的命令，' +
        '改完直接生效，不必重新导入论文</span>';
    }
if (m.state === 'busy') {
      // ⚠⚠⚠ `busy`（2026-10-07 晚实测新增）= **后端在跑，但慢到查询等不到**。
      //   它与 `unreachable` 是**两件事**，处方没有一条重合：
      //     unreachable → 去配 PAPER_EMBED_URL
      //     busy        → 开 GPU / 调大 --parallel / 等回填让出单槽
      //
      //   为什么非拆不可（真机取证，11450 上的 llama-server，5 轮一致）：
      //       /health          200  0.0s     ← 活着
      //       /v1/models       200  0.0s     ← 清单可读
      //       /v1/embeddings   8s 超时         ← 等不到
      //       同一条另测：46.2 / 50.5 / 54.9 秒才返回，dim=1024 全对
      //   探针与 `_embed_query` 的超时都远小于 50 秒 ⇒ **必然**踩空。
      //
      //   ⚠ 合并成 `unreachable` 的代价（已实测发生）：
      //   状态说「连不上后端」、处方说「用 PAPER_EMBED_URL 指向它」——
      //   而那个变量**已经配好了**。用户照做不会有任何变化，
      //   于是「向量检索怎么不通」这件事永远找不到原因。
      //   **处方指向用户没做错的那件事，比诊断说错更坏。**
      //
      //   ⚠ 也不能落进 `partial`：那是「覆盖不足」，处方是补回填，
      //     与本状态无关（实测这两个状态是同时成立的）。
      why = '嵌入后端（' + (m.backend || '地址读不到') + '）**正在跑**，' +
        '但算一条向量比检索的等待上限还慢（实测本机 46~55 秒/条，纯 CPU），' +
        '所以查一次要先把问题算成向量那一步等不到 —— ' +
        '库里那 ' + String(m.rows) + ' 条向量一条都用不上，' +
        '检索静默退化成纯关键词';
      visible = '⚠ ' + spec.name + '等不到后端（后端在但太慢）';
      return '<span class="papers-stats-mode warn" title="' +
        esc(why + '。' + spec.impact) + '">' + esc(visible) + '</span>' +
        '<span class="papers-note papers-index-leg-fix">' +
        (m.remedy ? esc(m.remedy) : '给嵌入后端开 GPU，或把它的 <code>--parallel</code> ' +
          '调大，或等回填跑完') +
        '</span>';
    }
    if (m.state === 'unreachable') {
      // ⚠⚠ `unreachable`（2026-10-07 新增）= **后端连不上**，
      //   与 `partial`（覆盖不足）是**两件事**，修法也相反。
      //
      //   实测：库里 27520 条向量、覆盖 57%，面板只说「覆盖不足」，
      //   而真因是检索侧 `PAPER_EMBED_URL` 没设、打到空端口 11434
      //   ⇒ `_embed_query` 返回 None ⇒ 向量腿一次都没召回。
      //   用户照着「补回填」跑一遍，**一点不会变好** ——
      //   库里本来就有向量，缺的是「连得上」。
      //
      //   ⚠ 绝不能落进 `partial` 或最后的 `else`：
      //     前者会把「连不上」说成「不够」，
      //     后者会说「未建」+「重新导入论文」，两条都指错方向。
      why = '库里躺着 ' + String(m.rows) + ' 条向量，' +
        '但检索连不上嵌入后端（' + (m.backend || '地址读不到') + '）—— ' +
        '查一次要先把问题算成向量，而那一步现在就是失败的，' +
        '所以向量腿一次都没召回，检索静默退化成纯关键词';
      visible = '⚠ ' + spec.name + '连不上后端';
      return '<span class="papers-stats-mode warn" title="' +
        esc(why + '。' + spec.impact) + '">' + esc(visible) + '</span>' +
        '<span class="papers-note papers-index-leg-fix">修复：' +
        '<code>' + esc(m.remedy || 'PAPER_EMBED_URL=&lt;后端地址&gt;') +
        '</code></span>';
    }
    if (m.state === 'partial') {
      // ⚠⚠ `partial`（2026-10-07 新增）**绝不能落进下面的 else**。
      //
      //   实测形态：47867 个块里只有 17056 个有向量（36%），后端据此报
      //   `partial` + 覆盖数字。若落进 else，文案是
      //   「⚠ 向量索引未建」+「恢复方式：重新导入论文」——
      //   而索引**建得好好的**，只是没建完；重新导入论文**也治不好**
      //   （导入仍会写同一个模型的向量，且要再花几十分钟）。
      //   把「建了一半」说成「没建」，是把状态渲染成另一个原因。
      //
      //   判据：`papers_panel_label_honesty.test.mjs`
      //   （守「partial 不许被渲染成未建」）。
      var got = Number(m.covered != null ? m.covered : m.rows) || 0;
      var all = Number(m.total) || 0;
      var pct = m.covered_pct != null
        ? Number(m.covered_pct)
        : (all > 0 ? Math.round(1000 * got / all) / 10 : 0);
      why = spec.name + '只覆盖了 ' + got + ' / ' + all +
        ' 个正文块（' + pct + '%）—— 没向量的那些块语义检索**一条都捞不到**' +
        '（_vector_search 只返回有向量的块），检索会静默退化成纯关键词';
      visible = '⚠ ' + spec.name + '仅覆盖 ' + pct + '%';
      return '<span class="papers-stats-mode warn" title="' +
        esc(why + '。' + spec.impact) + '">' + esc(visible) + '</span>' +
        '<span class="papers-note papers-index-leg-fix">补齐：' +
        '<code>' + esc(m.remedy ||
          'python3 -m scripts.papers.backfill_embeddings') + '</code>' +
        '（可续跑，已算过的块会跳过）—— ' +
        '补齐前，「换个说法也能搜到」对没向量的块<b>不成立</b>，' +
        '重新导入论文治不了这个</span>';
    }
    if (m.state === 'unknown') {
      // 「读不到」≠「缺」。与 `missing` 分开：缺是结论，读不到是故障。
      return '<span class="papers-stats-mode warn" title="' +
        esc('后端没能读出' + spec.name + '的状态。' + spec.impact) +
        '">⚠ ' + esc(spec.name) + '状态未知</span>';
    }
    if (m.state === 'stale') {
      // ⚠ `stale` **不是** `missing`。索引建着，只是行数对不上
      //   （新导入的没进这条腿，或删掉的留下了孤儿）。
      //   旧文案把两者都说成「未建」—— 那是**假结论**：
      //   用户会去建一个已经存在的索引，而真正的问题（对不上）没被说。
      why = spec.name + '只索引了 ' + String(m.rows) + ' 行，与库里的数量对不上'
        + '（新导入的论文还没进这条腿，或删掉的论文留下了行）';
      visible = '⚠ ' + spec.name + '与库对不上';
      // ⚠⚠⚠ 2026-10-06 加：**说清这条修复命令治不了哪些论文**。
      //
      //   重建 `papers_fts` 能把「有摘要但没进索引」的论文捞回来，
      //   可它**救不了**既没有正文块、又没有任何摘要的那批 ——
      //   真库实测 15207 篇（`official_proceedings` 会议录用清单）：
      //       有标题 15206 · **有摘要 0** · 有 pdf_path 0
      //
      //   不说这一句的话，用户会以为「跑完那条命令全部就好了」，
      //   跑完发现那 15207 篇照样搜不到 ⇒ **指了一条治不好病的路**。
      //   `LEG_BODY` 那段注释已经立过同一条规矩：
      //   「没有能修它的命令就不给命令」；这里是它的镜像
      //   —— **给了命令，就得说清它治不了什么**。
      //
      // ⚠ `unsearchable` 为 **null**（后端降级、算不出来）时**不能说这句**：
      //   「不知道」不能渲染成「0 篇搜不到」（那是把故障说成结论）。
      var n = Number(unsearchable);
      if (n > 0 && spec.key === 'meta') {
        return '<span class="papers-stats-mode warn" title="' +
          esc(why + '。' + spec.impact) + '">' + esc(visible) + '</span>' +
          '<span class="papers-note papers-index-leg-fix">重建：' +
          '<code>' + esc(spec.fixCmd) + '</code>' +
          ' 能把「有摘要但没进索引」的论文找回来，' +
          '但其中 <b>' + esc(String(n)) + ' 篇</b>既没有正文块也没有摘要' +
          '（会议录用清单那类），重建后依然搜不到 —— 要让它们可检索，' +
          '得先补上摘要或全文</span>';
      }
    } else {
      why = spec.name + '未建';
      visible = '⚠ ' + spec.name + '未建';
    }
    var fix = spec.fixCmd
      ? '<span class="papers-note papers-index-leg-fix">重建：' +
        '<code>' + esc(spec.fixCmd) + '</code></span>'
      : '<span class="papers-note">恢复方式：重新导入论文（右上角「导入 PDF」）；' +
        '本项目**没有**重建这条索引的命令，' +
        '只有 <code>' + esc('scripts/papers/rebuild_meta_fts.py') + '</code>，它只管标题/摘要那条腿</span>';
    return '<span class="papers-stats-mode warn" title="' +
      esc(why + '。' + spec.impact) + '">' + esc(visible) + '</span>' + fix;
  }

  // ══════════════════ 导入 PDF（常驻入口） ══════════════════
  //
  // 后端是**既有的**那套索引作业，前端只是补一个不依赖「库里 0 篇」的入口：
  //   POST /onboarding/index            {folder} → {status:"ok",total} | {status:"error",error}
  //   GET  /onboarding/index-progress   → {status,total,done,errors,current,error,elapsed_s}
  //   POST /onboarding/index-cancel     → {status:"ok"|"error", error}
  //
  // 全部是 **HTTP 200 + 响应体里的 status**（与 POST /settings 同一族），
  // 所以判据一律看 body 的 status，**不能只看 resp.ok**。

  function _importEls() {
    // ⚠️ 这里**只用 getElementById，不用 querySelector**。
    //    ① 挂载时序：mountShell 会先整块重建 innerHTML，元素在这一刻才存在；
    //       而 paintImport() 又被 mountShell 无条件调用，早于任何数据到位。
    //    ② papers_ui.test.mjs 的 document 桩只实现了 getElementById，
    //       调 querySelector 会直接 TypeError，把一个**既有测试**打红。
    //       「我新写的代码把老测试搞崩了」这种账不该由老测试的桩来背。
    // 所以两个按钮也补了 id（原来靠 data-act 属性选），
    // 与本文件其它控件（#papers-search / #papers-sort / #papers-count…）一致。
    var doc = (typeof document !== 'undefined') ? document : null;
    if (!doc) return {};
    return {
      box: doc.getElementById('papers-import'),
      input: doc.getElementById('papers-import-folder'),
      status: doc.getElementById('papers-import-status'),
      cancel: doc.getElementById('papers-import-cancel'),
      start: doc.getElementById('papers-import-start'),
      toggle: doc.getElementById('papers-import-toggle'),
      uploadFile: doc.getElementById('papers-upload-file'),
      uploadStart: doc.getElementById('papers-upload-start'),
      uploadStatus: doc.getElementById('papers-upload-status'),
    };
  }

  function paintImport() {
    var e = _importEls();
    if (!e.box) return;
    e.box.hidden = !_lib.importOpen;
    if (e.input) {
      // 只在「用户没正在编辑」时回填，避免轮询把光标位置冲掉
      if (document.activeElement !== e.input) e.input.value = _lib.importFolder || '';
    }
    if (e.cancel) e.cancel.disabled = !_lib.importRunning;
    // ⚠ 2026-10-03 修：「开始索引」原来**从不禁用**，所以索引进行中能连点。
    //   后端 `onboarding.py:231-232` 对第二次点击回
    //   `{status:'error', error:'已有索引任务在跑（可先取消）'}`
    //   ⇒ 走 catch 分支 ⇒ `_lib.importRunning = false`
    //   ⇒ 这一行立刻把「取消」**重新启用**（此刻真有作业在跑）
    //   ⇒ 用户点「取消」，会真的停掉一次正在正常跑的索引。
    // 按钮跟着**真实状态**走，这是最省事也最不容易错的一处。
    if (e.start) e.start.disabled = !!_lib.importRunning;
    if (!e.status) return;
    e.status.textContent = _lib.importStatus || '';
    e.status.className = 'papers-import-status' + (_lib.importError ? ' err' : '');
    if (e.uploadStart) e.uploadStart.disabled = !!_lib.uploadRunning;
    if (e.uploadStatus) {
      e.uploadStatus.textContent = _lib.uploadStatus || '';
      e.uploadStatus.className = 'papers-import-status' + (_lib.uploadError ? ' err' : '');
    }
  }

  function toggleImportPanel() {
    _lib.importOpen = !_lib.importOpen;
    var e0 = _importEls();
    if (e0.toggle) e0.toggle.setAttribute('aria-expanded', _lib.importOpen ? 'true' : 'false');
    paintImport();
    var e = _importEls();
    if (_lib.importOpen && e.input) e.input.focus();
  }

  // ── 单篇/多文件 PDF 上传（2026-10-18）────────────────────────
  //
  // 后端：POST /api/papers/import?filename=&force=&embed=
  // body 是 PDF 原始字节（不用 multipart；见 app/backend/paper_import.py）。
  // 逐文件报告，撞库先问用户再 force=1；单篇失败不影响其它文件。
  var UPLOAD_MAX_BYTES = 50 * 1024 * 1024;

  function uploadOne(file, force) {
    var url = '/api/papers/import?filename=' + encodeURIComponent(file.name) +
      '&embed=1' + (force ? '&force=1' : '');
    return fetchJson(url, {
      method: 'POST',
      headers: { 'Content-Type': file.type || 'application/pdf' },
      body: file,
      timeoutMs: 180000,
    });
  }

  function startUpload() {
    var e = _importEls();
    var list = e.uploadFile && e.uploadFile.files ? Array.prototype.slice.call(e.uploadFile.files) : [];
    if (!list.length) {
      _lib.uploadStatus = '先选择一个或多个 PDF 文件。';
      _lib.uploadError = true;
      paintImport();
      return;
    }
    uploadFiles(list);
  }

  async function uploadFiles(list) {
    if (_lib.uploadRunning) return;
    _lib.uploadRunning = true;
    _lib.uploadError = false;
    _lib.uploadStatus = '正在上传 0/' + list.length + '…';
    paintImport();
    var ok = 0, skip = 0, fail = 0, lines = [];
    for (var i = 0; i < list.length; i++) {
      var file = list[i];
      _lib.uploadStatus = '正在上传 ' + (i + 1) + '/' + list.length + '：' + file.name;
      paintImport();
      if (file.size > UPLOAD_MAX_BYTES) {
        fail++; lines.push('失败 ' + file.name + '：超过 50MB 上限');
        continue;
      }
      try {
        var data = await uploadOne(file, false);
        if (data && data.status === 'duplicate') {
          var dup = data.duplicate || {};
          var label = dup.kind === 'same_file'
            ? ('这个文件此前已导入过（' + (dup.title || dup.paper_id || '') + '）')
            : ('库里已有同题论文（' + (dup.title || '') + '）');
          var go = (typeof window.confirm === 'function')
            ? window.confirm(label + '。仍然导入吗？') : false;
          if (!go) { skip++; lines.push('跳过 ' + file.name + '：' + label); continue; }
          data = await uploadOne(file, true);
        }
        if (data && data.status === 'ok') {
          ok++;
          lines.push('已导入《' + (data.title || file.name) + '》：' + data.chunks + ' 块' +
            (data.embedded ? ('，' + data.embedded + ' 条向量') : '，未生成向量'));
        } else {
          fail++;
          lines.push('失败 ' + file.name + '：' + ((data && data.error) || '未确认结果'));
        }
      } catch (error) {
        fail++;
        lines.push('失败 ' + file.name + '：' + ((error && error.message) || String(error)));
      }
    }
    _lib.uploadRunning = false;
    _lib.uploadError = fail > 0;
    _lib.uploadStatus = '完成：成功 ' + ok + ' · 跳过 ' + skip + ' · 失败 ' + fail +
      (lines.length ? '\n' + lines.join('\n') : '');
    paintImport();
    if (ok) { loadStats(); loadLibrary('upload'); }
  }

  function wireUploadDrop() {
    var e = _importEls();
    var box = e.box;
    if (!box || box.dataset.uploadWired === '1') return;
    box.dataset.uploadWired = '1';
    box.addEventListener('dragover', function (ev) {
      var types = ev.dataTransfer && ev.dataTransfer.types;
      if (types && Array.prototype.indexOf.call(types, 'Files') >= 0) {
        ev.preventDefault();
        box.classList.add('is-drop');
      }
    });
    box.addEventListener('dragleave', function () { box.classList.remove('is-drop'); });
    box.addEventListener('drop', function (ev) {
      ev.preventDefault();
      box.classList.remove('is-drop');
      var files = ev.dataTransfer && ev.dataTransfer.files
        ? Array.prototype.slice.call(ev.dataTransfer.files) : [];
      if (!files.length) return;
      _lib.importOpen = true;
      paintImport();
      uploadFiles(files);
    });
  }

  // ── 跨源重复检测（2026-10-18，只读）────────────────────────
  // 后端：GET /api/papers/duplicates?limit=200
  // 只提示，不删/不合并不合并；论文 id 不进 HTML（只用下标，防注入）。
  function paintDupes() {
    var doc = (typeof document !== 'undefined') ? document : null;
    if (!doc) return;
    var box = doc.getElementById('papers-dupes');
    var status = doc.getElementById('papers-dupes-status');
    var list = doc.getElementById('papers-dupes-list');
    var toggle = doc.getElementById('papers-dupes-toggle');
    if (!box) return;
    box.hidden = !_lib.dupesOpen;
    if (toggle) toggle.setAttribute('aria-expanded', _lib.dupesOpen ? 'true' : 'false');
    if (!_lib.dupesOpen || !status || !list) return;
    if (_lib.dupesLoading) {
      status.textContent = '正在检测重复…';
      status.className = 'papers-import-status';
      list.innerHTML = '';
      return;
    }
    if (_lib.dupesError) {
      status.textContent = _lib.dupesError;
      status.className = 'papers-import-status err';
      list.innerHTML = '';
      return;
    }
    var data = _lib.dupesData;
    if (!data) { status.textContent = ''; list.innerHTML = ''; return; }
    var n = data.total_groups || 0;
    status.textContent = '共 ' + n + ' 组（扫描 ' + (data.scanned_papers || 0) + ' 篇）'
      + (data.truncated ? '；只显示前 ' + (data.groups || []).length + ' 组' : '')
      + '。仅提示，不自动删除；合并或删除需人工确认。';
    status.className = 'papers-import-status' + (n ? ' warn' : '');
    if (!n) { list.innerHTML = '<div class="papers-note">没有发现同基 arXiv 号或跨源同题重复。</div>'; return; }
    list.innerHTML = (data.groups || []).map(function (g, gi) {
      var kind = g.kind === 'same_arxiv_base' ? '同一 arXiv 基号' : '跨来源同题';
      var papers = (g.papers || []).map(function (p, pi) {
        return '<li><button class="papers-btn papers-link" type="button"' +
          ' data-dupe-open="' + gi + '" data-dupe-paper="' + pi + '">' +
          esc('《' + (p.title || p.paper_id || '') + '》') + '</button>' +
          ' <span class="papers-dupe-meta">' + esc(p.source || '') +
          (p.year ? ' · ' + esc(String(p.year)) : '') + '</span></li>';
      }).join('');
      return '<div class="papers-dupe-group">' +
        '<div class="papers-dupe-head">' + esc(kind) + '：' + esc(g.evidence || '') + '</div>' +
        '<ul>' + papers + '</ul></div>';
    }).join('');
  }

  async function loadDuplicates() {
    if (_lib.dupesLoading) return;
    _lib.dupesLoading = true; _lib.dupesError = ''; paintDupes();
    try {
      var data = await fetchJson('/api/papers/duplicates?limit=200', { timeoutMs: 20000 });
      if (!data || data.status !== 'ok') {
        throw new Error((data && data.error) || '重复检测未返回结果');
      }
      _lib.dupesData = data;
    } catch (error) {
      _lib.dupesError = '重复检测失败：' + ((error && error.message) || String(error));
      _lib.dupesData = null;
    } finally {
      _lib.dupesLoading = false;
      paintDupes();
    }
  }

  // ══════════════════ 拉取 arXiv 新论文 ══════════════════
  //
  // 后端（2026-10-06 新增）：
  //   POST /api/arxiv/pull/start   {name, fulltext_limit, embed} → 立即返回
  //   GET  /api/arxiv/pull/status  → {status, done, ingested, with_fulltext,
  //                                  abstract_only, errors, failures, notice}
  //   POST /api/arxiv/pull/cancel
  //
  // 全部 HTTP 200 + body 里的 status（同 /onboarding/index 那一族），
  // 判据看 body.status，**不能只看 resp.ok**。

  function _pullEls() {
    // ⚠ 与 _importEls 同理：只用 getElementById。
    //   papers_ui.test.mjs 的 document 桩只实现了 getElementById。
    var doc = (typeof document !== 'undefined') ? document : null;
    if (!doc) return {};
    return {
      box: doc.getElementById('papers-pull'),
      sub: doc.getElementById('papers-pull-sub'),
      status: doc.getElementById('papers-pull-status'),
      notice: doc.getElementById('papers-pull-notice'),
      cancel: doc.getElementById('papers-pull-cancel'),
      start: doc.getElementById('papers-pull-start'),
      toggle: doc.getElementById('papers-pull-toggle'),
    };
  }

  function paintPull() {
    var e = _pullEls();
    if (!e.box) return;
    e.box.hidden = !_lib.pullOpen;
    // ⚠ 按钮跟着**真实状态**走：进行中禁掉「开始」，
    //   否则连点会连发多个 start（后端会拒，但界面不该让人以为发出去了）。
    if (e.start) e.start.disabled = !!_lib.pullRunning;
    if (e.cancel) e.cancel.disabled = !_lib.pullRunning;
    if (e.sub && document.activeElement !== e.sub) e.sub.value = _lib.pullSub || '';
    if (e.status) {
      e.status.textContent = _lib.pullStatus || '';
      e.status.className = 'papers-import-status' + (_lib.pullError ? ' err' : '');
    }
    if (e.notice) {
      e.notice.textContent = _lib.pullNotice || '';
      e.notice.hidden = !_lib.pullNotice;
    }
  }

  function togglePullPanel() {
    _lib.pullOpen = !_lib.pullOpen;
    var e0 = _pullEls();
    if (e0.toggle) e0.toggle.setAttribute('aria-expanded', _lib.pullOpen ? 'true' : 'false');
    paintPull();
    var e = _pullEls();
    if (_lib.pullOpen) {
      if (e.sub) e.sub.focus();
      // ⚠⚠ **打开面板就去读一次真实状态**（2026-10-21 补）。
      //   原来那行状态只有「点了开始拉取」之后才会被更新 ⇒
      //   面板上那行「还没有拉取过」是**写死的静态 HTML**，永远是假的。
      refreshPullStatus();
    }
  }

  /**
   * 一次拉取作业结束时，**该怎么跟用户说**。
   *
   * 抽成纯函数（不碰 DOM、不读 _lib）——和 `importDoneText` 同一个理由：
   * 内联的话判据只能对源码做正则匹配，改坏一行也没人知道。
   *
   * ⚠⚠ **最要紧的一条：「入库 N 篇」不等于「拿到 N 篇全文」**。
   *   后端实测（`fulltext_limit=1`）：入库 20 篇里 **18 篇只有摘要**，
   *   只有 2 篇是真全文 —— `fulltext_limit` 只限**下载**，不限**入库**。
   *   所以 `with_fulltext` / `abstract_only` 必须原样报出来，
   *   只说「已入库 20 篇」就是在骗人。
   */
  /**
   * 一次拉取（当前这次或**上一次已结束**的那次）的结果怎么说。
   *
   * 抽成纯函数，和 `pullDoneText` 同一个理由：
   * 内联的话判据只能对源码做正则匹配，改坏一行也没人知道。
   *
   * ⚠⚠ **「入库 N 篇」不等于「拿到 N 篇全文」**（口径见 `pullDoneText`）。
   * @param {object} j  一次拉取的记录
   * @param {string} prefix 句首的限定词（'' = 就是当前这次；'上次拉取' = 上一轮）
   */
  function pullSummaryText(j, prefix) {
    var ingested = Number(j && j.ingested) || 0;
    var errs = Number(j && j.errors) > 0 ? Number(j.errors) : 0;
    var withFt = Number(j && j.with_fulltext) || 0;
    var onlyAbs = Number(j && j.abstract_only) || 0;
    var st = String((j && j.status) || '');

    var parts = [];
    // ⚠⚠ 2026-10-21 第十七轮：**这份记录说的是不是当前这个库，而且那个库还在不在**。
    //   拉取状态文件是**共享**的（夜间任务 / 面板 / 试跑都写它）⇒
    //   一次对着别的库的运行会把「上次拉取」覆盖成那个库的。
    //   ⇒ 后端已经把判决做在 `db_binding.verdict` 上（口径在 `core/pull_state.py`）⇒
    //   这里**只原样说出来**，⛔ 不自己猜「这个库对不对」。
    //   ⚠ 四档：ok / other_db（另一个库）/ missing_db（指向的库现在不存在）/
    //     unknown_db（没说是哪个库）⇒ 「不知道」不许说成「另一个」。
    var bind = (j && j.db_binding) || null;
    if (bind && bind.verdict && bind.verdict !== 'ok') {
      parts.push('⚠ ' + String(bind.reason || '这份记录与当前这个库对不上'));
    } else if (j && j.db_matches === false) {
      // ⚠ 老后端（没有 db_binding）时的兜底 ⇒ 只说「路径对不上」这一件能证实的事
      parts.push('⚠ 这条记录说的是另一个库（' + String(j.db || '未标注') + '）');
    }
    // ⚠⚠ **内容核对**：状态说入库 N 篇，当前这个库里到底有几篇？
    //   ⚠ 路径对得上**也不代表**那次入库还在库里
    //   （实测：记录说的就是当前这个库，而库里一篇都没有）。
    var content = (j && j.content_check) || null;
    if (content && content.verdict === 'contradiction') {
      parts.push('⚠ ' + String(content.reason ||
        ('state 说入库 ' + content.claimed + ' 篇，但当前这个库里一篇都没有')));
    }
    if ((st === 'done' || st === 'ok') && ingested > 0) {
      // ⚠ 全文/摘要必须分开说，不能只报总数
      if (withFt || onlyAbs) {
        parts.push('入库 ' + ingested + ' 篇：全文 ' + withFt + ' 篇');
        if (onlyAbs > 0) parts.push('仅摘要 ' + onlyAbs + ' 篇');
      } else {
        // 后端没给 with_fulltext（老后端）⇒ 不编一个数字出来
        parts.push('入库 ' + ingested + ' 篇（后端未报告全文篇数）');
      }
    } else if (st === 'done' || st === 'ok') {
      parts.push('这轮没有新论文入库。');
    } else if (st === 'cancelled') {
      parts.push('已请求取消。' + (ingested ? '已入库 ' + ingested + ' 篇。' : ''));
    } else {
      parts.push('拉取失败。');
    }
    if (errs > 0) parts.push('失败 ' + errs + ' 条');
    var reason = (j && j.error) ? String(j.error) : '';
    if (reason) parts.push(reason);
    return prefix + parts.join(' · ');
  }

  /**
   * 拉取记录的时间。**手动补零**，不用 `toLocaleString`
   * （它按运行环境的 locale 加分隔符 ⇒ 同一份代码在别的机器上
   *  渲染出不同的字符串，判据会飘 —— 与 `researchNum` 同一个理由）。
   */
  function pullWhenText(j) {
    var ts = Number(j && (j.finished_at || j.saved_at));
    if (!isFinite(ts) || ts <= 0) return '';
    var d = new Date(ts * 1000);
    function p2(x) { return (x < 10 ? '0' : '') + x; }
    try {
      return d.getFullYear() + '-' + p2(d.getMonth() + 1) + '-' + p2(d.getDate());
    } catch (e) {
      return '';
    }
  }

  function pullDoneText(j) {
    var st = String((j && j.status) || '');
    var ingested = Number(j && j.ingested) || 0;
    var done = Number(j && j.done) || 0;

    if (st === 'running') {
      return '拉取中…（已尝试下载 ' + done + ' 篇全文' +
        (j && j.current ? ' · ' + String(j.current) : '') + '）';
    }
    if (st === 'idle') {
      // ⚠⚠ **「当前没有任务在跑」≠「从来没有拉取过」**（2026-10-21 补）。
      //   后端 `JOB` 是模块级单例、状态只在进程内存里 ⇒ 应用一重启，
      //   这里就会回到「还没有拉取过」，而事实是昨天入库了 20 篇。
      //   ⇒ 后端把上一次**已结束**的拉取落盘并读回（`last_run`），
      //     这里如实说「上次拉取…」。
      var lr = j && j.last_run;
      if (lr && typeof lr === 'object') {
        var when = pullWhenText(lr);
        // ⚠ 「谁拉的」只在**能确定**时说：`source === 'gui'` 是面板自己写的；
        //   别的来源（夜间任务 / 命令行）不猜 —— 猜错了就是编事实。
        var who = (lr.source === 'gui') ? '（面板）' : '';
        var head = '上次拉取' + who + (when ? '（' + when + '）' : '') + '：';
        return '当前没有拉取任务在跑。' + pullSummaryText(lr, head);
      }
      // ⚠ 记录**在但读不出来** ⇒ 不能说「还没有拉取过」
      //   （「读不到」与「没有」是两件事，混起来界面就会说错话）。
      if (j && j.last_run_state === 'unreadable') {
        return '当前没有拉取任务在跑。上次拉取的记录读不出来（' +
          String(j.last_run_error || '原因未给出') +
          '），所以不能断言「从来没有拉取过」。';
      }
      return '还没有拉取过。填一个订阅名，然后点「开始拉取」。';
    }
    if (st === 'cancelled') {
      return '已请求取消。' + (ingested ? '已入库 ' + ingested + ' 篇。' : '');
    }
    return pullSummaryText(j, '');
  }

  function startPull() {
    var e = _pullEls();
    var name = String((e.sub && e.sub.value) || _lib.pullSub || '').trim();
    if (!name) {
      _lib.pullError = true;
      _lib.pullStatus = '先填一个订阅名（在对话里发 /arxiv_daily add 订一个）。';
      paintPull();
      return;
    }
    _lib.pullSub = name;
    _lib.pullError = false;
    _lib.pullNotice = '';
    _lib.pullRunning = true;
    _lib.pullStatus = '正在启动…';
    paintPull();

    fetchJson('/api/arxiv/pull/start', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name: name }),
    }).then(function (d) {
      if (!d || d.status === 'error') {
        throw new Error(String((d && (d.reason || d.error)) || '后端没给出失败原因'));
      }
      // 后端说「已有任务在跑」时，**启动其实没失败** ——
      // 真状态是有一个作业正在跑。无条件把 running 设 false
      // 会把「正在跑」改写成「没在跑」，连带点亮「取消」。
      if (d.status === 'running' && /在跑|已经/.test(String(d.reason || ''))) {
        _lib.pullError = false;
        _lib.pullStatus = '已有一个拉取任务在跑（这次没有重复启动）';
        paintPull();
        watchPull();
        return;
      }
      _lib.pullStatus = '已启动，正在检索 arXiv…（限速 3 秒/篇，较慢）';
      paintPull();
      watchPull();
    }).catch(function (err) {
      var msg = String((err && err.message) || err);
      if (/在跑|已经/.test(msg)) {
        _lib.pullRunning = true;
        _lib.pullError = false;
        _lib.pullStatus = '已有一个拉取任务在跑（这次没有重复启动）';
        paintPull();
        watchPull();
        return;
      }
      _lib.pullRunning = false;
      _lib.pullError = true;
      _lib.pullStatus = '启动失败：' + msg;
      paintPull();
    });
  }

  function cancelPull() {
    fetchJson('/api/arxiv/pull/cancel', { method: 'POST' })
      .then(function (d) {
        if (!d || d.status !== 'ok') {
          throw new Error(String((d && (d.reason || d.error)) || '后端没给出失败原因'));
        }
        // ⚠ 取消**只在下一次下载之间生效**（单篇下载本身是阻塞的），
        //   所以这里说「已请求取消」而不是「已取消」。
        _lib.pullStatus = '已请求取消（当前这一篇下完就停）。';
        paintPull();
      })
      .catch(function (err) {
        _lib.pullError = true;
        _lib.pullStatus = '取消失败：' + ((err && err.message) || String(err));
        paintPull();
      });
  }

  /**
   * 读一次拉取状态并画出来（**不是**轮询）。
   *
   * ⚠⚠ **为什么必须有这一步**（2026-10-21 实测）
   *   原来 `watchPull()` **只在用户点了「开始拉取」之后**才会跑，
   *   而面板里那行状态是**写死的静态 HTML** ⇒
   *   **用户打开面板看到的永远是「还没有拉取过」**，
   *   哪怕昨天刚入库了 20 篇。
   *   ⇒ 打开面板就读一次真实状态；真有任务在跑才转成轮询。
   *
   * ⚠ 与 `watchPull` 一样**刻意不用 fetchJson**：
   *   `fetchJson` 有一句 `if (data.status === 'error') throw` ——
   *   而这里的 `status` 是**作业本身的状态**，失败时它恰恰就是 'error'，
   *   真实原因在 `j.error` / `j.failures` 里。走 fetchJson 会先扔掉。
   */
  function refreshPullStatus() {
    fetch('/api/arxiv/pull/status').then(function (r) {
      return r.json().catch(function () { return null; }).then(function (j) {
        if (!r.ok) throw new Error('HTTP ' + r.status);
        if (!j || typeof j !== 'object') throw new Error('后端返回体不是对象');
        return j;
      });
    }).then(function (j) {
      var st = String(j.status || '');
      _lib.pullStatus = pullDoneText(j);
      // ⚠ 上一次那一轮的 notice（没算向量 / 全文与摘要的差额）也得给用户看，
      //   否则「上次拉取」只剩一个数，解释力全丢了。
      _lib.pullNotice = String(j.notice || (j.last_run && j.last_run.notice) || '');
      _lib.pullError = st === 'error';
      _lib.pullRunning = st === 'running';
      if (_lib.pullRunning) watchPull();   // 有任务在跑 ⇒ 继续轮询
      paintPull();
    }).catch(function (err) {
      _lib.pullError = true;
      _lib.pullRunning = false;
      _lib.pullStatus = '读不到拉取记录：' + ((err && err.message) || String(err));
      paintPull();
    });
  }

  function watchPull() {
    if (_lib.pullWatch) clearInterval(_lib.pullWatch);
    _lib.pullWatch = setInterval(function () {
      // ⚠ 与 watchImport 同理，**刻意不用 fetchJson**：
      //   fetchJson 有一句 `if (data.status === 'error') throw` ——
      //   而这里的 `status` 是**作业本身的状态**，失败时它恰恰就是
      //   'error'，真正的失败原因在 `j.error` / `j.failures` 里。
      //   走 fetchJson 会把响应在读到原因**之前**扔掉。
      fetch('/api/arxiv/pull/status').then(function (r) {
        return r.json().catch(function () { return null; }).then(function (j) {
          if (!r.ok) throw new Error('HTTP ' + r.status);
          if (!j || typeof j !== 'object') throw new Error('后端返回体不是对象');
          return j;
        });
      }).then(function (j) {
        var st = String(j.status || '');
        _lib.pullStatus = pullDoneText(j);
        _lib.pullNotice = String(j.notice || '');
        _lib.pullError = st === 'error';
        if (st !== 'running') {
          _lib.pullRunning = false;
          if (_lib.pullWatch) { clearInterval(_lib.pullWatch); _lib.pullWatch = null; }
          // 真的入库了才刷新列表（空结果不必打扰）
          if (Number(j.ingested) > 0) {
            _lib.page = 1;
            loadPapers();
          }
        }
        paintPull();
      }).catch(function (err) {
        _lib.pullError = true;
        _lib.pullStatus = '读不到拉取进度：' + ((err && err.message) || String(err));
        paintPull();
      });
    }, 1500);
  }

  function _fmtElapsed(s) {
    var n = Number(s);
    if (!isFinite(n) || n <= 0) return '';
    if (n < 60) return n + 's';
    return Math.floor(n / 60) + 'm' + String(n % 60).padStart(2, '0') + 's';
  }

  function startImport() {
    var e = _importEls();
    var folder = String((e.input && e.input.value) || _lib.importFolder || '').trim();
    if (!folder) {
      _lib.importError = true;
      _lib.importStatus = '先填一个放着 PDF 的文件夹的绝对路径。';
      paintImport();
      return;
    }
    _lib.importFolder = folder;
    _lib.importError = false;
    _lib.importStatus = '正在扫描文件夹…';
    _lib.importRunning = true;
    paintImport();

    fetchJson('/onboarding/index', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ folder: folder }),
    }).then(function (d) {
      // 判据看 body.status：这个端点失败时也是 HTTP 200
      if (!d || d.status !== 'ok') {
        throw new Error(String((d && d.error) || '后端没给出失败原因'));
      }
      _lib.importStatus = '找到 ' + String(d.total == null ? '?' : d.total) + ' 个 PDF，开始索引…';
      paintImport();
      watchImport();
    }).catch(function (err) {
      var msg = String((err && err.message) || err);
      // ⚠ 2026-10-03 修：后端说「已有索引任务在跑」时，**启动其实没失败** ——
      //   真状态是「有一个作业正在跑」。原来这里无条件
      //   `_lib.importRunning = false`，把「正在跑」改写成了「没在跑」，
      //   连带把「取消」按钮点亮（见 paintImport）——
      //   用户照着点，会真的取消掉一次正常进行中的索引。
      //   ⇒ 这一支**不改 running 状态**，只说明情况，并接上看板。
      if (/已有索引任务在跑/.test(msg)) {
        _lib.importRunning = true;
        _lib.importError = false;
        _lib.importStatus = '已有一个索引任务在跑（这次没有重复启动）';
        paintImport();
        watchImport();
        return;
      }
      _lib.importRunning = false;
      _lib.importError = true;
      // fetchJson 已经把后端的 error 原文放进 err.message 了，直接用，
      // 不要再套一层 failText（会变成「启动失败：索引失败：…」这种叠词）
      _lib.importStatus = '启动失败：' + msg;
      paintImport();
    });
  }

  function cancelImport() {
    fetchJson('/onboarding/index-cancel', { method: 'POST' })
      .then(function (d) {
        if (!d || d.status !== 'ok') {
          // 后端原文是「没有在跑的任务」—— 透传，不要自己编
          throw new Error(String((d && d.error) || '后端没给出失败原因'));
        }
        _lib.importStatus = '已请求取消。';
        paintImport();
      })
      .catch(function (err) {
        _lib.importError = true;
        // ⚠ 这里**不能**写 '取消失败：' + failText('取消索引', err) ——
        //    failText 本身已经拼成「取消索引失败：<原因>」，外面再套一层
        //    就是「取消失败：取消索引失败：没有在跑的任务」这种叠词。
        //    startImport 那处已经踩过一次，这里是同一个坑的第二次。
        //    直接用 err.message：后端原文已经在里面了（上一行 throw 出来的）。
        _lib.importStatus = '取消失败：' + ((err && err.message) || String(err));
        paintImport();
      });
  }

  /**
   * 一次索引作业结束时，**该怎么跟用户说**。
   *
   * 抽成纯函数（不碰 DOM、不读 _lib）是因为这是本项目最贵的一个教训：
   * 原来这段逻辑内联在 watchImport 里，判据只能对源码做正则匹配，
   * 改坏了一行也没人知道。现在可以直接喂三种输入、看真实输出：
   *   · 0 失败   → ✅ 成功 N
   *   · 有失败   → ⚠️ 必须出现失败数与**文件名**
   *   · 后端没给 indexed（老后端）→ 退回 done-errors，且仍不许显示 ✅
   *
   * ⚠ 绝不能因为 `status === 'done'` 就显示 ✅：后端的 `done` 是
   *   **尝试数**，失败的文件也 +1 ⇒ 全部失败时它照样是 N/N。
   *   判据只看 `errors`。
   */
  function importDoneText(j) {
    var st = String(j.status || '');
    var errs = Number(j.errors) > 0 ? Number(j.errors) : 0;
    var total = Number(j.total) || 0;
    var done = Number(j.done) || 0;
    // indexed 是「真正可被检索的文件数」。老后端没这个键 ⇒ 用
    // done-errors 近似（那是旧代码自己算 success 的同一个式子）。
    var indexed = (j.indexed === undefined || j.indexed === null)
      ? Math.max(0, done - errs) : Number(j.indexed) || 0;
    var pct = total > 0 ? '（已处理 ' + done + '/' + total + '）' : '';
    var el = _fmtElapsed(j.elapsed_s);
    var head = errs > 0 ? '⚠️ 索引部分失败' : '✅ 索引完成';

    if (errs <= 0) {
      return {
        error: false,
        text: head + ' ' + (total > 0 ? '（已入库 ' + indexed + '/' + total + '）' : '') +
          (el ? '，用时 ' + el : '') + '。点「刷新」查看新论文。'
      };
    }

    // 失败明细逐条列出来（后端已截断，这里只显示前 3 条免得刷屏）
    var fails = Array.isArray(j.failures) ? j.failures : [];
    var lines = [];
    for (var i = 0; i < fails.length && i < 3; i++) {
      var f = fails[i] || {};
      lines.push('· ' + String(f.file || '(未知名)') + '：' + String(f.reason || '后端未给原因'));
    }
    if (fails.length > 3) lines.push('…另外 ' + (fails.length - 3) + ' 个，详见后端 /onboarding/index-progress');
    if (!lines.length) lines.push('· 后端没给失败明细（老版本），只知道有 ' + errs + ' 个没进去');
    return {
      error: true,
      text: head + '：已入库 ' + indexed + ' 篇' +
        (total > 0 ? '（已处理 ' + done + '/' + total + '）' : '') +
        '，失败 ' + errs + ' 篇' + (el ? '，用时 ' + el : '') + '。\n' +
        lines.join('\n') + '\n这些文件提问检索不到（多半是扫描件，需先 OCR）。' +
        '已入库的部分照常可用，点「刷新」查看。'
    };
  }

  function watchImport() {
    if (_lib.importWatch) clearInterval(_lib.importWatch);
    _lib.importWatch = setInterval(function () {
      // ⚠️ 这里**刻意不用 fetchJson**。
      //    fetchJson 有一句 `if (data.status === 'error') throw` ——
      //    那对列表类端点是对的（后端用 status 字段当 API 错误信封），
      //    但 /onboarding/index-progress 的 `status` 是**索引作业本身的状态**，
      //    作业失败时它**恰恰就是 'error'**，而真正的失败原因在 `job.error` 里。
      //    走 fetchJson 的话，那句 throw 会在我们读到 job.error **之前**
      //    就把响应扔掉，于是用户只会看到「读不到索引进度」，
      //    索引失败的真实原因反而被吞掉 —— 这正是本项目反复吃过亏的那一类。
      fetch('/onboarding/index-progress').then(function (r) {
        return r.json().catch(function () { return null; }).then(function (j) {
          if (!r.ok) throw new Error('HTTP ' + r.status);
          if (!j || typeof j !== 'object') throw new Error('后端返回体不是对象');
          return j;
        });
      }).then(function (j) {
          var st = String(j.status || '');
          // ⚠ `done` 是后端的**尝试数**（失败的文件也 +1），不是成功数。
          //   印成「（N/M）」而不写「已处理」，等于把尝试数说成完成数。
          var pct = (Number(j.total) > 0)
            ? '（已处理 ' + Number(j.done) + '/' + Number(j.total) + '）' : '';
          var cur = j.current ? '：' + String(j.current) : '';
          var el = _fmtElapsed(j.elapsed_s);
          var errs = Number(j.errors) > 0 ? ' · 失败 ' + Number(j.errors) : '';

          if (st === 'running') {
            _lib.importStatus = '索引中 ' + pct + cur + (el ? ' · 已用 ' + el : '') + errs;
            _lib.importError = Number(j.errors) > 0;
          } else if (st === 'ok' || st === 'done' || st === 'success') {
            stopImportWatch();
            _lib.importRunning = false;
            // ⚠ 这里原来无条件 `_lib.importError = false`，于是**哪怕有
            //   失败也用 ✅ 成功样式**（`errs` 拼在文案里、样式却是绿的）。
            //   判据与文案都交给 importDoneText 一处算，避免两处各算一半。
            var fin = importDoneText(j);
            _lib.importError = fin.error;
            _lib.importStatus = fin.text;
            loadStats();
            loadLibrary('import-done');
          } else if (st === 'error') {
            stopImportWatch();
            _lib.importRunning = false;
            _lib.importError = true;
            // 后端专门给了 error 字段（onboarding.py 的 job.error），
            // 原来前端只显示裸英文 status，用户只看到 "error"
            _lib.importStatus = '❌ 索引失败：' +
              String(j.error || '后端未提供失败原因') + pct + (el ? ' · 已用 ' + el : '');
          } else if (st === 'cancelled') {
            stopImportWatch();
            _lib.importRunning = false;
            _lib.importError = false;
            _lib.importStatus = '已取消 ' + pct + (el ? ' · 已用 ' + el : '');
          } else if (st === 'idle') {
            // ⚠ 2026-10-03 修：后端进程重启后 `JOB` 回到 `idle`
            //   （`onboarding.py:79`）。此时**没有任何作业在跑**，
            //   但原来这一支既不停表、也不清 `importRunning`
            //   ⇒ 「取消」按钮恒亮，在声称「有东西可取消」。
            //   文案本身是诚实的（就写着 idle），骗人的是那个按钮。
            stopImportWatch();
            _lib.importRunning = false;
            _lib.importError = false;
            _lib.importStatus = '索引状态：idle（后端已重启，没有作业在跑）';
          } else {
            // 状态不认识就是不认识 —— 不猜它是成功还是失败
            _lib.importStatus = '索引状态：' + (st || '(后端没给 status)');
          }
          paintImport();
        })
        .catch(function (err) {
          // 轮询本身失败 ≠ 索引失败，如实说「读不到进度」，不要谎报。
          // 同 cancelImport：不用 failText（它自带「查询进度失败：」），
          // 否则会拼成「读不到索引进度：查询进度失败：…」。
          _lib.importError = true;
          _lib.importStatus = '读不到索引进度：' + ((err && err.message) || String(err));
          paintImport();
        });
    }, 1000);
  }

  function stopImportWatch() {
    if (_lib.importWatch) {
      clearInterval(_lib.importWatch);
      _lib.importWatch = null;
    }
  }

  function fmtBytes(n) {
    var v = Number(n);
    if (!isFinite(v) || v <= 0) return '—';
    if (v < 1024) return v + ' B';
    if (v < 1024 * 1024) return (v / 1024).toFixed(1) + ' KB';
    // ⚖⚠ 2026-10-23 加一档 **GB**（1 GiB 以上）：
    //   原来最大只到 MB ⇒ 论文库这个体量会被写成「32,520.2 MB」
    //   ⇒ ⇒ 用户**一眼看不出**「主库 4.3 GB / 实占 30.3 GB」那个 7 倍关系
    //   ⇒ ⇒ 目标说的「界面上要让人**一眼看清**」就落空了。
    // ⚖ 阈值用 1 GiB（1024³）⇒ 与既有 KB / MB 那两档的进位口径一致
    //   （都是 1024 进位）⇒ 不引入第二套单位口径。
    if (v < 1024 * 1024 * 1024) return (v / 1024 / 1024).toFixed(1) + ' MB';
    return (v / 1024 / 1024 / 1024).toFixed(1) + ' GB';
  }

  function renderCountHtml(lib) {
    var total = Number(lib.total) || 0;
    var limit = Number(lib.limit) || 20;
    if (lib.loading && !lib.count) return '正在读取…';
    if (!total) return '—';
    var from = (Number(lib.page) || 0) * limit + 1;
    // ⚠ 必须钳到 total：翻页请求发出后**这一帧**的 count 还是上一页的，
    //   而 page 已经是新值。实测（total=35 / limit=20 / page=1 / count=20）
    //   计数行会说「第 21–**40** 篇 / 共 35 篇」—— 末页越界，
    //   而且同一屏幕的页码器（有 Math.min）显示 21–35，两行自相矛盾。
    //   真值 1 帧后才会对，但用户先读到的是错的那一帧。
    var to = Math.min(total, from + lib.count - 1);
    var out = '第 ' + from + '–' + to + ' 篇 / 共 ' + total + ' 篇' +
      (lib.loading ? ' <span class="papers-count-loading" title="正在读取新的一页，下面的数字以刷新后为准">（刷新中）</span>' : '');
    // ⚠ 2026-10-02：后端 `GET /api/papers` 多了 `match` 字段
    //   （None / "exact" / "relaxed"）。精确路一条都拿不到时它会改用
    //   高召回那一路（切块 + 前缀通配），真实库实测「自然语言问题」档
    //   从 4/4 空手变成 1/4。
    //
    //   **静默放宽比搜不到更坏**：用户看到 5 篇结果会以为这就是精确匹配，
    //   而论文库里几乎只写「扩散模型」、他打的是「扩散模型可控生成」。
    //   所以必须说出来，而且要说清「这批是放宽后的相关结果」。
    if (lib.match === 'relaxed') {
      out += ' <span class="papers-match-relaxed" ' +
        'title="没找到完全匹配的查询，已放宽为相关段落 —— 这些论文里没有写全你的整句">≈ 已放宽</span>';
    }
    // ⚠ 2026-10-04：后端多了第四档 `"or"`。拉丁词级 OR 回退后的口径 ——
    //   **和「已放宽」不是一回事**，文案不能混用：
    //     relaxed = 换了一条更宽的检索路（切块 + 前缀通配）
    //     or      = 同一路，只是这批里没有一篇同时含你打的全部词
    //   真实库实测 `graph neural network`：OR 796 篇 vs 短语 33 篇，
    //   差的 763 篇只是**各含一个词**（含 graph 的 / 含 neural 的 / 含 network 的）。
    //   标成「精确匹配」时界面一个字都不显示，用户以为这就是全部。
    if (lib.match === 'or') {
      out += ' <span class="papers-match-or" ' +
        'title="没找到把你这几个词连在一起写的论文，下面是每个词分别命中的结果 —— ' +
        '换个说法或只留一个词会更准">≈ OR 匹配 · ' + total + ' 篇</span>';
    }
    // ⚠ 2026-10-02：后端多了 `zh_bridge`（本次把哪些中文词换成了英文去检索）。
    //   论文库几乎全是英文，用户打中文时会额外发一条英文支路
    //   （实测「注意力机制」原本只命中 5 篇，接桥接后 38 篇）。
    //   **这一条和「已放宽」是同一类义务**：都是「我们悄悄替你做了一件事」。
    //   项目规则第 2 条就是「改写必须可追溯」（联网检索那条路每条结果都带
    //   query_rewritten_from）。不说的后果很具体：用户搜「注意力机制」，
    //   回来一堆英文标题的论文，而界面**零解释**地看上去像库有问题。
    if (lib.zh_bridge) {
      out += ' <span class="papers-zh-bridge" title="论文库几乎全是英文，' +
        '所以把你输入里的中文术语换成了英文一起检索，原查询仍然保留">' +
        '已按英文检索：' + esc(lib.zh_bridge) + '</span>';
    }
    return out;
  }

  function renderScoreInfoHtml(lib) {
    if (effectiveSort(lib) !== 'score') return '';
    if (lib.loading) return '<div class="papers-note papers-score-summary">正在读取评分统计…</div>';
    var data = lib.listData || {};
    var coverage = data.score_coverage;
    var valid = coverage && Number.isInteger(coverage.total) && coverage.total >= 0 &&
      Number.isInteger(coverage.scored) && coverage.scored >= 0 && coverage.scored <= coverage.total;
    var text = valid ? '全库可读评分 ' + coverage.scored + ' / ' + coverage.total + ' 篇' +
      (coverage.total ? '（' + (100 * coverage.scored / coverage.total).toFixed(1) + '%）' : '') : '全库评分覆盖率未知';
    text += data.score_order === 'scale_groups_v1'
      ? '。按分制分组：0–1 在前，十分制在后；各档内按数值降序。分制不明只列出，不参与排名。'
      : '。评分排序规则未确认，不能据此比较不同分制。';
    return '<div class="papers-note papers-score-summary">' + esc(text) + '</div>';
  }

  // ── 「研究相关名次」（2026-10-19）────────────────────────────────
  //
  // ⚖⚠ 这一档排的是「相对**我的研究方向**的名次」，口径写死在
  // ⚖   `core/research_rank.py`（CLI 打分榜与论文库共用**同一份**定义）。
  // ⚖ 前端这里**只改说法**（中文），⛔ 不改判定 ——
  // ⚖ 抄一份公式必然漂移（本项目记过不止一次「同一个概念散在两处」）。
  //
  // ⚖ 下面四个都是**纯函数** ⇒ 判据能直接喂输入看真实输出，
  // ⚖ 而不是去正则匹配卡片模板（改坏了一行也没人知道）。

  /** venue 那一轴的中文说法。词表与后端 `VENUE_WEIGHT` 的档位对齐。 */
  function researchVenueLabel(level) {
    if (level === 'official') return 'venue 官方收录';
    if (level === 'self_reported') return 'venue 作者自述';
    if (level === 'unknown') return 'venue 无信号';
    return 'venue 无记录';
  }

  /** 证据档那一轴的中文说法。词表与后端 `BASIS_WEIGHT` 的档位对齐。 */
  function researchBasisLabel(basis) {
    if (basis === 'fulltext') return '读过正文';
    if (basis === 'abstract') return '只有摘要';
    if (basis === 'metadata') return '只有元数据';
    return '证据档未知';
  }

  function researchWeight(w) {
    var n = Number(w);
    if (!isFinite(n)) return '—';
    return n.toFixed(2);
  }

  /**
   * 千分位：真库的名次号动辄几千（最大同分组 **6,137 篇**），
   * 「6137」和「6,137」读起来是两种难度。
   * ⚠ 不许用 `toLocaleString` —— 它按**运行环境的 locale** 加分隔符，
   * ⚖ 同一份代码在别的机器上会渲染出不同的字符串（判据会飘）。
   */
  function researchNum(n) {
    var v = Number(n);
    if (!isFinite(v)) return String(n == null ? '' : n);
    var neg = v < 0;
    var s = String(Math.abs(Math.round(v)));
    var out = '';
    for (var i = 0; i < s.length; i++) {
      if (i > 0 && (s.length - i) % 3 === 0) out += ',';
      out += s.charAt(i);
    }
    return (neg ? '-' : '') + out;
  }

  /**
   * 名次徽标：`第 N 名（同分 M 篇）`。
   *
   * ⚠⚠ **同分组大小必须一起显示**。真库实测最大同分组 **6,137 篇**
   * ⚖ （分值都是 0.4）⇒ 只写「第 3,388 名」会让人以为那是个精确位置，
   * ⚖ 而它其实与另外 6,136 篇**并列**。
   * ⚖ 界面上的诚实说法是「并列规模可见」，⛔ 不是「名次号更精确」。
   */
  function researchRankBadgeText(r) {
    if (!r || typeof r !== 'object') return '';
    if (r.rank === null || r.rank === undefined) return '未参与排名';
    var t = '第 ' + researchNum(r.rank) + ' 名';
    if (Number(r.tied) > 1) t += '（同分 ' + researchNum(r.tied) + ' 篇）';
    return t;
  }

  /**
   * 名次来源：**逐项**说清三个轴各给了多少。
   *
   * ⚖ 用户要的是「逐项显示名次来源」⇒ 不能只给一个名次号。
   * ⚖ 三轴 = 标签匹配度 / venue 证据强度 / 证据档（后端各给一个权重）。
   *
   * ⚠ 「缺信号 ≠ 0 分」在界面上**必须**说得不一样：
   * ⚖ `rank == null` ⇒ 这篇**没有**相关性信号（没贴 task/method 标签），
   * ⚖ 它的 venue 与证据档再高也**排不出名次** ⇒ 沉底但不丢。
   */
  function researchRankSourceText(r) {
    if (!r || typeof r !== 'object') return '';
    var parts = [];
    var m = Array.isArray(r.matched_tags) ? r.matched_tags : [];
    var n = Number(r.focus_size) || 0;
    // ⚖⚠ 2026-10-21：**相关性信号是哪来的**（`tag_source`）。
    //   `label` = 人工标签 · `mention` = 文本提及（弱信号）· 别的 = 没有信号。
    //   ⛔ 不许把「提及」渲染成「标签」—— 那是把没打标签的说成打了标签。
    var src = r.tag_source || 'label';
    if (r.rank === null || r.rank === undefined) {
      if (r.tag_score === null || r.tag_score === undefined) {
        parts.push('没有 task/method 标签，标题/摘要里也没有关注方向 ⇒ 没有相关性信号，未参与排名');
      } else {
        parts.push('标签测过了但一条没中 ⇒ 没有相关性信号，未参与排名');
      }
    } else if (src === 'mention') {
      // ⚖ 折算系数**由后端下发**（`mention_discount`）⇒ 前端不硬编码。
      var d = Number(r.mention_discount);
      parts.push('文本提及 ' + m.length + (n ? '/' + n : '') +
        (m.length ? '（' + m.join('、') + '）' : '（一条没中）') +
        '（无人工标签' + (isFinite(d) ? '，按 ' + Math.round(d * 100) + '% 折算' : '') + '）');
      parts.push(researchVenueLabel(r.venue_level) + ' ' + researchWeight(r.venue_weight));
      parts.push(researchBasisLabel(r.basis) + ' ' + researchWeight(r.basis_weight));
    } else {
      // ⚖⚠⚖ 2026-10-21（第十九轮）：**「提及」不是「标签」** ⇒ 界面不许混为一谈。
      //   ⚖ 后端已用 `tag_source` 三态说了来源（`label` / `mention` / `none`），
      //   折算系数也**由后端下发**（`mention_discount`，实测严格精确率 82.65% ⇒ 0.83）
      //   ⇒ ⇒ 前端**不许**自己编另一个数（两个数漂了，界面就在骗人）。
      //   ⚖ 之前这里**不管来源**一律说「标签 N/13」⇒ ⇒ 「文本提及」被说成「标签命中」
      //   ⇒ ⇒ 弱信号冒充强信号（判据 `papers_rank_honesty` 4 条红当场抓住）。
      var 提及 = r.tag_source === 'mention';
      if (提及) {
        // ⚖ 提及命中的词：优先用后端给的 `mention_labels`（它才是提及的那一批）
        var ml = (Array.isArray(r.mention_labels) && r.mention_labels.length)
          ? r.mention_labels : m;
        var 折 = Number(r.mention_discount);
        var 折字 = Number.isFinite(折) && 折 > 0
          ? Math.round(折 * 100) + '%' : '折算系数没拿到';
        parts.push('文本提及 ' + ml.length + (n ? '/' + n : '') +
          (ml.length ? '（' + ml.join('、') + '）' : '（一条没中）') +
          '：这篇无人工标签，按 ' + 折字 + ' 折算');
      } else {
        parts.push('标签 ' + m.length + (n ? '/' + n : '') +
          (m.length ? '（' + m.join('、') + '）' : '（一条没中）'));
      }
      parts.push(researchVenueLabel(r.venue_level) + ' ' + researchWeight(r.venue_weight));
      parts.push(researchBasisLabel(r.basis) + ' ' + researchWeight(r.basis_weight));
    }
    return '名次来源：' + parts.join(' · ');
  }

  /**
   * 这一档的总览行：**名次是怎么算的**。
   *
   * ⚠⚠ **名次号很粗这件事必须写在界面上**。真库实测：
   * ⚖ 18,886 篇候选里 15,236 篇有名次，却只有 **32 个不同分值**，
   * ⚖ 最大同分组 **6,137 篇** ⇒ 「第 3,388 名」远不如「同分 6,137 篇」有信息量。
   */
  function renderResearchInfoHtml(lib) {
    if (effectiveSort(lib) !== 'research') return '';
    var data = (lib && lib.listData) || {};
    var s = data.research_rank;
    if (!s || typeof s !== 'object') return '';
    var focus = Array.isArray(data.research_focus) ? data.research_focus : [];
    // ⚖⚠⚖ 2026-10-21（第十九轮）：**轴的名字由后端下发**（`s.basis_axis_label`）
    //   ⇒ 前端**不许**硬写「正文档」/「证据档」。
    //   ⚖ 起因（真实事故）：名次那一轴换过（证据档 → 正文档）⇒
    //   而这里**硬写**着「0.15×证据档」⇒ ⇒ 换轴时忘了改前端
    //   ⇒ ⇒ **界面说的名字与算的轴不是一回事**
    //   ⇒ ⇒ 判据 `papers_rank_honesty.test.mjs` 的 6 条红当场抓住。
    //   ⇒ ⇒ 纪律：**同一个事实只许有一个测量点**（后端 `core/research_rank.BASIS_AXIS`）。
    //   ⚖ 拿不到 ⇒ **不猜**：如实说「轴名没拿到」。
    var 轴名 = (s && typeof s.basis_axis_label === 'string' && s.basis_axis_label)
      ? s.basis_axis_label : '轴名没拿到';
    var text = '名次口径：0.60×标签匹配 + 0.25×venue 证据强度 + 0.15×' + 轴名 + '。' +
      '候选 ' + researchNum(s.candidates) + ' 篇里 ' + researchNum(s.ranked) +
      ' 篇有相关性信号可排名，' + researchNum(s.unranked) + ' 篇没有（沉底但不丢）。';
    // ⚖⚠ 2026-10-21 第十一轮：那一轴**换成正文档**（按块数现算）
    //   ⇒ 与卡片上的「读了正文 / 只有摘要」徽章**同源** ⇒
    //   不会再出现「徽章说只有摘要、名次说读过正文」（换轴前真库有 7 篇打架）。
    // ⚖⚠ 换轴不是零影响：改 11 篇的分数 ⇒ 90.27% 的名次号、83.85% 的位置变，
    //   44,540 对论文的先后被调换 ⇒ 名次号整体平移（下面那句已说明）。
    // ⚖⚠ 2026-10-21：**没有人工标签**的论文走**文本提及**信号
    //   （标题/摘要里出现了关注方向的检索式词）⇒ 它是**弱信号**：
    //   实测在 7,506 篇非关注论文上假阳性率 6.83%、严格精确率 82.65%
    //   ⇒ 按 83% 折算，且界面上明说「无人工标签」。
    //   ⚖ 覆盖只有 3,650 篇里的 388 篇（10.6%）⇒ 其余仍没有相关性信号。
    // ⚠⚠ 2026-10-20 第十轮：名次号是**累计计数**（永远成立，与分值组数无关）。
    //   真库实测（zju-53，18,962 篇）：改 11 篇的分数（0.058%）
    //   ⇒ 13,822 篇（90.27%）的**名次号**变了、12,839 篇（83.85%）的**位置**变了、
    //     44,540 对论文的先后被调换
    //   ⇒ 因为名次分只有 32 个取值、最大同分组 6,137 篇 ⇒ 一篇改分就能跨过整组。
    //   ⇒ 「第 3,388 名」**不是**永久位置 ⇒ 界面不说清楚，用户只会以为名次乱跳是 bug。
    text += '名次号是累计计数：库里任何一篇的分数变了，它后面所有论文的名次号都会平移 ⇒ 名次号不是稳定位置。';
    if (s.distinct_scores) {
      text += '名次分只有 ' + researchNum(s.distinct_scores) + ' 个不同取值';
      if (Number(s.largest_tie) > 1) {
        text += '，最大同分组 ' + researchNum(s.largest_tie) + ' 篇';
      }
      text += ' ⇒ 名次号很粗，要看每张卡片的逐项来源。';
      // ⚖ 同一组里**分不出先后**（后端 ORDER BY 是 `p.added_at DESC, p.id ASC`）
      //   ⇒ 顺序按**入库时间** ⇒ 不说清楚，用户会以为那是分值排出来的。
      if (Number(s.largest_tie) > 1) {
        text += '同分的 ' + researchNum(s.largest_tie) + ' 篇之间按入库时间排（分值一样，分不出先后）。';
      }
    }
    if (focus.length) {
      text += '关注方向 ' + focus.length + ' 个：' + focus.join('、');
    }
    return '<div class="papers-note">' + esc(text) + '</div>';
  }

  // ─────────────────────────────────────────────────────────────
  // 命中块（2026-10-19）：搜到了**哪一段**
  // ─────────────────────────────────────────────────────────────
  //
  // ⚠ 为什么要做这一块：面板原来只给**篇级**的 `MIN(f.rank)`，
  //   用户看到「搜到了这篇」，看不到「**是哪一段**命中、在哪一节、为什么」。
  // ⚠ 而实测（真库 6.5 GB）面板 FTS 腿「每篇的最佳命中块」里
  //   **22.1% 是参考文献条目** ⇒ 每 5 篇就有 1 篇给用户看一条文献清单。
  // ⚖ 后端已把参考文献段排除，这一段负责把**剩下的那块**如实显示出来。

  /** 命中块类别的中文标签。 */
  function hitKindLabel(kind) {
    switch (String(kind || '')) {
      case 'body': return '正文';
      case 'math': return '公式区';
      // ⚠⚠ 2026-10-22 第三十二轮（D16）：旧的 `short` 一档**拆成两档**。
      //   老标签把「整块就是一行标题」与「太短（< 40 字）」混在一起
      //   ⇒ 一律说「标题碎片」⇒ 表格残片/公式残骸/模板占位**全被说成标题**
      //   ⇒ 分类是假的（真库实测：那 14,018 块里 99.5% 是残片）。
      case 'heading': return '标题碎片';
      case 'debris': return '残片';
      case 'reference': return '参考文献';
      case 'empty': return '空块';
      default: return '未标注';
    }
  }

  /** 命中块类别**能不能直接读下去、能直接引用**。 */
  function hitKindReadable(kind) {
    return String(kind || '') === 'body';
  }

  // ⚠⚠ **分类 ≠ 判决**（2026-10-21 第十三轮实测后改的，
  //   ⚠⚠ **2026-10-21 第十九轮复原**：这两段被 `dee51bec`（第十五轮接拉取进度）
  //   整段覆盖掉了 ⇒ 界面「不能直接引用」又回到**按分类说** ⇒ 那个假话回来了。
  //   判据 `app/frontend/tests/papers_hit_quotable.test.mjs` 当场变红。）
  //
  // ⚖ `hitKindReadable(kind)` 问的是「这个块的**分类**是不是正文」。
  // ⚖⚠ **那不是「能不能引用」**：分类是**事实**（这一段确实含公式区标记），
  //   而「能不能引用」是**判决**（用户读它一眼，能不能直接抄进稿子）。
  //   ⚖ D14 实测（真库 1,091,555 块）：全库含 C0 控制字符的块 **87,049（7.97%）**，
  //     而以 `\x00` 开头的 407 块里 **401 块（98.5%）剥掉标记后是正常散文**
  //     ⇒ 「含公式区」**不等于**「读不下去」。
  //   ⚖ 面板腿实测（真库 · 6 条查询 × 20 张卡片 = 101 张）：
  //     **8 张（7.92%）**的命中块被标成「公式区」⇒ 界面照着分类说
  //     「这一段是公式区，**不能直接引用**」⇒ 而那 8 段剥掉标记后**全是散文**
  //     ⇒ **那句话是假的**。
  //
  // ⚖⇒ 判决由**后端**给（`hit.quotable`，按「剥掉抽取标记后的内容」判，
  //   与聊天腿**同一把尺子**）⇒ 前端**不许**再拿分类当判决。
  //
  // ⚠ 老形状（没有 `quotable` 字段）⇒ 回落到「分类是正文」⇒ 与旧行为一致。
  function hitQuotable(hit) {
    var h = (hit && typeof hit === 'object') ? hit : null;
    if (!h) return false;
    if (typeof h.quotable === 'boolean') return h.quotable;
    return hitKindReadable(String(h.kind || ''));
  }

  /**
   * 「分类不是正文、但判决说可以引用」的命中，**如实**怎么说明。
   *
   * ⚖⚠ **不许**在这里说「不能直接引用」—— 那正是这段代码要修的那句假话。
   * ⚖ 只说**两件真事**：① 它属于哪一类（标签已经写了）② 正文能不能用。
   */
  function hitQuotableNote(kind) {
    switch (String(kind || '')) {
      case 'math':
        // ⚖ 实测样本：`We study the problem of self-improving a coding agent's own…`
        //   ⇒ 标记剥掉之后，它就是一段**正常的散文**。
        return '这一段含公式区标记，标记已去掉后正文可以引用。';
      default:
        return '这一段不是正文分类，但正文可以引用。';
    }
  }

  /**
   * 欠账面板「向量缺口」那一行的文案（**纯函数** ⇒ 判据能真执行它）。
   *
   * ⚖⚠ 2026-10-22（第十六轮）：**分档报** —— 一个总数说不了「后果」。
   *   真库实测：**329 篇一条向量都没有**（⇒ 概念级检索**完全召不回**它们）
   *   vs **10,267 篇缺一部分**（⇒ 只召不回那几块）⇒ 两件事的处理方式完全不同
   *   ⇒ ⇒ 「129,356 块 / 10,596 篇」这个总数**掩盖了**那 329 篇。
   *
   * ⚖ 三条不许（与本文件其它渲染函数同一套口径）：
   * 1. ⛔ **档位与口径都由后端给**（`states`）⇒ 前端不自己数块、不自己归类；
   * 2. ⛔ **「量不到」不许渲染成 0**（`blocks == null` ⇒ 写「量不到」）；
   * 3. ⚖ **零篇的那一档不显示**（`none: 0` 不占地方 ⇒ 但**不许**因此
   *    把「一条向量都没有」这件事藏起来 ⇒ 所以只在**非零**时显示，
   *    而「量不到」永远显示）。
   *
   * ⚖⚠ **每档都要把「后果」说出来**（2026-10-22 与 `papers_debts.test.mjs` 对齐）：
   *   「一条向量都没有」⇒ **整篇召不回**；「缺一部分」⇒ **只召不回那部分**
   *   ⇒ 光有档名，用户还是不知道该慌到什么程度。
   */
  function vectorGapText(vec) {
    var v = (vec && typeof vec === 'object') ? vec : null;
    if (!v || v.blocks == null) return '量不到';
    var txt = researchNum(v.blocks) + ' 块 / ' + researchNum(v.papers) + ' 篇'
      + '（共 ' + researchNum(v.of_blocks) + ' 块 / '
      + researchNum(v.of_papers) + ' 篇）';
    // ⚖⚠ **D31（2026-10-22）：毛缺口与「真正的欠账」不是一个数** ⇒
    //   把能还的那部分**单独说出来**，并说清另一部分**按策略不补**（不是欠账）。
    //   ⚖⚠ 判据 `papers_vector_gap_states.test.mjs` 把三档的措辞**钉死**了
    //   ⇒ ⇒ 这里只**追加**，一个字都不动原来那三档 ⇒
    //   ⇒ 老后端没有这两个字段 ⇒ 整段不出现 ⇒ **不崩、不编数**。
    //   ⚖ 零缺口时不追加（没有要解释的东西 ⇒ 别制造噪声）。
    if (Number(v.blocks) > 0 && v.fillable_blocks != null) {
      txt += ' · 真正该补而没补 ' + researchNum(v.fillable_blocks) + ' 块 / '
        + researchNum(v.fillable_papers) + ' 篇';
      if (Number(v.unfillable_blocks) > 0) {
        txt += ' · 另有 ' + researchNum(v.unfillable_blocks) + ' 块 / '
          + researchNum(v.unfillable_papers) + ' 篇在参考文献小节（按策略不补，不是欠账）';
      }
    }
    var s = v.states;
    if (s && typeof s === 'object') {
      var parts = [];
      if (s.none) {
        parts.push('一条向量都没有 ' + researchNum(s.none) + ' 篇（整篇召不回）');
      }
      if (s.partial) {
        parts.push('缺一部分 ' + researchNum(s.partial) + ' 篇（只召不回那部分）');
      }
      if (s.ok) parts.push('向量齐 ' + researchNum(s.ok) + ' 篇');
      if (parts.length) txt += ' · ' + parts.join(' · ');
    }
    return txt;
  }


  /** 匹配档位 → 人话。「为什么是这个结果」的第一层。 */
  function hitModeLabel(mode) {
    switch (String(mode || '')) {
      case 'exact': return '精确短语';
      case 'or': return '词级 OR（这些论文没同时写全你的词）';
      case 'relaxed': return '已放宽（换了一条更宽的检索路）';
      default: return '未标注档位';
    }
  }

  /** 出处：「3. Method · 第 12 段」。 */
  function hitWhereText(hit) {
    var h = (hit && typeof hit === 'object') ? hit : {};
    var bits = [];
    var sec = String(h.section || '').trim();
    bits.push(sec || '未标注小节');
    if (h.seq != null && h.seq !== '') {
      bits.push('第 ' + (Number(h.seq) + 1) + ' 段');
    }
    return bits.join(' · ');
  }

  /**
   * 分数：BM25 原始值 + 一句「怎么看它」。
   * ⚠ BM25 是**负数**，越负越靠前 —— 不解释的话用户看不懂。
   */
  function hitScoreText(hit) {
    var h = (hit && typeof hit === 'object') ? hit : {};
    if (h.rank == null || typeof h.rank === 'boolean' || isNaN(Number(h.rank))) {
      return '分数不可用';
    }
    return 'BM25 ' + (Math.round(Number(h.rank) * 100) / 100) + '（越负越靠前）';
  }

  /**
   * 「为什么是这个分数」那一行。
   * ⚖ 答三件事：**怎么匹配的**（档位）、**哪些词命中了**（引擎给的）、
   * ⚖ **这篇命中了多少块**（一个数说明命中是宽是窄）。
   */
  function hitWhyText(hit, mode) {
    var h = (hit && typeof hit === 'object') ? hit : {};
    var bits = [hitModeLabel(mode)];
    var terms = Array.isArray(h.terms) ? h.terms : [];
    if (terms.length) {
      bits.push('命中词 ' + terms.join('、'));
    }
    if (h.n_hits != null && !isNaN(Number(h.n_hits))) {
      bits.push('本篇 ' + Number(h.n_hits) + ' 块命中');
    }
    return bits.join(' · ');
  }

  /**
   * 把命中段落里**命中词**标出来（`<mark>`）。
   * ⚠ 先在**原文**上定位、再逐段转义 —— 顺序反了就会被标签内容骗到。
   */
  function hitHighlightHtml(text, terms) {
    var s = String(text == null ? '' : text);
    var ts = (Array.isArray(terms) ? terms : [])
      .filter(function (t) { return t != null && String(t).trim(); })
      .map(function (t) { return String(t); })
      // 长词先找：短词会把长词切碎（"multi" 先命中，"multi agent" 就没了）
      .sort(function (a, b) { return b.length - a.length; });
    if (!s) return '';
    if (!ts.length) return esc(s);
    var lower = s.toLowerCase();
    var spans = [];
    for (var i = 0; i < ts.length; i++) {
      var needle = ts[i].toLowerCase();
      var from = 0;
      for (;;) {
        var at = lower.indexOf(needle, from);
        if (at < 0) break;
        var end = at + needle.length;
        var hit = false;
        for (var j = 0; j < spans.length; j++) {
          if (at < spans[j][1] && end > spans[j][0]) { hit = true; break; }
        }
        if (!hit) spans.push([at, end]);
        from = at + 1;
      }
    }
    if (!spans.length) return esc(s);
    spans.sort(function (a, b) { return a[0] - b[0]; });
    var out = '';
    var pos = 0;
    for (var k = 0; k < spans.length; k++) {
      out += esc(s.slice(pos, spans[k][0]));
      out += '<mark class="papers-hit-mark">' + esc(s.slice(spans[k][0], spans[k][1])) + '</mark>';
      pos = spans[k][1];
    }
    return out + esc(s.slice(pos));
  }

  /**
   * 命中段落的**摘录**：以第一个命中词为中心取一段。
   * ⚠ 不能从头截：命中词常常在段落中后段，从头截会把命中点切掉，
   * ⚖ 那就等于「显示了一段，但看不出为什么是它」。
   */
  function hitExcerpt(text, terms, width) {
    var s = String(text == null ? '' : text).replace(/\s+/g, ' ').trim();
    var w = Number(width) || 220;
    if (s.length <= w) return s;
    var ts = (Array.isArray(terms) ? terms : []).map(function (t) {
      return String(t == null ? '' : t).toLowerCase();
    }).filter(function (t) { return t; });
    var low = s.toLowerCase();
    var at = -1;
    for (var i = 0; i < ts.length && at < 0; i++) {
      at = low.indexOf(ts[i]);
    }
    if (at < 0) return s.slice(0, w) + '…';
    var start = Math.max(0, at - Math.floor(w / 3));
    var end = Math.min(s.length, start + w);
    start = Math.max(0, end - w);
    return (start > 0 ? '…' : '') + s.slice(start, end) + (end < s.length ? '…' : '');
  }

  /** 命中块整块渲染（卡片里那一段）。 */
  function renderHitHtml(hit, mode) {
    var h = (hit && typeof hit === 'object') ? hit : null;
    if (!h) return '';
    var kind = String(h.kind || 'body');
    var terms = Array.isArray(h.terms) ? h.terms : [];
    var excerpt = hitExcerpt(h.text, terms, 220);
    var html = '<div class="papers-hit papers-hit-' + esc(kind) + '">' +
      '<div class="papers-hit-head">' +
      '<span class="papers-hit-kind">' + esc(hitKindLabel(kind)) + '</span>' +
      '<span class="papers-hit-where">' + esc(hitWhereText(h)) + '</span>' +
      '<span class="papers-hit-score">' + esc(hitScoreText(h)) + '</span>' +
      '</div>' +
      '<div class="papers-hit-text">' + hitHighlightHtml(excerpt, terms) + '</div>';
    // ⚠ 非正文的命中：如实说「不能直接引用」，并给出**就近的可读正文**。
    // ⚠ 那段**不带分数** —— 分数是命中块自己的。
    // ⚠⚠ **这句话由「判决」驱动，不由「分类」驱动**（2026-10-21）：
    //   分类是事实（含公式区标记），判决才是「能不能直接引用」。
    //   ⚖ 实测：真库 101 张卡片里 8 张的命中块含公式区标记，剥掉后全是散文
    //   ⇒ 照分类说「不能直接引用」= **对用户说假话**。
    //   ⚠⚠ 这段曾被第十五轮整段覆盖掉（第十九轮复原）⇒ 判据
    //   `app/frontend/tests/papers_hit_quotable.test.mjs` 盯着它。
    var quotable = hitQuotable(h);
    if (!quotable) {
      html += '<div class="papers-hit-warn">这一段是' + esc(hitKindLabel(kind)) +
        '，不能直接引用。' +
        (h.context ? '下面这段是就近的正文：' : '这一篇没有找到就近的正文段落。') +
        '</div>';
      if (h.context) {
        html += '<div class="papers-hit-context">' +
          hitHighlightHtml(hitExcerpt(h.context.text, terms, 180), terms) + '</div>';
      }
    } else if (kind !== 'body') {
      // ⚖ 判决说能引用、分类说不是正文 ⇒ 两句话**分开说**，不许合成一句假话。
      html += '<div class="papers-hit-note">' + esc(hitQuotableNote(kind)) +
        (h.context ? '下面这段是命中附近的正文：' : '') +
        '</div>';
      if (h.context) {
        html += '<div class="papers-hit-context">' +
          hitHighlightHtml(hitExcerpt(h.context.text, terms, 180), terms) + '</div>';
      }
    }
    html += '<div class="papers-hit-why">' + esc(hitWhyText(h, mode)) + '</div>';
    return html + '</div>';
  }

  /**
   * 面板顶部的**命中总览**一行。
   * ⚖ 必须说清「有多少篇只在参考文献里命中、已被排除」——
   * ⚖ 不说的话，用户会以为系统吞了结果（真库 '大语言模型' 6,291 → 2,737）。
   */
  function renderHitInfoHtml(lib) {
    var data = (lib && lib.listData) || {};
    var s = data.hit_summary;
    if (!s || typeof s !== 'object') return '';
    var bits = [];
    if (s.papers != null) {
      bits.push('正文命中 ' + researchNum(s.papers) + ' 篇');
    }
    // ⚠⚠ **「缺失」与「真的是 0」必须分开说**（变异台 M10 抓到的）。
    //   原来只有 `Number(s.refs_only) > 0` 一条 ⇒ 字段缺失时**整句消失**，
    //   而用户读到的是「没提这回事」⇒ 以为搜到的就是全部 ⇒ **面板骗人**。
    //   ⛔ 缺字段 ≠ 0 篇：0 是「量到了，确实没有」；缺是「量不到」。
    var refsOnly = s.refs_only;
    if (refsOnly == null || refsOnly === '') {
      bits.push('「只在参考文献里命中」的篇数未提供');
    } else if (isNaN(Number(refsOnly))) {
      bits.push('「只在参考文献里命中」的篇数不可读');
    } else if (Number(refsOnly) > 0) {
      bits.push('另有 ' + researchNum(refsOnly) + ' 篇只在参考文献里命中，已排除');
    }
    if (s.mode) {
      bits.push('匹配档位：' + hitModeLabel(s.mode));
    }
    if (!bits.length) return '';
    return '<div class="papers-note">' + esc(bits.join(' · ')) + '</div>';
  }

  function scoreGroupLabel(paper) {
    if (paper.score == null || typeof paper.score === 'boolean' || Array.isArray(paper.score) || numOrNull(paper.score) === null) return '无可读评分';
    if (paper.score_scale === 'ratio') return '0–1 分制 · 档内降序';
    if (paper.score_scale === 'ten') return '十分制 · 档内降序';
    return '分制不明 · 不参与排名';
  }

  /**
   * facets 侧栏。三个维度各自成组，**每组都全量显示自己那维的计数**
   * （后端 facets 算某维时会跳过该维自己的过滤，所以选中"2025"之后
   * 其它年份的计数依然在 —— 这正是标准 faceted search 的行为）。
   * 分类实测 66 个，默认按篇数取前 10 + 「全部 N 个」。
   */
  function renderFacetsHtml(facets, state, showAllCategories) {
    var f = (facets && typeof facets === 'object') ? facets : null;
    if (!f) {
      // ⚠⚠ **「没有 facets」是三件事**（2026-10-21 第十九轮 · 浏览器级实测抓到）
      //   ① **还在路上**（首次加载，`loading=true`）⇒ 说「正在读取」；
      //      ⛔ 原来这里一律说「筛选维度不可用（后端没返回 facets）」
      //      ⇒ **把「还没回来」说成「后端没返回」= 假指控后端**。
      //      实测（副本 · 18,962 篇）：面板首帧就是那句话，
      //      而后端 **0.5 s** 后就把 year/source/task/method/ptype/venue/
      //      body_grade/added **八组**全送回来了 ⇒ 面板第一眼就在冤枉后端。
      //   ② **读失败了**（`error`）⇒ 说失败 + 原因，不说「不可用」。
      //   ③ **回来了但里面没有 facets** ⇒ 这才是「后端没返回 facets」。
      var st = (state && typeof state === 'object') ? state : {};
      if (st.error) {
        return '<div class="papers-note papers-note-err">⚠ 筛选维度读不出来：' +
          esc(String(st.error)) + '</div>';
      }
      if (st.loading) {
        return '<div class="papers-note papers-note-loading">正在读取筛选维度…</div>';
      }
      return '<div class="papers-note">筛选维度不可用（后端没返回 facets）</div>';
    }
    // 第三个参数以前是布尔（"category 展开了吗"），现在是按维度记录。
    // 两种形态都收：传 true 等价于"所有可折叠维度都展开"，
    // 这样旧调用点（和旧测试）不用改，新维度也能各自独立展开。
    var expandAll = (showAllCategories === true);
    var allD = (showAllCategories && typeof showAllCategories === 'object')
      ? showAllCategories : null;
    function isExpanded(dim) {
      return expandAll || !!(allD && allD[dim]);
    }
    var cats = (f.cats && typeof f.cats === 'object') ? f.cats : null;
    // 后端把 venue/type/task/method 拆成四个独立维度（facets.cats）。
    // 之前它们被压在一个 `category` 袋子里，于是 "agent"（task 10 篇）和
    // "agent"（method 287 篇）点起来没区别，Nature（期刊）还会和 cot（方法）
    // 并排 —— 压根不在同一个语义轴上。旧的 `category` 维度保留不动。
    var dims = [
      { dim: 'year', title: '年份', order: 'year' },
      { dim: 'source', title: '来源', order: 'count' },
      { dim: 'task', title: '研究任务', order: 'count', from: 'cats' },
      { dim: 'method', title: '方法', order: 'count', from: 'cats' },
      { dim: 'ptype', title: '论文类型', order: 'count', from: 'cats' },
      { dim: 'venue', title: '发表 venue', order: 'count', from: 'cats' },
      // ⚖ 2026-10-20：「**正文档**」这一维（界面四件事第 ① 件的浏览维度）。
      //   用户原话「可按主题、venue、证据档浏览」⇒ 这一维必须**能点**。
      //   ⚖ 取值是枚举（body / abstract_only / none）⇒ 显示时走中文映射，
      //   ⛔ 不把英文枚举直接摆给用户看。
      { dim: 'body_grade', title: '正文档', order: 'count' },
      // ⚖ 2026-10-20：「**入库日期**」这一维（界面四件事第 ③ 件
      //   「今天新来了什么」的入口）⇒ 用户能点某一天，看那批入库的论文。
      //   ⚖ 取值是日期（`YYYY-MM-DD`）⇒ 显示时**原样**显示，不做中文映射。
      //   ⚖ 排序用 `order: 'date'`（新→旧）—— 照抄「按篇数」的话，
      //   **本地 10-07 那个 17,908 篇的批量入库日**会排在 10-20 前面 ⇒
      //   用户第一眼看到的是三个月前的批量，而不是今天新来的。
      //   ⚖⚠ 这里是**本地日**口径：同一批论文在 **UTC** 口径下是
      //   「10-06、17,356 篇」⇒ 引这个数必须带口径，否则又是一处自相矛盾。
      { dim: 'added', title: '入库日期', order: 'date' },
      { dim: 'category', title: '分类（不分维度）', order: 'count' }
    ];
    var html = '';
    for (var d = 0; d < dims.length; d++) {
      var dim = dims[d].dim;
      var src = dims[d].from === 'cats' ? cats : f;
      var bucket = (src && typeof src[dim] === 'object') ? src[dim] : null;
      // 没返回这个维度就整组不画 —— 宁可少一个筛选器，也不要画一个点下去
      // 永远返回 0 条的假入口。
      if (!bucket) continue;
      var raw = bucket;
      var keys = Object.keys(raw);
      if (!keys.length) {
        html += facetGroupHtml(dim, dims[d].title, '<div class="papers-note">（无可用取值）</div>', state);
        continue;
      }
      // ⚖ 排序口径来自维度表里的 `order`（**不写死**）：
      //   'year' → 新→旧；'date' → 新→旧（日期是 `YYYY-MM-DD`，字典序即时间序）；
      //   其余（'count'）→ 篇数多的在前。
      var ord = dims[d].order || 'count';
      keys.sort(ord === 'year'
        ? function (a, b) { return Number(b) - Number(a); }        // 年份新→旧
        : (ord === 'date'
          ? function (a, b) { return String(b).localeCompare(String(a)); }  // 日期新→旧
          : function (a, b) { return (raw[b] - raw[a]) || String(a).localeCompare(String(b)); }));
      var shown = keys;
      var more = 0;
      var collapsible = (dim === 'category' || dims[d].from === 'cats');
      if (collapsible && !isExpanded(dim) && keys.length > FACET_TOP_N) {
        shown = keys.slice(0, FACET_TOP_N);
        more = keys.length - shown.length;
      }
      var items = '';
      for (var i = 0; i < shown.length; i++) {
        var v = shown[i];
        var on = String(state[dim] == null ? '' : state[dim]) === String(v);
        items += '<button type="button" class="papers-facet' + (on ? ' on' : '') + '"' +
          ' data-act="facet" data-dim="' + esc(dim) + '" data-value="' + esc(v) + '"' +
          ' aria-pressed="' + (on ? 'true' : 'false') + '">' +
          '<span class="papers-facet-v">' +
          esc(facetValueLabel(dim, v)) + '</span>' +
          '<span class="papers-facet-n">' + esc(String(raw[v])) + '</span></button>';
      }
      if (more > 0) {
        items += '<button type="button" class="papers-facet papers-facet-more"' +
          ' data-act="facets-more" data-dim="' + esc(dim) + '">' +
          '全部 ' + keys.length + ' 个 ▾</button>';
      } else if (collapsible && keys.length > FACET_TOP_N && isExpanded(dim)) {
        items += '<button type="button" class="papers-facet papers-facet-more"' +
          ' data-act="facets-less" data-dim="' + esc(dim) + '">' +
          '收起 ▴</button>';
      }
      html += facetGroupHtml(dim, dims[d].title, items, state);
    }
    return html;
  }

  /**
   * 「正文档」三档的中文说法。
   *
   * ⚖⚠ **与后端同一套词表**（`body_grade` / `abstract_only` / `none`），
   *   但**界面上不许直接显示英文枚举** —— 用户要的是「只有摘要」这种话。
   *   ⚖ 徽章（`bodyGradeBadge`）也用同一套说法 ⇒ 两处不许漂
   *   （用户原话就是「只有摘要」）。
   */
  function bodyGradeLabel(v) {
    switch (String(v || '')) {
      case 'body': return '读了正文';
      case 'abstract_only': return '只有摘要';
      case 'none': return '无正文';
      default: return String(v || '');
    }
  }

  /** facet 取值的中文说法（只对**枚举型**维度有映射；其余原样显示）。 */
  function facetValueLabel(dim, v) {
    if (dim === 'body_grade') return bodyGradeLabel(v);
    return String(v == null ? '' : v);
  }

  function facetGroupHtml(dim, title, inner, state) {
    var active = String(state[dim] == null ? '' : state[dim]);
    var head = '<div class="papers-facet-head">' + esc(title) +
      (active ? '<button type="button" class="papers-facet-clear" data-act="facet-clear" data-dim="' +
        esc(dim) + '" title="取消该维筛选">✕ ' +
        esc(facetValueLabel(dim, active)) + '</button>' : '') + '</div>';
    return '<div class="papers-facet-group" data-dim="' + esc(dim) + '">' + head + inner + '</div>';
  }

  /** 列表项。id **不进 HTML**（只放 data-i 下标），避免任何注入面。 */
  function renderPaperItemHtml(p, i, lib) {
    var o = p || {};
    var zh = String(o.title_zh || '').trim();
    var en = String(o.title || '').trim();
    var main = zh || en || '(无标题)';
    var alt = (zh && en) ? en : '';
    var score = numOrNull(o.score);
    var cats = Array.isArray(o.categories) ? o.categories : [];
    var catHtml = '';
    for (var c = 0; c < cats.length && c < 4; c++) {
      catHtml += '<span class="papers-tag">' + esc(cats[c]) + '</span>';
    }
    if (cats.length > 4) catHtml += '<span class="papers-tag papers-tag-more">+' + (cats.length - 4) + '</span>';

    var picked = !!(o.id && _lib.selected && _lib.selected[o.id]);
    return '<article class="papers-item' + (picked ? ' is-picked' : '') +
      '" data-i="' + esc(String(i)) + '"' +
      ' role="button" tabindex="0" aria-label="打开论文详情：' + esc(main) + '">' +
      '<div class="papers-item-head">' +
      // 多选用于「论文整合」。放在标题前、不占整行：勾选是次要动作，
      // 不能把「打开详情」这个主操作挤出视线。
      '<label class="papers-select" title="选择用于多篇整合">' +
      // ⚠ 只放 data-i（列表下标），**不放 paper id**：现有判据
      //   「论文 id 不进 HTML」是防注入的，id 由点击时从 _lib.papers 解析。
      '<input type="checkbox" data-act="select-paper" data-i="' + esc(String(i)) + '"' +
      (picked ? ' checked' : '') + ' aria-label="选择这篇论文用于整合"></label>' +
      '<span class="papers-item-title">' + esc(main) + '</span>' +
      (alt ? '<span class="papers-item-title-alt">' + esc(clampText(alt, 90)) + '</span>' : '') +
      '</div>' +
      '<div class="papers-item-meta">' +
      '<span class="papers-badge papers-badge-src" data-src="' + esc(o.source) + '">' +
      esc(sourceLabel(o.source)) + '</span>' +
      (o.year != null ? '<span class="papers-badge">' + esc(String(o.year)) + '</span>' : '') +
      (score != null ? '<span class="papers-badge papers-badge-score" title="' +
        esc(o.score_basis === 'meta_rank'
          ? '这条只命中标题/摘要，名次是**该腿内**的名次，跨腿不可与其它结果直接比较'
          : 'DPR 相关性评分（库里两套量表：0-1 与 1-10，跨档不可直接比较）') +
        '">' + esc(scoreLabel(score, o.score_scale, o.score_basis, o.meta_rank)) +
        '</span>' : '') +
      '<span class="papers-badge' + (o.has_fulltext ? ' papers-badge-ft' : '') + '">' +
      esc(fulltextBadge(o)) + '</span>' +
      // ⚖ 2026-10-20：「只有摘要」那一档（界面四件事第 ① 件的第一档）。
      //   ⚖ 与「有全文 / 仅片段 / 仅卡片」是**两个维度**：那一档说
      //   「全文从哪来」，这一档说「库里到底有没有正文」。
      bodyGradeBadge(o) +
      // ⚖ 2026-10-20：「还缺向量」那一档（界面四件事第 ① 件的最后一档）。
      //   ⚖ 状态与口径都是**后端给的**（`vector.state` / `vector.what`）⇒
      //   ⚖ 前端只原样显示；后端没给这个键时**不显示任何徽章**（⛔ 不编）。
      vectorBadgeHtml(o) +
      // ⚠ 2026-10-19：「研究相关名次」徽标。
      //   ⚖ **只有这一档**的后端会挂 `research` 字段（别的一档不挂），
      //   ⚖ 所以这里天然只在选了那一档时出现。
      //   ⚖ 徽标里带**同分规模**（真库最大同分组 6,137 篇）⇒ 并列可见。
      (o.research ? '<span class="papers-badge" title="' +
        esc(researchRankSourceText(o.research)) +
        '">' + esc(researchRankBadgeText(o.research)) + '</span>' : '') +
      // ⚠「仅卡片」说的是**读不到正文文件**，没说「提问也检索不到」。
      //   0 块的论文（扫描件导入的）就停在这个状态：列表里看着完全正常，
      //   而提问永远命中不了它 —— 用户没有任何地方能看出这篇是死的。
      //   所以在**出现症状的列表里**直接标出来。
      //   判据：`readable === false` 且 `chunk_count` 为 0（后端 `_summary`
      //   给的两个事实，不是前端自己拼的）。
      (!o.readable && !Number(o.chunk_count) ?
        '<span class="papers-badge papers-badge-warn" title="' +
        esc('这篇没有任何正文块，提问检索不到它的正文内容（多半是扫描件 PDF 导入的，需要先 OCR 再入库）') +
        '">⚠️ 无正文</span>' : '') +
      uncitableBadge(o) +
      (catHtml ? '<span class="papers-tags">' + catHtml + '</span>' : '') +
      '</div>' +
      // ⚠ 「名次来源」逐项：标签 / venue / 证据档三轴各给多少。
      //   ⚖ 用户要的是「逐项显示名次来源」⇒ 只给名次号等于没答。
      (o.research ? '<div class="papers-note">' +
        esc(researchRankSourceText(o.research)) + '</div>' : '') +
      // ⚖ 2026-10-19：**命中块**（搜到了哪一段 / 在哪一节 / 为什么是这个名次）。
      //   ⚖ 后端只在有查询词时挂 `hit` ⇒ 这里天然只在检索时出现。
      renderHitHtml(o.hit, (lib && lib.listData) ? lib.listData.match : null) +
      '<div class="papers-item-authors">' + esc(formatAuthors(o.authors, AUTHOR_MAX) || '（无作者信息）') + '</div>' +
      '<div class="papers-item-tldr">' + esc(clampText(paperTldr(o), TLDR_CLAMP) || '（无摘要）') + '</div>' +
      '</article>';
  }

  function renderPagerHtml(lib) {
    var total = Number(lib.total) || 0;
    var limit = Number(lib.limit) || 20;
    var page = Number(lib.page) || 0;
    var pages = Math.ceil(total / limit);
    if (pages <= 1) return '';
    var from = page * limit + 1;
    var to = Math.min(total, from + lib.count - 1);
    return '<div class="papers-pager">' +
      '<button type="button" class="papers-btn" data-act="page-first"' +
      (page === 0 ? ' disabled' : '') + '>« 首页</button>' +
      '<button type="button" class="papers-btn" data-act="page-prev"' +
      (page === 0 ? ' disabled' : '') + '>‹ 上一页</button>' +
      '<span class="papers-pager-info">第 ' + (page + 1) + ' / ' + pages + ' 页（' +
      from + '–' + to + ' / ' + total + '）</span>' +
      '<button type="button" class="papers-btn" data-act="page-next"' +
      (page >= pages - 1 ? ' disabled' : '') + '>下一页 ›</button>' +
      '<button type="button" class="papers-btn" data-act="page-last"' +
      (page >= pages - 1 ? ' disabled' : '') + '>末页 »</button>' +
      '</div>';
  }

  function mdBlock(text, md, cls) {
    var src = String(text == null ? '' : text);
    if (!src) return '';
    if (typeof md === 'function') {
      try {
        return '<div class="' + cls + '">' + String(md(src) || '') + '</div>';
      } catch (e) { /* 渲染器炸了就退回纯文本，绝不把原文当 HTML */ }
    }
    return '<div class="' + cls + '"><pre class="papers-ft-raw">' + esc(src) + '</pre>' +
      '<div class="papers-note">⚠ Markdown 渲染器未就绪（window.Chat.md 不可用），以上为纯文本。</div></div>';
  }

  /** 详情：结构化中文字段分块 + 外链 + 看全文入口。 */
  /**
   * 插图条。
   *
   * 两类图**都要显示**，只是长得不一样：
   *   · 能出的     → 缩略图，点开看原图
   *   · 过大/已丢  → 一个写着原因的占位块
   * 静默只显示"能出的那几张"，用户会以为这篇论文本来就只有这几张图 ——
   * 实测最多的论文有 106 张，静默少掉一半比明说更糟。
   */
  function renderFigureStrip(o) {
    var items = (o && o.figs) || [];
    if (!items.length) return '<div class="papers-note">没有可显示的插图</div>';
    var cells = items.map(function (f) {
      var name = String(f.name || '');
      var head = '<div class="papers-fig-cell" title="' + esc(name) + '">';
      if (f.missing) {
        return head + '<div class="papers-fig-missing">⚠️ 找不到</div>' +
          '<div class="papers-fig-cap">' + esc(name) + '</div></div>';
      }
      if (f.oversized || !f.url) {
        var kb = Math.round((Number(f.bytes) || 0) / 1024);
        return head + '<div class="papers-fig-missing">过大 ' + kb + ' KB</div>' +
          '<div class="papers-fig-cap">' + esc(name) +
          '<br>（界面不内联这么大的图）</div></div>';
      }
      // ⚠ url 来自后端且已做过白名单过滤，但仍然走 esc()：
      //   后端将来改了拼 url 的方式，这里不能是裸的字符串插值。
      return head + '<a class="papers-fig-link" target="_blank" ' +
        'rel="noopener" href="' + esc(String(f.url)) + '">' +
        '<img class="papers-fig-img" loading="lazy" ' +
        'src="' + esc(String(f.url)) + '" alt="' + esc(name) + '"></a>' +
        '<div class="papers-fig-cap">' + esc(name) + '</div></div>';
    }).join('');
    return '<div class="papers-fig-strip">' + cells + '</div>';
  }

  // 详情会随全文、摘录等响应重绘；复用挂载节点，保留反馈菜单与折叠状态。
  function readingHtml() {
    return '<section id="papers-reading" class="papers-reading">' +
      '<div id="papers-reading-feedback"></div>' +
      '<details class="papers-reading-note" open><summary>速览</summary>' +
      '<div id="papers-reading-quick" role="status">读取笔记中…</div></details>' +
      '<details class="papers-reading-note"><summary>精读</summary>' +
      '<div id="papers-reading-deep" role="status">读取笔记中…</div></details></section>';
  }

  function mountReading(detail) {
    if (!_lib.detail || _lib.detailLoading || _lib.detailError) return;
    var host = detail.querySelector('#papers-reading');
    if (!host) return;
    if (_readingHost && _readingHost !== host && typeof host.replaceWith === 'function') {
      host.replaceWith(_readingHost);
      return;
    }
    if (_readingHost === host) return;
    _readingHost = host;
    var pid = _lib.detailId;
    // 身份也要校验：同一个 id 重新打开时，上一轮响应同样作废。
    var current = function () { return _readingHost === host && _lib.detailId === pid && !!_lib.detail; };
    fetchJson('/api/research-projects').then(function (data) {
      return Array.isArray(data && data.projects) ? data.projects : [];
    }).catch(function () { return []; }).then(function (projects) {
      if (!current() || !window.PaperFeedback) return;
      window.PaperFeedback.mount(host.querySelector('#papers-reading-feedback'), {
        paperId: pid, projects: projects,
        onChange: function (state) { if (current()) _lib.detail.user_state = state; }
      });
    });
    var quick = host.querySelector('#papers-reading-quick');
    var deep = host.querySelector('#papers-reading-deep');
    Promise.resolve().then(function () {
      if (!window.PaperNotes) throw Error('笔记组件不可用');
      return window.PaperNotes.load(pid);
    }).then(function (data) {
      if (!current()) return;
      if (data && data.status === 'unavailable') throw Error(data.reason || '未记录原因');
      if (!data || !Array.isArray(data.notes)) throw Error('笔记响应无法判读');
      // 接口按新到旧返回笔记；同 kind 的其余记录只计数，不混入正文。
      [['four-part', quick, '速览'], ['deep-dive', deep, '精读']].forEach(function (entry) {
        var notes = data.notes.filter(function (n) { return n.kind === entry[0]; });
        var note = notes[0];
        if (!note) { entry[1].textContent = '这篇还没有' + entry[2]; return; }
        var opts = { olderVersions: Number.isSafeInteger(note.older_versions) ? note.older_versions : notes.length - 1 };
        entry[1].innerHTML = entry[0] === 'four-part'
          ? window.PaperNotes.quickHtml(note.content_json, note.provenance, opts)
          : window.PaperNotes.deepHtml(note.content, note.provenance, opts);
      });
    }).catch(function (error) {
      if (!current()) return;
      quick.textContent = deep.textContent = '笔记库不可用：' + error.message;
    });
  }

  function renderDetailHtml(detail, opts) {
    var o = opts || {};
    if (o.loading) return '<div class="papers-detail-loading">正在读取详情…</div>';
    if (o.error) {
      return '<div class="papers-empty papers-empty-err">' +
        '<div class="papers-empty-icon">⚠️</div>' +
        '<div class="papers-empty-title">读不到这篇论文</div>' +
        '<div class="papers-empty-body">' + esc(String(o.error)) + '</div>' +
        '<button class="papers-btn" data-act="detail-retry" type="button">重试</button>' +
        '<button class="papers-btn" data-act="detail-back" type="button">返回列表</button></div>';
    }
    if (!detail) return '';
    var d = detail;
    var zh = String(d.title_zh || '').trim();
    var en = String(d.title || '').trim();

    var meta = '<div class="papers-detail-meta">' +
      '<span class="papers-badge papers-badge-src" data-src="' + esc(d.source) + '">' +
      esc(sourceLabel(d.source)) + '</span>' +
      (d.year != null ? '<span class="papers-badge">' + esc(String(d.year)) + '</span>' : '') +
      (numOrNull(d.score) != null ? '<span class="papers-badge papers-badge-score">' +
        esc(scoreLabel(d.score, d.score_scale, d.score_basis, d.meta_rank)) +
        '</span>' : '') +
      '<span class="papers-badge">' + esc(fulltextBadge(d)) + '</span>' +
      (d.chunk_count ? '<span class="papers-badge">' + esc(String(d.chunk_count)) + ' 块</span>' : '') +
      '</div>';

    var link = '';
    if (d.url) {
      link = '<a class="papers-detail-link" href="' + esc(String(d.url)) +
        '" target="_blank" rel="noopener noreferrer"' +
        // 桌面端（pywebview）里 target="_blank" 默认不新建窗口也不导航
        // ⇒ 点「打开原文 ↗」没反应。而 15 篇超长论文被 200k 截断后
        // （最大丢 66%），这个链接是**唯一**的读全出口。
        // 带上 data-ext 让文档级的委托处理器接走（见 mountExternalLinkBridge）。
        // 浏览器 / 开发模式下没有这个 API，处理器原样放行 ⇒ 行为不变。
        ' data-ext="1">打开原文 ↗</a>';
    }
    var cats = Array.isArray(d.categories) ? d.categories : [];
    var catHtml = cats.length
      ? '<span class="papers-tags">' + cats.map(function (c) {
        return '<span class="papers-tag">' + esc(c) + '</span>';
      }).join('') + '</span>'
      : '';

    var fields = [
      ['研究动机', d.motivation],
      ['方法', d.method],
      ['结果', d.result],
      ['结论', d.conclusion]
    ].filter(function (f) { return String(f[1] || '').trim(); });
    var fieldsHtml = fields.length
      ? fields.map(function (f) {
        return '<div class="papers-field-block">' +
          '<div class="papers-field-title">' + esc(f[0]) + '</div>' +
          '<div class="papers-field-body">' + esc(String(f[1]).trim()) + '</div></div>';
      }).join('')
      : '<div class="papers-note">这篇没有结构化中文摘要（motivation/method/result/conclusion 都是空的）' +
      '——库里只有 LLM 没生成出来的那部分，不编。</div>';

    var tldr = String(d.tldr || d.abstract || '').trim();
    var figs = Array.isArray(d.figures) ? d.figures : [];
    // 详情接口给的是**本地绝对路径**（后端 docstring 明说「没有静态挂载路由
    // 所以这里给路径而不是 URL」）。现在有了出图路由，路径只用来数一张，
    // 真正显示走 /api/papers/{id}/figures 拿到的 url —— 绝对路径不进 DOM，
    // 它是用户主机的目录结构，漏到页面上等于泄露。
    var figState = {
      count: figs.length,
      open: !!(opts && opts.figsOpen),
      loading: !!(opts && opts.figsLoading),
      error: (opts && opts.figsError) || '',
      items: (opts && opts.figs) || null
    };

    return '<div class="papers-detail">' +
      '<div class="papers-detail-head">' +
      '<button class="papers-btn" data-act="detail-back" type="button">‹ 返回列表</button>' +
      link +
      '<span class="papers-detail-id" title="论文 id">' + esc(String(d.id || '')) + '</span>' +
      '</div>' +
      '<h2 class="papers-detail-title">' + esc(zh || en || '(无标题)') + '</h2>' +
      (zh && en ? '<div class="papers-detail-title-alt">' + esc(en) + '</div>' : '') +
      '<div class="papers-detail-authors">' +
      esc(formatAuthors(d.authors, 12) || '（无作者信息）') + '</div>' +
      meta + (catHtml ? '<div class="papers-detail-cats">' + catHtml + '</div>' : '') +
      readingHtml() +
      (tldr ? '<div class="papers-field-block papers-field-tldr">' +
        '<div class="papers-field-title">一句话（tldr）</div>' +
        '<div class="papers-field-body">' + esc(tldr) + '</div></div>' : '') +
      fieldsHtml +
      // ★ 插图（2026-10-03）。原来这里是：
      //   「插图 N 张在后端给的本地目录里（如 <绝对路径>），
      //     本应用没有静态挂载它们，所以这里不画图。」
      // 后端那句「没有静态挂载路由」的注释是**那时**的事实；现在
      // `GET /api/papers/{id}/figures` 已经能出图了（真库 826/837 篇有图、
      // 7570 张），继续显示"不画图"就是把已经有的东西说成没有。
      //
      // 不自动加载：一篇论文中位 6 张、最多 106 张，全塞进详情页会拖慢打开。
      // 按钮点开再拉 —— 拉取状态与出错都在界面上说。
      (figState.count
        ? '<div class="papers-figures">' +
          '<button class="papers-btn" data-act="figures-toggle" type="button">' +
          (figState.open ? '收起插图' : '看插图（' + figState.count + ' 张）') +
          '</button>' +
          (figState.open ? renderFigureStrip(o) : '') +
          '</div>'
        : (figState.loading
          ? '<div class="papers-note">正在读取插图…</div>'
          : (figState.error
            ? '<div class="papers-note papers-empty-err">插图读取失败：' +
              esc(String(figState.error)) + '</div>'
            : ''))) +
      '<div class="papers-detail-actions">' +
      // ⚠ 2026-10-02 改：门控读**后端给的** `readable`，不再自己拼
      //   `d.has_fulltext`。原来只看 has_fulltext（＝有 .txt 文件），
      //   而导入 PDF 的论文**根本没有 .txt**，全文被切块存在 chunks 表里
      //   （真库实测有 3 篇这种）⇒ 按钮永远不出现，详情页还写着
      //   「这篇只有卡片，没有全文文件」——
      //   **库里有全文，界面说没有**。后端 `get_fulltext()` 里从 chunks
      //   重建的分支 2026-10-01 就写好了，端点修好了而界面到不了。
      (paperReadable(d)
        ? '<button class="papers-btn papers-btn-primary" data-act="fulltext" type="button">' +
        (o.fulltext ? '重新读取全文' : '看全文') + '</button>'
        : '<span class="papers-note">这篇只有卡片：既没有全文文件，' +
        '数据库里也没有可重组的正文</span>') +
      // ★「问这一篇」放在**全文按钮旁边**而不是别处：它是"读这篇"的
      //   另一个出口，摆在同一行用户才会把两者当成一件事。
      //   不设 disabled 门控 —— 即使这篇没有全文，"它的元数据/标题/摘要
      //   是什么"依然是能问的，禁掉它等于凭空多一条限制。
      '<button class="papers-btn" data-act="ask-this" type="button" ' +
      'title="接下来几轮检索只在这一篇里">💬 问这一篇</button>' +
      // 🧠 论文解读（2026-10-17）：不是「再问一句」，而是把这篇的
      //   问题/方法/发现/贡献/局限一次性读出来，落库可回显。
      //   不设 disabled 门控：没有全文时后端会退回摘要并标 source_kind，
      //   禁掉等于凭空多一条限制（前端不能替后端判断可读性）。
      '<button class="papers-btn" data-act="digest" type="button" ' +
      'title="用本地库正文生成结构化解读（问题/方法/发现/贡献/局限）">核验解读</button>' +
      '<small class="papers-digest-hint">逐字引句核验，字段与速览不同</small>' +
      // ✍ 记摘录。放在同一行的理由同上：它也是「读这一篇」的出口。
      //   不设 disabled 门控 —— 没有全文也能记（记的是元数据/标题/摘要
      //   里的要点），禁掉等于凭空多一条限制。
      '<button class="papers-btn" data-act="excerpt" type="button" ' +
      'title="把这段记下来，自动锚定到当前小节">✍ 记摘录</button>' +
      '</div>' +
      (o.fulltextLoading ? '<div class="papers-detail-loading">正在读取全文…</div>' : '') +
      (o.fulltextError ? '<div class="papers-empty papers-empty-err"><div class="papers-empty-body">' +
        esc(String(o.fulltextError)) + '</div></div>' : '') +
      (o.fulltext ? renderFulltextHtml(o.fulltext, {
        md: o.md, section: o.ftSection, chunk: o.ftChunk, name: o.ftName,
        navAll: o.ftNavAll,
        // 截断提示要判断「原文链接到底渲染了没有」—— 那个链接在
        // 上面的 `if (d.url)`（:2340）里生成，所以这里必须把**同一个** url 传下去。
        //
        // ⚠ 2026-10-03 修：原来这里写的是 `String((o.detail && o.detail.url) || '')`，
        //   而 `o` 是 opts，**从来没有 `detail` 键**（详情是位置参数 `d`）
        //   ⇒ `o.detail` 恒 undefined ⇒ `url` 恒 `''` ⇒ 提示恒走 hasLink=false 分支。
        //
        //   后果（真执行实测，url="http://x/a.pdf" 的论文）：
        //     同一屏上「打开原文 ↗」链接 **在**
        //     而截断提示说「这篇没有原文链接…可在论文库里删掉它，改用文本版 PDF 重新导入」
        //   —— 一边给链接，一边叫用户删掉论文重导，**自相矛盾且导向破坏性操作**。
        //   真库坐实有 4 篇超长论文落在这一支（被 200k 截断、但 url 齐全）。
        //
        //   这与摘录面板是同一族的第五处，但更隐蔽：那次是**没投递**，
        //   这次是**投递了一个恒为假的值** —— 界面上两句话都在，内容都对，
        //   合起来是错的。「判据只测纯函数 = 没测投递」的又一次。
        //   守卫见 `tests/fulltext_trunc_link_delivery.test.mjs`。
        url: String((d && d.url) || '')
      }) : '') +
      renderDigestPanel(o) +
      renderExcerptPanel(o) +
      '</div>';
  }

  /**
   * 摘录面板的**纯渲染**。
   *
   * 抽成独立函数有两个理由，第二个更重要：
   *   ① 这一块的文案分支多（加载中 / 出错 / 空的 / 有摘录），
   *      内联在详情模板里就没法单独验；
   *   ② 它是**唯一**要处理「原论文已不存在」这块地的地方 ——
   *      端点返回的 `paper_exists` 是**三态**（在 / 不在 / 查不到），
   *      三种在界面上的说法完全不同：
   *        false → 明确标「原论文已不在库里」，不假装还能点进去
   *        null  → 标「暂时查不到这篇论文」（**故障**，不是否定结论）
   *        缺键  → 本来就没有锚点，不提论文
   *      把「查不到」渲染成「已删除」会让用户以为白记了、删掉重记。
   *
   * @param {object} o  _lib 状态
   * @param {string} [section] 当前小节名（保存时用作锚点）
   * @returns {string} HTML
   */
  /**
   * 保存摘录成功后，**该说什么、该不该清空草稿**（纯函数，2026-10-03）。
   *
   * ## 为什么抽出来
   *
   * 截断判定原先埋在 `saveExcerpt` 的 `.then` 里 —— 它不导出、也不纯，
   * 判据够不到。而这段判断恰恰是本项目反复治的那一族的核心：
   * **故障渲染成肯定结论**。
   *
   * 修前实测：6000 字的摘录，POST 回 `{"status":"ok"}`（正文有 4000 字
   * 上限，而后端把「被截断」整个吞掉了）⇒ 界面弹「✓ 已保存」、
   * 草稿被清空，而磁盘上只剩 4000 字，**2000 字永久丢失且零提示**。
   *
   * ## 两条语义各自独立
   *
   *   text       界面上那句话
   *   clearDraft 草稿要不要清
   *
   * 截断时**保留草稿**：清掉就等于让丢掉的那部分从用户眼前也一起消失，
   * 用户连复制都做不到。
   *
   * ⚠ 后端没给 `truncated` 字段时按「没截断」处理（`!== true`）。
   *   这是**故意**的：老后端 / 降级响应不带这个键，不能因此对用户说
   *   「丢东西了」——那是把「不知道」渲染成「故障」，与
   *   `total` 那条同一个形状的反面。
   *
   * @param {object} d POST /api/memory/notes 的响应体
   * @returns {{text: string, clearDraft: boolean}}
   */
  function excerptSavedText(d) {
    if (d && d.truncated === true) {
      var stored = Number(d.stored_chars) || 0;
      var total = Number(d.total_chars) || 0;
      var limit = Number(d.limit) || 0;
      var lost = Math.max(0, total - stored);
      return {
        text: '只存了前 ' + stored + ' 字，后面 ' + lost + ' 字没存进去'
          + '（单条上限 ' + limit + ' 字）—— 草稿没清，可自行复制',
        clearDraft: false,
      };
    }
    return { text: '已保存', clearDraft: true };
  }

  function excerptListHtml(notes, opts) {
    opts = opts || {};
    var rows = Array.isArray(notes) ? notes : [];
    // ⚠ 2026-10-03：`opts.total` 是这篇**共有**多少条摘录
    //   （`count` 只是返回条数）。两者不等时必须说出来 ——
    //   `notes_for_paper` 按阅读顺序升序排再 `[:limit]`，limit 用尽时
    //   被丢掉的是**最新**那批。实测：铺 200 条后记第 201 条，
    //   POST 回 ok、界面「✓ 已保存」，而面板 count 仍是 200、
    //   刚记的那条不在列表里、磁盘上却有 201 条。
    //   不说这一句，「保存成功但读不回来」= 用户认定「系统丢数据」。
    //
    //   ⚠ `total` 为 null/undefined 时**什么都不显示** ——
    //     「读不到总数」不能渲染成「一共 0 条」（那是把故障说成结论）。
    //   ⚠ 抽成纯函数是为了让判据能**真执行**这段判断；
    //     放在 renderExcerptPanel 里时它既不导出、也不纯（要读 _lib）。
    var note = '';
    var total = (opts.total == null) ? null : Number(opts.total);
    if (total != null && !isNaN(total) && total > rows.length) {
      note = '<div class="excerpt-note">⚠ 只显示最早的 ' + rows.length
        + ' 条，这篇共有 ' + total + ' 条（其余 ' + (total - rows.length)
        + ' 条没显示出来）</div>';
    }
    if (!rows.length) {
      return note + '<div class="excerpt-empty">还没有摘录。' +
        '读到关键段落时用上面的「✍ 记摘录」记下来，它会自动锚定到当前小节。</div>';
    }
    var h = '<ol class="excerpt-list">';
    for (var i = 0; i < rows.length; i++) {
      var n = rows[i] || {};
      var exists = n.paper_exists;
      var anchor = '';
      if (n.section) anchor = '<span class="excerpt-sec">' + esc(String(n.section)) + '</span>';
      // 三态各自的说法。**绝不能**把 null 说成「已删除」。
      var flag = '';
      if (exists === false) {
        flag = '<span class="excerpt-flag excerpt-gone">⚠ 原论文已不在库里</span>';
      } else if (exists === null) {
        flag = '<span class="excerpt-flag excerpt-unknown">⚠ 暂时查不到这篇论文（论文库读取失败）</span>';
      }
      h += '<li class="excerpt-item' + (exists === false ? ' is-gone' : '') + '">' +
        '<div class="excerpt-text">' + esc(String(n.text || '')) + '</div>' +
        '<div class="excerpt-meta">' + anchor + flag + '</div>' +
        '</li>';
    }
    return h + '</ol>' + note;
  }

  /** 摘录面板（输入框 + 列表）。写操作是显式的，不做「选中即存」。 */
  /**
   * 摘录面板头部那个计数的**纯函数**。
   *
   * ⚠⚠ 2026-10-04 修的缺陷有两层，第二层比第一层严重得多：
   *
   * ① 头部写的是 `o.excerpts.length` —— **返回条数**，不是总数。
   *    `excerptNotesUrl` 硬编码 `limit=200`，而 `notes_for_paper` 按
   *    **阅读顺序升序**排再 `[:limit]`（`memory/mid_term.py:198`），
   *    所以 limit 用尽时被丢掉的是**最新**那批。
   *    ⇒ 同一屏上：头部「200 条」、底部「这篇共有 201 条」。
   *    头部是**扫视时唯一会读到的那个数字**。
   *
   * ② 更严重的：`o.excerptsTotal` **压根没人给它赋值**。
   *    `_lib.excerptsTotal` 在 `loadExcerpts`（`:3791`）里正确填了，
   *    `excerptListHtml(o.excerpts, {total: o.excerptsTotal})` 也在读它 ——
   *    而构造给 `renderDetailHtml` 的 opts **没有这个键**
   *    ⇒ `o.excerptsTotal` 恒为 `undefined` ⇒
   *    **`excerptListHtml` 里那段「只显示最早的 200 条，这篇共有 201 条」
   *    在产品里从来没有出现过。**
   *    后端 2026-10-03 加的 `total` 键、加上精心写的三态纪律
   *    （`total` 为 null 时什么都不显示），全在死路上。
   *    这是「投递断在最后一米」那一族的**第五处**。
   *
   *    为什么既有判据没抓到：`excerpt_loss_visible.test.mjs` 直接
   *    `P.excerptListHtml(rows, { total: 201 })` —— **自己把该验的值喂了进去**，
   *    于是断的是渲染函数，不是投递。
   *    新的交付判据在 `excerpt_delivery.test.mjs`（走真装置）。
   *
   * ⚠ 三态：**读不到总数**不能渲染成「一共 N 条」。
   *   · 拿得到 total → 「共 N 条」（总数，用户真正想知道的那个数）
   *   · 拿不到 total → 「已显示 N 条」（我们确知有 N 条**在屏幕上**，
   *     不声称那就是全部）
   *   · 连 `excerpts` 都不是数组（读取中 / 失败）→ '—'（沿用既有约定）
   *
   * @param {Array|undefined} notes 后端返回的 `notes`
   * @param {number|null|undefined} total 后端报的**共有**条数
   * @returns {string} 头部徽标里的那段文字
   */
  function excerptCountText(notes, total) {
    if (!Array.isArray(notes)) return '—';
    var n = notes.length;
    var t = (total == null || total === '') ? null : Number(total);
    if (t == null || isNaN(t)) return '已显示 ' + n + ' 条';
    return '共 ' + t + ' 条';
  }

  function renderExcerptPanel(o) {
    if (!o || !o.detailId) return '';
    var sec = String(o.ftName || currentSectionLabel(o) || '');
    var h = '<div class="excerpt-panel" data-excerpt-panel="' + esc(String(o.detailId)) + '">' +
      '<div class="excerpt-head">✍ 我的摘录' +
      '<span class="excerpt-count">' +
      esc(excerptCountText(o.excerpts, o.excerptsTotal)) + '</span></div>';
    if (o.excerptsLoading) {
      h += '<div class="excerpt-loading">正在读取摘录…</div>';
    }
    // 「读取失败」和「你一条都没有」对用户意味着完全不同的下一步
    // （重试 vs 去记一条），并列显示等于没提示。
    //
    // ⚠ 提前返回的是**列表**，不是整个面板。写入（输入框 + 保存）
    //   不依赖读取结果 —— 读列表失败时仍然应该能记新摘录。
    //   （判据 `papers_honest_empty_and_counts.test.mjs` 里那条
    //    「读取失败时仍要保留写入路径」就是钉这个边界的：
    //    写成「有错就整个面板 return」的话，空态断言照样绿，
    //    但功能被一起删了。）
    if (o.excerptsError) {
      h += '<div class="excerpt-error">⚠ ' + esc(String(o.excerptsError)) + '</div>';
    }
    h += '<textarea class="excerpt-input" data-excerpt-input rows="3" ' +
      'placeholder="记下这一段…（会锚定到「' +
      esc(sec || '整篇') + '」）">' + esc(String(o.excerptDraft || '')) + '</textarea>' +
      '<div class="excerpt-actions">' +
      '<button class="papers-btn papers-btn-primary" data-act="excerpt-save" type="button"' +
      (o.excerptSaving ? ' disabled' : '') + '>' +
      (o.excerptSaving ? '保存中…' : '保存摘录') + '</button>';
    if (o.excerptSaved) {
      h += '<span class="excerpt-saved">✓ ' + esc(String(o.excerptSaved)) + '</span>';
    }
    // ⚠⚠ 2026-10-04 补：**写入**侧的错误单独一块，位置就在保存按钮旁边。
    //
    //   它原先和读取失败共用 `excerptsError`，于是被下面那个提前返回
    //   一起当成了「列表不可用」—— 实测（真装置，同一份 5 条摘录）：
    //     保存成功：列表 5 → 5
    //     保存失败：列表 5 → 0，而 `_lib.excerpts` 仍 5 条
    //   数据一条不少，界面说「没有」。用户刚给自己记的东西从视野里没了。
    //
    //   而最容易触发的是**点空输入框直接保存**：`onPanelClick` 会先把
    //   `box.value` 取回，空框就是空串 ⇒ 命中「不能为空」那条分支。
    //
    //   放在按钮旁边而不是列表上方：它是**这次点击**的反馈，
    //   紧挨着触发它的那个控件，用户的眼睛本来就在那儿。
    if (o.excerptSaveError) {
      h += '<div class="excerpt-error excerpt-save-error">⚠ ' +
        esc(String(o.excerptSaveError)) + '</div>';
    }
    h += '</div>';
    // ⚠ 2026-10-03 修：原来上面两条**都没有提前返回**，读完直接拼
    // `excerptListHtml(o.excerpts, {})` —— 而 `o.excerpts` 在读取失败时
    // 一直是 `null`（`catch` 只设 `excerptsError`），进函数就是 `rows = []`
    // ⇒ 空态。于是用户同一屏上同时看到「⚠ 读取摘录：<真实原因>」
    // 和「还没有摘录」—— 两个互相矛盾的结论并列，对用户意味着
    // 完全不同的下一步（重试 vs 去记一条）。
    //
    // 头部那个「— 条」本来就诚实（`Array.isArray` 不成立就给 —），留着。
    if (o.excerptsLoading || o.excerptsError) return h + '</div>';
    h += excerptListHtml(o.excerpts, { total: o.excerptsTotal });
    return h + '</div>';
  }

  /** 当前该用作锚点的小节名：服务端小节优先，其次前端切分的小节标题。 */
  // ---- 全文面板头部与截断提示：**纯函数**，判据直接喂真实载荷看真实输出 ----
  //
  // ## #1 为什么标题不能恒写「全文」
  // 用户点任意小节 ⇒ `fulltextUrl(id, section)` 带 `?section=` ⇒ 后端
  // `library.py:1801` 的 `_pick_section(full, want, rows)` **把 full 换成了那一节**，
  // 于是 `:1808` 的 `chars` 是**节长**、`:1809` 的 `total_chars` 也是节长。
  // 界面却写「全文（4000 字符）」⇒ 用户把「3 Method 有 4000 字」当成整篇长度，
  // 据此判断论文篇幅、决定要不要读全文。
  //
  // ⚠ 而且这一屏**没有任何地方给得出整篇总长** —— 后端在单节请求下已经
  //   把它换掉了。所以能做的只有把标签改准，不是「顺便把总数也显示出来」。
  // ⇒ 判据要钉的是「节视图不许自称全文」。
  /** 现在显示的是**一节**（而不是整篇）吗？
   *
   * ⚠ 2026-10-03 新增，**从 `fulltextHeadLabel` 里抽出来共用**。
   *   起因：`fulltextHeadLabel` 早就正确区分了「全文（N 字符）」与
   *   「本节（N 字符，全文未展开）」，而**同一屏**的 `truncNote`
   *   却无条件写「全文共 N 字符」—— 同文件、同一个 `p`，两处口径不一致。
   *   两处各写一遍判据，迟早再次漂移。
   */
  function isSectionView(p) {
    p = p || {};
    var matched = Array.isArray(p.matched_sections)
      ? p.matched_sections.filter(Boolean) : [];
    return !!(String(p.section || '').trim() || matched.length);
  }

  function fulltextHeadLabel(p) {
    p = p || {};
    // ⚠⚠ 2026-10-04 修：截断时 `p.chars` 是**上限**，不是长度。
    //
    // 后端 `library.py:1872` 是 `"chars": min(len(full), MAX_FULLTEXT_CHARS)`，
    // `MAX_FULLTEXT_CHARS = 200_000`（`:75`）。所以 `chars` 只在没截断时
    // 才是这段正文的真长度。
    //
    // 原来无条件用 `p.chars` ⇒ 同一屏上：
    //     标题：全文（200000 字符）
    //     提示：⚠ 已截断：…全文共 436235 字符。（truncNote 用 total_chars）
    // 用户先读标题 ⇒ 把 20 万当成论文篇幅，据此判断「这篇值不值得读」。
    // 而这个函数当初就是为了修「节长冒充全文」而抽出来的 ——
    // **只修了口径，没修截断**。
    //
    // 真库实测（.cache/probe/mvs_probe_trunc_reach.py，837 篇）：
    //   整篇 >200k 的 16 篇，**全部**命中这个形态
    //   最长 2608.00133v1 = 1,164,449 字符 ⇒ 标题写 200000，差 5.8 倍
    //
    // ⇒ 截断时报 `total_chars`（真值）并标出「已截断」；
    //   拿不到 total_chars 时**宁可不说长度**，也不把上限当长度报出去。
    var isTrunc = !!p.truncated;
    var n;
    if (isTrunc) {
      n = p.total_chars != null ? p.total_chars : null;
    } else {
      n = p.chars != null ? p.chars : String(p.text || '').length;
    }
    var size = n == null ? '长度未知' : String(n) + ' 字符';
    var mark = isTrunc ? '，已截断' : '';
    var matched = Array.isArray(p.matched_sections) ? p.matched_sections.filter(Boolean) : [];
    var isSection = isSectionView(p);
    if (!isSection) return '全文（' + size + mark + '）';
    // 合并了多节要报多节，别让正文长度看起来像只有一节那么长
    var what = matched.length > 1 ? '「' + matched.join(' + ') + '」合并' : (String(p.section || '') || '本节');
    return what + '（' + size + mark + '，全文未展开）';
  }

  // ---- #2 截断提示不许把人指到一个不存在的控件上 ----
  //
  // 原文链接只在 `if (d.url)` 时渲染（`papers.js:2329`），而 chunks 重建路径
  // `source_path: None`（`library.py:1813`）的论文**可以没有 url**。
  // 原来这句无条件渲染「要读完整全文请打开上面的原文链接」——
  // 一个**假出口**：界面上没有那个链接，用户只能卡住、或者以为 app 坏了。
  //
  // ⇒ 有链接才叫用户去点；没有就把「这部分读不到」和**能做什么**一起说清。
  // 那个「原文链接」只在 `if (d.url)` 时才真的渲染出来（renderDetail 2329）。
  // 判据要的是「界面上有没有那个控件」，不是「库里有没有这个字段」。
  function hasFulltextLink(opts) {
    return !!(opts && String(opts.url || '').trim());
  }

  function truncNote(p, hasLink) {
    p = p || {};
    var shown = p.chars != null ? p.chars : String(p.text || '').length;
    var total = p.total_chars != null ? p.total_chars : shown;
    // ⚠⚠ 2026-10-03 修：原来无条件写「全文共 N 字符」。
    //   而 `p.total_chars` 是**后端换完节之后**才算的
    //   （`app/backend/library.py:1801` `_pick_section` 先把正文换成那一节，
    //   `:1803/:1809` 随后才算 `truncated` 与 `total_chars`）
    //   ⇒ 点任意小节时，这个 N 是**那一节**的长度，却顶着「全文」两个字。
    //
    //   ⚠ 真库**现在就有**这样一篇，不是假想可达性：
    //       2608.14877v1 的小节 `...` 共 276,976 字 / 173 块
    //       > MAX_FULLTEXT_CHARS=200,000（library.py:75）
    //   ⇒ 提示会说「全文共 276976 字符」，而它是一节。
    //
    //   同文件 `fulltextHeadLabel` 早就分开了这两种口径，判据现在共用
    //   `isSectionView`（见其注释），免得两处再漂移。
    var scopeTxt = isSectionView(p) ? '本节' : '全文';
    var head = '⚠ 已截断：后端只返回前 ' + String(shown) + ' 字符，' +
      scopeTxt + '共 ' + String(total) + ' 字符。';
    if (hasLink) return head + '要读完整全文请打开上面的原文链接。';

    // ---- 没有原文链接时 ----
    //
    // ⚠⚠ 2026-10-04 重写。原来那句有三处不成立：
    //
    //   ①「可在论文库里**删掉它**」指向一个**全产品不存在**的控件。
    //      `grep -rn "DELETE" app/frontend/js/` 在论文面板零命中；
    //      `papers.js` 头部的接口清单里明写：
    //        「DELETE /api/papers/{id} —— ⚠ 本文件**故意不给删除按钮**：
    //          该端点无鉴权、不可逆、没有二次确认。」
    //      ⇒ 这是「把人指到不存在的控件」那一族，而且指的是**不可逆**操作。
    //      同族的另一处是 `ee232e3` 修的「点『重新探测』」——那个按钮
    //      全仓也不存在。
    //
    //   ②「界面上读不到剩下的部分」是**假结论**。同一屏正上方的小节导航
    //      由 `_sections_of`（`library.py:1889`）给出，**与 200k 上限无关**，
    //      逐节点过去能读完整篇。真库实测：16 篇超长论文里 **15 篇**
    //      最长的一节都 < 200k（小节这条路救得了），只有 2608.14877v1
    //      的小节 `...`(276,976) 救不了。
    //      ⇒ 「读不到」这个断言要**看有没有小节**才能下，不能无条件说。
    //
    //   ③「改用文本版 PDF 重新导入」治不了 200k **字符上限** ——
    //      用户导入的就是 PDF，截断的原因是长度，不是缺文本层。
    //
    // ⇒ 改成：只说**确实知道**的（这篇没有原文链接），并指向**确实在**的
    //   （上面的小节导航）。真的一个出口都没有时，才说读不到。
    var hasSections = Array.isArray(p.sections) && p.sections.length > 0;
    if (hasSections) {
      return head + '这篇没有原文链接，可以点上面的小节逐节读；'
        + '单节本身太长时同样会截断。';
    }
    return head + '这篇没有原文链接，上面也没有可展开的小节 —— '
      + '剩下的部分在这个 app 里读不到。';
  }

  function currentSectionLabel(o) {
    if (!o || !o.fulltext) return '';
    // ⚠⚠⚠ 2026-10-07 修：整篇视图下**根本没有小节**，锚点必须留空。
    //
    // 原来无条件 `backend[ftSection]`，而**整篇视图里 `ftSection` 是初值 0**
    // （`:1341` 的 `ftSection: 0`，只有点小节按钮才会被改写）。
    // ⇒ 用户在整篇里从任意位置（比如「3. Experiments」那段）记摘录，
    //   `saveExcerpt` 里 `String(_lib.ftName || currentSectionLabel(_lib) || '')`
    //   会写成 **第 0 个小节的名字，并落进 `notes.section`**。
    // ⇒ 那不是「锚点名字不好看」，是**把不属于那一节的内容永久归到那一节**，
    //   点回去还跳到别的章节。
    //
    // ⚠ 用 `isSectionView`（**后端**给的 `p.section` / `matched_sections`）
    //   判定，不自己猜 —— 与小节导航用的是同一张表。
    if (!isSectionView(o.fulltext)) return '';
    try {
      var i = Number(o.ftSection) || 0;
      // ⚠⚠ 2026-10-03 修：**索引必须对得上后端的小节表**。
      //
      // 原来无条件用 `splitFulltextSections(markdown)` 自己切一遍，
      // 拿 `ftSection` 去索引**那个自己切的数组** —— 而 `ftSection`
      // 来自**后端** `fulltext.sections` 的导航，两个数组根本不是一回事。
      // 真库 2305.16291v1 实测（5/5 全错）：
      //
      //   后端 sections（20 个）：（前言）/ 2 Method / 3 Experiments / …
      //   前端 split（ 2 个）：开头（元信息）/ References
      //
      //   ftSection=0  真小节（前言）        锚点显示 开头（元信息）   ❌
      //   ftSection=1  真小节 2 Method      锚点显示 References       ❌ 最恶劣
      //   ftSection=2  真小节 3 Experiments 锚点显示（越界 ⇒ 空串）  ❌
      //
      // ⇒ 后果不是「名字不好看」：用户在小节导航里选了「2 Method」再记摘录，
      //   锚点会写成 **References**，而且 `body.section` 把它**存进库** ⇒
      //   摘录永久归错节，点回去跳到 References。`ftSection≥2` 时锚点更是空的
      //   （这一整篇都摘不到小节锚点）。
      //
      // ⇒ 所以顺序是：**后端 sections 优先**（它才是导航用的那张表），
      //   只有老后端没给 sections 时才退回前端切分。
      // ⚠ 「开头（元信息）」是 `splitFulltextSections` 给「标题之前那段」
      //   造的占位名，原文里**没有这一节**。真库实测那段内容是抓取水印
      //   （`Title: …` / `URL Source: https://www.biorxiv.org/…`）或
      //   PDF 转出来的目录（`- 1 Introduction - 2 Method …`）。
      //   把它当小节名露出去，等于宣称论文里有这么一节。
      var backend = Array.isArray(o.fulltext.sections)
        ? o.fulltext.sections : null;
      if (backend && backend.length) {
        return String(backend[i] == null ? '' : backend[i]).trim();
      }
      var secs = splitFulltextSections(o.fulltext.markdown || o.fulltext.text || '');
      var sec = (secs && secs[i]) || null;
      // ⚠ 2026-10-03 修：原来 `return sec || ''` 返回的是**对象**
      //   （splitFulltextSections 每项是 `{title, level, body}`），
      //   而消费方 `esc(String(sec))` ⇒ 摘录锚点显示成 **「[object Object]」**，
      //   并且 `body.section` 也把这个字符串存进库里 —— 摘录锚错节且不可读。
      //   调用方要的是**小节名**，不是整个小节对象。
      return sec ? String(sec.title || '') : '';
    } catch (e) { return ''; }
  }

  /**
   * 全文按小节切（后端返回的 Markdown 有 `## ` 标题），**只渲染当前小节**。
   * 原因：一篇全文实测 4.8 万字符，长的能到 60 万；一次性 innerHTML 会卡死界面。
   * 一个小节还是太长时再按 chunk 切，"继续显示"追加。
   */
  function splitFulltextSections(text) {
    var src = String(text == null ? '' : text).replace(/\r\n/g, '\n');
    if (!src.trim()) return [];
    var lines = src.split('\n');
    var out = [];
    var cur = { title: '开头（元信息）', level: 0, lines: [] };
    for (var i = 0; i < lines.length; i++) {
      var m = /^(#{1,6})\s+(.+?)\s*$/.exec(lines[i]);
      if (m) {
        if (cur.lines.length) out.push({ title: cur.title, level: cur.level, body: cur.lines.join('\n').trim() });
        cur = { title: m[2].trim(), level: m[1].length, lines: [] };
      } else {
        cur.lines.push(lines[i]);
      }
    }
    if (cur.lines.length) out.push({ title: cur.title, level: cur.level, body: cur.lines.join('\n').trim() });
    return out.filter(function (s) { return s.body; });
  }

  // 「这篇能不能读到全文」——**以后端为准**，前端不自己拼条件。
  //
  // 为什么要有这个函数而不是直接写 `d.readable`：
  //   ① 老后端没有 `readable` 键（undefined）时退回 `has_fulltext`，
  //      不让升级前后的行为突然变一半；
  //   ② `chunk_count > 0` 是一条**独立证据**（库里确实有正文块），
  //      即使后端是介于两者之间的版本也能正确放行。
  // 详见 `app/backend/library.py::_summary()` 的 docstring。
  function paperReadable(d) {
    if (!d) return false;
    if (d.readable !== undefined) return !!d.readable;
    if (d.fulltext_kind === 'chunks') return true;
    if (Number(d.chunk_count) > 0) return true;
    return !!d.has_fulltext;
  }

  // ── 「有全文 / 仅片段 / 仅卡片」三态徽章 —— **纯函数**，且必须导出 ──
  //
  // ## 为什么不能用 has_fulltext 一刀切（2026-10-03 修）
  // 徽章原本写的是 `d.has_fulltext ? '有全文' : '仅卡片'`，而**按钮**的门控
  // 用的是 `paperReadable(d)`。两个判据语义不同：
  //   has_fulltext  「有一个 .txt 全文文件」（还要不是抓取残骸）
  //   readable      「有**任何**可读的东西」（.txt，或能从 chunks 重组）
  // 于是同一屏上两个元素互相打架：徽章写「仅卡片」、下面却渲染出
  // 「看全文」按钮。
  //
  // 真库实测（2026-10-03，837 篇）：
  //     has_fulltext=True  readable=True  kind=txt     → 833 篇
  //     has_fulltext=False readable=True  kind=chunks  →   4 篇  ← 徽章在撒谎
  // 而且这 4 篇里有 **Attention Is All You Need**（`paper_deep_read` 的
  // 默认论文）与 **Dense Passage Retrieval**（`literature_map` 的默认方向）
  // —— 正是新用户最可能打开的那两篇。
  //
  // ## 讽刺之处
  // 按钮门控那段代码的注释（`2364` 附近）**自己就写着**：
  //     「库里有全文，界面说没有。后端 get_fulltext() 里从 chunks 重建的
  //       分支 2026-10-01 就写好了，端点修好了而界面到不了。」
  // ⇒ 2026-10-01 修了**按钮**、漏了**徽章**。同屏两个判据必须同源。
  function fulltextBadge(d) {
    if (!d) return '仅卡片';
    if (d.has_fulltext) return '有全文';
    // 有东西能读，但不是全文文件：说「仅片段」而不是「仅卡片」——
    // 「仅卡片」会被读成「点进去什么都看不到」。
    if (paperReadable(d)) return '仅片段';
    return '仅卡片';
  }

  // ── 「只有摘要」徽章（2026-10-20）──────────────────────────────
  //
  // 界面四件事第 ① 件的**第一档**：卡片要标明这篇是「读了正文」还是
  // 「只有摘要」。用户的原话：「每张标明这篇是读了正文、只有摘要，
  // 还是还缺向量」——第三档（向量）见下面的 `vectorBadgeHtml`。
  //
  // ⚖⚠ **为什么不能靠「有没有块」判**（这是本条存在的全部理由）：
  //   真库实测（2026-10-20）：全库 18,962 篇里 **2,999 篇（15.8%）**
  //   的块数只有 1~3 块，块内容**就是标题 + 摘要**（抽样逐条看过：
  //   `arxiv:2605.07821` 1 块 1,614 字；`cvf:Han_TV2TV_…` 3 块 =
  //   标题 72 字 + 摘要两段 1,800/416 字）；其余 15,939 篇（84.1%）
  //   块数 ≥ 20、正文完整。
  //   ⇒ 「有块 ⇒ 有正文」会把那 15.8% 算成有正文 ⇒ 卡片上不亮警示档
  //   ⇒ 用户看着像正常论文，**引到的却是摘要**，而界面一个字都不说。
  //
  // ⚖ 档位与口径都由**后端**给（`body_grade`）⇒ 前端不自己数块、不自己猜。
  //   ⛔ 后端没给这个键时**不显示任何徽章**（字段缺失 ≠ 它有正文）。
  function bodyGradeBadge(o) {
    if (!o || typeof o !== 'object') return '';
    var g = String(o.body_grade || '');
    if (g !== 'abstract_only') return '';
    return '<span class="papers-badge papers-badge-warn" title="' +
      esc('这篇论文库里只有标题和摘要，没有正文全文。' +
        '检索只能命中摘要，引用它时不能当论文正文原话用。') +
      '">⚠️ 只有摘要</span>';
  }

  // ── 「缺向量」徽章（2026-10-20）────────────────────────────────
  //
  // 界面四件事第 ① 件的**最后一档**：卡片要标明「这篇是读了正文、
  // 只有摘要，还是还缺向量」。前两档是 `fulltextBadge`，这一档是**向量**。
  //
  // ⚖ 为何值得标（2026-10-20 真库 6.10 GB 实测）：
  //   全库 1,091,452 块里 **129,253 块没有向量**，分布在
  //   **10,593 / 18,959 篇**里 ⇒ **55.9% 的论文**有一块以上的正文
  //   在聊天那条路（概念级检索）召不回 ⇒ 而卡片上原先一点都看不出来。
  //
  // ⚠⚠ 三条不许（与本文件其它渲染函数同一套口径）：
  // 1. ⛔ **老后端没给 `vector` 字段时不许显示徽章** ——
  //    显示一个「有向量」就是**编了一个结论**（字段缺失 ≠ 有向量）。
  // 2. ⛔ **「量不到」不许渲染成「有向量」，也不许渲染成 0** ——
  //    后端给 `state:"missing"` 就写「量不到」。
  // 3. ⚖ **状态与口径都是后端给的**（`state` / `semantic_ok` / `what`）⇒ 前端不自己数块、
  //    不自己算百分比。
  function vectorBadgeText(v) {
    if (!v || typeof v !== 'object') return '';
    var st = String(v.state || '');
    if (st === 'ok') return '有向量';
    if (st === 'partial') return v.semantic_ok === true ? '有向量' : '⚠️ 部分缺向量';
    if (st === 'none') return '⚠️ 缺向量';
    if (st === 'empty') return '无正文块';
    if (st === 'missing') return '⚠️ 向量量不到';
    return '';
  }

  function vectorBadgeHtml(paper) {
    var v = (paper && paper.vector) ? paper.vector : null;
    var text = vectorBadgeText(v);
    if (!text) return '';
    var st = String(v.state || '');
    // ⚠ 「量不到」也走警示档：它是**系统的问题**（用户看不到这篇的真状态），
    //   而不是一个安静的事实 ⇒ 必须能一眼看见。
    var warn = ((st === 'partial' && v.semantic_ok !== true) || st === 'none' || st === 'missing');
    var tip = String(v.what || '');
    return '<span class="papers-badge' + (warn ? ' papers-badge-warn' : '') +
      '" title="' + esc(tip) + '">' + esc(text) + '</span>';
  }

  // ── 「无法引用」徽章 ──────────────────────────────────────────
  //
  // 与上面「无正文」是**两个方向**的问题，别混：
  //   无正文  = 有元数据，但检索不到它的内容（`readable===false` 且 0 块）
  //   无法引用 = 有内容，但**说不出这是什么文献**（作者/年份/摘要全空）
  //
  // 2026-10-04 真机实测（后端起在当前源码、论文库 837 篇）：
  // 用户库里混着 3 条**测试夹具**（同一秒入库、meta 里
  // `stale_pdf_path` 指向 `/tmp/test_papers/`）：
  //
  //   Attention Is All You Need              1 块  摘要 0 字  年份 null
  //   Denoising Diffusion Probabilistic...   1 块  摘要 0 字  年份 null
  //   Dense Passage Retrieval for Open QA    1 块  摘要 0 字  年份 null
  //
  // 三条都**不是**「无正文」那一类（有块 ⇒ 那个徽章不亮），
  // 所以列表里看着完全正常：标题是真的，徽章是「仅片段」。
  // 而实测一次真实提问「Transformer 的注意力机制为什么用点积？
  // 论文里怎么说的？」，返回的出处里就有
  // 「Attention Is All You Need」这条桩。
  //
  // ⇒ 引用它的读者无从判断出处（谁写的、哪一年、什么期刊），
  //   而这个毛病**界面上没有任何地方说得出**。
  //
  // 判据只用后端 `_summary` 已有的三个事实（authors / year / abstract），
  // 不新增字段、不在前端猜。
  function uncitableBadge(o) {
    // ⚠ 「键不存在」= **不知道**，「键存在但为空」= 真的没有。
    //   老后端可能整组不给这三个键（`readable` 就有过同样的先例：
    //   `!undefined` 为 true 会让满屏论文都被标成「无正文」）。
    //   不知道时**不许**判红 —— 那是最坏的一种假标。
    if (!('authors' in o) && !('year' in o) && !('abstract' in o)) return '';
    var hasAuthors = Array.isArray(o.authors) && o.authors.length > 0;
    var hasYear = o.year != null && o.year !== '';
    var hasAbstract = !!(o.abstract && String(o.abstract).trim());
    if (hasAuthors || hasYear || hasAbstract) return '';
    return '<span class="papers-badge papers-badge-warn" title="' +
      esc('这条记录只有标题：没有作者、年份、摘要。引用它时读者无从判断出处，' +
        '多半是导入时的占位或测试数据（本项目**没有**删除按钮，' +
        '要清掉它得用 DELETE /api/papers/{id}）') +
      '">⚠️ 无法引用</span>';
  }

  // ── 全文内查找 ────────────────────────────────────────────────
  //
  // 搜索范围**由渲染时记下的 `_lib.ftFindScope` 决定**，不从 `p.text` 现推。
  // 为什么必须这样：`renderFulltextHtml` 有两条分支 ——
  //   ① 服务端切好的小节（PDF 路径）：`body === p.text`；
  //   ② 本地 markdown `^#{1,6}` 切分：`body` 只是**当前那一节**。
  // 2026-10-02 那一版直接搜 `p.text`，走分支 ② 时报的是**全篇**命中数，
  // 而屏幕上只有一节 —— 数和眼前的东西对不上，正是本项目反复栽的坑。
  // 现在数的是**真正铺在屏幕上的那段字符串**，措辞按构造就不可能说谎。
  //
  // 四个必须诚实的地方（都有判据，见 tests/fulltext_find.test.mjs）：
  //   ① 被 200k 截断、或只渲染了前 FT_CHUNK_CHARS 字时，措辞带上
  //      「只搜了已显示的 N 字，全文共 M 字」。
  //   ② 0 命中就说 0 命中，不退回「大概没有」。
  //   ③ 计数不区分大小写（找 Transformer / transformer 期望同一结果）。
  //   ④ **不报「定位 N」**。那需要把字符下标映射回 DOM；2026-10-02 那一版
  //      用 `box.scrollIntoView({block:'center'})` 冒充，探针实测它只收到
  //      `{block:'center'}` —— 滚的是**整块**居中，与第 N 个字符毫无关系。
  //      数字看着精确、滚动是随机的，比不滚更糟。改成给**命中上下文**：
  //      纯字符串函数，位置与转义都能验，且读到哪儿一眼看见。

  /** 与全局 `esc` 同义。单独一份是为了让查找这一块能被整段切出来单测。 */
  function ftEsc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  /** 全部命中的 [start, end) 区间。非重叠、不区分大小写。 */
  function ftFindSpans(q) {
    var sc = ftFindScope();
    var text = String(sc.text || '');
    var needle = String(q == null ? '' : q);
    if (!needle) return [];
    var hay = text.toLowerCase(), nd = needle.toLowerCase();
    var out = [], from = 0, i;
    while ((i = hay.indexOf(nd, from)) >= 0) {
      out.push([i, i + nd.length]);
      from = i + nd.length;          // 非重叠：aaaa 里的 aa 只算 2 处
    }
    return out;
  }

  /**
   * 本次可搜的文本 + 已渲染长度 + 该怎么措辞。
   * 正常路径由两条渲染分支各写一次；这里兜住「没记过」的老载荷。
   *
   * ⚠ 兜底分支的措辞**故意与 ftScopeLabel 不同**：走到这里说明没人记过
   *   `rendered`，那我们并不知道屏幕上有多少 —— 说「已显示」是猜的。
   */
  function ftFindScope() {
    var sc = _lib.ftFindScope;
    if (sc && typeof sc === 'object' && sc.text != null) return sc;
    var p = _lib.fulltext || {};
    var t = String(p.text || '');
    var total = Number(p.total_chars) || t.length;
    return {
      text: t, rendered: t.length, total: total,
      // ⚠ 兜底分支同样不能说死「全文」：走这条路说明没人记过 rendered，
      //   但 section 在不在载荷里是知道的。
      label: p.truncated
        ? ('只搜了本次返回的 ' + t.length + ' 字，' +
           (isSectionView(p) ? '本节' : '全文') + '共 ' + total + ' 字')
        : (p.section ? '只搜了这一节' : ''),
    };
  }

  /**
   * 措辞只有这一处生成，别的地方别再各写各的。
   *
   * ⚠ `scope` 是**节视图/全文视图**的判据来源，必须走 `isSectionView(p)`
   *   —— 同一屏的 `truncNote`（:2839）也用它，两处共用一个函数才不会漂移。
   *
   * 2026-10-04 修掉的缺陷：这里原来**无条件**写「全文共 N 字」，
   * 而 `total` 在生产里是**那一节**的长度。实测（子 agent 用生产函数实调）：
   *     2608.10812v2 的 `E Full On-Policy Distillation Results` 节
   *     → 界面显示「只搜了已显示的 40000 字，全文共 172439 字」
   *     → 而 172439 是**节长**，同屏 truncNote 已经正确地说「本节共 …」
   *   真库实测 173 个小节 / 154 篇论文超过 FT_CHUNK_CHARS(40000)，
   *   约 1/5 的论文可命中。
   *
   * ⚠ 既有两条守卫都没抓到它，原因是**夹具喂了整篇长度**：
   *   `fulltext_find.test.mjs` 传 `total: 1144589` / `total: full.length`，
   *   假设 `total` 是全文长 —— 而生产里在节视图下从来不是。
   *   `cite_leg_and_scope_honesty.test.mjs` 的口径守卫只切了 `truncNote`。
   */
  function ftScopeLabel(sectionNote, rendered, total, scope) {
    var bits = [];
    if (sectionNote) bits.push(sectionNote);
    if (Number(rendered) < Number(total)) {
      // ⚠ 拿不到判断时**不加** scope 后缀，而不是默认说「全文」——
      //   「读不到是哪一节」时宁可少说，也不要说错（故障不能渲染成肯定结论）。
      var word = scope === 'section' ? '本节' : '全文';
      bits.push('只搜了已显示的 ' + Number(rendered) + ' 字，' +
        word + '共 ' + Number(total) + ' 字');
    }
    return bits.join(' · ');
  }

  function ftFindStats(q) {
    var sc = ftFindScope();
    var spans = ftFindSpans(q);
    // ⚠ 不把 spans 带出去：20 万字全文搜一个高频词能有上万处，
    //   而调用方（ftFindRender）只要个数。把数组挂在返回值上
    //   就是本项目记过的那种「新字段没人读」。
    return {
      hits: spans.length,
      at: spans.length ? spans[0][0] : -1,
      total: String(sc.text || '').length,
      needle: String(q == null ? '' : q),
    };
  }

  /**
   * 当前命中的上下文片段，命中部分用 `<mark>` 标出。
   * 纯字符串：没有 DOM 依赖，转义与截断都能单测。
   */
  function ftFindContext(q, at, width) {
    var text = String(ftFindScope().text || '');
    var needle = String(q == null ? '' : q);
    var w = Number(width) || 90;
    if (!needle || at == null || at < 0 || at >= text.length) return '';
    var start = Math.max(0, at - w);
    var end = Math.min(text.length, at + needle.length + w);
    return (start > 0 ? '…' : '') +
      ftEsc(text.slice(start, at)) +
      '<mark class="papers-ft-hit-ctx">' + ftEsc(text.slice(at, at + needle.length)) + '</mark>' +
      ftEsc(text.slice(at + needle.length, end)) +
      (end < text.length ? '…' : '');
  }

  /** 把「搜到几处 / 搜的是哪一段」如实写进结果行。 */
  function ftFindRender(q) {
    var sc = ftFindScope();
    var out = document.querySelector('[data-ftfind-out]');
    var s = ftFindStats(q);
    // 改词就回到「还没定位」状态，否则 ↑↓ 会拿着上一词的序号去数新词。
    if (_lib.ftFindQ !== String(q == null ? '' : q)) {
      _lib.ftFindQ = String(q == null ? '' : q);
      _lib.ftFindCur = -1;
    }
    if (!String(q || '').trim()) {
      if (out) out.textContent = '';
      return s;
    }
    if (!out) return s;
    var tail = sc.label ? '（' + sc.label + '）' : '';
    out.textContent = s.hits ? (s.hits + ' 处' + tail) : ('没有命中' + tail);
    return s;
  }

  /** ↑ / ↓ 在命中之间跳（首尾循环），并显示当前那处的上下文。 */
  function ftFindStep(dir) {
    var inp = document.querySelector('[data-ftfind]');
    var out = document.querySelector('[data-ftfind-out]');
    var q = inp ? String(inp.value || '') : '';
    var sc = ftFindScope();
    var spans = ftFindSpans(q);
    _lib.ftFindQ = q;
    if (!spans.length) { _lib.ftFindCur = -1; ftFindRender(q); return; }
    var d = Number(dir) >= 0 ? 1 : -1;
    var cur;
    if (_lib.ftFindCur == null || _lib.ftFindCur < 0 || _lib.ftFindCur >= spans.length) {
      // 第一次 / 换了词：↓ 从头、↑ 从尾，都符合直觉
      cur = d > 0 ? 0 : spans.length - 1;
    } else {
      cur = (_lib.ftFindCur + d + spans.length) % spans.length;   // 循环，不卡死
    }
    _lib.ftFindCur = cur;
    if (!out) return;
    var head = '第 ' + (cur + 1) + '/' + spans.length + ' 处' + (sc.label ? '（' + sc.label + '）' : '');
    var at = spans[cur][0];
    // 命中在还没渲染出来的那截里：**说清**，不假装已经滚过去了。
    if (at >= Number(sc.rendered) && Number(sc.rendered) < Number(sc.total)) {
      out.textContent = head + ' · 在还没显示的部分，点「继续显示」才能看到';
      return;
    }
    out.innerHTML = ftEsc(head) + ' · ' + ftFindContext(q, at, 90);
  }

  /**
   * 「本文全文是由片段重建的」——**两条渲染路径共用**。
   *
   * ⚠ 2026-10-07 抽出来：`renderServerSections` 与整篇兜底路径
   *   各抄了一份，抄漏的那份让 `source=chunks` 的论文
   *   **看不到「重叠已消解」**（真库 88 篇会走兜底）。
   *   抄两份的文案，日志里已经因此错过一次。
   */
  function chunksRebuildNote(p) {
    if (!p || p.source !== 'chunks') return '';
    return '<div class="papers-note">本文全文由数据库里的 ' +
      esc(String(p.chunks != null ? p.chunks : '?')) + ' 个片段重建' +
      (p.overlap_trimmed ? '，相邻片段的重叠已消解。' : '。') + '</div>';
  }

  function renderFulltextHtml(payload, opts) {
    var o = opts || {};
    var p = payload || {};
    // 全文内查找。**刻意放在前端做**：全文已经在 `p.text` 里，
    // 后端一个参数都不用加 —— 少一处后端改动就少一处「新字段没人读」的可能。
    // 搜索范围与措辞由两条分支各自写入 `_lib.ftFindScope`（见 ftFindScope）。
    var head = '<div class="papers-ft-head">' +
      '<span class="papers-ft-title">' + esc(fulltextHeadLabel(p)) + '</span>' +
      '<span class="papers-ft-find">' +
      '<input class="papers-ft-find-input" type="search" autocomplete="off" ' +
      'placeholder="在这篇里找…" data-ftfind="1" aria-label="在这篇全文里查找">' +
      '<span class="papers-ft-find-out" data-ftfind-out="1"></span>' +
      '<button class="papers-btn papers-btn-sm" data-act="ft-find-prev" type="button">↑</button>' +
      '<button class="papers-btn papers-btn-sm" data-act="ft-find-next" type="button">↓</button>' +
      '</span>' +
      (p.source_path ? '<span class="papers-ft-path" title="全文文件路径">' +
        esc(String(p.source_path)) + '</span>' : '') + '</div>';

    // ⚠ 截断必须显式说明。静默显示半篇 = 让用户以为论文就这么长。
    var trunc = p.truncated
      ? '<div class="papers-ft-trunc">' + esc(truncNote(p, hasFulltextLink(o))) + '</div>'
      : '';
    if (p.formula_evidence && p.formula_evidence.state === 'needs_review') {
      trunc += '<div class="papers-note">⚠ 公式抽取或展示有残缺迹象，原字符未修复；请核对原文，不能据残片确认推导。</div>';
    }
    if (p.formula_evidence && p.formula_evidence.ranges_complete === false) {
      trunc += '<div class="papers-note">公式边界检查达到显示预算，后续区间尚未确认。</div>';
    }


    // 后端切好的小节（PDF 路径）优先。⚠ 不要退回 splitFulltextSections：
    //   那是 markdown `^#{1,6}` 切分，而 PDF 正文**没有 `#`**，
    //   于是对导入的论文恒切出 1 个叫「开头（元信息）」的假小节 ——
    //   界面上「有小节功能」但实际不可用，这正是本次要修的。
    var names = Array.isArray(p.sections)
      ? p.sections.filter(function (x) { return !!String(x || '').trim(); })
      : [];
    if (names.length) return renderServerSections(p, names, head, trunc, o);

    var sections = splitFulltextSections(p.text);

    // ⚠⚠⚠ 2026-10-07 修两处「说反了」。两处都把**一件很具体的事**
    //   报成了**另一件很严重的事**，方向恰好相反。
    //
    // ① `section_missing`（**这一节不存在**）时 `p.text` 是空的，
    //    原来落进下面那条「全文内容是空的」。
    //    ⇒ 用户读到「全文内容是空的」会以为**整篇论文没正文**，
    //      于是去重新导入 —— 而重导也修不好，因为问题在这一节。
    //    ⇒ `renderServerSections` 对同一个字段说的是
    //      「论文里没有「X」这一节」（`:4048`），两条路径口径相反。
    if (p.section_missing) {
      return '<div class="papers-fulltext">' + head + trunc +
        '<div class="papers-note">⚠ 论文里没有「' +
        esc(String(p.section || '')) +
        '」这一节（可能索引时的章节判定与现在不同）。' +
        '**这一节不存在 ≠ 整篇没有正文**。</div></div>';
    }

    // ② 切不出小节 ≠ 全文是空的。
    //   `splitFulltextSections` 是 markdown `^#{1,6}` 切分，而**只有目录
    //   的 PDF** 正文整篇都是标题行 ⇒ 每节 body 都是空 ⇒ 被 filter 掉
    //   ⇒ 返回 0 节，而 `p.text` 实实在在有内容。
    var notes = '';
    if (!sections.length && String(p.text || '').trim()) {
      sections = [{ title: '整篇', body: String(p.text || '') }];
      notes += '<div class="papers-note">ℹ 这篇全文里没有可识别的小节标题' +
        '（常见于只有目录的 PDF），下面按整篇铺开；检索范围不受影响。</div>';
    }
    // 走到这里才是真的空。
    if (!sections.length) {
      return '<div class="papers-fulltext">' + head + trunc +
        '<div class="papers-note">这篇没有正文内容（全文文本为空，' +
        '不是「切不出小节」）。</div></div>';
    }

    // ⚠ 2026-10-07：`source=chunks` 的「重建 / 重叠已消解」标注
    //   原来只有 `renderServerSections` 那条路径有，这条兜底路径整块丢失
    //   （真库 88 篇会走到这里）⇒ 用户看到的正文是重建的，却没有任何说明。
    notes += chunksRebuildNote(p);

    var cur = Number(o.section) || 0;
    if (cur >= sections.length) cur = 0;

    var nav = '<div class="papers-ft-nav">' + sections.map(function (s, i) {
      return '<button type="button" class="papers-ft-sec' + (i === cur ? ' on' : '') + '"' +
        ' data-act="ft-sec" data-sec="' + esc(String(i)) + '">' + esc(s.title) + '</button>';
    }).join('') + '</div>';

    var body = sections[cur].body;
    var chunk = Number(o.chunk) || FT_CHUNK_CHARS;
    var slice = body.slice(0, chunk);
    // 只用后端显示文本的精确坐标；小节 body 必须是唯一原子串才映射。
    var formulaData = p.formula_evidence;
    if (formulaData && formulaData.offset_basis === 'displayed_text' && formulaData.offset_unit === 'utf16' && Array.isArray(formulaData.display_ranges)) {
      var sourceBody = String(p.text || '');
      var offset = sourceBody === body ? 0 : sourceBody.indexOf(body);
      if (offset >= 0 && (sourceBody === body || sourceBody.lastIndexOf(body) === offset)) {
        formulaData.display_ranges.forEach(function (range) {
          if (!Array.isArray(range) || !Number.isInteger(range[0]) || !Number.isInteger(range[1]) ||
              range[0] < 0 || range[0] >= range[1] || range[1] > sourceBody.length) return;
          var a = range[0] - offset, b = range[1] - offset;
          if (a >= 0 && a < slice.length && b > slice.length) {
            slice = body.slice(0, a);
            notes += '<div class="papers-note">当前显示窗口放不下完整公式，已保留到公式之前；请继续展开或核对原文。</div>';
          }
        });
      } else if (slice.length < body.length && formulaData.explicit_regions_seen > 0) {
        notes += '<div class="papers-note">当前小节未能确认公式显示边界，请继续展开并核对原文。</div>';
      }
    }

    // 记下本次**真正铺在屏幕上的**那段。查找只搜它 —— 上面那句注释里
    // 说过为什么不能直接搜 p.text：那会把别的小节的命中也算进来。
    _lib.ftFindScope = {
      text: body,
      rendered: slice.length,
      total: body.length,
      label: ftScopeLabel(
        sections.length > 1 ? '只搜了这一节（' + sections[cur].title + '）' : '',
        slice.length, body.length,
        sections.length > 1 || isSectionView(p) ? 'section' : 'full'),
    };
    var more = body.length > chunk
      ? '<button type="button" class="papers-btn" data-act="ft-more" data-sec="' +
        esc(String(cur)) + '">继续显示后面的 ' + Math.min(chunk, body.length - slice.length) +
        ' 字符（还剩 ' + (body.length - slice.length) + '）</button>'
      : '';

    return '<div class="papers-fulltext">' + head + trunc + nav + notes +
      '<div class="papers-ft-body">' + mdBlock(slice, o.md, 'papers-ft-md') + '</div>' + more + '</div>';
  }

  /**
   * 服务端小节视图：小节由后端切好，前端只负责「点哪个就请求哪个」。
   *
   * ⚠ 点小节会**重新请求**（`?section=名称`），不是本地切片 ——
   *   本地切片需要知道每个小节在整篇里的起止位置，而后端返回的
   *   `text` 是**已经过滤过**的那一节，两边对不上。
   *   代价是每次点击一次本地往返（~5ms），换来的是与后端判定口径
   *   **完全一致** —— 前端自己猜边界必然会和 `?section=` 的匹配规则分叉。
   */
  function renderServerSections(p, names, head, trunc, o) {
    var cur = String(o.name == null ? '' : o.name).trim();
    var all = (Array.isArray(names) ? names : []).map(function (n) { return String(n); });
    // ⚠ 默认折叠是这个导航存在的原因（2026-10-02 真库实测 837 篇）：
    //   全库 15734 个小节按钮，>20 节的 300 篇，最多的 2608.00133v1 有 **813** 个
    //   （其实是一整本书的目录级标题：`Who this book is for` …）。
    //   全铺会把正文顶到几屏之后，点一次小节又把整面墙重新 innerHTML。
    //   模式照抄上面 facets 侧栏的「前 N 个 + 全部 N 个 ▾ / 收起 ▴」，阈值共用 FACET_TOP_N。
    var expanded = !!o.navAll;
    var shown = all;
    if (!expanded && all.length > FACET_TOP_N) {
      shown = all.slice(0, FACET_TOP_N);
      // 正在看的那一节必须留在导航里：展开 → 点第 700 节 → 收起，
      // 若它被切掉，界面上就一个「当前」按钮都没有了（正文却还是那一节）。
      if (cur && shown.indexOf(cur) < 0) shown = shown.concat([cur]);
    }
    var nav = all.length
      ? '<div class="papers-ft-nav' + (expanded ? ' papers-ft-nav-all' : '') + '">' +
        '<button type="button" class="papers-ft-sec' + (cur ? '' : ' on') + '"' +
        ' data-act="ft-all">整篇</button>' +
        shown.map(function (n) {
          return '<button type="button" class="papers-ft-sec' +
            (n === cur ? ' on' : '') + '"' +
            ' data-act="ft-sec" data-sec-name="' + esc(n) + '">' + esc(n) + '</button>';
        }).join('') +
        (all.length > FACET_TOP_N
          ? (expanded
            ? '<button type="button" class="papers-ft-sec papers-ft-nav-more"' +
              ' data-act="ft-nav-less">收起 ▴</button>'
            : '<button type="button" class="papers-ft-sec papers-ft-nav-more"' +
              ' data-act="ft-nav-more">全部 ' + all.length + ' 个 ▾</button>')
          : '') +
        '</div>'
      : '';

    // 诚实标注：这一小节不存在 / 全文是重建的 / 块间重叠已消解
    var notes = '';
    if (p.section_missing) {
      notes += '<div class="papers-note">⚠ 论文里没有「' + esc(String(p.section || cur)) +
        '」这一节（可能索引时的章节判定与现在不同）。</div>';
    }
    // 本次**实际**合并了几节。后端先做精确匹配，只有精确一个都没命中
    // 才退回包含匹配（用户手输片段才会走到那一步）。
    // 不说的话，正文里混着别的小节看起来就像「这一节本来就这么长」。
    var matched = Array.isArray(p.matched_sections) ? p.matched_sections : [];
    if (matched.length > 1) {
      notes += '<div class="papers-note">ℹ 你要的是「' +
        esc(String(p.section || cur)) + '」，它没有精确同名的小节，' +
        '这里按名字包含合并了 ' + matched.length + ' 节：' +
        esc(matched.join('、')) + '。</div>';
    }
    if (p.source === 'chunks') {
      notes += chunksRebuildNote(p);
    }

    var body = String(p.text || '');
    if (!body.trim() && !p.section_missing) {
      return '<div class="papers-fulltext">' + head + trunc + nav +
        '<div class="papers-note">这一节的内容是空的。</div></div>';
    }
    var chunk = Number(o.chunk) || FT_CHUNK_CHARS;
    var slice = body.slice(0, chunk);
    // 只用后端显示文本的精确坐标；小节 body 必须是唯一原子串才映射。
    var formulaData = p.formula_evidence;
    if (formulaData && formulaData.offset_basis === 'displayed_text' && formulaData.offset_unit === 'utf16' && Array.isArray(formulaData.display_ranges)) {
      var sourceBody = String(p.text || '');
      var offset = sourceBody === body ? 0 : sourceBody.indexOf(body);
      if (offset >= 0 && (sourceBody === body || sourceBody.lastIndexOf(body) === offset)) {
        formulaData.display_ranges.forEach(function (range) {
          if (!Array.isArray(range) || !Number.isInteger(range[0]) || !Number.isInteger(range[1]) ||
              range[0] < 0 || range[0] >= range[1] || range[1] > sourceBody.length) return;
          var a = range[0] - offset, b = range[1] - offset;
          if (a >= 0 && a < slice.length && b > slice.length) {
            slice = body.slice(0, a);
            notes += '<div class="papers-note">当前显示窗口放不下完整公式，已保留到公式之前；请继续展开或核对原文。</div>';
          }
        });
      } else if (slice.length < body.length && formulaData.explicit_regions_seen > 0) {
        notes += '<div class="papers-note">当前小节未能确认公式显示边界，请继续展开并核对原文。</div>';
      }
    }

    // 同上：这一分支 `body === p.text`，但 `rendered` 仍要如实记 ——
    // 一节 10 万字时，屏幕上只有前 FT_CHUNK_CHARS 个。
    // ⚠ `total` 取 max(body.length, total_chars) 而不是直接信 total_chars：
    //   载荷不一致时（实测夹具就是 chars:4 而 text 有 5 个字符）直接信它
    //   会得出 rendered > total，后面 `rendered < total` 的判断就反了，
    //   于是「全都在屏幕上」被误报成「只搜了一部分」。
    var ftTotal = Math.max(Number(p.total_chars) || 0, body.length);
    _lib.ftFindScope = {
      text: body,
      rendered: slice.length,
      total: ftTotal,
      label: ftScopeLabel(p.section ? '只搜了这一节' : '', slice.length, ftTotal,
        isSectionView(p) ? 'section' : 'full'),
    };
    var more = body.length > chunk
      ? '<button type="button" class="papers-btn" data-act="ft-more">' +
        '继续显示后面的 ' + Math.min(chunk, body.length - slice.length) +
        ' 字符（还剩 ' + (body.length - slice.length) + '）</button>'
      : '';
    return '<div class="papers-fulltext">' + head + trunc + nav + notes +
      '<div class="papers-ft-body">' + mdBlock(slice, o.md, 'papers-ft-md') + '</div>' +
      more + '</div>';
  }

  // ---- 4.8 渲染汇总 -----------------------------------------------------

  /** 列表区（不含详情）。空态三态在这里分派。 */
  function renderResultsHtml(lib) {
    if (lib.loading && !lib.count) {
      return '<div class="papers-state papers-state-loading">正在读取论文列表…</div>';
    }
    if (lib.error) {
      // 网络错误 / 500 **如实显示**，不降级成"暂无数据"
      return '<div class="papers-empty papers-empty-err">' +
        '<div class="papers-empty-icon">⚠️</div>' +
        '<div class="papers-empty-title">论文列表读不到</div>' +
        '<div class="papers-empty-body">' + esc(String(lib.error)) + '</div>' +
        '<div class="papers-note">这条是真的接口错误（网络或后端 4xx/5xx），不是"库里没数据"。</div>' +
        '<button class="papers-btn" data-act="retry" type="button">重试</button></div>';
    }
    var kind = emptyStateKind(lib.listData, lib);
    if (kind !== 'ok' && !lib.count) {
      // data 一起传下去：空态要用后端报的 db_path 拼导入命令，
      // 否则打包版用户会导到 memory_store/ 去、app 照样空（见 emptyStateCopy）
      return renderEmptyStateHtml(kind, {
        state: lib,
        degradedReason: lib.degradedReason,
        degradedRemedy: lib.degradedRemedy,
        data: lib.listData
      });
    }
    var items = '';
    var grouped = effectiveSort(lib) === 'score' && lib.listData && lib.listData.score_order === 'scale_groups_v1';
    var lastGroup = '';
    for (var i = 0; i < lib.papers.length; i++) {
      var group = grouped ? scoreGroupLabel(lib.papers[i]) : '';
      if (group && group !== lastGroup) items += '<h4 class="papers-score-group">' + esc(group) + '</h4>';
      lastGroup = group;
      items += renderPaperItemHtml(lib.papers[i], i, lib);
    }
    return (lib.loading ? '<div class="papers-state papers-state-loading">正在刷新…（下面还是上一次的结果）</div>' : '') +
      renderSynthesisBar(lib) + renderSynthesisPanel(lib) + items + renderPagerHtml(lib);
  }

  // ── 论文整合（2026-10-18）────────────────────────────────────
  //
  // 与单篇解读的分工：解读 = 一次一篇；整合 = 选中 2~6 篇放一起对比。
  // 三条口径都由后端给，前端只转述：
  //   · 每篇的阅读范围（字符比例、已读/未读小节）；
  //   · 每条引句在**对应论文**摘录中的逐字核验（✅/⚠️）；
  //   · 记录的新鲜度（论文正文变化后 stale）。
  var SYNTH_MIN = 2;
  var SYNTH_MAX = 6;

  function selectedIds(lib) {
    return Object.keys((lib && lib.selected) || {});
  }

  function synthesisUrl(rid) {
    return '/api/papers/synthesis/' + encodeURIComponent(String(rid));
  }

  function synthesisExportUrl(rid) {
    return synthesisUrl(rid) + '/export';
  }

  function renderSynthesisBar(lib) {
    var ids = selectedIds(lib);
    if (!ids.length) return '';
    var canRun = ids.length >= SYNTH_MIN;
    return '<div class="papers-synthesis-bar">' +
      '<strong>已选 ' + ids.length + ' 篇</strong>' +
      (canRun ? '' : '<span class="papers-note">再选 ' + (SYNTH_MIN - ids.length) +
        ' 篇可整合（最多 ' + SYNTH_MAX + ' 篇）</span>') +
      '<button class="papers-btn papers-btn-primary" data-act="synth-run" type="button"' +
      (canRun ? '' : ' disabled') + '>整合选中</button>' +
      '<button class="papers-btn" data-act="synth-clear" type="button">清空选择</button>' +
      '</div>';
  }

  function synthesisListHtml(items) {
    if (!Array.isArray(items) || !items.length) return '';
    return '<ul class="papers-synthesis-list">' + items.map(function (item) {
      return '<li>' + esc(String(item)) + '</li>';
    }).join('') + '</ul>';
  }

  function renderSynthesisPanel(lib) {
    var h = '';
    if (lib.synthLoading) {
      h += '<div class="papers-synthesis papers-synthesis-loading">' +
        '正在整合选中的论文…（模型参与，可能要几十秒）</div>';
    }
    if (lib.synthError) {
      h += '<div class="papers-empty papers-empty-err"><div class="papers-empty-body">' +
        esc(String(lib.synthError)) + '</div>' +
        '<button class="papers-btn" data-act="synth-run" type="button">重试</button></div>';
    }
    var rec = lib.synth;
    if (!rec) return h;
    var syn = rec.synthesis || {};
    var papers = Array.isArray(rec.papers) ? rec.papers : [];
    h += '<div class="papers-synthesis">';
    h += '<div class="papers-synthesis-head"><strong>🧠 论文整合（' +
      papers.length + ' 篇）</strong>' +
      '<a class="papers-btn" href="' + esc(synthesisExportUrl(rec.record_id)) +
      '" download="paper-synthesis.md">导出 Markdown</a>' +
      '<button class="papers-btn" data-act="synth-clear" type="button">清空</button></div>';
    if (lib.synthStale) {
      h += '<div class="papers-digest-warn">⚠️ ' +
        esc(lib.synthStaleReason || '论文正文已变化，这份整合对应的是旧正文') +
        '。建议重新整合。</div>';
    }
    var ev = syn.evidence || {};
    h += '<div class="papers-synthesis-meta">状态：' +
      (rec.state === 'ok' ? '✅ 引句全部在对应论文摘录中命中' :
        ('⚠️ 部分引句未核验（' + (Number(ev.verified) || 0) + '/' +
          (Number(ev.total) || 0) + ' 命中）')) +
      (rec.reason ? '；' + esc(String(rec.reason)) : '') +
      (rec.created_at ? ' · 生成于 ' + esc(String(rec.created_at)) : '') +
      '</div>';
    if (papers.length) {
      h += '<div class="papers-synthesis-scope"><strong>阅读范围</strong><ul>' +
        papers.map(function (p) {
          var cov = p.coverage || {};
          var ratio = Math.round((Number(cov.selected_ratio) || 0) * 1000) / 10;
          return '<li><code>' + esc(String(p.paper_id || '')) + '</code> ' +
            esc(String(p.title || '')) + '：选取 ' +
            (Number(cov.selected_chars) || 0) + '/' + (Number(cov.corpus_chars) || 0) +
            ' 字符（' + ratio + '%）；未读：' +
            esc((cov.sections_omitted || []).join('、') || '无') + '</li>';
        }).join('') + '</ul></div>';
    }
    if (syn.overview) {
      h += '<div class="papers-field-block"><div class="papers-field-title">总体对比</div>' +
        '<div class="papers-field-body">' + esc(String(syn.overview)) + '</div></div>';
    }
    (syn.dimensions || []).forEach(function (dim) {
      h += '<div class="papers-field-title">' + esc(String(dim.name || '')) + '</div>';
      h += '<ul class="papers-synthesis-entries">' +
        (dim.entries || []).map(function (entry) {
          var mark = entry.verified ? '✅' : '⚠️';
          var out = '<li><div class="papers-synthesis-claim">' + mark + ' <code>' +
            esc(String(entry.paper_id || '')) + '</code> ' +
            esc(String(entry.claim || '')) + '</div>';
          if (entry.quote) {
            out += '<blockquote class="papers-digest-quote">' +
              esc(String(entry.quote)) + '</blockquote>';
          }
          if (entry.section) {
            out += '<div class="papers-digest-sec">小节：' + esc(String(entry.section)) + '</div>';
          }
          if (!entry.verified && entry.verify_reason) {
            out += '<div class="papers-digest-sec">核验：' +
              esc(String(entry.verify_reason)) + '</div>';
          }
          return out + '</li>';
        }).join('') + '</ul>';
    });
    if (Array.isArray(syn.agreements) && syn.agreements.length) {
      h += '<div class="papers-field-title">共识</div>' + synthesisListHtml(syn.agreements);
    }
    if (Array.isArray(syn.disagreements) && syn.disagreements.length) {
      h += '<div class="papers-field-title">分歧</div><ul class="papers-synthesis-list">' +
        syn.disagreements.map(function (item) {
          return '<li>' + esc(String(item.claim || '')) +
            '（' + esc((item.papers || []).join('、')) + '）' +
            (item.reason ? '：' + esc(String(item.reason)) : '') + '</li>';
        }).join('') + '</ul>';
    }
    [['gaps', '证据缺口'], ['reusable', '可复用点'], ['next_steps', '下一步']].forEach(function (pair) {
      var items = syn[pair[0]];
      if (Array.isArray(items) && items.length) {
        h += '<div class="papers-field-title">' + pair[1] + '</div>' + synthesisListHtml(items);
      }
    });
    if (syn.reading_note) {
      h += '<div class="papers-note">模型自述阅读注意：' + esc(String(syn.reading_note)) + '</div>';
    }
    h += '<div class="papers-digest-foot">共识/分歧是模型基于本次摘录给出的线索，不是统计结论；' +
      '引句核验只证明出处，不证明论文结论正确、数值无误或实验可复现。</div>';
    h += '</div>';
    return h;
  }

  function toggleSelect(pid, on) {
    if (!pid) return;
    _lib.selected = _lib.selected || {};
    var ids = selectedIds(_lib);
    if (on && !_lib.selected[pid] && ids.length >= SYNTH_MAX) {
      _lib.synthError = '最多同时整合 ' + SYNTH_MAX + ' 篇论文；先取消一篇再选。';
      paintLibrary();
      return;
    }
    if (on) _lib.selected[pid] = true;
    else delete _lib.selected[pid];
    _lib.synthError = '';
    paintLibrary();
  }

  function clearSynthesis() {
    _lib.selected = {};
    _lib.synth = null;
    _lib.synthLoading = false;
    _lib.synthError = '';
    _lib.synthStale = false;
    _lib.synthStaleReason = '';
    _synthGate.invalidate();
    paintLibrary();
  }

  function runSynthesis() {
    var ids = selectedIds(_lib);
    if (ids.length < SYNTH_MIN) {
      _lib.synthError = '至少选 ' + SYNTH_MIN + ' 篇论文才能整合';
      paintLibrary();
      return;
    }
    if (ids.length > SYNTH_MAX) {
      _lib.synthError = '最多同时整合 ' + SYNTH_MAX + ' 篇论文';
      paintLibrary();
      return;
    }
    if (_lib.synthLoading) return;
    _lib.synthLoading = true;
    _lib.synthError = '';
    _lib.synth = null;
    _lib.synthStale = false;
    _lib.synthStaleReason = '';
    paintLibrary();
    var myId = _synthGate.begin();
    fetchJson('/api/papers/synthesis', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ paper_ids: ids }),
      // 生成要调模型：默认 8s 的超时必然误报失败。
      timeoutMs: 180000
    }).then(function (data) {
      if (!_synthGate.isCurrent(myId)) return null;
      _lib.synthLoading = false;
      if (data && data.status === 'ok' && data.record) {
        _lib.synth = data.record;
      } else if (data && data.status === 'unavailable') {
        _lib.synthError = String(data.error || '当前模型不可用，未生成整合');
      } else if (data && data.status === 'busy') {
        _lib.synthError = String(data.error || '整合正在生成，请稍后重试');
      } else {
        _lib.synthError = String((data && data.error) || '整合没有返回可判读的记录');
      }
      paintLibrary();
      return data;
    }).catch(function (e) {
      if (!_synthGate.isCurrent(myId)) return null;
      _lib.synthLoading = false;
      _lib.synthError = failText('生成论文整合', e);
      paintLibrary();
      return null;
    });
  }

  function renderStatsLine(lib) {
    return renderStatsLineHtml(lib.stats, lib.statsError);
  }

  // ---- 4.9 外壳挂载与增量刷新 -----------------------------------------
  //
  // 面板结构（全部在 #papers-list 里，本文件不碰 index.html）：
  //   #papers-stats   库统计一行
  //   #papers-search  搜索框（**不随重绘重建**，否则打字时光标/焦点被冲掉）
  //   #papers-sort    排序 select
  //   #papers-limit   每页条数 select
  //   #papers-count   计数文本
  //   #papers-facets  年份/来源/分类
  //   #papers-detail  详情（打开时显示，列表收起）
  //   #papers-results 列表
  var _shellMounted = false;

  function sub(id) {
    var d = dom();
    var body = d.panelBody;
    if (body && body.querySelector) {
      try {
        var n = body.querySelector('#' + id);
        if (n) return n;
      } catch (e) { /* 老浏览器不支持 id 选择器就退到全局查 */ }
    }
    if (typeof document !== 'undefined' && document && document.getElementById) {
      return document.getElementById(id);
    }
    return null;
  }

  function shellHtml() {
    // ⚠ 下拉框显示的是**实际生效**的排序（effectiveSort），不是 `_lib.sort`。
    //   不这么做的话：用户没动过排序、打了查询、结果按相关性排，
    //   而下拉框还亮着「时间」—— 用户会以为按时间排却看不到，
    //   于是以为是相关性排序有问题。**指示器与实际行为不符**，
    //   是在制造一个新的"界面在说假话"。
    var shown = effectiveSort(_lib);
    // ⚠ 「语义相关性」必须有查询词才有意义（后端没有 q 会如实报
    //   interest_needs_query 而不是悄悄退回时间排序）。所以**没有查询时
    //   这一档是 disabled**，而不是让用户点下去吃一个错误。
    //   指示器与实际行为必须一致 —— 同一段注释里记过一次教训：
    //   下拉框亮着「时间」而实际按相关性排，用户会去怀疑排序坏了。
    //
    // ⚠⚠ 2026-10-19：「**相关性**」也是同一类 —— 没有查询词就没有相关性可排，
    //   而后端原来会**静默给时间序**（2026-10-19 已补上 `relevance_needs_query`）。
    //   ⇒ 这一档在无查询时同样 disabled，⛔ 不给用户选一个做不到的档。
    var NEEDS_QUERY = { relevance: 1, interest: 1 };
    var hasQ = !!(String(_lib.q || '').trim());
    var sortOpts = SORTS.map(function (s) {
      var needQ = !!NEEDS_QUERY[s.v] && !hasQ;
      var off = needQ ? ' disabled' : '';
      var tip = needQ ? ' title="先在搜索框输入你感兴趣的主题"' : '';
      return '<option value="' + esc(s.v) + '"' + off + tip +
        (s.v === shown ? ' selected' : '') + '>' + esc(s.label) + '</option>';
    }).join('');
    var limitOpts = PAGE_SIZES.map(function (n) {
      return '<option value="' + esc(String(n)) + '"' + (n === _lib.limit ? ' selected' : '') + '>' +
        esc(String(n)) + ' 条</option>';
    }).join('');

    // 外层 .papers-root 是**唯一**一层自己的布局壳（height 链的起点）。
    // 之所以要它：#papers-list 是 cursor.css 的 .panel-body，本文件不能改它的 class。
    return '<div class="papers-root">' +
      '<div class="papers-intro">' +
      '按标题、作者或正文查找论文。打开论文后可查看已有原文、按小节阅读或向助手提问。' +
      '<span class="papers-intro-todo">新增文献可选择“导入 PDF”或“拉 arXiv 新论文”；只有摘要或片段时会明确说明。</span>' +
      '</div>' +

      '<div class="papers-toolbar">' +
      '<div class="papers-search-row">' +
      '<input id="papers-search" class="papers-search" type="search" autocomplete="off"' +
      ' placeholder="搜标题 / 作者 / 正文（中文会自动分段）" value="' + esc(String(_lib.q)) + '">' +
      '<button class="papers-btn papers-btn-primary" data-act="search" type="button">搜索</button>' +
      '</div>' +
      '<div class="papers-toolbar-row">' +
      '<label class="papers-field">排序 ' +
      '<select id="papers-sort" class="papers-select">' + sortOpts + '</select></label>' +
      '<label class="papers-field">每页 ' +
      '<select id="papers-limit" class="papers-select">' + limitOpts + '</select></label>' +
      '<span id="papers-count" class="papers-count"></span>' +
      // ⚖ 2026-10-20：欠账盘点区（界面四件事的第 ④ 件）。
      //   放在工具条**下面**、列表**上面** ⇒ 一眼能看见，又不挤占筛选区。
      '<div id="papers-debts" class="papers-debts-wrap"></div>' +
      '<button class="papers-btn" data-act="refresh" type="button">刷新</button>' +
      '<button class="papers-btn" data-act="reset" type="button">清除筛选</button>' +
      // 常驻导入入口。原先**整个界面没有导入入口**：
      //   唯一能填论文目录的输入框 #ob-papers-folder 在首启引导里，
      //   而 openOnboarding() 的唯一触发条件是「库里 0 篇」
      //   （js/assembler.js:229 `if (!total) openOnboarding()`）。
      //   库里一旦有论文，那个入口就永远不出现 ⇒ 用户只能开终端跑
      //   scripts/papers/ingest_dpr.py，而后端其实早就有
      //   POST /onboarding/index + GET /onboarding/index-progress。
      '<button class="papers-btn" id="papers-import-toggle" data-act="import-toggle" type="button"' +
      ' aria-expanded="false" aria-controls="papers-import">导入 PDF</button>' +
      '<button class="papers-btn" data-act="paper-add" type="button">＋ 添加论文</button>' +
      // 拉 arXiv 新论文。与「导入 PDF」是两条**不同的写入路径**
      // （本地文件夹 index_pdf → source='manual'；
      //  arXiv 订阅 ingest_arxiv → source='arxiv'），
      // 合并成一个面板会让人以为是一回事。
      '<button class="papers-btn" id="papers-pull-toggle" data-act="pull-toggle" type="button"'
      + ' aria-expanded="false" aria-controls="papers-pull">拉 arXiv 新论文</button>' +
      // 导出当前筛选结果。语义是**屏幕上这批**（同样的 q / 维度筛选），
      // 不是「整库」也不是「勾选的」—— 勾选要引入一套选择态 UI，
      // 而「导出你正在看的这批」零歧义，条数也会在结果里如实报。
      '<button class="papers-btn" id="papers-bib-toggle" data-act="bib-export" type="button">导出 BibTeX</button>' +
      // 「我的摘录」（2026-10-04）。这个入口**必须存在**，否则摘录功能
      // 是「只能在原来那篇论文里找」—— 而用户早就翻到别的论文去了。
      // 详见 `_lib.allNotes` 那段注释。
      '<button class="papers-btn" id="papers-notes-toggle" data-act="notes-view" type="button">' +
      esc(notesToggleLabel()) + '</button>' +
      // 跨源重复检测（2026-10-18）：只提示，不自动删/并不合并。
      '<button class="papers-btn" id="papers-dupes-toggle" data-act="dupes" type="button"' +
      ' aria-expanded="false" aria-controls="papers-dupes">查重复</button>' +
      '</div><div id="papers-stats" class="papers-stats-wrap"></div>' +
      '<div id="papers-score-info"></div><div id="papers-research-info"></div>' +
      // ⚖ 2026-10-19：命中总览（正文命中多少篇 / 多少篇只在参考文献里命中被排除）
      '<div id="papers-hit-info"></div></div>' +

      // 导入区：默认隐藏，点上面的按钮才展开
      '<div id="papers-import" class="papers-import" hidden>' +
      '<div class="papers-import-row">' +
      '<input id="papers-import-folder" class="papers-import-input" type="text"' +
      ' autocomplete="off" spellcheck="false"' +
      ' placeholder="放 PDF 的文件夹的绝对路径">' +
      '<button class="papers-btn papers-btn-primary" id="papers-import-start"'
      + ' data-act="import-start" type="button">开始索引</button>' +
      '<button class="papers-btn" id="papers-import-cancel" data-act="import-cancel" type="button" disabled>取消</button>' +
      '</div>' +
      '<div id="papers-import-status" class="papers-import-status">填一个放着 PDF 的文件夹路径，然后点「开始索引」。</div>' +
      '<div class="papers-import-row">' +
      '<input id="papers-upload-file" class="papers-import-input" type="file"' +
      ' accept=".pdf,application/pdf" multiple aria-label="选择一个或多个 PDF 上传">' +
      '<button class="papers-btn papers-btn-primary" id="papers-upload-start"' +
      ' data-act="upload-start" type="button">上传选中 PDF</button>' +
      '</div>' +
      '<div id="papers-upload-status" class="papers-import-status">' +
      '或直接上传一个/多个 PDF（也可以把文件拖到这里）；同一文件/同题会先提示再确认。</div>' +
      '<div class="papers-note">索引用的是后端既有的 <code>/onboarding/index</code>，' +
      '和你首次启动时走的是同一套。索引期间可以继续用这个面板，' +
      '索引完点「刷新」就能看到新论文。</div>' +
      '</div>' +

      // 跨源重复检测（2026-10-18）：默认隐藏，点「查重复」才发请求。
      '<div id="papers-dupes" class="papers-import" hidden>' +
      '<div class="papers-import-row">' +
      '<button class="papers-btn papers-btn-primary" id="papers-dupes-refresh"' +
      ' data-act="dupe-refresh" type="button">重新检测</button>' +
      '<span class="papers-note">只读检测：同基 arXiv 号 / 跨源同题。仅提示，不自动删除。</span>' +
      '</div>' +
      '<div id="papers-dupes-status" class="papers-import-status"></div>' +
      '<div id="papers-dupes-list" class="papers-dupe-list"></div>' +
      '</div>' +

      // 拉取 arXiv 新论文（2026-10-06）。**刻意与上面的「导入 PDF」分开**：
      // 那条走本地文件夹 + indexer.pipeline.index_pdf（写 source='manual'），
      // 这条走 arXiv 订阅 + db.arxiv_source.ingest_arxiv（写 source='arxiv'）。
      // 两条是**不同的写入路径**，塞进一个面板会让人以为是一回事。
      //
      // 这个入口必须存在：在此之前，「拉 arXiv 新论文进库」这件事
      // 只能开终端跑 scripts/papers/arxiv_pull.py，而后端能力（784 篇实证）早就在了。
      '<div id="papers-pull" class="papers-import" hidden>' +
      '<div class="papers-import-row">' +
      '<input id="papers-pull-sub" class="papers-import-input" type="text"' +
      ' autocomplete="off" spellcheck="false"' +
      ' placeholder="订阅名（先在对话里发 /arxiv_daily add）">' +
      '<button class="papers-btn papers-btn-primary" id="papers-pull-start"'
      + ' data-act="pull-start" type="button">开始拉取</button>' +
      '<button class="papers-btn" id="papers-pull-cancel" data-act="pull-cancel" type="button" disabled>取消</button>' +
      '</div>' +
      // ⚠⚠ **这里不许预判历史**（2026-10-21 改）。
      //   原来这里写死「还没有拉取过。填一个订阅名，然后点「开始拉取」。」——
      //   那是**还没读过任何状态**就先下的历史结论（一个未核实的断言），
      //   而面板打开时 `refreshPullStatus()` 才会去读真状态。
      //   ⇒ 静态文案只说「这里是干什么的」，历史由真状态来报。
      '<div id="papers-pull-status" class="papers-import-status">'
      + '正在读取上次拉取记录…（点「开始拉取」按订阅抓 arXiv 新论文）</div>' +
      '<div id="papers-pull-notice" class="papers-note" hidden></div>' +
      '<div class="papers-note">按 arXiv 订阅检索 → 下载全文（<strong>限速 3 秒/篇</strong>，' +
      '所以慢）→ 入库并可被全文检索。' +
      '⚠️ 下载全文篇数受 <code>fulltext_limit</code> 限制，' +
      '而入库篇数不限于此 —— 面板会分别报「全文 N 篇」与「仅摘要 N 篇」。</div>' +
      '</div>' +

      '<div class="papers-main">' +
      '<div class="papers-side">' +
      '<div class="papers-section-title">筛选 <span>点已选中项取消</span></div>' +
      '<div id="papers-facets" class="papers-facets"></div>' +

      // ---- 技能面板 ----
      // 骨架与内容分开：#skills-search **建好后永不重建**（重建会丢焦点与光标），
      // 只有 #skills-cats / #skills-meta / #skills-cards 会被重画。
      '<div class="papers-section-title">技能面板 <span>来自 /api/skills/list</span></div>' +
      '<div class="papers-skills">' +
      '<input id="skills-search" class="papers-skills-search" type="search" autocomplete="off"' +
      ' placeholder="按名字或说明搜技能" value="' + esc(String(_skills.q)) + '">' +
      '<div id="skills-cats" class="papers-skills-cats"></div>' +
      '<div id="skills-meta" class="papers-skills-meta-wrap"></div>' +
      '<div id="skills-cards" class="papers-skills-cards"></div>' +
      '</div>' +
      '<div class="papers-note">说明与参数名都来自 <code>/api/skills/info/{name}</code>（必填以 ' +
      '<code>required_params</code> 为准），前端不另写一份。' +
      '在输入框敲 <b>/</b> 可用键盘选：↑↓ 选择、Enter 或 Tab 补全、Esc 关闭。</div>' +
      '</div>' +
      '<div class="papers-col">' +
      '<div id="papers-detail" class="papers-detail-wrap" style="display:none"></div>' +
      '<div id="papers-results" class="papers-results"></div>' +
      '</div></div>' +
      '</div>';
  }

  function mountShell() {
    // 外链桥接在**第一次**装壳时挂一次即可 —— 它是 document 级委托，
    // 挂在 document 上，重建壳不影响它。
    mountExternalLinkBridge();
    var d = dom();
    if (!d.panelBody) return false;
    d.panelBody.innerHTML = shellHtml();
    _shellMounted = true;
    // 壳是整块重建的（innerHTML 覆盖），所以导入区的 open/路径/状态要重新渲染，
    // 否则重开面板时那个输入框会被清空、展开状态也会丢。
    // ⚠️ 必须在 innerHTML 之后调用：此时元素才存在。
    paintImport();
    return true;
  }

  /** 只改子节点，**不重建搜索框**（重建会丢焦点与光标位置）。 */
  function setHtml(node, html) {
    if (node && typeof node !== 'string') node.innerHTML = html;
  }

  function syncControls() {
    var search = sub('papers-search');
    if (search && search.value !== String(_lib.q)) search.value = String(_lib.q);
    var sort = sub('papers-sort');
    if (sort && String(sort.value) !== String(_lib.sort)) sort.value = String(_lib.sort);
    var limit = sub('papers-limit');
    if (limit && String(limit.value) !== String(_lib.limit)) limit.value = String(_lib.limit);
  }

  function setPanelHint() {
    if (typeof document === 'undefined' || !document || !document.getElementById) return;
    try {
      var panel = document.getElementById('papers-panel');
      if (!panel || !panel.querySelector) return;
      var hint = panel.querySelector('.panel-hint');
      if (hint) {
        var n = Number(_lib.total) || 0;
        // ⚠⚠ 2026-10-03 修：原来无条件写「库 N 篇」，而 `_lib.total`
        //   来自 `GET /api/papers` 的 `d.total`（`papers.js:3622`），
        //   那条 `total_sql` 带**全部筛选条件**（`library.py:619-620/625`）——
        //   它是**本次查询的命中数**，不是库存数。
        //   真库量级：未筛选 837，搜「注意力机制」后这里就变成「库 38 篇」。
        //
        //   ⇒ 用户会以为库里只剩 38 篇。而**同一个面板**里的统计行
        //     （`renderCountHtml`）写的是真库存 `stats.papers` = 837，
        //     两行同屏，一个报筛选后、一个报库存。
        //
        //   修法不是去后端多要一个 total（那会让两个数字长得更像却含义不同），
        //   而是**有筛选时就不说「库」**。筛选状态取自 `_lib` 上那 8 个筛选字段
        //   （`papers.js:1205-1208`），不另造一份真相。
        var filtered = ['q', 'year', 'category', 'source',
                        'task', 'method', 'ptype', 'venue']
          .some(function (k) { return String(_lib[k] == null ? '' : _lib[k]).trim(); });
        hint.textContent = n
          ? ((filtered ? '匹配 ' : '库 ') + n + ' 篇 · 或用左侧 skill')
          : '论文库 · 搜索 / 筛选 / 看全文';
      }
    } catch (e) { /* 面板还没挂上就跳过，不影响功能 */ }
  }

  function paintLibrary() {
    var d = dom();
    if (!d.panelBody) return;
    // 只有**刚挂完壳**这一次才重画技能面板：论文库每次翻页/改筛选都会走到这里，
    // 顺带重画几十张技能卡纯属白烧（而且正在打字的搜索框会被闪一下）。
    var freshShell = !_shellMounted;
    if (freshShell) { mountShell(); wireUploadDrop(); }
    syncNotesToggle();
    setHtml(sub('papers-facets'), renderFacetsHtml(_lib.facets, _lib, _lib.showAllCategories));
    setHtml(sub('papers-count'), renderCountHtml(_lib));
    setHtml(sub('papers-score-info'), renderScoreInfoHtml(_lib));
    setHtml(sub('papers-research-info'), renderResearchInfoHtml(_lib));
    setHtml(sub('papers-hit-info'), renderHitInfoHtml(_lib));
    setHtml(sub('papers-debts'), renderDebtsHtml(_lib));
    setHtml(sub('papers-stats'), renderStatsLine(_lib));
    paintDupes();
    var results = sub('papers-results');
    // ⚠ `detail` 必须**先**取出来再用。`var` 提升会让「写在声明之前」的
    //   那个引用恒为 `undefined` ⇒ `if (detail)` 永远假
    //   ⇒ 详情面板永远关不掉 ⇒ 「我的摘录」挤在一篇论文详情下面，
    //   看着像那篇论文的摘录（而它其实是所有论文的）。
    //   第一版就是把 `var detail` 留在原处、在这里直接用 —— 判据当场抓出来。
    var detail = sub('papers-detail');
    // 「我的摘录」视图与论文列表**共用这一个容器**：切视图不需要另一套
    // 滚动/高度逻辑，切回列表时下面那行照常画回列表。
    if (_lib.notesView) {
      setHtml(results, allNotesHtml(_lib.allNotes, {
        error: _lib.allNotesError,
        total: _lib.allNotesTotal
      }));
      if (detail) detail.style.display = 'none';
      return;
    }
    setHtml(results, renderResultsHtml(_lib));
    if (detail) {
      if (_lib.detail || _lib.detailLoading || _lib.detailError) {
        detail.style.display = '';
        // ⚠ 2026-10-03 修：这里原来只传了 15 个字段，**摘录那 7 个一个都没传** ——
        //   而 `renderDetailHtml` 末尾调的是 `renderExcerptPanel(o)`，
        //   它第一行就是 `if (!o || !o.detailId) return '';`
        //   ⇒ 摘录面板**整块返回空串，永不渲染**。
        //
        //   为什么连「✍ 记摘录」按钮都照常显示（看着完全正常）：
        //   那个按钮在 `renderDetailHtml` 的模板里（:2446），**不走**
        //   `renderExcerptPanel`。所以详情页一切正常，用户一点「记摘录」，
        //   `focusExcerptInput()` 找不到 `[data-excerpt-input]` → **静默无反应**。
        //   ⇒ 输入框和保存按钮从未进 DOM ⇒ **写入路径 100% 不可达**，
        //     之前记过的摘录也一条都看不见。
        //
        //   实测（真 openPaper + 真 200 + 1 条摘录）：
        //     GET /api/memory/notes 1 次 ✅ / `_lib.excerpts` 有数据 ✅
        //     「记摘录」按钮 有 / 面板容器·输入框·保存按钮·摘录正文 全部【没有】
        //
        //   这是「载荷/请求都对，投递断在最后一米」那族缺陷的**第四处**
        //   （前三次：状态栏、论文库统计、引用跳小节），也是其中最重的一处 ——
        //   前三次是显示不对，这一次是**功能整个不可达**。
        //   ⇒ 守卫见 `tests/excerpt_delivery.test.mjs`（真执行 + 变异）。
        setHtml(detail, renderDetailHtml(_lib.detail, {
          // 摘录：detailId 是 renderExcerptPanel 的守卫字段，**必须**在这里，
          // 否则整块面板静默消失。其余 6 个是面板内部读的四种状态。
          detailId: _lib.detailId,
          excerpts: _lib.excerpts,
          // ⚠⚠ 2026-10-04 补：这一行之前**不存在**，而
          //   `renderExcerptPanel` 读的是 `o.excerptsTotal`、
          //   `excerptListHtml(o.excerpts, {total: o.excerptsTotal})` 也读它
          //   ⇒ 缺这一行时恒为 `undefined` ⇒ 底部那句「只显示最早的 200 条，
          //   这篇共有 201 条」**在产品里从来没有出现过**。
          //   症状形态与 `detailId` 缺那次**完全同形**（同一屏少一块），
          //   而那次是因为缺**守卫字段**（整块静默消失）、判据是
          //   `excerpt_delivery.test.mjs`（真装置）⇒ 这次也配一条。
          excerptsTotal: _lib.excerptsTotal,
          excerptsLoading: _lib.excerptsLoading,
          excerptsError: _lib.excerptsError,
          // ⚠ 2026-10-04 新增的投递点。**漏了它症状是「静默」**：
          //   `renderExcerptPanel` 读不到 `o.excerptSaveError` ⇒
          //   保存失败时**什么都不显示**，而列表照常渲染 ——
          //   用户点完保存看见没反应，连草稿还在都不知道。
          //   这与 `detailId` / `excerptsTotal` 那两次同形，
          //   所以配一条**走真装置**的判据（`excerpt_delivery.test.mjs` 第 5 节）。
          excerptSaveError: _lib.excerptSaveError,
          excerptDraft: _lib.excerptDraft,
          excerptSaving: _lib.excerptSaving,
          excerptSaved: _lib.excerptSaved,
          loading: _lib.detailLoading,
          error: _lib.detailError,
          fulltext: _lib.fulltext,
          fulltextLoading: _lib.fulltextLoading,
          fulltextError: _lib.fulltextError,
          ftSection: _lib.ftSection,
          ftChunk: _lib.ftChunk,
          ftName: _lib.ftName,
          ftNavAll: _lib.ftNavAll,
          figs: _lib.figs,
          figsOpen: _lib.figsOpen,
          figsLoading: _lib.figsLoading,
          figsError: _lib.figsError,
          // 论文解读：与摘录同族的投递点 —— 少传一个键，面板就静默不显示
          // 或显示上一篇的状态（本项目已吃过四次「载荷对、投递断」的亏）。
          digest: _lib.digest,
          digestLoading: _lib.digestLoading,
          digestError: _lib.digestError,
          digestStale: _lib.digestStale,
          digestStaleReason: _lib.digestStaleReason,
          md: resolveMd()
        }));
        mountReading(detail);
        if (results) results.style.display = 'none';    // 详情与列表互斥
      } else {
        detail.style.display = 'none';
        detail.innerHTML = '';
        if (results) results.style.display = '';
      }
    }
    syncControls();
    setPanelHint();
    if (freshShell) paintSkills();   // 技能面板与论文库互不影响，只是共用这次壳重建
  }

  // ---- 4.10 数据加载 ---------------------------------------------------

  /**
   * 统一 JSON 取数。**错误一律带后端给的原因**：400 的 `{error}`、
   * HTTPException 的 `{detail}`、网络失败的 `Failed to fetch` 都如实上抛，
   * 绝不 catch 掉变成空列表（那是本项目吃过亏的地方）。
   *
   * `opts` 透传给 fetch（导入 PDF 要 POST）。
   * ⚠️ 第一版这里只接一个参数 `fetchJson(url)`，内部 `fetch(url)`。
   *    于是调用方写 `fetchJson('/onboarding/index', {method:'POST', body:...})`
   *    时**第二个参数被静默丢掉**，那个 POST 会变成 GET ——
   *    表现为「点了开始索引，后端说没这个路由」或更糟的静默什么都不发生。
   *    加参数是向后兼容的：既便调用方只传一个，行为完全不变。
   *
   * ⚠ 2026-10-03 起每个请求都带 abort + 上限。
   *   起因是真机实测：某些 fetch 的 promise **服务器都回了 200 它也不 settle**。
   *   没有上限时那不是「慢」，是**静默地永久停住** ——
   *   `loadStats()` 不 resolve ⇒ `_lib.stats` 永远是 null ⇒
   *   `#papers-stats` 永远停在「读取中…」，而页面上没有任何报错。
   *   （与 js/assembler.js 的 MOUNT_TIMEOUT_MS 同一形态、同一处理办法。）
   *
   *   上限 8s 的依据是逐个端点实测（真库 837 篇 / 51958 块）：
   *       /api/papers/stats      0.57s   ← 最慢（210MB 库上要算两条索引腿）
   *       /api/papers?…          0.03s
   *       /api/papers/:id/fulltext 0.006s（分节懒加载，6 篇取样都是 5–6ms）
   *       /api/papers/:id/figures  0.005s
   *       /onboarding/index       只做 scan_folder(目录列举) + 起后台线程就返回
   *   8s 是最慢那个的 14 倍，正常路径永远碰不到。
   *   超时后走**既有的 catch 分支**：各调用方早已把失败渲染成「⚠ 读取XX失败：…」，
   *   所以故障会被说出来，而不是变成一个永远转下去的状态。
   *   真要接一个确实很慢的端点，在 opts 里传 `timeoutMs` 覆盖即可。
   *
   * ⚠⚠⚖ **2026-10-23 更正（账本 D69）**：上面那段标定依据**已经过期了**——
   *   它量的是**真库 837 篇 / 51,958 块 / 210 MB**，而现在的库是
   *   **18,962 篇 / 1,179,227 块 / 4.3 GB** ⇒ ⇒ **2,200 倍**。
   *   ⇒ ⇒ 「8s 是最慢那个的 14 倍，正常路径永远碰不到」这句话**不再成立**：
   *   实测（真库 · 2026-10-23）**库在被写的时候**，
   *   `/api/papers/stats` 会越过 8 s ⇒ ⇒ 前端**自己放弃** ⇒ ⇒
   *   界面「① 库里有什么」那一格显示的是
   *   「⚠ 统计接口失败：读取库统计失败：请求超时（> 8000ms）：/api/papers/stats」
   *   ⇒ ⇒ 而**后端那次请求的回应是 `200 OK`** ⇒ ⇒ 不是后端坏了。
   *   ⇒ ⇒ 那个端点现在**带自己的 `timeoutMs`（30 s）**（见 `loadStats`）⇒ ⇒
   *   **全局上限不动**（⛔ 动它会让**所有**端点的挂起保护一起变松）。
   *   ⇒ ⇒ 后端那一侧（探针的 single-flight）也一并修了，见账本 §6.36。
   */
  var FETCH_TIMEOUT_MS = 8000;

  function fetchJson(url, opts) {
    // 复制一份：不能就地改调用方传进来的对象（而且要能加 timeoutMs）
    var o = {};
    if (opts) {
      for (var k in opts) {
        if (Object.prototype.hasOwnProperty.call(opts, k)) o[k] = opts[k];
      }
    }
    var limitMs = o.timeoutMs || FETCH_TIMEOUT_MS;
    var ctrl = (typeof AbortController === 'function') ? new AbortController() : null;
    var timedOut = false;
    var timer = null;
    if (ctrl) {
      o.signal = ctrl.signal;
      timer = setTimeout(function () { timedOut = true; ctrl.abort(); }, limitMs);
    }
    return fetch(url, o).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (data) {
        if (!r.ok) {
          var msg = (data && (data.error || data.detail)) || ('HTTP ' + r.status);
          throw new Error(typeof msg === 'string' ? msg : JSON.stringify(msg));
        }
        if (data && data.status === 'error') throw new Error(String(data.error || '后端返回 status=error'));
        return data;
      });
    }).catch(function (e) {
      if (timedOut) throw new Error('请求超时（> ' + limitMs + 'ms）：' + url);
      throw e;
    }).finally(function () {
      if (timer) clearTimeout(timer);
    });
  }

  function failText(what, e) {
    return what + '失败：' + ((e && e.message) || String(e));
  }

  // ── 摘录（2026-10-03）────────────────────────────────────────
  //
  // 后端 `GET /api/memory/notes?paper_id=` 返回的 `notes` 是**阅读顺序**
  // （ts 升序）—— 「读到哪、记到哪」的顺序本身就是信息，所以原样渲染，
  // 前端不再按时间重排。

  function allNotesUrl() {
    // ⚠⚠ **不能带 `paper_id`**。带了就是「这一篇的摘录、按阅读顺序」，
    //   那正是详情面板已经有的那条路；**全局流靠的就是「不带」**
    //   （`server.py` 的 GET 端点：不传 → ts 降序的整个项目笔记流）。
    return '/api/memory/notes?project=default&limit=200';
  }

  function loadAllNotes() {
    _lib.allNotesLoading = true;
    _lib.allNotesError = '';
    paintLibrary();
    return fetchJson(allNotesUrl()).then(function (d) {
      _lib.allNotesLoading = false;
      _lib.allNotes = Array.isArray(d && d.notes) ? d.notes : [];
      // 与单篇那条同一个约定：`count` 是返回条数，`total` 才是总数。
      // ⚠ 2026-10-04 后端才给全局流补上 `total`（原先只给带 paper_id 的），
      //   补之前 `count === len(notes)` 恒等 ⇒ 界面看不出「还有更多」。
      //   读不到（键缺席 / null）时保持 null，**绝不当成 0**。
      _lib.allNotesTotal = (d && d.total != null) ? Number(d.total) : null;
      paintLibrary();
      return _lib.allNotes;
    }).catch(function (e) {
      _lib.allNotesLoading = false;
      // ⚠ 失败时**不动** `_lib.allNotes`：让它停在 null（= 读不到），
      // 而不是 []。空数组会被渲染成「还没有摘录」——
      // 那会让用户以为记过的全没了，而磁盘上明明有。
      _lib.allNotesError = failText('读取摘录', e);
      paintLibrary();
      return null;
    });
  }

  /** 三态旗标。**纯函数** —— 抽出来是为了让判据能真执行它，
   *  以及让「单篇摘录」与「全局摘录」两处**共用同一份措辞**：
   *  两处各写一份，迟早漂成「一处说已删除、一处说查不到」。 */
  function paperExistsFlag(exists) {
    // ⚠ 三态各说各话。**绝不能**把 null（查不到）说成「已删除」——
    //   那会让用户看着自己明明导入过的论文去重新导入，甚至以为摘录白记了。
    if (exists === false) {
      return '<span class="excerpt-flag excerpt-gone">⚠ 原论文已不在库里</span>';
    }
    if (exists === null) {
      return '<span class="excerpt-flag excerpt-unknown">⚠ 暂时查不到这篇论文（论文库读取失败）</span>';
    }
    return '';
  }

  /** 「我的摘录」列表。**纯函数**（不读 `_lib`），判据能真执行它。 */
  function allNotesHtml(notes, opts) {
    opts = opts || {};
    var err = String(opts.error || '');
    // ⚠ 顺序要紧：**失败先于空态**。`notes == null` 与 `[]` 必须分开渲染 ——
    //   前者是「读不到」，后者是「真的没有」。
    //   合成一句「还没有摘录」就是把故障说成结论。
    if (err) {
      return '<div class="excerpt-empty">读不到摘录：' + esc(err) +
        '（这不代表你没有记过 —— 之前记的都还在磁盘上）</div>';
    }
    if (notes == null) {
      return '<div class="excerpt-empty">正在读摘录…</div>';
    }
    var rows = notes;
    var total = (opts.total == null) ? null : Number(opts.total);
    var note = '';
    if (total != null && !isNaN(total) && total > rows.length) {
      // 与单篇那条同一个形状（那边是「只显示最早的 N 条」，
      // 这边是「只显示最近的 N 条」—— 方向由 ts 降序决定，必须说清）
      note = '<div class="excerpt-note">⚠ 只显示最近的 ' + rows.length +
        ' 条，你一共记了 ' + total + ' 条（其余 ' + (total - rows.length) +
        ' 条更早的没显示出来）</div>';
    }
    if (!rows.length) {
      return note + '<div class="excerpt-empty">还没有记过摘录。' +
        '在任意一篇论文里读到关键段落，用「✍ 记摘录」记下来，' +
        '它会自动锚定到那一篇的那一节。</div>';
    }
    var h = '<ol class="excerpt-list">';
    for (var i = 0; i < rows.length; i++) {
      var n = rows[i] || {};
      var pid = String(n.paper_id || '');
      var sec = String(n.section || '');
      var exists = n.paper_exists;
      var meta = '';
      // ⚠ 全局流里「属于哪一篇」是**首要信息**（单篇面板里它是显然的）。
      //   论文在库里 → 可点回原文那一节；不在/查不到 → 只给旗标，不给死链。
      if (pid && exists === true) {
        meta += '<a class="excerpt-paper" href="#" data-act="note-open" ' +
          'data-pid="' + esc(pid) + '" data-section="' + esc(sec) + '">' +
          esc(n.paper_title || pid) + '</a>';
      } else if (pid) {
        meta += '<span class="excerpt-paper is-gone">' +
          esc(n.paper_title || pid) + '</span>';
      }
      if (sec) meta += '<span class="excerpt-sec">' + esc(sec) + '</span>';
      meta += paperExistsFlag(exists);
      h += '<li class="excerpt-item' + (exists === false ? ' is-gone' : '') + '">' +
        '<div class="excerpt-text">' + esc(String(n.text || '')) + '</div>' +
        '<div class="excerpt-meta">' + meta + '</div>' +
        '</li>';
    }
    return h + '</ol>' + note;
  }

  /** 切换按钮的文案。**一处定义两处用** —— 壳里渲染 + 每次 paint 同步，
   *  两处各写一份三元表达式，迟早漂成「壳里是一种、切完是另一种」。 */
  function notesToggleLabel() {
    return _lib.notesView ? '← 回到论文列表' : '📝 我的摘录';
  }

  /** 壳**不重建**（`mountShell` 只在首次），所以切换后按钮文字不会自己变。
   *  ⇒ 每次 paint 都把 label/aria 同步一次，两条路径共用一个真相。 */
  function syncNotesToggle() {
    var b = sub('papers-notes-toggle');
    if (!b) return;
    b.textContent = notesToggleLabel();
    b.setAttribute('aria-pressed', _lib.notesView ? 'true' : 'false');
  }

  function toggleNotesView() {
    _lib.notesView = !_lib.notesView;
    if (_lib.notesView) {
      loadAllNotes();
      return;
    }
    paintLibrary();
  }

  function excerptNotesUrl(pid) {
    return '/api/memory/notes?project=default&limit=200&paper_id=' +
      encodeURIComponent(String(pid || ''));
  }

  function loadExcerpts() {
    var pid = _lib.detailId;
    if (!pid) return Promise.resolve(null);
    _lib.excerptsLoading = true;
    _lib.excerptsError = '';
    paintLibrary();
    return fetchJson(excerptNotesUrl(pid)).then(function (d) {
      _lib.excerptsLoading = false;
      _lib.excerpts = Array.isArray(d && d.notes) ? d.notes : [];
      // ⚠ 2026-10-03 记下 `total`（这篇共有多少条），不记就渲染不出来。
      //   `count` 是**返回条数**，不是总数 —— 两者不等时必须说出来，
      //   否则「保存成功但读不回来」对用户就等于「系统丢数据」。
      //   读不到（键缺席 / null）时保持 undefined，**绝不当成 0**。
      _lib.excerptsTotal = (d && d.total != null) ? Number(d.total) : null;
      paintLibrary();
      return _lib.excerpts;
    }).catch(function (e) {
      _lib.excerptsLoading = false;
      // 说清楚是哪一步失败。**不把失败渲染成「还没有摘录」** ——
      // 那个空态会让人以为之前记的都白记了。
      _lib.excerptsError = failText('读取摘录', e);
      paintLibrary();
      return null;
    });
  }

  function saveExcerpt() {
    var pid = _lib.detailId;
    var text = String(_lib.excerptDraft || '').trim();
    if (!pid) return Promise.resolve(false);
    // ⚠ 2026-10-04：写入侧的错误**不再**写进 `excerptsError`。
    //   那个字段从前身就是「读取摘录」专用的 —— `renderExcerptPanel` 的
    //   提前返回（:2839）拿它当「**列表不可用**」的判据。
    //   而写入失败时 `_lib.excerpts` 明明还有上一轮读到的完整列表，
    //   于是共用一个字段 = 把「写失败」渲染成「读失败」
    //   ⇒ 列表整块不渲染，而数据一条不少（实测 5 → 0）。
    //   ⇒ 现在开始清**写入侧**自己的错误位。
    _lib.excerptSaveError = '';
    if (!text) {
      // ⚠ 「摘录内容不能为空」也是**写**入路径的反馈，不是读取故障。
      //   以前它写进 `excerptsError`，后果是**点空框保存会把自己的摘录藏掉** ——
      //   而这是最容易触发的那条路径（`onPanelClick:4541` 会先把 box.value
      //   取回，空框就是空串）。
      _lib.excerptSaveError = '摘录内容不能为空';
      paintLibrary();
      return Promise.resolve(false);
    }
    var body = { project: 'default', text: text, paper_id: String(pid),
                 section: String(_lib.ftName || currentSectionLabel(_lib) || '') };
    _lib.excerptSaving = true;
    _lib.excerptsError = '';
    paintLibrary();
    return fetch('/api/memory/notes', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body)
    }).then(function (r) { return r.json().catch(function () { return {}; }); })
      .then(function (d) {
        _lib.excerptSaving = false;
        if (d && d.status === 'error') throw new Error(String(d.error || '写入失败'));
        // 截断判定抽成纯函数（excerptSavedText）——判据要能**真执行**它。
        var r = excerptSavedText(d);
        _lib.excerptSaved = r.text;
        // 截断时**故意不清空草稿**：清掉就等于让丢掉的那部分
        // 从用户眼前也一起消失，用户连复制都做不到。
        if (r.clearDraft) _lib.excerptDraft = '';
        paintLibrary();
        return loadExcerpts();
      })
      .catch(function (e) {
        _lib.excerptSaving = false;
        // ⚠ 写 `excerptSaveError` 而不是 `excerptsError`（见函数头的说明）：
        //   这次失败**没有**影响已经读到的列表，界面不该因此把列表收起来。
        _lib.excerptSaveError = failText('保存摘录', e);
        paintLibrary();
        return null;
      });
  }

  /** 聚焦摘录输入框（点「✍ 记摘录」时）。 */
  function focusExcerptInput() {
    var el = document.querySelector('[data-excerpt-input]');
    if (el && typeof el.focus === 'function') el.focus();
  }

  function applyListData(data) {
    var d = data || {};
    _lib.listData = d;
    _lib.papers = Array.isArray(d.papers) ? d.papers : [];
    _lib.count = _lib.papers.length;
    _lib.total = Number(d.total) || 0;
    // 检索档位（2026-10-02 新增）：null=没查询 / 'exact' / 'relaxed'。
    // 缺字段当 null（老后端），不默认成 'exact' —— 默认成 exact
    // 会让界面在**真的**放宽过时也不说，那是谎报。
    _lib.match = d.match == null ? null : String(d.match);
    // ⚠ 2026-10-03 补投递：把中文术语换成了英文去检索这件事，**必须说出来**。
    //   归一化成 null（不是空串、不是 "null"）——渲染器是 `if (lib.zh_bridge)`，
    //   空串虽然也假，但状态里存着 `''` 会让「英文检索」的判定看起来像有值，
    //   以后谁加一句 `lib.zh_bridge.length` 就会炸在英文查询上。
    _lib.zh_bridge = (d.zh_bridge == null || d.zh_bridge === '') ? null : String(d.zh_bridge);
    // ⚠ 2026-10-06：只认**真 true**。后端给的是 bool，但代理/老后端可能给
    //   字符串 "true" —— 用 `!!d.zh_unbridged` 会把非空串也判成真，
    //   于是英文查询被说成「没被检索」。这里显式收窄。
    _lib.zhUnbridged = d.zh_unbridged === true;
    _lib.facets = (d.facets && typeof d.facets === 'object') ? d.facets : null;
    _lib.degraded = !!d.degraded;
    _lib.degradedReason = d.degraded ? String(d.degraded_reason || '') : '';
    // ⚠ 空串是**有意义的信号** =「后端给不出可靠的下一步」⇒ 前端什么都不说。
    _lib.degradedRemedy = d.degraded ? String(d.degraded_remedy || '') : '';
  }

  /**
   * 拉论文列表。**竞态**：每次调用领一个自增 id，回来时 `isCurrent(id)` 为假
   * 就整条丢弃（连错误也丢）—— 快速连续输入时后发先至的响应不能覆盖先发的。
   */
  function loadLibrary(reason) {
    var myId = _listGate.begin();
    _lib.loading = true;
    _lib.error = '';
    paintLibrary();
    return fetchJson(listUrl(_lib)).then(function (data) {
      if (!_listGate.isCurrent(myId)) return null;
      _lib.loading = false;
      applyListData(data);
      paintLibrary();
      return data;
    }).catch(function (e) {
      if (!_listGate.isCurrent(myId)) return null;
      _lib.loading = false;
      _lib.error = failText('读取论文列表', e);
      _lib.listData = null;
      _lib.papers = [];
      _lib.count = 0;
      _lib.total = 0;
      paintLibrary();
      return null;
    });
  }

  function loadStats() {
    var myId = _statsGate.begin();
    _lib.statsError = '';
    // ⚠⚠⚖ 这个端点**必须带自己的超时**（2026-10-23 · 账本 **D69**）
    //   ⇒ ⇒ 它每次都要探一次嵌入后端（最坏 `5s detect + 15s embed_one` ＝ 20s）
    //   ⇒ ⇒ 而全局那个 8 s 的标定依据是**真库 837 篇 / 51,958 块**
    //   ⇒ ⇒ 现在这个库是它的 **2,200 倍** ⇒ ⇒ 「正常路径永远碰不到」已不成立
    //   ⇒ ⇒ 实测：库在被写的时候，这一格会显示「⚠ 统计接口失败：请求超时（> 8000ms）」
    //   ⇒ ⇒ 而**后端那次请求的回应是 `200 OK`** ⇒ ⇒ 是前端自己放弃了
    //   ⇒ ⇒ 30 s：大于探针最坏的 20 s（否则「探针正常地慢」会被判成失败），
    //   同时**保留挂起保护**（⛔ 不许把它调到很大 —— 那会让挂起变成永久转圈）
    return fetchJson('/api/papers/stats', { timeoutMs: 30000 }).then(function (data) {
      if (!_statsGate.isCurrent(myId)) return null;
      _lib.stats = (data && typeof data === 'object') ? data : null;
      paintLibrary();
      return data;
    }).catch(function (e) {
      if (!_statsGate.isCurrent(myId)) return null;
      _lib.stats = null;
      _lib.statsError = failText('读取库统计', e);
      paintLibrary();
      return null;
    });
  }

  function applyFilters(next) {
    var keys = FILTER_KEYS;
    for (var i = 0; i < keys.length; i++) _lib[keys[i]] = next[keys[i]];
    return loadLibrary('filter');
  }

  function setQuery(q) {
    _lib.q = String(q == null ? '' : q);
    _lib.page = 0;
    return loadLibrary('query');
  }

  /** 防抖：每敲一个字打一次后端是不可接受的（BM25 查询不便宜）。 */
  function onSearchInput(value) {
    _lib.q = String(value == null ? '' : value);
    _lib.page = 0;
    if (_searchTimer) clearTimeout(_searchTimer);
    _searchTimer = setTimeout(function () {
      _searchTimer = null;
      loadLibrary('debounce');
    }, DEBOUNCE_MS);
    return _lib.q;
  }

  function cancelSearch() {
    if (_searchTimer) { clearTimeout(_searchTimer); _searchTimer = null; }
  }

  /** 回车 / 点「搜索」：立刻搜，不等防抖。 */
  function flushSearch() {
    cancelSearch();
    return loadLibrary('enter');
  }

  /**
   * 引用来源卡（挂在助手气泡下方）。
   *
   * 为什么必须有：chat.js 一直写着
   *   `if (streamSources.length && typeof window.ChatRenderSources === 'function')`
   * 但 **ChatRenderSources 全项目从未被定义过** —— 于是回答正文里明明有 [1][2]，
   * 底下却一张出处卡都没有，用户既不知道 [1] 指哪篇，也点不进去看。
   * 回答"带引用"这件事其实只做了一半。
   *
   * 标题：**后端已经把 title 换成中文优先**（DPR 的 title_zh），title_en 是英文原题。
   * 这里两个都给 —— 中文主显，英文原题放 title 悬浮，让用户能拿去搜原文。
   */
  function renderSourcesHtml(sources) {
    var list = Array.isArray(sources) ? sources : [];
    // ⚠ 2026-10-01 修：旧代码在这里 `.filter(s => s.paper_id || s.title)`，
    // 命不中的条目**直接消失**，而且序号不重排、不告警。
    // 实测 3 条来源、第 2 条 paper_id 与 title 都空时，界面是：
    //     正文角标 [1][2][3]   来源卡 [1] [3]   ← 中间少一位
    // 于是「[2] 渲染丢了」和「模型凭空多引了一个 [3]」在界面上完全同形，
    // 用户没法判断该信哪一半。科研场景里这是最不该含糊的一种含糊。
    //
    // 改成**一条都不丢**：定位不到的那条照样画一张卡，写明无法定位；
    // 序号沿用原值不重排 —— 正文里的 [n] 是模型/后端给的，
    // 在这边重排会让对应关系全错。
    if (!list.length) return '';
    var items = list.map(function (s, i) {
      // n 缺失用下标+1 兜底，而不是渲染成空的 `[]`
      // （两条空号卡既互相分不开，也对不上正文任何一个角标）
      var nRaw = (s && s.n != null) ? s.n : (i + 1);
      var n = esc(String(nRaw));
      var locatable = !!(s && (s.paper_id || s.title));
      if (!locatable) {
        return '<span class="papers-cite papers-cite-lost" role="note"' +
          ' title="这条来源既没有 paper_id 也没有标题，点不开；正文里的 [' +
          esc(String(nRaw)) + '] 在此找不到对应条目">' +
          '<span class="papers-cite-n">[' + n + ']</span>' +
          '<span class="papers-cite-t">来源无法定位（缺 paper_id 与标题）</span>' +
          '</span>';
      }
      var zh = esc(String(s.title || '').trim() || '(无标题)');
      var en = String(s.title_en || '').trim();
      var attr = [
        'class="papers-cite"',
        'data-act="cite"',
        'role="button"',
        'tabindex="0"',
        'data-paper-id="' + esc(String(s.paper_id || '')) + '"'
      ].join(' ');
      // 中文标题为主，英文原题做 title 悬浮（能被搜到原文）
      var titleAttr = en ? ' title="' + esc(en) + '"' : '';
      var section = String(s.section || '').trim();
      var secHtml = section ? '<span class="papers-cite-sec">' + esc(section) + '</span>' : '';
      // 宽放命中必须画出来。后端一直在算 match，且两处注释都写明了
      // 「悄悄放宽却不说是掩盖」（indexer/search.py:508 / chat.py:709），但前端从头到尾
      // 一次都没读过它。实测：搜「扩散模型可控生成」返回 4 条，全是 relaxed
      // （只命中「扩散模型」这个前缀，一篇都不含完整查询串），
      // 但四个引用卡片和精确命中的长得一模一样。
      var relaxed = String(s.match || '') === 'relaxed';
      // ⚠⚠ 2026-10-03 修：原文是「这篇里没有写你的整个查询串」。
      //   后端 `indexer/search.py:1442` 判 `relaxed` 的查询是
      //       SELECT 1 FROM chunks_fts WHERE chunks_fts MATCH ? AND chunk_id=?
      //   —— **带 chunk_id 条件**，验的是**被引用的这一段**，
      //   不是整篇。一篇论文约 50 个块，论文完全可能在**另一个块**里
      //   写了整句，只是 FTS 排序把这一段排到了前面。
      //   ⇒ 块级事实说成篇级断言。
      //   ⚠ 这与本项目 2026-10-03 修 `exact_hits` 时写下的原话同源：
      //     「数字是真的，**说的是谁不是**」。那里换了字段，这里换了主语。
      var relaxedHtml = relaxed
        ? '<span class="papers-cite-relaxed" title="只命中了部分词汇：' +
          '引用的这一段没有写全你的查询串（论文的别的段落可能有）">≈</span>'
        : '';
      var formulaCandidateHtml = Array.isArray(s.formula_candidates) && s.formula_candidates.length
        ? '<span class="papers-cite-sec" title="数学表达式附近的原文候选，未核实完整原式或推导">公式候选</span>' : '';
      var formulaHtml = s.formula_evidence && s.formula_evidence.state === 'needs_review'
        ? '<span class="papers-cite-sec" title="公式抽取或展示有残缺迹象，原字符未修复；需核对原文">⚠ 公式需核对</span>' : '';
      return '<button type="button" ' + attr + titleAttr + '>' +
        '<span class="papers-cite-n">[' + n + ']</span>' +
        '<span class="papers-cite-t">' + zh + '</span>' + secHtml + relaxedHtml + formulaCandidateHtml + formulaHtml +
        '</button>';
    }).join('');
    // ⚠ 2026-10-03：如实说明这批来源**来自几篇论文**。
    //
    //   为什么必须说：按论文去重之后，「4 条来源」在单篇问答里经常是
    //   **同一篇的 4 个段落**（实测作用域模式 unique_papers=1 / count=4）。
    //   用户按 [1][2][3][4] 引用，心里默认是 4 篇不同的工作 ——
    //   科研场景里这个误解会直接变成"综述里引了 4 次同一篇"。
    //
    //   ⚠ 为什么**自己从 sources 数组算**，而不是读后端的 `unique_papers`：
    //     ① `local_search_status` 是 **SSE-only、不落盘**（实测 grep：
    //        chat.py:2156 只 yield，从不写进 extra）⇒ 走那条路的话，
    //        **重开历史会话时这句话就没了**。而 sources 是落盘的。
    //     ② 这里算的是**关于眼前这批卡片的事实**，不是对"当时意图"的推断。
    //        （对比：从"来源只有 1 篇"反推"这是不是单篇作用域"是**错的** ——
    //          AcoustoBots 这种生僻专名，全库提问也只命中 1 篇。
    //          同一个可观测量，描述它是一回事，拿它推意图是另一回事。）
    var paperIds = {};
    list.forEach(function (s) {
      var pid = String((s && s.paper_id) || '').trim();
      if (pid) paperIds[pid] = 1;
    });
    var nPapers = Object.keys(paperIds).length;
    // 只在「卡片数 > 论文数」时说。相等时每张卡本来就是不同论文，
    // 再加一句「4 段来自 4 篇论文」纯属噪音。
    var spreadNote = (nPapers > 0 && nPapers < list.length)
      ? '<span class="papers-cites-spread" title="这些引用不是 ' + nPapers +
        ' 篇不同的工作，而是同一篇里的多个段落">' +
        nPapers + ' 篇论文 · ' + list.length + ' 段</span>'
      : '';
    return '<div class="papers-cites" data-role="sources">' +
      '<div class="papers-cites-head">参考来源（点开看详情）' + spreadNote + '</div>' +
      items + '</div>';
  }

  /** 点某个引用出处 → 切到论文视图并打开该篇。 */
  function openCite(el) {
    var cid = el && el.getAttribute ? el.getAttribute('data-paper-id') : '';
    if (!cid) return false;
    // 顺手把视图切过去：详情开了但用户还停在聊天页，看起来就是"点了没反应"
    if (typeof global.setActivity === 'function') global.setActivity('papers');
    openPaper(cid);
    return true;
  }

  /**
   * 把来源卡挂到助手消息里。失败不抛：来源卡是锦上添花，不能弄坏对话。
   *
   * 位置：`.message-content`（正文）**之后**、`.message-meta`（时间戳）**之前**，
   * 作为 `.message-container` 的直接子节点。
   *
   * ⚠ 为什么不是塞进 .message-content 里：它是 `display:inline`（cursor.css:336），
   *   本项目已有明文约定 —— 块级内容一律作为正文 span 的**兄弟**节点插，
   *   且块内排版必须自带（见本文件技能执行块的注释）。
   *
   * ⚠ 插的是 box **自己**。早先写成 `while (box.firstChild) host.appendChild(box.firstChild)`
   *   只搬子节点，box 从未进 DOM —— 挂在它身上的 click 监听成了游离节点上的监听，
   *   卡片画得出来、点了永远没反应。这个是真在浏览器里点出来的。
   *
   * ⚠ 点击**必须自带监听**：面板的 onPanelClick 只绑在 #papers-list 上，
   *   而来源卡活在聊天气泡里 —— 指望那个委托是拿不到点击的。
   */
  function renderSources(msgEl, sources) {
    if (!msgEl || !msgEl.appendChild) return false;
    // 真数据存在**宿主元素**上，供 chat.js 的引用弹窗读。
    // 存在元素上而不是全局变量上：同一屏可能有多条消息，
    // 而「点的是哪一条消息里的 [1]」只有从锚点往上找才知道。
    // 之前弹窗只能硬编码 `arXiv:24xx.xxxxx`（假数据），就是因为
    // 没有任何地方把 sources 留下来。
    try {
      msgEl._sources = (Array.isArray(sources) ? sources : []).slice();
    } catch (_) { /* 宿主不支持就跳过：弹窗会如实说「找不到来源」 */ }
    var html = renderSourcesHtml(sources);
    if (!html) return false;
    // 已经挂过就先摘掉（重渲染时别叠两份）
    var old = msgEl.querySelector ? msgEl.querySelector('[data-role="sources"]') : null;
    if (old && old.parentNode) old.parentNode.removeChild(old);
    var box = document.createElement('div');
    box.className = 'papers-cites-box';
    box.innerHTML = html;
    // 插到时间戳前面；没有时间戳就追加到末尾
    var meta = msgEl.querySelector ? msgEl.querySelector('.message-meta') : null;
    if (meta && msgEl.insertBefore) msgEl.insertBefore(box, meta);
    else msgEl.appendChild(box);
    // 自带委托（聊天气泡在 #papers-list 之外，够不着 onPanelClick）
    box.addEventListener('click', function (e) {
      var t = e && e.target;
      if (t && t.closest) {
        var el = t.closest('[data-act="cite"]');
        if (el) openCite(el);
      }
    });
    return true;
  }

  // ★ `section`：从引用弹窗跳进来时，引用所在的小节名（2026-10-03）。
  //
  // 为什么需要：引用来源**本来就带着小节**（弹窗里就显示着
  // 「（3.2 Our Contributions）」），而以前这里只收 paper_id，
  // 用户被扔到论文开头，自己找去。真库实测 10 个真实查询 × top4：
  //     35 条可定位引用里，落在**第 1 个小节的有 0 条**
  //     中位序号 13，最大 43；前 10 个小节只覆盖 46%
  // 「检索器知道它在哪一节」这件事，在跳转这一步被扔掉了。
  //
  // 成本：单节正文实测中位 6177 字（整篇最大 590268 字），
  // 34/35 条能取到内容、1 条报 section_missing（界面已有如实标注），
  // 所以这里自动取那一节而不是整篇。
  function openPaper(id, section) {
    var pid = String(id == null ? '' : id);
    if (!pid) return Promise.resolve(null);
    if (window.PaperAdd) window.PaperAdd.close();
    _readingHost = null;
    _lib.detailId = pid;
    _lib.detail = null;
    _lib.detailError = '';
    _lib.detailLoading = true;
    _lib.fulltext = null;
    _lib.fulltextError = '';
    _lib.fulltextLoading = false;
    // 论文解读：切篇必须连同在途请求一起作废，否则 A 的解读会画在 B 上。
    _lib.digest = null;
    _lib.digestLoading = false;
    _lib.digestError = '';
    _lib.digestStale = false;
    _lib.digestStaleReason = '';
    _digestGate.invalidate();
    // ⚠⚠ 2026-10-04 补：`ftName` 原先**不在**这个重置块里，而它是
    //   `saveExcerpt`（:3870）算落库锚点时**优先级最高**的那一项：
    //       section: String(_lib.ftName || currentSectionLabel(_lib) || '')
    //   上面刚把 `fulltext` 置成 null ⇒ `currentSectionLabel` 恒返回 ''
    //   ⇒ 那个陈旧值是**唯一**可取值 ⇒ 实测（真装置，
    //   `excerpt_delivery.test.mjs` 第 4 节）：
    //       A 篇点进「2.1 Related Work」→ 回列表 → 打开 B 篇（还没看全文）
    //       → 写摘录保存 ⇒ POST body 的 section = "2.1 Related Work"
    //   界面显示「✓ 已保存」，而那条记录**永久锚到了 A 的小节名**。
    //   这一族里最重的一处：前面几处（detailId / excerptsTotal）都只是
    //   显示不对，这一处是**写错库**，且静默、回不去。
    //   ⇒ 清在这里（**开头**），不靠 `closeDetail` 兜底：
    //   引用跳转（chat.js 的 `openCite`）那条路上根本没有 closeDetail。
    _lib.ftName = '';
    // 插图状态也要清：不清的话上一篇的图条会挂在下一篇上 ——
    // 界面显示的 url 来自 /api/papers/{id}/figures，
    // 不清就是**在 B 的详情页里显示 A 的图**。
    _lib.figs = null; _lib.figsOpen = false; _lib.figsLoading = false; _lib.figsError = '';
    // 摘录状态同理必须清：不清就是**在 B 的详情页里显示 A 的摘录**，
    // 而摘录带锚点，看上去「引自某一节」—— 比图的错更不容易被察觉。
    _lib.excerpts = null; _lib.excerptsLoading = false; _lib.excerptsError = '';
    // ⚠ 2026-10-04 补：`excerptsTotal` 原先**不在**这个重置块里。
    //   它之所以没露出问题，是因为 `excerptCountText` 先判
    //   `Array.isArray(notes)`、`excerpts` 一被清空就返回 '—' ⇒ 根本读不到 total。
    //   **那是被顺序意外挡住的，不是被守卫挡住的** ——
    //   哪天有人把 `excerptCountText` 改成「有 total 就优先用」，
    //   「在 B 的详情页里显示 A 的摘录总数」就回来了。
    //   ⇒ 清状态要和它同组的兄弟字段一起清，不靠下游读不到。
    _lib.excerptsTotal = null;
    _lib.excerptDraft = ''; _lib.excerptSaving = false; _lib.excerptSaved = '';
    // ⚠ 2026-10-04 补：写入侧的错误位也要清。它与 `excerptsError` 是
    //   **两个**字段了（那个只归读取），但同属摘录状态，一并清。
    //   不清的话「上一篇保存失败」的提示会挂在「下一篇的详情页」上。
    _lib.excerptSaveError = '';
    _lib.ftSection = 0;
    _lib.ftChunk = FT_CHUNK_CHARS;
    // ⚠ 2026-10-04 补：全文内查找的三个状态此前**不在**重置块里。
    //
    //   查过了：今天**结构上不可达**，实测证据（`.cache/probe/mvs_probe_ftfind_stale.mjs`
    //   走真装置 + 真 innerHTML 比对）：
    //     · `ftFindScope()`（:3164）确实**优先**用记下的 `_lib.ftFindScope`
    //       （`sc.text != null` 就直接返回）⇒ 换论文后它给的是**上一篇的全文**；
    //     · 但它的全部消费点只有 `onPanelInput` 的 `[data-ftfind]` 委托与
    //       `ft-find-prev` / `ft-find-next` 两个按钮，
    //       而这些连同查找框本身**全在 `renderFulltextHtml` 的输出里**；
    //     · `openPaper` 已把 `fulltext` 置 null ⇒ 该面板不渲染
    //       ⇒ 换到 B 篇后渲染里 `data-ftfind` / `ft-find-prev` / `ft-find-next`
    //         **一个都不在**，强行注入事件也没有落点（结果区文本 = null）。
    //
    //   ⇒ 所以这是**卫生**问题，不是当前可触发的缺陷 ——
    //     两者要分开说，不假装它有守卫。
    //   ⇒ 仍然补上：清状态要靠「与同组兄弟一起清」，不靠「下游今天读不到」。
    //     哪天有人把查找框提到全文面板之外（一个很自然的重构），
    //     「在 B 篇里搜出 A 篇的命中数」就回来了，而那时没有任何判据会红。
    _lib.ftFindScope = null;
    _lib.ftFindQ = '';
    _lib.ftFindCur = -1;
    // 记下要落到哪一节。⚠ 必须在 openPaper 开头设、且只在**本次**有效：
    //   留到下一次 openPaper 就会把上一篇的小节带过来。
    _lib.jumpSection = String(section == null ? '' : section).trim();
    // 切篇时收起小节导航：上一篇展开过（813 节那种）不该让下一篇一进来
    // 就是一整面墙。⚠ 不在 loadFulltext 里重置 —— 展开后点某个小节时
    // 要保持展开，否则刚点的那节会被切回折叠窗口外、正文和导航对不上。
    _lib.ftNavAll = false;
    // ⚠ 2026-10-02 补：切篇时**必须**作废在途的全文请求。
    //   `loadFulltext` 只校验 `_ftGate.isCurrent(myId)`，而 `_ftGate`
    //   原来只在 `closeDetail()` 里作废 —— 于是：
    //     A 详情 → 点「看全文」（大响应，慢）→ 从引用跳到 B → `openPaper(B)`
    //   这时 A 那个请求回来时 gate 仍算 current ⇒
    //   `_lib.fulltext = A 的全文` 而 `_lib.detailId = B`
    //   ⇒ **B 的详情页显示 A 的全文**。
    //
    //   为什么作废 `_ftGate` 是安全的（这里只作废 `_listGate` 时踩过坑）：
    //   那个坑是列表请求被丢后没人把 loading 置回 false，
    //   而这里紧接着的 `fulltextLoading = false` 就是那次置位。
    //   被作废的 promise 走 `.then` 的早退分支，不会重复写状态。
    _ftGate.invalidate();
    // ⚠ 这里**不**作废在途的列表请求：它回来时正好刷新被收起的列表区，
    //   用户点「返回列表」看到的是最新结果。
    //   （早先这里调了 _listGate.invalidate()，副作用是那个请求被丢弃后没人
    //     再把 loading 置回 false → 列表区永远卡在"正在刷新…"。别再改回去。）
    paintLibrary();
    var myId = _detailGate.begin();
    return fetchJson(paperUrl(pid)).then(function (data) {
      if (!_detailGate.isCurrent(myId)) return null;
      _lib.detailLoading = false;
      if (data && data.degraded) {
        _lib.detailError = String(data.degraded_reason || '论文库降级');
        paintLibrary();
        return null;
      }
      if (!data || !data.id) {
        _lib.detailError = String((data && data.error) || '论文不存在');
        paintLibrary();
        return null;
      }
      _lib.detail = data;
      // 摘录跟着详情一起拉：它也是「这一篇」的一部分，不拉的话面板
      // 会一直停在「还没有摘录」的空态，而那**看起来就是真的没有**。
      // 失败由 loadExcerpts 自己显示，不影响详情打开。
      loadExcerpts();
      // ★ 引用跳进来时，直接把正文落在那一节（见上面 openPaper 的注释）。
      //   只在**这次**跳进来的小节非空时才自动取；从论文库列表点进来
      //   （section 为空）行为与以前完全一致，仍要点「看全文」。
      //   取之前先清掉，避免用户随后点别的论文时又跳回这一节。
      var jump = _lib.jumpSection || '';
      _lib.jumpSection = '';
      paintLibrary();
      if (jump) return loadFulltext(jump).then(function () { return data; });
      return data;
    }).catch(function (e) {
      if (!_detailGate.isCurrent(myId)) return null;
      _lib.detailLoading = false;
      _lib.detailError = failText('读取论文详情', e);
      paintLibrary();
      return null;
    });
  }

  function closeDetail() {
    _detailGate.invalidate();
    _ftGate.invalidate();
    _lib.detail = null;
    _lib.detailId = '';
    _lib.detailError = '';
    _lib.detailLoading = false;
    _lib.fulltext = null;
    _lib.fulltextError = '';
    _lib.fulltextLoading = false;
    _lib.digest = null;
    _lib.digestLoading = false;
    _lib.digestError = '';
    _lib.digestStale = false;
    _lib.digestStaleReason = '';
    _digestGate.invalidate();
    // ⚠⚠ 2026-10-04 补：`ftName` 原先**不在**这个重置块里。
    //   承重的那一处在 `openPaper` 开头（见那里的注释），这里是配套 ——
    //   「回列表 → 还没开新论文」的窗口期里状态就该是干净的，
    //   而用户在这段时间里看到的任何东西都不该带上一轮的小节名。
    _lib.ftName = '';
    // 插图状态也要清：不带 `figs: null` 的话，上一篇的图条会挂到下一篇上
    _lib.figs = null; _lib.figsOpen = false; _lib.figsLoading = false; _lib.figsError = '';
    // ⚠ 一次性的小节目标：返回列表时必须清掉，否则下次从引用跳进来
    // 若是「返回列表」后没重新 openPaper，那一节会滞留到下一次打开。
    _lib.jumpSection = '';
    // ⚠️ 必须在这里把列表补拉一次。
    //
    // 原来的死路：closeDetail() 只调 paintLibrary()，而从引用进论文这条路
    //   chat.js 的 openCite → setActivity('papers') → VIEW_LOADERS 里**没有 papers 键**
    //   ⇒ 面板显示出来了，但列表一个字节都没加载，_lib.listData 仍是初始的 null
    //   ⇒ 点「返回列表」时 emptyStateKind(null) 首行就 return 'unknown'
    //   ⇒ 用户看到「❓ 后端响应看不懂 / 没有 papers 字段。」
    // 而他上一秒才成功 GET /api/papers/{id} 取到那篇论文 —— 一边说论文取到了，
    // 一边说后端响应看不懂。
    //
    // 只在 listData 为 null（列表**从未**加载过）时才拉：已经有列表就直接画，
    // 保住用户的筛选条件和滚动位置，不做多余请求。
    if (_lib.listData === null && typeof loadLibrary === 'function') {
      loadLibrary('closeDetail');
    }
    paintLibrary();
  }

  // ★ 小节名：**只认「后端按小节返回过全文」这一种**（2026-10-04）。
  //
  //   为什么不能用 `currentSectionLabel(_lib)` 兜底：
  //   那个函数在**老后端**（没有 `sections`）时退回前端 markdown 切分，
  //   而切分的第 0 段叫「开头（元信息）」—— 那是**这个函数自己造的占位名**，
  //   论文里**根本没有这一节**（papers.js:3111 处的注释已写明，
  //   那段内容其实是抓取水印或 PDF 目录）。
  //   把它当小节名下发 ⇒ 后端如实回「这一篇里没有这一节」，
  //   用户刚点开一篇好端端的论文就被告知论文坏了 ——
  //   而错的是我们编的那个名字。
  //
  //   ⇒ 新后端路径下点小节按钮会 `loadFulltext(nm)`，而它把请求的
  //     小节名原样记在 `_lib.ftName` 上（`loadFulltext` 第一件事）。
  //     那是**我们自己发出去的请求**，不是猜的。
  function currentAskSection() {
    return String((_lib && _lib.ftName) || '').trim();
  }

  // ★「问这一篇」（2026-10-03）
  //
  // 论文阅读的核心回路：读一篇 → 问它。原先这条回路在产品里**不存在** ——
  // 聊天不知道你在读哪一篇，检索是全库按相关度排的。实测（真库）：
  //   「这篇的核心贡献是什么」「它的实验是怎么做的」「作者用了什么方法」
  //     → 全库 0 条来源，界面显示"本地论文库已检索，没有命中"
  //   「它的baseline是什么」
  //     → 4 条来源，全是**别的**论文（这条比 0 条更坏：它自信地答错了）
  //
  // 所以这里做两件事：设作用域 + 切到聊天。**不代填问题** ——
  // 代填等于替用户决定要问什么，而"这一篇"该问什么只有他清楚。
  function askThisPaper() {
    var d = _lib.detail;
    var pid = _lib.detailId;
    if (!pid || !d) return;
    // 中文标题优先（界面上显示的就是它），没有就退回英文原题
    var title = (d.title_zh || d.title || pid);
    var C = (typeof window !== 'undefined') && window.Chat;
    if (!C || typeof C.setPaperScope !== 'function') {
      // chat.js 没加载：作用域无处可设。**说出来**，不要静默切个空视图
      // 让用户以为已经设好了（那正是本项目反复吃的"看起来能用"）。
      alert('聊天模块还没加载好，无法限定到这一篇。请稍后重试。');
      return;
    }
    // ⚠ 用户在全文面板点过某一节 ⇒ 检索也只限**那一节**。
    //   这不是锦上添花：他在 `5 Concluding Remarks` 里问
    //   「这个符号 μ 是什么意思」，整篇检索 0 命中时会退回**摘要** ——
    //   而摘要对「这个符号」最不可能有答案，却长得像在回答。
    //   给了他一个错的结论（「这篇没讲这个」），比给 0 条糟得多。
    C.setPaperScope(String(pid), String(title), currentAskSection());
    if (typeof C.setActivity === 'function') C.setActivity('chat');
  }

  /**
   * 拉这篇论文的插图清单。
   *
   * 失败**要说出来**：原来详情页那句「本应用没有静态挂载它们，所以这里不画图」
   * 是一条永远不变的静态文案 —— 用户看到它会以为图本来就不显示，
   * 而不会想到是请求失败了。
   */
  function loadFigures() {
    var pid = _lib.detailId;
    if (!pid) return Promise.resolve(null);
    _lib.figsLoading = true;
    _lib.figsError = '';
    paintLibrary();
    return fetchJson(figureListUrl(pid)).then(function (d) {
      if (!_ftGate.isCurrent(_ftGate.token)) return null;
      _lib.figsLoading = false;
      _lib.figsOpen = true;
      _lib.figs = (d && d.figures) || [];
      // 后端自己判定"这篇没有登记插图目录"时会给 note —— 照实转述，
      // 不要把 0 张显示成"加载成功但空空如也"
      _lib.figsError = (d && d.note && !d.count) ? String(d.note) : '';
      paintLibrary();
      return d;
    }).catch(function (e) {
      if (!_ftGate.isCurrent(_ftGate.token)) return null;
      _lib.figsLoading = false;
      _lib.figsError = failText('读取插图', e);
      paintLibrary();
      return null;
    });
  }

  function loadFulltext(section) {
    var pid = _lib.detailId;
    if (!pid) return Promise.resolve(null);
    _lib.fulltextLoading = true;
    _lib.fulltextError = '';
    _lib.ftSection = 0;
    _lib.ftChunk = FT_CHUNK_CHARS;
    // ⚠ `section` 为空表示看整篇；给了名字就只取那一节。
    //   走 `?section=` 而不是本地切片：本地切片要自己算边界，
    //   而后端返回的 text 已经是过滤过的那一节，两边对不上。
    var want = (section == null ? '' : String(section)).trim();
    _lib.ftName = want;
    paintLibrary();
    var myId = _ftGate.begin();
    return fetchJson(fulltextUrl(pid, want)).then(function (data) {
      if (!_ftGate.isCurrent(myId)) return null;
      // 第二层：即使 gate 漏了（新增入口忘了 invalidate），
      // 拿响应的 paper_id 和当前详情对一次，这是最后一道。
      // 实测过真的会发生：B 的详情显示 A 的全文，而界面各处都看不出异常
      //（全文头部里带着 A 的 source_path，但没人会去核对它）。
      if (data && data.paper_id != null && String(data.paper_id) !== String(pid)) {
        return null;
      }
      if (String(_lib.detailId) !== String(pid)) return null;
      _lib.fulltextLoading = false;
      _lib.fulltext = data;
      _lib.ftSection = 0;
      _lib.ftChunk = FT_CHUNK_CHARS;
      paintLibrary();
      return data;
    }).catch(function (e) {
      if (!_ftGate.isCurrent(myId)) return null;
      _lib.fulltextLoading = false;
      _lib.fulltextError = failText('读取全文', e);
      paintLibrary();
      return null;
    });
  }

  // ── 论文解读（2026-10-17）────────────────────────────────────
  //
  // 与「问这一篇」的分工：
  //   · 问这一篇 = 用户提问 → 只在这篇里检索 → 一轮回答；
  //   · 论文解读 = 一次性生成结构化解读（问题/方法/发现/贡献/局限/可复用/
  //     开放问题），落库到 /api/papers/{id}/digest，可回显、可导出。
  //
  // 界面上的三条硬口径（都由后端给，前端只转述）：
  //   1) 阅读范围（读了哪些小节、多少字符）—— 代码算，不是模型自述；
  //   2) 引句核验（✅ 命中本次摘录 / ⚠️ 未核验）—— 代码核验，不是模型自评；
  //   3) stale（正文变了、旧解读对应旧正文）—— 后端算指纹，前端不能自己猜。
  function digestUrl(id) {
    return paperUrl(id) + '/digest';
  }

  function digestExportUrl(id) {
    return paperUrl(id) + '/digest/export';
  }

  function loadDigest(force) {
    var pid = _lib.detailId;
    if (!pid) return Promise.resolve(null);
    if (_lib.digestLoading) return Promise.resolve(null);
    _lib.digestLoading = true;
    _lib.digestError = '';
    if (force) {
      _lib.digest = null;
      _lib.digestStale = false;
      _lib.digestStaleReason = '';
    }
    paintLibrary();
    var myId = _digestGate.begin();
    var req = force
      // 生成要调模型：默认 15s 的超时必然误报失败，单独放宽到 180s。
      ? fetchJson(digestUrl(pid), { method: 'POST', headers: { 'Content-Type': 'application/json' },
                                    body: '{}', timeoutMs: 180000 })
      : fetchJson(digestUrl(pid));
    return req.then(function (data) {
      if (!_digestGate.isCurrent(myId) || String(_lib.detailId) !== String(pid)) return null;
      _lib.digestLoading = false;
      if (data && data.status === 'unavailable') {
        // 模型不可用是**显式降级**：说清楚原因，不渲染成「这篇没有可解读内容」。
        _lib.digestError = String(data.error || '当前模型不可用，未生成解读');
        _lib.digest = null;
        paintLibrary();
        return null;
      }
      _lib.digest = (data && data.record) || null;
      if (!force) {
        _lib.digestStale = !!(data && data.stale);
        _lib.digestStaleReason = String((data && data.reason) || '');
      } else {
        _lib.digestStale = false;
        _lib.digestStaleReason = '';
      }
      if (!_lib.digest) _lib.digestError = String((data && data.reason) || '还没生成解读');
      paintLibrary();
      return data;
    }).catch(function (e) {
      if (!_digestGate.isCurrent(myId) || String(_lib.detailId) !== String(pid)) return null;
      _lib.digestLoading = false;
      _lib.digestError = failText('读取/生成论文解读', e);
      paintLibrary();
      return null;
    });
  }

  function digestListHtml(items) {
    if (!Array.isArray(items) || !items.length) return '';
    return '<ul class="papers-digest-list">' + items.map(function (item) {
      return '<li>' + esc(String(item)) + '</li>';
    }).join('') + '</ul>';
  }

  function renderDigestPanel(o) {
    if (!o) return '';
    if (!o.digest && !o.digestLoading && !o.digestError) return '';
    var rec = o.digest || null;
    var h = '<div class="papers-digest" data-papers-digest="' + esc(String(o.detailId || '')) + '">';
    h += '<div class="papers-digest-head"><strong>🧠 论文解读</strong>' +
      '<span class="papers-note">按本地库正文生成，引句由代码核验</span>' +
      '<button class="papers-btn" data-act="digest-refresh" type="button">' +
      (rec ? '重新生成' : '生成解读') + '</button>' +
      (rec ? '<a class="papers-btn" href="' + esc(digestExportUrl(o.detailId)) +
        '" download="paper-digest.md">导出 Markdown</a>' : '') +
      '</div>';
    if (o.digestLoading) {
      h += '<div class="papers-digest-loading">正在生成解读…（需要模型参与，可能要几十秒）</div>';
    }
    if (o.digestError) {
      h += '<div class="papers-empty papers-empty-err"><div class="papers-empty-body">' +
        esc(String(o.digestError)) + '</div>' +
        '<button class="papers-btn" data-act="digest-refresh" type="button">重试</button></div>';
    }
    if (rec) {
      if (o.digestStale) {
        h += '<div class="papers-digest-warn">⚠️ ' +
          esc(o.digestStaleReason || '论文正文已变化，这份解读对应的是旧正文') +
          '。建议重新生成；旧解读仍保留，导出时会带上它自己的范围。</div>';
      }
      var cov = rec.coverage || {};
      var ratio = Math.round((Number(cov.selected_ratio) || 0) * 1000) / 10;
      var scope = '阅读范围：' + (cov.source_kind === 'fulltext' ? '本地库全文' : '只有摘要') +
        '；选取 ' + (Number(cov.selected_chars) || 0) + '/' + (Number(cov.corpus_chars) || 0) +
        ' 字符（' + ratio + '%）';
      var included = (cov.sections_included || []).join('、');
      var omitted = (cov.sections_omitted || []).join('、');
      if (included) scope += '；已读：' + included;
      if (omitted) scope += '；未读：' + omitted;
      h += '<div class="papers-digest-scope">' + esc(scope) + '</div>';
      var ev = (rec.digest && rec.digest.evidence) || {};
      h += '<div class="papers-digest-meta">状态：' +
        (rec.state === 'ok' ? '✅ 引句全部命中本次摘录' :
          ('⚠️ 部分引句未核验（' + (Number(ev.verified) || 0) + '/' + (Number(ev.total) || 0) + ' 命中）')) +
        (rec.reason ? '；' + esc(String(rec.reason)) : '') + '</div>';
      var dg = rec.digest || {};
      if (dg.tldr) {
        h += '<div class="papers-field-block"><div class="papers-field-title">一句话</div>' +
          '<div class="papers-field-body">' + esc(String(dg.tldr)) + '</div></div>';
      }
      if (dg.problem) {
        h += '<div class="papers-field-block"><div class="papers-field-title">研究问题</div>' +
          '<div class="papers-field-body">' + esc(String(dg.problem)) + '</div></div>';
      }
      if (dg.method) {
        h += '<div class="papers-field-block"><div class="papers-field-title">方法</div>' +
          '<div class="papers-field-body">' + esc(String(dg.method)) + '</div></div>';
      }
      var findings = Array.isArray(dg.findings) ? dg.findings : [];
      if (findings.length) {
        h += '<div class="papers-field-title">关键发现</div><ol class="papers-digest-findings">';
        findings.forEach(function (f) {
          var mark = f && f.verified ? '✅' : '⚠️';
          h += '<li><div class="papers-digest-claim">' + mark + ' ' +
            esc(String((f && f.claim) || '')) + '</div>';
          if (f && f.quote) {
            h += '<blockquote class="papers-digest-quote">' + esc(String(f.quote)) + '</blockquote>';
          }
          if (f && f.section) {
            h += '<div class="papers-digest-sec">小节：' + esc(String(f.section)) + '</div>';
          }
          if (f && !f.verified && f.verify_reason) {
            h += '<div class="papers-digest-sec">核验：' + esc(String(f.verify_reason)) + '</div>';
          }
          h += '</li>';
        });
        h += '</ol>';
      } else {
        h += '<div class="papers-digest-warn">本次输出没有可核验的逐字引句 —— ' +
          '下面几条只作线索，未被当作证据。</div>';
      }
      [['contributions', '贡献'], ['limitations', '局限'],
       ['reusable', '可复用点'], ['open_questions', '开放问题']].forEach(function (pair) {
        var items = dg[pair[0]];
        if (Array.isArray(items) && items.length) {
          h += '<div class="papers-field-title">' + pair[1] + '</div>' + digestListHtml(items);
        }
      });
      if (dg.reading_note) {
        h += '<div class="papers-note">模型自述阅读注意：' + esc(String(dg.reading_note)) + '</div>';
      }
      h += '<div class="papers-digest-foot">引句核验只证明「这句话出现在本次摘录里」，' +
        '不证明论文结论正确、数值无误或实验可复现。' +
        (rec.created_at ? ' 生成时间：' + esc(String(rec.created_at)) : '') +
        (rec.model ? '；模型：' + esc(String(rec.model)) : '') + '</div>';
    }
    h += '</div>';
    return h;
  }

  function goPage(n) {
    var pages = Math.max(1, Math.ceil((Number(_lib.total) || 0) / (Number(_lib.limit) || 20)));
    var page = Math.min(Math.max(0, Number(n) || 0), pages - 1);
    if (page === _lib.page) return Promise.resolve(null);
    _lib.page = page;
    return loadLibrary('page');
  }

  // ---- 4.11 事件 --------------------------------------------------------

  function openPanel() {
    // 复用 chat.js 的视图分发（**不重新定义 setActivity**，那是 chat.js 的全局）
    if (typeof global.setActivity === 'function') global.setActivity('papers');
    renderPapersPanel();
  }

  function renderPapersPanel() {
    var d = dom();
    if (!d.panelBody) return;
    mountShell();
    paintLibrary();          // 内部会在"刚挂完壳"这一次带上 paintSkills()
    loadStats();
    // ⚖ 欠账盘点：后端自己缓存 300 s ⇒ 这里取一次就够
    // ⚖⚠ 代价**带口径**（2026-10-21 第十九轮实测）：冷 **6.77 s** / 热 **2.64 s**
    //   （副本 4.96 GB · 1,091,555 块）⇒ 用户第一次等的是**冷**那一趟。
    loadDebts();
    loadLibrary('mount');
    // 注册表还没拿到时（首帧）就把技能面板画成加载态，避免留白
    loadSkills(false);
  }

  /** 点技能卡 → 把 `/name ` 填进输入框并聚焦（并把视图切回聊天，否则填了看不见） */
  function usePaperSkill(name) {
    var d = dom();
    var n = String(name == null ? '' : name).trim();
    // ⚠ 这里**故意不在前端清单里查这个名字**（旧实现是查 PAPER_SKILLS）：
    //   卡片只可能来自 /api/skills/list，函数里再抄一份就是第二处会过期的数据源。
    //   输入框本来就接受任意 `/名字`（斜杠命令面板也不校验注册表），
    //   所以这里只做"把命令填进去"这一件事，不假装校验。
    if (!n) return false;
    if (global.Chat && global.Chat.currentView && global.Chat.currentView !== 'chat'
        && typeof global.setActivity === 'function') {
      global.setActivity('chat');
    }
    if (!d.input) return false;
    d.input.value = '/' + n + ' ';
    d.input.dispatchEvent(new Event('input', { bubbles: true }));
    d.input.focus();
    closePalette();
    return true;
  }

  /**
   * 面板上的**唯一** click 监听（事件委托）。
   * 为什么不用 inline onclick：本项目栽过「裸函数名被 chat.js 的 window.X = X
   * 覆盖」的跟头，而论文 id 里带引号的极端情况还会变成 HTML 注入面。
   * 全部走委托 + data-act，函数名一律不进 HTML。
   */
  function onPanelClick(e) {
    var t = e && e.target;
    if (!t || !t.closest) return;

    // 顺序要紧：skill 卡片是上一轮的老行为，排在最前面保证不被新分支抢走
    var card = t.closest('.papers-card');
    if (card) { usePaperSkill(card.getAttribute('data-skill')); return; }

    // 重复组里的论文：只带下标（id 不进 HTML），点开走正常详情。
    var dupe = t.closest('[data-dupe-open]');
    if (dupe && _lib.dupesData) {
      var gi = Number(dupe.getAttribute('data-dupe-open'));
      var pi = Number(dupe.getAttribute('data-dupe-paper'));
      var group = (_lib.dupesData.groups || [])[gi];
      var paper = group && (group.papers || [])[pi];
      if (paper && paper.paper_id) { openPaper(paper.paper_id); }
      return;
    }

    var act = t.closest('[data-act]');
    if (act) {
      var a = act.getAttribute('data-act');
      var dim = act.getAttribute('data-dim');
      var val = act.getAttribute('data-value');
      var sec = Number(act.getAttribute('data-sec'));
      // ---- 技能面板（分类切换 / 清空 / 重试 / 再显示一批） ----
      if (a === 'skills-cat') { setSkillCategory(val); return; }
      if (a === 'skills-clear') { clearSkills(); return; }
      if (a === 'skills-retry') { loadSkills(true); return; }
      // 全文内查找：↑ / ↓ 在命中之间跳
      if (a === 'ft-find-next') { ftFindStep(1); return; }
      if (a === 'ft-find-prev') { ftFindStep(-1); return; }
      if (a === 'skills-more') { showMoreSkills(); return; }
      // 「我的摘录」视图切换（2026-10-04）
      if (a === 'notes-view') { toggleNotesView(); return; }
      // 从摘录跳回原文那一篇那一节。
      // ⚠ 只给 `paper_exists === true` 的条目渲染成链接（见 allNotesHtml），
      //   不在库里 / 查不到的那些是**死链**——点了只会让用户以为自己记错了。
      if (a === 'note-open') {
        var npid = String(act.getAttribute('data-pid') || '');
        var nsec = String(act.getAttribute('data-section') || '');
        if (!npid) return;
        _lib.notesView = false;
        return openPaper(npid, nsec);
      }
      if (a === 'skill') { usePaperSkill(act.getAttribute('data-skill')); return; }
      if (a === 'facet') { applyFilters(toggleFacet(_lib, dim, val)); return; }
      // 点引用出处 → 在论文面板里打开该篇（renderSources 那边也走同一个 openCite）
      if (a === 'cite') { openCite(act); return; }
      if (a === 'facet-clear') { applyFilters(toggleFacet(_lib, dim, '')); return; }
      if (a === 'facets-more' || a === 'facets-less') {
        // ⚠️ 原来这里写的是 `btn.getAttribute('data-dim')`，而 papers.js 的 IIFE 里
        //    **从来没有声明过 btn**（全文其余 18 处 btn 都只是 HTML 里的
        //    `<button class="papers-btn">` 字符串或 CSS 类名）。
        //    ⇒ 点「全部 N 个 ▾」必然抛 ReferenceError，按钮点了没反应。
        //    act 才是被点的那个元素：renderFacets 渲染时给它带了
        //    data-act="facets-more|facets-less" 和 data-dim="<维度>"（:1592-1598），
        //    它就是 t.closest('[data-act]')（:2502）。
        var fdim = act.getAttribute('data-dim') || 'category';
        if (!_lib.showAllCategories || typeof _lib.showAllCategories !== 'object') {
          _lib.showAllCategories = { category: false, task: false, method: false,
                                    ptype: false, venue: false };
        }
        _lib.showAllCategories[fdim] = (a === 'facets-more');
        paintLibrary();
        return;
      }
      if (a === 'search') { flushSearch(); return; }
      if (a === 'import-toggle') { toggleImportPanel(); return; }
      if (a === 'paper-add') { if (window.PaperAdd) window.PaperAdd.open(); return; }
      // 拉 arXiv 新论文（2026-10-06）。与 import-* 一一对应。
      if (a === 'pull-toggle') { togglePullPanel(); return; }
      if (a === 'pull-start') { startPull(); return; }
      if (a === 'pull-cancel') { cancelPull(); return; }
      if (a === 'bib-export') { exportBibtex(); return; }
      if (a === 'import-start') { startImport(); return; }
      if (a === 'upload-start') { startUpload(); return; }
      if (a === 'dupes') {
        _lib.dupesOpen = !_lib.dupesOpen;
        paintDupes();
        if (_lib.dupesOpen && !_lib.dupesData && !_lib.dupesLoading) loadDuplicates();
        return;
      }
      if (a === 'dupe-refresh') { loadDuplicates(); return; }
      if (a === 'import-cancel') { cancelImport(); return; }
      if (a === 'refresh') { loadStats(); loadLibrary('refresh'); return; }
      if (a === 'retry') { loadLibrary('retry'); return; }
      if (a === 'reset') {
        _lib.showAllCategories = { category: false, task: false, method: false,
                                   ptype: false, venue: false };
        applyFilters(clearFilters(_lib));
        return;
      }
      if (a === 'page-first') { goPage(0); return; }
      if (a === 'page-prev') { goPage((Number(_lib.page) || 0) - 1); return; }
      if (a === 'page-next') { goPage((Number(_lib.page) || 0) + 1); return; }
      if (a === 'page-last') { goPage(1e9); return; }
      if (a === 'fulltext') { loadFulltext(); return; }
      // 🧠 论文解读：没有已保存解读时=生成；有=读取（顺带刷新 stale）。
      if (a === 'digest') { loadDigest(!_lib.digest); return; }
      if (a === 'digest-refresh') { loadDigest(true); return; }
      // 🧠 论文整合：列表多选 → 生成；清空选择/结果。
      if (a === 'select-paper') {
        var pickIdx = Number(act.getAttribute('data-i'));
        var pickPaper = isFinite(pickIdx) ? _lib.papers[pickIdx] : null;
        toggleSelect(String((pickPaper && pickPaper.id) || ''), !!act.checked);
        return;
      }
      if (a === 'synth-run') { runSynthesis(); return; }
      if (a === 'synth-clear') { clearSynthesis(); return; }
      if (a === 'ft-all') { loadFulltext(); return; }
      // ★ 插图展开/收起（2026-10-03）。第一次点才去拉 —— 详情页不该
      //   打开就带 106 张图的请求。
      if (a === 'figures-toggle') {
        if (_lib.figs) { _lib.figsOpen = !_lib.figsOpen; paintLibrary(); }
        else { _lib.figsOpen = true; loadFigures(); }
        return;
      }
      // ★「问这一篇」（2026-10-03）：把当前论文设成聊天的检索作用域。
      //   没有它，"读一篇论文然后问它"这条回路在产品里根本不存在 ——
      //   实测那四个最自然的提问全库 0 条，带英文词时还会答成别的论文。
      if (a === 'ask-this') { askThisPaper(); return; }
      if (a === 'excerpt') { focusExcerptInput(); return; }
      if (a === 'excerpt-save') {
        // 输入框的内容不会自动进状态：先从 DOM 取回来再存，
        // 否则用户明明打了字、点保存却存了个空串。
        var box = t.closest('[data-excerpt-panel]')
          ? document.querySelector('[data-excerpt-input]') : null;
        if (box) _lib.excerptDraft = box.value || '';
        saveExcerpt();
        return;
      }
      // 小节导航的「全部 N 个 ▾ / 收起 ▴」。
      // ⚠ 只改 _lib.ftNavAll 再重画，**绝不调 loadFulltext**：
      //   展开只是让那排按钮多渲染一些，正文一模一样，重发 `?section=`
      //   就是白等一次本地往返（而且 813 个小节时用户会连点很多次）。
      if (a === 'ft-nav-more' || a === 'ft-nav-less') {
        _lib.ftNavAll = (a === 'ft-nav-more');
        paintLibrary();
        return;
      }
      if (a === 'ft-sec') {
        // 两种小节按钮：
        //   data-sec-name 有值 → 服务端小节（PDF 路径），要**重新请求**
        //   只有 data-sec     → 前端 markdown 切分出来的下标，本地切即可
        var nm = act.getAttribute('data-sec-name');
        if (nm) { loadFulltext(nm); return; }
        _lib.ftSection = isFinite(sec) ? sec : 0;
        _lib.ftChunk = FT_CHUNK_CHARS;
        paintLibrary();
        return;
      }
      if (a === 'ft-more') {
        _lib.ftSection = isFinite(sec) ? sec : _lib.ftSection;
        _lib.ftChunk = (Number(_lib.ftChunk) || FT_CHUNK_CHARS) * 2;
        paintLibrary();
        return;
      }
      if (a === 'detail-back') { closeDetail(); return; }
      if (a === 'detail-retry') { openPaper(_lib.detailId); return; }
      return;
    }

    var item = t.closest('.papers-item');
    if (item) {
      var idx = Number(item.getAttribute('data-i'));
      var p = _lib.papers[idx];
      if (p && p.id) openPaper(p.id);
      return;
    }
  }

  /**
   * 面板上的 input 委托：两个搜索框各走各的。
   *   #papers-search → 防抖 300ms 后打后端（BM25 查询不便宜）
   *   #skills-search → **立即**过滤（纯本地，过滤 115 个是微秒级；
   *                     这里套防抖只会白给用户 300ms 延迟）
   */
  function onPanelInput(e) {
    var t = e && e.target;
    if (!t) return;
    if (t.id === 'papers-search') { onSearchInput(t.value); return; }
    if (t.id === 'skills-search') { onSkillsInput(t.value); return; }
    // 全文内查找框：边打边报命中数。
    // ⚠ 中文输入法 **composition 期间也会发 input**，此时 `t.value` 还是
    //   没上屏的拼音，拿它去数命中会报出一个错的数。所以 composition
    //   期间直接跳过 —— 提交之后浏览器还会再发一次 input，那次照常处理。
    if (e && e.isComposing) return;
    if (t.closest && t.closest('[data-ftfind]')) { ftFindRender(t.value); return; }
    // ⚠ 2026-10-03 补：摘录输入框原来**没有**这条 —— `excerptDraft`
    //   这个状态字段从头到尾没人往里写（只被 saveExcerpt 读、被成功分支清空），
    //   是个死字段。而 `renderExcerptPanel` 回显 textarea 用的正是
    //   `esc(String(o.excerptDraft || ''))` ⇒ 面板每次重画都把用户
    //   **正在打的字清空**。
    //   最容易踩到的场景不是「打字时」而是「保存失败时」：
    //   点保存 → 网络失败 → catch → paintLibrary() 重画 →
    //   刚打的那段话凭空消失，用户得从头再打一遍。
    //   （保存**成功**时清空是对的，那是提交完成。）
    if (t.closest && t.closest('[data-excerpt-input]')) {
      _lib.excerptDraft = t.value || '';
      return;
    }
  }

  /** 面板上的 change 委托：排序 / 每页条数。 */
  function onPanelChange(e) {
    var t = e && e.target;
    if (!t) return;
    if (t.id === 'papers-sort') {
      _lib.sort = String(t.value || 'date');
      // ★ 记下用户**主动**选过。此后 effectiveSort 一律尊重它 ——
      //   哪怕他选回「时间」，而此时有查询，那也是他要的顺序。
      _lib.sortTouched = true;
      _lib.page = 0;
      loadLibrary('sort');
      return;
    }
    if (t.id === 'papers-limit') {
      var n = Number(t.value);
      _lib.limit = PAGE_SIZES.indexOf(n) >= 0 ? n : 20;
      _lib.page = 0;
      loadLibrary('limit');
      return;
    }
    if (t.id === 'papers-search' && (e.key === 'Enter' || e.type === 'search')) flushSearch();
  }

  /** 搜索框回车立即搜（防抖只挡打字，不挡"我要搜这个"）。 */
  function onPanelKeydown(e) {
    if (!e || !e.key) return;
    var t = e.target;
    if (e.key === 'Enter' && t && t.id === 'papers-search') {
      if (typeof e.preventDefault === 'function') e.preventDefault();
      flushSearch();
      return;
    }
    // 技能搜索框：过滤本来就是即时的，回车不需要额外动作，
    // 但**不能让它冒泡去触发"发送消息"** —— 这个框不是聊天输入框。
    if (t && t.id === 'skills-search') {
      if (e.key === 'Enter' && typeof e.preventDefault === 'function') e.preventDefault();
      return;
    }
    // 列表项是 tabindex=0 的 role="button"，回车/空格必须真的有反应 ——
    // 给一个聚焦了却按不动的元素，比不给 tabindex 更糟。
    if ((e.key === 'Enter' || e.key === ' ') && t && t.classList
        && t.classList.contains('papers-item')) {
      if (typeof e.preventDefault === 'function') e.preventDefault();
      var i = Number(t.getAttribute('data-i'));
      var p = _lib.papers[i];
      if (p && p.id) openPaper(p.id);
    }
  }

  // ==================================================================
  // 5. SSE：skill_invoked / skill_result
  // ==================================================================

  /**
   * 解析 Markdown。
   *
   * ⚠⚠ **2026-10-06 更正**：这段注释原来写着「chat.js 当前没有导出 md()
   *    （return 对象里没有 md，window.md 也不存在）」—— **那是错的**，
   *    实测 `chat.js:4227` 的返回对象里有 `md,`，`:4240` 有
   *    `window.md = Chat.md;`。按原注释行事的人会去 papers.js 里
   *    **自己抄一个渲染器**，那正是这层间接要避免的事。
   *    错因：当时只用 grep 查了 `window.md`，没查到就下了结论 ——
   *    **「grep 没找到」是声称，「node 里 import 一下看看」才是判据**。
   *
   * 保持「有就用、没有就退化成转义纯文本」而不是自己写渲染器。
   * 三段查找里第一段 `PAPERS_MD` 是**测试钩子**，生产环境恒为 undefined；
   * 真的接缝是后两段（`Chat.md` / `window.md`）。
   * 测试钩子：window.PAPERS_MD。
   *
   * 投递面由 `fulltext_math_delivery.test.mjs` 守（真 openPaper + 真 md() +
   * KaTeX 桩 + 负控 + 变异 5/5）—— 只测 `md()` 本身的话，
   * 接缝断了照样全绿。
   */
  function resolveMd() {
    if (typeof global.PAPERS_MD === 'function') return global.PAPERS_MD;
    if (global.Chat && typeof global.Chat.md === 'function') return global.Chat.md;
    if (typeof global.md === 'function') return global.md;
    return null;
  }

  function currentBubble() {
    if (typeof document === 'undefined') return null;
    var list = document.querySelectorAll('#messages .message-container.assistant');
    if (!list || !list.length) return null;
    var host = list[list.length - 1];
    return host && host.querySelector('.message-content') ? host : null;
  }

  // ── 外部链接：桌面端交给系统浏览器 ──────────────────────────────
  //
  // pywebview 6.2.1 没有任何外链 API（实测 `dir(webview)` 无
  // `open_in_browser`，`webview.util` 也没有，Window 只有 `load_url`
  // ——那会把当前窗口换成那个网页，等于把应用变成浏览器）。
  // 而 WKWebView 里 `<a target="_blank">` 默认不新建窗口也不导航
  // ⇒ 「打开原文 ↗」点了没反应。
  //
  // 桌面端桥接见 app/app.py 的 js_api= 与 app/desktop_bridge.py。
  // **没有这个 API 时原样放行** —— 用普通浏览器打开后端（开发模式）
  // 的行为与加它之前逐字节相同。
  function mountExternalLinkBridge() {
    if (typeof document === 'undefined') return;
    document.addEventListener('click', function (ev) {
      var a = ev.target && ev.target.closest ? ev.target.closest('a[data-ext]') : null;
      if (!a) return;
      var api = (typeof window !== 'undefined' && window.pywebview &&
        window.pywebview.api) ? window.pywebview.api : null;
      if (!api || typeof api.open_external !== 'function') return;   // 浏览器：放行
      var url = a.getAttribute('href') || '';
      if (!url) return;
      ev.preventDefault();
      var done = function (r) {
        // 说不出原因时也要说出来 —— 不能「点了没反应」也不解释
        if (r && r.ok) return;
        var why = (r && r.reason) || '系统浏览器没打开';
        toast('打不开原文链接：' + why, 'error');
      };
      try {
        var p = api.open_external(url);
        // pywebview 的 JS API 返回 Promise；老版本可能直接给值
        if (p && typeof p.then === 'function') p.then(done, function (e) {
          done({ ok: false, reason: String(e) });
        });
        else done(p);
      } catch (e) {
        done({ ok: false, reason: (e && e.message) || String(e) });
      }
    }, true);
  }

  const toast = (msg, kind) => notifyToast(msg, { type: kind || 'info', prefer: 'chat', logPrefix: '[Papers]' });

  /**
   * 处理一个 skill_* SSE 事件（**公开 API**，可直接被别的模块调用）。
   * skill_invoked → 建一个"执行中"的块；skill_result → 就地把它填上。
   * 两步走而不是等结果再建块：skill 常常要跑几秒，用户能先看到"在跑什么"。
   */
  function handleSkillEvent(msg) {
    if (!msg || !msg.type) return null;
    if (msg.type !== 'skill_invoked' && msg.type !== 'skill_result') return null;

    var host = currentBubble();
    if (!host) {
      // 块必须在助手气泡里（要能跟着消息滚动、随历史回看）。没有气泡就不外挂，
      // 也不静默吞掉 —— 至少留一条可见痕迹。
      console.warn('[Papers] 收到 ' + msg.type + ' 但当前没有助手气泡，事件未渲染:', msg);
      return null;
    }

    var name = String(msg.name || '');
    var anchor = host.querySelector('.message-content');
    var block = null;
    var i, nodes = host.querySelectorAll('.papers-skill-block');
    for (i = 0; i < nodes.length; i++) {
      if (nodes[i].getAttribute('data-skill') === name) { block = nodes[i]; break; }
    }

    var payload = {
      name: name,
      args: msg.args || '',
      ms: msg.ms,
      // ⚠ 2026-10-01 修：`msg.status || 'ok'` 会把「后端压根没发 status」
      // 渲染成徽章「完成」。实测两种情况在界面上完全同形，
      // 而纯函数 renderSkillBlockHtml({status: undefined}) 给的是「执行中」——
      // 假绿只来自这个调用点的默认值。
      // 缺 status 时保留 undefined：渲染层已经有「执行中」这个诚实档位，
      // 用它比编一个「完成」强。
      status: msg.type === 'skill_invoked' ? (msg.status || 'running') : msg.status,
      summary: msg.summary || '',
      markdown: msg.type === 'skill_result' ? (msg.markdown || '') : '',
      // ⚠ 失败原因：没有它，失败块在界面上就只剩一个「失败」徽章。
      //   后端四条失败分支都只往这个字段填原因（见 renderSkillBlockHtml 的注释）。
      //   只在 skill_result 上取：skill_invoked 时**还没有**结论，
      //   取到一个空串就够了，不必让「执行中」阶段凭空长出原因行。
      error: msg.type === 'skill_result' ? (msg.error || '') : '',
      md: resolveMd()
    };

    var holder = document.createElement('div');
    holder.innerHTML = renderSkillBlockHtml(payload, payload.md);
    var fresh = holder.firstElementChild;
    if (!fresh) return null;

    if (block) {
      block.parentNode.replaceChild(fresh, block);   // 就地更新，不新增块
    } else if (anchor) {
      // 插在 .message-content 之前：与 web-search-block 同款位置，
      // 且多次调用时顺序不会像 insertBefore(firstChild) 那样倒过来
      host.insertBefore(fresh, anchor);
    } else {
      host.appendChild(fresh);
    }
    return fresh;
  }

  // ---- fetch 观察器：把 chat.js 读不到的 SSE 帧接过来 ----
  //
  // 为什么需要它：chat.js 的 SSE 循环是 `if (type==='web_search') … else if
  // (type==='delta') … else if (type==='done')`，**未知类型直接落空**，
  // 而我又不能改 chat.js（文件被别的 worker 独占）。所以在 fetch 外面包一层，
  // 对 /api/chat/stream 的响应 clone 一份自己读，只关心 skill_* 两类事件。
  // 原响应原样返回给 chat.js —— 对它零影响。
  var FETCH_FLAG = '__papersStreamObserver';

  function parseFrames(text) {
    var out = [];
    String(text || '').split('\n\n').forEach(function (raw) {
      var frame = raw.trim();
      if (!frame) return;
      var line = frame.split('\n').map(function (l) { return l.trim(); })
        .filter(function (l) { return l.indexOf('data:') === 0; })[0];
      if (!line) return;
      var payload = line.slice(5).trim();
      if (!payload) return;
      try { out.push(JSON.parse(payload)); } catch (e) { /* 半截帧留给下一轮 */ }
    });
    return out;
  }

  function drainSkillFrames(body) {
    if (!body || !body.getReader) return Promise.resolve();
    var reader;
    try { reader = body.getReader(); } catch (e) { return Promise.resolve(); }
    var decoder = new TextDecoder('utf-8');
    var buf = '';
    function pump() {
      return reader.read().then(function (r) {
        if (r.done) {
          parseFrames(buf).forEach(handleSkillEvent);
          return;
        }
        buf += decoder.decode(r.value, { stream: true });
        var frames = buf.split('\n\n');
        buf = frames.pop() || '';
        frames.forEach(function (f) {
          parseFrames(f).forEach(function (m) {
            if (m && (m.type === 'skill_invoked' || m.type === 'skill_result')) handleSkillEvent(m);
          });
        });
        return pump();
      });
    }
    return pump().catch(function () { /* 观察器永远不能影响主链路 */ });
  }

  function teeStream(resp, attempt) {
    var n = attempt || 0;
    var clone;
    try { clone = resp.clone(); } catch (e) { clone = null; }
    if (clone && clone.body) { drainSkillFrames(clone.body); return; }
    // clone 可能与 chat.js 的 getReader() 抢锁失败 → 让一拍再试，最多 3 次
    if (n < 3) setTimeout(function () { teeStream(resp, n + 1); }, 0);
  }

  function attachStreamObserver() {
    if (typeof global.fetch !== 'function') return false;
    if (global.fetch[FETCH_FLAG]) return true;          // 已被接管，不重复包装
    var orig = global.fetch;
    var wrapped = function (input) {
      var p = orig.apply(this, arguments);              // 用 function 而非箭头：保住 this
      try {
        var url = typeof input === 'string' ? input : ((input && input.url) || '');
        if (url.indexOf('/api/chat/stream') !== -1) {
          p.then(function (resp) {
            if (resp && resp.body && typeof resp.clone === 'function') teeStream(resp, 0);
          }).catch(function () { /* 非流式响应 / 网络错误：与观察无关 */ });
        }
      } catch (e) { /* 观察器任何异常都不许影响主链路 */ }
      return p;
    };
    try { Object.defineProperty(wrapped, 'name', { value: 'fetch' }); } catch (e) { /* 可选优化 */ }
    try { wrapped[FETCH_FLAG] = true; } catch (e) { /* 冻结环境下不可写则不标记 */ }
    global.fetch = wrapped;
    return true;
  }

  // ==================================================================
  // 6. 启动
  // ==================================================================

  /**
   * 输入框上的两个监听器。
   *
   * ⚠️ **必须在这里就绑（脚本执行期），不能等到 DOMContentLoaded** ——
   *    这不是洁癖，是一个会静默失效的顺序陷阱：
   *      1) 解析到 index.html 末尾的内联 <script>（无 defer）→ 立即执行 →
   *         它注册了 DOMContentLoaded 回调，**并在那时才**给 #input 挂 Enter→sendMessage；
   *      2) 解析结束 → defer 脚本按序执行（含本文件）；
   *      3) DOMContentLoaded 触发 → 按注册顺序跑回调 → index.html 那份排在前面。
   *    也就是说：如果本文件也在 DOMContentLoaded 里绑，
   *    同节点上的两个 keydown 监听器是**index.html 的先跑**，
   *    Enter 会被 sendMessage() 先吃掉，补全永远不生效（且看不出任何报错）。
   *    defer 脚本执行时整个 DOM 已解析完毕，#input 一定存在，所以这里直接绑是安全的。
   */
  function bindComposer() {
    var d = dom();
    if (!d.input || d.input.__papersBound) return false;
    d.input.__papersBound = true;
    d.input.addEventListener('input', onInputChange);
    d.input.addEventListener('keydown', onKeydown);
    return true;
  }

  function boot() {
    // 正常路径下 bindComposer() 早在脚本执行期就绑好了；这里兜底，
    // 覆盖"本文件被挪到 head 且没有 defer"这种不合规的引用方式。
    bindComposer();
    var d = dom();
    if (d.list) {
      d.list.addEventListener('mouseover', onListMouseover);
      d.list.addEventListener('mousedown', onListMousedown);
    }
    if (d.palette) {
      // 显隐一律走行内 style（首帧显式写死 none，不依赖任何 CSS 规则）
      d.palette.style.display = 'none';
      // 点面板外面不关闭：用户还要看输入框里的参数
    }
    // 论文面板：click 委托是**第一个**挂的（旧测试按 listeners.click[0] 取），
    // 后面三个是论文库新增的（搜索防抖 / 排序下拉 / 回车立即搜）。
    if (d.panelBody) {
      d.panelBody.addEventListener('click', onPanelClick);
      d.panelBody.addEventListener('input', onPanelInput);
      d.panelBody.addEventListener('change', onPanelChange);
      d.panelBody.addEventListener('keydown', onPanelKeydown);
    }
    // 预热技能清单：5 分钟缓存，第一次敲 / 时就不用等
    loadCatalogIntoState();
    attachStreamObserver();
    if (d.panelBody) renderPapersPanel();
  }

  if (typeof document !== 'undefined' && document && document.addEventListener) {
    document.addEventListener('DOMContentLoaded', boot);
  }
  // 输入框的监听在**脚本执行期**就绑（见 bindComposer 的注释：顺序陷阱），
  // 不放进 DOMContentLoaded。
  bindComposer();

  // ==================================================================
  // 7. 导出（全部挂在 Papers 命名空间下，HTML 上只写 Papers.xxx()）
  // ==================================================================
  global.Papers = {
    // 纯函数（测试打这些）
    esc: esc,
    // ⚖⚠ 2026-10-23 把 `fmtBytes` 也挂出来：
    //   欠账面板那一行要显示「磁盘实占」⇒ 判据要能断言那个数
    //   ⇒ 而**断言里不许再抄一份格式化器**（抄一份 = 两份口径必然漂）
    //   ⇒ ⇒ 判据直接调前端自己那个函数。
    fmtBytes: fmtBytes,
    // 「我的摘录」全局视图（2026-10-04）。
    // ⚠ `allNotesHtml` 是**纯函数**（不读 `_lib`）⇒ 判据能真执行它，
    //   这与 `excerptListHtml` 抽出来的理由完全一样。
    // ⚠ 这三个都**必须**在导出面上：不在的话面板的 data-act 委托够不着，
    //   而判据也无从真执行 —— 「函数定义了但没导出」在本目录已栽过
    //   一次（`setPaperScope` 被挤出 exportFace，界面看着正常、行为是死的）。
    allNotesHtml: allNotesHtml,
    paperExistsFlag: paperExistsFlag,
    notesToggleLabel: notesToggleLabel,
    toggleNotesView: toggleNotesView,
    loadAllNotes: loadAllNotes,
    allNotesUrl: allNotesUrl,
    fuzzyScore: fuzzyScore,
    filterSkills: filterSkills,
    parseSlashCommand: parseSlashCommand,
    formatMs: formatMs,
    statusLabel: statusLabel,
    renderSkillBlockHtml: renderSkillBlockHtml,
    buildCatalog: buildCatalog,
    parseFrames: parseFrames,
    // 技能面板：纯函数（测试打这些）
    categoryLabel: categoryLabel,
    skillCategoryStats: skillCategoryStats,
    sortSkillPanel: sortSkillPanel,
    filterSkillPanel: filterSkillPanel,
    paramNames: paramNames,
    skillParams: skillParams,
    skillDescText: skillDescText,
    renderParamsHtml: renderParamsHtml,
    renderSkillCardHtml: renderSkillCardHtml,
    renderSkillCatsHtml: renderSkillCatsHtml,
    renderSkillsMetaHtml: renderSkillsMetaHtml,
    renderSkillCardsHtml: renderSkillCardsHtml,
    applyInfoToItem: applyInfoToItem,
    // 技能面板：动作（HTML 上只写 Papers.xxx()，面板内部走 data-act 委托）
    loadSkills: loadSkills,
    paintSkills: paintSkills,
    recomputeSkills: recomputeSkills,
    hydrateSkillsInfo: hydrateSkillsInfo,
    setSkillCategory: setSkillCategory,
    setSkillsQuery: setSkillsQuery,
    onSkillsInput: onSkillsInput,
    clearSkills: clearSkills,
    showMoreSkills: showMoreSkills,
    // 命令面板
    onInputChange: onInputChange,
    onKeydown: onKeydown,
    openPalette: openPalette,
    closePalette: closePalette,
    applySelection: applySelection,
    moveSelection: moveSelection,
    // 论文库面板
    openPanel: openPanel,
    renderPapersPanel: renderPapersPanel,
    usePaperSkill: usePaperSkill,
    // 论文库：纯函数（测试打这些）
    listQuery: listQuery,
    // bibQuery 也要导出：它和 listQuery **必须**共用同一份筛选维度清单
    // （见函数里的理由），而「有没有共用」只有两条串能比出来。
    bibQuery: bibQuery,
    listUrl: listUrl,
    paperUrl: paperUrl,
    fulltextUrl: fulltextUrl,
    // 「索引结束怎么跟用户说」也是纯函数 —— 判据直接喂三种输入看真实输出，
    // 而不是对内联在 watchImport 里的那几行做正则匹配（改坏了一行也没人知道）
    // 「这篇能不能读」也是纯函数 —— 徽章与「看全文」按钮**必须同源**，
    // 同屏两个元素说两套话（2026-10-03 实测真库有 4 篇触发）就是这个漏洞。
    fulltextBadge: fulltextBadge,
    importDoneText: importDoneText,
    // 添加论文对话框复用现有原始字节上传（不重复实现上传协议）。
    uploadOne: uploadOne,
    // ⚠ 必须导出：它是唯一处理「入库 N 篇 ≠ N 篇有全文」的地方，
    //   而这个差异在界面上有两种**不同**的说法（分别报 vs 后端没给时
    //   不编数字）。内联在轮询里就没法直接喂输入、看真实输出。
    pullDoneText: pullDoneText,
    pullSummaryText: pullSummaryText,
    pullWhenText: pullWhenText,
    // ⚠ 必须导出：`score` 在库里是**两套分制**（0-1 与 1-10），
    //   而「判不出量纲时加个分母」是在编一个量纲。判据要能直接喂
    //   (score, scale) 看真实输出，而不是对两处渲染做正则匹配。
    scoreLabel: scoreLabel,
    renderScoreInfoHtml: renderScoreInfoHtml,
    // ⚠ 必须导出：「研究相关名次」的四个纯函数 + 总览行。
    //   ⚖ 卡片上「名次来源」是**义务最重**的一段（用户要的就是它），
    //   ⚖ 不导出就没法直接喂输入看真实输出，判据只能去正则匹配模板。
    researchVenueLabel: researchVenueLabel,
    researchBasisLabel: researchBasisLabel,
    researchNum: researchNum,
    researchRankBadgeText: researchRankBadgeText,
    researchRankSourceText: researchRankSourceText,
    renderResearchInfoHtml: renderResearchInfoHtml,
    // ⚠ 必须导出：命中块的六个纯函数 + 整块渲染 + 总览行。
    //   ⚖ 「搜到了什么」是面板四件事里最弱的一环（原来只给篇级命中），
    //   ⚖ 而它必须能被直接喂输入、看真实输出 —— 判据不该去正则匹配模板。
    hitKindLabel: hitKindLabel,
    hitKindReadable: hitKindReadable,
    // ⚠⚠ 第十九轮复原：`hitQuotable` / `hitQuotableNote` 曾被第十五轮覆盖掉
    //   ⇒ 判据 `papers_hit_quotable.test.mjs` 盯的就是这两个导出。
    hitQuotable: hitQuotable,
    hitQuotableNote: hitQuotableNote,
    // ⚖ 2026-10-22：欠账面板「向量缺口」那行的文案（**纯函数** ⇒ 判据能真执行）
    vectorGapText: vectorGapText,
    hitModeLabel: hitModeLabel,
    hitWhereText: hitWhereText,
    hitScoreText: hitScoreText,
    hitWhyText: hitWhyText,
    hitHighlightHtml: hitHighlightHtml,
    hitExcerpt: hitExcerpt,
    renderHitHtml: renderHitHtml,
    renderHitInfoHtml: renderHitInfoHtml,
    renderDebtsHtml: renderDebtsHtml,
    // ⚠ 必须导出：卡片上「还缺向量」那一档的**状态与措辞**。
    //   ⚖ 判据要能直接喂五种状态看真实输出，而不是去正则匹配模板 ——
    //   ⚖ 而「量不到」与「字段缺失」两种情况的**区别**（一个要显示、一个不显示）
    //   恰恰是正则看不出来的。
    vectorBadgeText: vectorBadgeText,
    vectorBadgeHtml: vectorBadgeHtml,
    // ⚠ 必须导出：欠账区**挂在面板的哪个位置**是界面四件事里的一环
    //   （工具条下、列表上 ⇒ 一眼可见又不挤筛选区）。
    //   不导出的话，判据只能去正则匹配源码 —— 而「挂载点在不在 / 位置对不对」
    //   恰恰是**接线**问题，正则看不出接线。
    shellHtml: shellHtml,
    // 摘录列表的渲染。**必须导出**：它是唯一处理
    // `paper_exists` 三态的地方，而三态在界面上有三种**不同**的说法
    // （在 / 已不在库里 / 暂时查不到）—— 内联在详情模板里就没法
    // 单独喂输入看真实输出，判据只能去正则匹配源码。
    excerptListHtml: excerptListHtml,
    excerptCountText: excerptCountText,
    // 2026-10-03：截断判定抽成纯函数并导出 —— 判据要能**真执行**它
    excerptSavedText: excerptSavedText,
    // 摘录面板的**整块**渲染：判「读失败时会不会顺带渲染「你一条都没有」」
    // 必须落在整块上 —— excerptListHtml 自己无从知道外层读没读成功。
    renderExcerptPanel: renderExcerptPanel,
    // 全文面板的头部标题与截断提示：**纯函数**。判据要能直接喂
    // 「点了一个小节」的载荷，看它说的是「全文」还是「本节」——
    // 这段以前内联在 renderFulltextHtml 里，只能靠正则匹配源码。
    fulltextHeadLabel: fulltextHeadLabel,
    truncNote: truncNote,
    toggleFacet: toggleFacet,
    clearFilters: clearFilters,
    hasFilters: hasFilters,
    clampText: clampText,
    formatAuthors: formatAuthors,
    paperTldr: paperTldr,
    sourceLabel: sourceLabel,
    emptyStateKind: emptyStateKind,
    emptyStateCopy: emptyStateCopy,
    filterBits: filterBits,
    renderEmptyStateHtml: renderEmptyStateHtml,
    renderFacetsHtml: renderFacetsHtml,
    renderSourcesHtml: renderSourcesHtml,
    renderSources: renderSources,
    renderPaperItemHtml: renderPaperItemHtml,
    renderPagerHtml: renderPagerHtml,
    renderDetailHtml: renderDetailHtml,
    mountExternalLinkBridge: mountExternalLinkBridge,
    renderFulltextHtml: renderFulltextHtml,
    renderResultsHtml: renderResultsHtml,
    renderStatsLineHtml: renderStatsLineHtml,
    renderCountHtml: renderCountHtml,
    exportHeadText: exportHeadText,
    splitFulltextSections: splitFulltextSections,
    // ⚠ 2026-10-07 补导出。理由与本表上方那条注释同源：
    //   「函数定义了但没导出」在本目录栽过一次（`setPaperScope`）。
    //   这三个决定了「用户看到的是不是一句实话」，
    //   判据拿不到它们就只能对着源码做正则匹配 —— 那种判据验不了行为。
    currentSectionLabel: currentSectionLabel,
    isSectionView: isSectionView,
    renderFulltextHtml: renderFulltextHtml,
    chunksRebuildNote: chunksRebuildNote,
    createGate: createGate,
    fetchJson: fetchJson,
    // 论文库：动作（HTML 上只写 Papers.xxx()，面板内部走 data-act 委托）
    loadLibrary: loadLibrary,
    loadStats: loadStats,
    setQuery: setQuery,
    onSearchInput: onSearchInput,
    flushSearch: flushSearch,
    cancelSearch: cancelSearch,
    applyFilters: applyFilters,
    openPaper: openPaper,
    closeDetail: closeDetail,
    loadFulltext: loadFulltext,
    goPage: goPage,
    onPanelClick: onPanelClick,
    onPanelInput: onPanelInput,
    onPanelChange: onPanelChange,
    onPanelKeydown: onPanelKeydown,
    // SSE
    handleSkillEvent: handleSkillEvent,
    resolveMd: resolveMd,
    attachStreamObserver: attachStreamObserver,
    // 数据
    fetchSkills: fetchSkills,
    fetchSkillInfo: fetchSkillInfo,
    // 调试口子：看一眼当前状态
    get state() { return _state; },
    get lib() { return _lib; },
    get skills() { return _skills; },
    reset: function () {
      _readingHost = null;
      _listCache = null; _listInflight = null; _infoCache = {}; _infoInflight = {};
      _state.catalog = null; _state.ready = false; _state.items = []; _state.index = 0;
      _state.error = '';
      _skills.ready = false; _skills.error = ''; _skills.q = ''; _skills.category = '';
      _skills.shown = SKILL_CHUNK; _skills.total = 0; _skills.visible = []; _skills.stats = [];
      if (_skillsPaintTimer) { clearTimeout(_skillsPaintTimer); _skillsPaintTimer = null; }
      cancelSearch();
      _listGate.invalidate(); _detailGate.invalidate(); _ftGate.invalidate(); _statsGate.invalidate();
      var fresh = {
        q: '', year: '', category: '', source: '', sort: 'date', limit: 20, page: 0,
        // ⚠ 重置必须一起清 sortTouched。否则"清空筛选"之后，
        //   用户上次手动选过的排序还生效着 —— 而界面上看不出是残留的。
        sortTouched: false,
        listData: null, papers: [], count: 0, total: 0, facets: null, match: null,
        // ⚠ `degradedRemedy` 必须与 `degradedReason` 一起投递。
    //   2026-10-03 加的补救字段，若只渲染不投递 =「字段写好了没人消费」，
    //   而症状是「界面没给出任何指示」，与「压根没这个字段」完全同形。
    degraded: false, degradedReason: '', degradedRemedy: '', loading: false, error: '',
        showAllCategories: { category: false, task: false, method: false,
                             ptype: false, venue: false },
        stats: null, statsError: '',
        detailId: '', detail: null, detailLoading: false, detailError: '',
        fulltext: null, fulltextLoading: false, fulltextError: '',
        ftSection: 0, ftChunk: FT_CHUNK_CHARS
      };
      for (var k in fresh) if (Object.prototype.hasOwnProperty.call(fresh, k)) _lib[k] = fresh[k];
    }
  };
})(typeof window !== 'undefined' ? window : globalThis);
