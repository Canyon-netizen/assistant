# AGENTS.md — 本文件由 `CLAUDE.md` 常驻区生成

> ⚠ **`CLAUDE.md` 是唯一权威源。** 本文件只镜像它的「常驻区」（到 🚧 分界为止），
> ⛔ 不要在本文件里直接编辑 —— 下次生成会被覆盖。
> 📚 🚧 分界以下的内容见 `docs/knowledge/INDEX.md`。
> ⚗ 重新生成：`.venv/bin/python scripts/release/gen_agents_mirror.py`（`--check` 只校验不写）

# CLAUDE.md

> 本文件为 AI 会话提供项目上下文。新会话先读这里，再读 `plans/README.md`。

## 项目是什么

**科研人的本地第二大脑**——基于小模型 + 框架的跨学科科研助手桌面应用。

- **定位**：本地优先（隐私/零边际成本）+ 科研纵深（引用核查/复现/实验对比）
- **技术栈**：Python + PyWebView + FastAPI + ollama(Qwen3 系列) + SQLite
- **目标机器**：M4 Pro 48GB Mac（本地跑 Qwen3.6-27B Q4_K_M 级别模型）
- **竞品对照**：WorkBuddy（腾讯，云）、Elicit/SciSpace（云科研）、Cherry Studio（本地通用）——详见 `plans/03-调研分析/22-competitive-analysis.md`

## 仓库结构

⚗ **目录树本身 `ls` 就能得到，不在这里重复** —— 省下的常驻预算留给硬约束与索引。
⚖ 下面只保留 **`ls` 给不出来的注释**（数量、不一致、陷阱）：

| 路径 | 注释 |
|---|---|
| `app/` | 桌面应用（PyWebView + FastAPI + HTML 前端）。`app.py` 是入口（**单实例锁 + watchdog**）；`backend/server.py` 有 **86 个路由**（/chat /settings /setup/* /memory /monitor /onboarding 等）；`frontend/` 是单文件 `index.html` + `theme.css` + splash/welcome；`installer/` 是 ollama / modelscope 安装引导 |
| `core/` | 框架层（AppContext 组装点 + 接口契约 + Config）★ **先读 `core/app.py`** |
| `prompts/` | Prompt 注册表（YAML + 版本 + 快照测试） |
| `workflows/` `sandbox/` | 工作流引擎 + 进程级沙箱 |
| `skills/` | **17 个领域 skill + 4 个路由子模块**。领域：arxiv_search / pdf_parser / python_sandbox / latex_compile / arxiv_daily / citation_network / code_reproduce / github_search / report_generator / bibtex_manager / experiment_\* / benchmark_runner / hf_dataset_loader / paper_review / semantic_scholar / citation_check / hf_hub_search / paper_summarizer；路由（C4）：semantic / executor / c4_phase（C-033~C-040 共 8 模块） |
| `memory/` | 三层记忆（short_term / mid_term / long_term）+ conflict / decay / index / monitor / profile / storage 增强层 |
| `agents/` | Orchestrator(MVP) + Designer Agent + 完整子包。顶层 gate / fact_checker / orchestrator；**C3** 事实核查 **7** 模块 · **C2** 高级模式 **10** · **C5** 设计反馈 **10** 子模块 · **C8** 主动能力 **10** · **C9** 协作 **10** · **C10** 高级智能 **10**；`bridge/` 是 **C6** 桥接 **10** 模块 + 凭证系统（DPR / Feishu / Slack / Discord / Telegram / MultiBridgeHub / RateLimiter / WebhookReceiver / PlatformCredentials / OAuthFlow / CredentialStore / SignatureVerifier）。⚠ **具体模块名以 `ls agents/` 为准** —— 枚举清单会过期，数量与分代不会 |
| `benchmarks/` | 评测金字塔 L0-L5 协议 + harness（**50 题基线**）。⚠ L0-L5 **只存在于文档层，代码里无显式分层**，且仓库里有**三套互不相容的定义**（README/ROADMAP 的能力金字塔 · plans 的 D1-D6 编号 · `harness/monthly_l5.py` 的「L5=月度复盘」）；另有 5 个模块（cross_domain / cross_repo / context_long / complex_decision / swe_bench_adapter，共 **940 行**）**全是 mock 且零生产调用方** —— 详见 `docs/experiments/llm-exp-method.md` 6.1 |
| `db/` `indexer/` | 论文库 schema + 索引管线 + 混合检索 |
| `telemetry/` `training/` | 遥测（**默认关**）+ 反馈训练池 |
| `scripts/` | 开发辅助（commit spec 生成器 + 端口转发） |
| `plans/` | 全部规划文档（入口 `plans/README.md`）：01-战略路线 / 02-项目管理 / 03-调研分析 / 04-Phase规划 / 05-Commit规格 / `commits/`（**670+ 个** commit 规格，A-F 六阶段 + G 基础补强） |
| `memory_store/` | 运行时数据（记忆 / 会话） |
| `models/` | 模型选型文档 |

## 怎么跑

```bash
# 后端（开发模式，端口 7860）
python3 -m app.backend.server

# 桌面应用（需 pywebview[qt]）
python3 -m app.app

# 测试：**按目录分进程**，一次一个
make test-all          # 按 tests/TEST_DIRS.txt 全跑（85 个条目）
make test CORE=tests/app    # 只跑改动波及的那几个

# 前端（判**退出码**，不是输出里的 # fail N）
make test-frontend
```

⚠ `pytest tests/ skills/tests/ ... ` **一把梭的数字不可信**，不要用它下结论
（原因见下面「测试必须按目录分进程跑」那节）。

### 回归目录清单是生成的，不是手写的

全仓回归对象共 **85 个条目 = 72 个目录 + 13 个文件**，清单在 `tests/TEST_DIRS.txt`，
由 `python3 -m scripts.gen_test_dirs` 生成，`--check` 只校验。

⚠ 生成器**扫全仓**（`git ls-files` + 静态 `ast` 判「有没有真判据」）——
原来只扫 `tests/` + 4 个硬编码包根 ⇒ **漏了 5 个目录 / 266 条判据**（第三十九轮实测）。
守卫 `test_regression_covers_whole_repo.py` **自己扫仓**（真跑 pytest）⇒ 两把尺子互相盯着。

**新增 / 删除测试目录（或 `tests/` 根目录下的测试文件）后必须重跑那个脚本**，
否则 `tests/repo_hygiene/test_test_dirs_are_registered.py` 当场判红。

⚠ 为什么不能再手写：**已经造成过绿灯两次** ——
2026-10-03 漏 **53 个目录** ⇒ 70 条 fixture error 一路放行；
2026-10-23 漏 `tests/` 根目录下 **13 个文件** ⇒ **约 1,326 条判据从未被执行过**。
⚖⚠ 清单、生成器、守卫**曾一致地漏了同一类东西** ⇒ 「三处都对」的假绿更难发现。
⚖ 详见账本 §4.2 与 §6.14。

### 🔴🔴 「已知红」有名有姓 —— CI 第一次能真跑（2026-10-23）

既有红是**旧账** ⇒ 有表 `tests/known_red.json`，钩子在**根** `conftest.py`：
还红着 ⇒ 记成 `xfailed`（**不挡 CI**，欠账可见）· 变绿了 ⇒ **XPASS(strict) ⇒ 判红**
（叫你删行）· **表外**的红 ⇒ 照红。
⚖ 每条带 `requires` ⇒ 前提不满足就 `skip` ⇒ 「没检查」与「检查了、没有」长得不一样。
⚠ 守卫 `tests/repo_hygiene/test_known_red_registry.py`（8 条，含 2 条**牙齿自证**）。
⚖⚠ 细节与收据见账本 §6.14（可见窗口 32,768 B，超了判红）。

### 📄 文档守卫在 `tests/repo_hygiene` —— ⚠⚠ **绿灯 ≠ 没有断链**（2026-10-15 实测）

⚠⚠⚴ **`test_md_links.py` 全绿，但它绿的意思不是「没有断链」**，
而是「**没有新的、未登记的**断链」。已知断链被显式登记在
`KNOWN_MISSING` 里（4 条），**每次跑都摆在测试文件里**：

| 登记项 | 为什么修不了 |
|---|---|
| `CONTRIBUTING.md` → `./CODE_OF_CONDUCT.md` | 行为准则从未写过 |
| `docs/api/index.md` → `./openapi.json` | OpenAPI 产物从未生成到 `docs/` 下 |
| `docs/dev/release_process.md` → `./runbooks/rollback.md` | 回滚 runbook 从未写过 |
| `skills/README.md` → `../research/skills/02-…-design.md` | 设计文档不在本仓 |

⚗ 设计意图是**「删链接 = 把没交付这件事藏起来，伪造占位文件更糟」**
⇒ 折中是登记 + 反作弊：D2 清单里已有文件必须移除、
D3 清单不许被删空、D4 每条都要写清理由。

🔴 **我踩过的坑**：`d7978d40` 的 commit message 里写了
「『2 处失效引用』不存在」，**这是错的** ——
它们存在，只是被登记了。⚠ 判据绿的**含义**必须先读清楚再引用，
否则会把「已登记的债」误报成「不存在」。

⚠⚠ **修链接与写文档是两种活**：路径写错而文件在 ⇒ 改路径；
文件从来没写过 ⇒ 要么写文档（**内容决策，未擅自代写**），
要么接受它长期挂在清单里。⚗ 别把这两种混成「修个链接」。

其余文档类守卫（同目录，`pytest tests/repo_hygiene` 一次跑全，
本轮 **218 passed**）：
`test_docs_index_links.py`（文档索引）· `test_no_raw_control_chars.py`
（⚠ **裸控制字符会让工具把文件判成二进制 ⇒ 内容搜索静默零命中**，
本轮在 `CLAUDE.md:7189` 抓到一个裸退格符，`d7978d40` 已修）·
`test_claude_md_claims_are_measurable.py`（CLAUDE.md 里的断言必须可测）·
`test_schema_drift.py` · `test_venue_status.py` · `test_no_fts_join.py`。

##### ⚠⚠ **U+FFFD（`U+FFFD` / 字节 `EF BF BD`）是另一类损坏，现有守卫管不到** —— 全仓 56 文件 / 168 处

⚠ `test_no_raw_control_chars.py` 只管**裸控制字符**，**不管 U+FFFD**。
⚠⚠ `git ls-files` 全量实测（2026-10-15）：**3,680 个跟踪文件里 56 个带 U+FFFD，
合计 168 处**，例如 `skills/web_search.py` 9 处 · `app/desktop_bridge.py` 3 ·
`db/venue_status.py` 3 · `workflows/compose.py` 3 · `tests/scripts/test_score_papers_ranking.py` 7。
⚠ 其中 **16 个在 `dist/`**（构建产物，与源文件重复计数）。

⚠⚴ **为什么它是隐形损坏**：U+FFFD 是**解码失败后的替换字符**，
⇒ **原字已经没了**，按上下文猜也未必猜得对。
⚗ 而它不改变文件大小与行数 ⇒ 编译得过、diff 看得出「改了一行」，
**测试也不会因此变红**（除非断言正好碰到那一句）。

⚠ 本会话修了 1 处：`scripts/tag_papers.py:747` 注释「旧标签永久留**在**库里」
（HEAD 里就带 3 个 U+FFFD，是上一句「清掉 db/arxiv_pull.py 那 2 个」时的**漏网**）。

✅ **2026-10-16 已加守卫** `tests/repo_hygiene/test_no_replacement_char.py`
（照 `test_md_links.py` 的 `KNOWN_MISSING` 模式，项目里本就有先例）：
**登记现存 43 个源文件 / 126 处的条数，只对新增判红**，五条判据 ——
D1 新文件带 U+FFFD · D2 **同一文件里条数变多**（登记的是条数不是「有没有」）·
D3 修好了必须移出清单 · D4 清单不许删空（≥40）· D5 每条要写清为什么。
⚠ 覆盖 `git ls-files` 的**源文件**，**排除 `dist/`**（构建产物会重新生成，
纳入只会制造「改了源忘了改产物」的噪音）。**变异 5/5**（五条判据逐条自证）。
⚠⚠ **现存那 126 处仍未修** —— 三个在同事未提交改动里（不碰），
其余每个原字都是内容决策，待拍板。

🔴🔴🔴 **守卫写完后差点把自己判红：「自指」是这类扫描型守卫的固有坑**
（`git add` 的瞬间 D1 就炸了，实测复现）：守卫文件自己要数 U+FFFD
⇒ 源码里**必然**含那个字面量 ⇒ 一旦被 `git ls-files` 扫到，
它不在 `KNOWN_FFFD` 里 ⇒ D1 判红。
⚗ 三条正解的取舍（我选了第 3 条）：
① **把自己排除** ⇒ 有覆盖盲区，守卫文件里再多的损坏也抓不到；
② **把自己登记进 `KNOWN_FFFD`** ⇒ 将来有人做「正确的事」——
   把字面量换成转义 —— 反而触发 D3「你修好了，请更新清单」，**永久误报**；
③ ✅ **用转义 `"` + `uFFFD` 写那个字面量** ⇒ 本文件含 **0 处** U+FFFD，
   不必自我登记、也没有盲区，语义逐位不变。
⚠⚠ 判别式：**扫描型守卫要问「被扫集合里有没有我自己」** ——
在 `git add` 之前它是安全的，一提交就炸 ⇒ ⛔ **提交前必须实测一次「已暂存状态」**，
⛔ 不能只在「未跟踪」状态下跑绿就当过。

⚠ **D5 一开始是唯一没被证明会红的判据**（变异台只有 M1-M4）。
⇒ 「5 条判据全绿」不等于「5 条都有牙齿」；⚗ **每条判据都要有一条对应的变异**，
漏证的那条可能只是个恒真的摆设（本例已补 M5 ⇒ 5/5）。

🔴⚠ **这次变异台自己出了事故，如实记**：
第一版 `mutate_and_check(path=CLEAN, old="# ")` 的还原分支执行了
`path.write_text(old)` ⇒ 写的是**搜索串**而不是该文件原文
⇒ **整个 `db/__init__.py` 被覆盖成 2 字节**。
✅ 用 `git checkout -- db/__init__.py` 恢复（**自检确认过它变异前是干净的**，
所以 checkout 只回滚我这一次破坏，没碰同事的改动；已复核 122 行 / import 正常）。
⚗⇒ **变异台的还原分支必须用「文件原文」且包在 `try/finally` 里** ——
断言失败、异常、超时都要还原，且收尾要再校验一次 `git status`。

### 🔴🔴 检索延迟与召回质量 ⇒ **已后置到 `docs/knowledge/retrieval.md`**

⚖ 向量腿 / FTS 腿 / `_matched_exactly` / sidecar / 短块占席位 等**全部剖面与实测**
（**3,803 行 / 218 KB**）都在那份披露参考里。

🔴⚠ **为什么它不在这里**：这一节原本从第 161 行开始，而 `CLAUDE.md` 的注入预算是
**32,768 B** ⇒ ⚠ **它跨越了可见区边界**（可读到前 375 行、读不到后 348 行）。
⚖ 跨越边界是最坏的一种：agent 拿到一幅**自信但不完整**的图，却**收不到「它不完整」的信号**。
⚗⇒ 整节后置到 `docs/knowledge/retrieval.md`，此处只留指针。

⚖ **要动检索相关的代码或指标时**，读那份文件；它含本仓全部检索层实测数字与踩过的坑。
⚖ 与本文件其余章节若有冲突，⚗ **以 `docs/knowledge/retrieval.md` 为准**。
## 核心约定

⛔ **始终在 `main` 上做，不切分支**（2026-10-23 用户定）。

1. **Commit 规格驱动开发**：所有工作按 `plans/commits/{PHASE}-{STEP:03d}-{SUB}-{slug}.md` 执行。
   执行顺序见 `plans/05-Commit规格/19-commit-priority-order.md`（Stage 0-6）。
   新文件归档：`cd plans/commits && python3 _organize.py`；重建索引：`python3 _gen_index.py`。
2. **文件命名**：`{PHASE}-{步号:03d}-{子号}-{slug}.md`（PHASE = A/B/C/D/E/F/G）。
   文件内 H1、`**Step**`、`**前置 commit**` 用同一 ID（不含 slug）。
3. **plans/ 不纳入 git**（用户决定，保持 gitignore）；建议定期手动备份 plans/ 目录。
4. **降级优先**：所有新功能必须考虑 LLM/embedding/网络不可用时的 fallback。

   ⚠⚠⚠ **2026-10-07 更正：这条约定依据的「降级矩阵」实际没有生效**（实测）。
   原句是「（降级矩阵见 G3）」，读起来像有一张在跑的降级矩阵。**事实是：**

   | 该做什么 | 实际状态 |
   |---|---|
   | 五类故障探测（LLM/embedding/网络/磁盘/内存） | 代码在，**生产零调用方** |
   | `core/degradation_matrix.py::start_background_probe` | 全仓只有 `tests/g9/` 调它（⚠ 该文件已于 2026-10-08 作为死代码删除，见下） |
   | `/health` 里的 `degradation` 块 | 发的是**从未被测量的默认值** |

   ⇒ 自然实验（2026-10-07，本机无 ollama）：`/health` 报
     `mode:"normal" llm:true`，而同一时刻实测 ollama `URLError`。
   ⇒ 已由 `01983b7` 修掉**说谎的那一半**：新增 `Mode.UNKNOWN`、
     未探测过的组件在 `snapshot()` 里给 `None`、判定顺序改为
     「先报已测故障、再谈未知」⇒ 现在报 `mode:"unknown" probed:[]`。
   ⚠⚠ **2026-10-08 更正**：上面那张表讲的是 `core/degradation_matrix.py`
     那份**初稿**（已删除），而 `Mode` / `UNKNOWN` / `probed` 是
     **`app/backend/degradation.py`（现役那套）**的成员——`01983b7`
     与 `f1b3c63` 都只改了那一个文件。core 那份定义的是
     `DegradationMode`、共 **6** 个成员、**从来没有 `UNKNOWN`**（实测）。

   ⚠ **探测线程已通电（同事 2026-10-07 做的，`app/backend/server.py:521`
   在 lifespan 里调 `background_probe()`）**，实测现在报的是**真测值**：

       curl /health → {"mode":"normal","llm":null,"embedding":false,
                        "network":null,"disk_ok":true,"memory_ok":true,
                        "probed":["disk_ok","embedding","memory_ok"],
                        "not_applicable":["llm","network"], …}

   ⇒ `embedding:false` 是**真的**（本机没起嵌入后端），
     `llm/network:null` 带明确理由（测不了，不是好）。

   ⚠ **但 `/api/health` 的文案还在说谎**（本轮实测抓到，第六例假绿灯）：
     同一次响应里「降级档位」报 `ok`「模型、语义检索…都在正常档位」，
     而下一条「语义检索」报 `warning`。⇒ 已由 `f1b3c63` 修（见下）。

   ⚠ **仍未做的一半**：前端对 `degradation` **零引用**
     （`grep -rn degradation app/frontend/` 空）⇒
     后端已经测出真实能力边界，**界面上一个字都看不到**。
   ✅ **2026-10-08 已拍板并落地**：`core/degradation_matrix.py`
     （初稿、生产零调用方、只有测试在调）**已删除** ⇒ 现在**唯一**
     实现是 `app/backend/degradation.py`，`Mode.UNKNOWN` 也在那一侧。
   ⚠ **顺带更正上面那段对初稿的描述：它默认报的是 `normal`，不是
     `rule_only`**（实测：字段是 `bool = True`、默认快照五条全
     `True`）⇒ 它的病是「**一条探测都没跑，却报 normal**」，
     属同一族假绿灯，只是**方向相反**（初稿把「没测」解析成**好**值）。
     `if not self.llm` 只有在**显式赋 `None`** 时才落到 `rule_only`。

   ⇒ **写新功能时不要假设「已经有降级兜底」**：自己实现 fallback，
     并在返回里带上「这条腿降级了」的标记（照 `retrieve_sources_detailed`
     的 `status.state` 那种做法）。
5. **中文优先**：文档、注释、commit message 正文用中文；代码标识符用英文。
6. **agents/ 模块化**：C3+ 阶段按 `agents/c<N>_phase.py` 单文件聚合同 sub-phase 的所有模块，
   配 `agents/tests/test_c<N>_phase.py` 测试文件。每个模块遵循 dataclass + 防御性输入 +
   优雅降级模板。
7. **包级 __init__.py 导出**：所有 agents/ 和 skills/ 子模块的公开符号都在对应 __init__.py
   集中导出，避免 `from agents.X.Y import Z` 路径依赖。

### 🔴🔴 检索质量：**分数分得开** —— 相关性闸失败不是因为模型不会判

⚠ 这个结论**推翻了**一个看着很自然的推论，先把那个推论写出来免得重犯：

    `scripts/relevance_gate.py` 的 docstring 记着两条实测 ——
      绝对口径：真库 arXiv 论文 0.356–0.552 vs 事故那批离题论文 0.389–0.411
        ⇒ 「两个分布几乎重叠，**阈值切不开**」
      相对口径（0.2 档）：门槛 0.4424 < 离题 0.461 / 同主题 0.462 的最小值
        ⇒ 实测**拦截率 0%**
    ⇒ `scripts/arxiv_pull.py:530-537` 因此写着「两个参数都别当成把关手段」

⚠⚠ **于是很容易推出**：「模型分不开相关/无关 ⇒ 检索质量也存疑」——
🔴 **这条推论是错的。** 实测（`.runtime/probe_score_separation.py`，
同一个模型、同一次比较，抽 20,000 条随机库向量当基线）：

| 查询 | TOP30 最低 | RAND p50 | RAND p99 | **分离度** |
|---|---:|---:|---:|---:|
| large language model reasoning… | 0.6939 | 0.4516 | 0.5709 | **0.1230** |
| future directions and open problems | 0.6391 | 0.4019 | 0.5122 | **0.1270** |
| graph neural network message passing | 0.6687 | 0.4394 | 0.5440 | **0.1247** |

    分离度 = TOP30 最低 − RAND p99   ⇒ **三条全为正，且跨查询高度一致**
    从 RAND p50 抬到 TOP30 最低 = +0.2423 / +0.2372 / +0.2293

⇒ **top-30 的最低那条，全库 975,157 条里排得进前 1%** ⇒ **检索分得开**。

⚠⚠ **那两道闸为什么必然失败？—— 两条独立的原因，都不是「模型不会判」：**

① **它切的是分布的稠密中段**。
⚗ 全库 p50 ≈ 0.40~0.45、p90 ≈ 0.46~0.51
⇒ 而那两批「相关 0.356–0.552 / 离题 0.389–0.411」**都落在中段**
⇒ 它们重叠是因为**整个语料都在那儿**，不是因为模型分不出。
⚗ 判别力在**尾部**：真正相关的命中落在 0.64~0.76，那儿本来就是空的。

② ⚠⚠ **它比的是「论文级」相似度，检索用的是「块级」**。
⚠ `relevance_gate.py::_text_of` 喂的是**标题+摘要**，
而 `_vector_search` 匹配的是**块正文** ⇒ **两个分布根本不是一回事**，
⚗ 一个分布上定出来的阈值，**不能**搬到另一个分布上用。
⚗ 而且 docstring 自己已经记了「换 embedding 模型 0.62 可能完全不是这个含义」——
⚗ 同一个道理换了个说法：**绝对阈值不可迁移**。

⚠⚠ ⚠️ **判别式：看到「阈值切不开」，先问「切在哪一段」** ——
⚗ 稠密中段切不开是**语料的常态**，不是模型的缺陷；
⚗ 判别力通常只在**尾部**才体现出来。
⛔ 本次**不要**据此去换模型或调 `rel-threshold` ——
⚗ 那是在一个本来就没信号的地方调旋钮。

⚠ 顺带一个我自己的口径错误（已修，别照抄）：
⚗ `rand_max` **不能当基线** —— 随机样本抽自全库，
⚗ **本来就含 top-30 成员**（实测 1 个 / 20,000），
⚗ 于是它会 ≥ top-30 最低那条，看着像「随机样本赢了 top-30」。
⚗ **只能用分位数**（p99 是 ~第 200 高，污染 ≤30 个，不影响）。

### 🔴🔴 检索质量：短块在占召回席位 —— 但「退化块」这个说法**已被推翻**

这一节是 2026-10-15 顺着 fp16 边界对的「并列」查出来的。
⚠⚠⚴ **2026-10-15 当天二次实测后大改**：上一版把三类东西混成一个
「退化块」并报出 8.68%，⛔ **那个 8.68% 里 95% 是好内容**。

#### 起因：第 30/31 名分差**恰好是 0.0**

fp16 边界对探针里，`rl_agents` 的边界分差正好 0.0。浮点余弦精确并列
概率极低 ⇒ 查下去发现边界上并列的块**文本完全一样**：

    rl_agents      2 条并列，文本都是「2 agents」（8 字符）
    rl_algorithms  4 条并列，文本都是「Method\nR1\nR2\nR3」（15 字符）

⇒ **那 2 条「fp16 改变了 top-30」大部分不是 fp16 的锅**：
⚗ 并列时「谁进谁出」**本来就是任意的**，换个人解算也会变。
⚗ 把并列记成「量化损坏了召回」是**甩错锅**。

#### ⛔ 已被推翻的那一版：「GARBAGE 93,161 条（8.68%）」

上一版按「含 C0 控制字符 ∨ 私用区 ∨ 符号占比 ≥30%」判垃圾。
⚠⚠⚴ **这个判据量的不是垃圾，是抽取器的数学区标记**。

码位频次**成对相等**（决定性证据，不是推测）：

    \x00 80715 ≈ \x01 83038    \x02 30148 ≈ \x03 33218
    \x10 57825 ≈ \x11 57123    \x12 45966 ≈ \x13 47835
    \x14 18246 ≈ \x15 18792

⚠⚠ **逐字符对齐位置**（实测配对率与包住的内容）：

| 标记对 | 配对率 | 包住的内容（抽样） |
|---|---:|---|
| `\x00…\x01` | **94.1%** | `' sign( ˆ𝜖HP\n𝑡\n) ≥0'` |
| `\x02…\x03` | 79.1% | `'\n∥gτ −g∥2\n2\n'` |
| `\x10…\x11` | 77.8% | `'\n\nlog πθθ (ai,t \| si,t ) − log πT(ai,t \| si,t )\n\n'` |
| `\x12…\x13` | 77.9% | `' Z\n\n> Z\n\nH(t, x, i, ϕ x, …) γdz\n\n'` |
| `\x14…\x15` | 51.3% | `' Z\n\n> Z\n\nb(t, x, i ; y, z )γ dz\n\n'` |

⇒ **包住的每一段都是公式**。命中块 **93.8%** 集中在
`papers.source='official_proceedings'`（`arxiv` 只占 6.1%）
⇒ 是**全文回填那条路**的抽取器行为。
⚠ 样例块正文是干净的：`where the summation ranges over al…`、
`During training, the policy π(a…` —— **这是好内容**。

⚠⚠ **「符号占比 ≥30%」那条**确实误伤真公式
（`'framework following the Bellman Backup Functions along the…'` sym=0.34），
⚗ 但它在席位上只值 **0.3pp**（带它 4.23% vs 去掉它 4.23%）
⇒ **上一版真正的问题不是这条，是「含控制字符 = 垃圾」这个前提本身。**

#### ✅ 站得住的那一版：席位按三类拆开（**互斥穷举**，求和 = 1,072,876 ✅）

`.runtime/probe_slot_composition.py`，**一次 `retrieve()` 遍历**、
四个口径只换分类函数 ⇒ ⛔ 不重跑检索，差异里不会混进检索抖动。

**全库 1,072,876 块：**

    MATHMARK 78,473（7.31%）  公式区标记 —— 好内容，只是带了抽取痕迹
    HEADING  27,453（2.56%）  编号小节标题（`3. Method`）—— 有信息量
    TEXT    944,326（88.02%）

**`retrieve()` 最终输出 · 块级：**

| 类别 | top_k=10 | top_k=200 |
|---|---:|---:|
| HEADING（有信息量） | **3.85%** | 8.74% |
| MATHMARK（好内容） | **0.38%** | 1.47% |
| OTHER_SHORT（短且不像标题） | 1.54% | 7.43% |
| TEXT | 94.23% | 82.37% |
| **短块合计** | **5.38%** | **16.17%** |

⚠⚠ **`MATHMARK` 只占 0.38% 席位** ⇒ 上一版「8.68% 垃圾」把好内容
**放大了 19 倍**。这是本轮最贵的一次错判。

⚠⚠⚴ **`OTHER_SHORT` 自己也是混的** —— 那版 `HEADING` 正则只认 `^\d+`，
把 markdown 标题和裸小节名全漏进去了（实测再拆解）：

| `OTHER_SHORT` 内部 | 条数 | 性质 |
|---|---:|---|
| markdown 标题（`## 2 Preliminary`） | 6,530 | **有信息量** |
| 裸小节名（`Method` ×605 / `Introduction` ×224 / `Abstract` ×122） | 2,208 | **有信息量** |
| 真残骸候选（`#Degree`、`> !"#$`、表格残片） | **13,878** | 上界 |

⇒ **可议的处置对象只剩 13,878 条 = 全库 1.29%**（上界）。
⚠ 另有 **3.37% 是有信息量的小节标题**，**不该按垃圾处理**。

#### ⚠⚠⚴ 两处必须同时读的更正

1. **内部数不是对外数**（**成立，保留**）：向量腿内部 top-30 曾量到
   平均 **37.4%**（最差 **100%**），而融合 + FTS 腿 + `max_per_paper` 分组
   **把它洗到 5.38%**。⚗ 我第一版差点把 37.4% 当「用户看到的污染」报出去。

2. 🔴 **「两版判据结论相反」是我写的，那是错的**。⚠⚠ 实测五个口径：

   | 口径 | top_k=10 平均 | 最差 |
   |---|---:|---:|
   | `<40 字符`（v1） | 5.38% | 70.0% |
   | 控制字符∨私用区∨符号≥.30∨标题（v2） | 4.23% | 60.0% |
   | 同上去掉符号占比 | 4.23% | 60.0% |
   | 同上但符号阈值抬到 .50 | 4.23% | 60.0% |
   | 只算控制字符 | **0.38%** | 10.0% |

   ⇒ **五个口径的最差查询全是同一条 `rlhf_finetuning`**，
   24/26 条查询在 `top_k=10` 上五个口径**全为 0**。
   ⚗ **口径只改量级，不改结论方向。**
   ⚠⚠ 我当时是被「多数查询都是 0/10」扫了一眼就写成「几乎全 0」，
   **没看最终汇总行**。

⚠⚠ **报「占 x%」必须同时报最坏那条**（**成立，保留**）：

    rlhf_finetuning  top_k=10  短块 **70.0%** = HEADING 5 + OTHER_SHORT 2 + MATHMARK 1 + TEXT 2
                     top_k=200 短块 48.3%

⚠ 那 70% 里**过半是有信息量的标题** ⇒ 「被污染透」这个说法也要打折。

#### ✅ 定位：污染**只存在于深检索档**

26 条查询逐条拆（`.runtime/slot_composition.json`）：

**`top_k=10`（用户默认档）—— 基本是干净的**

    26 条里 23 条 0 条残骸 ｜ 合计 4/260 = 1.54%
    最差 rlhf_finetuning 2/10 = 20.0%（另 3 条 10%）

**`top_k=200`（深检索档）—— 才有量级**

    平均 7.43% ｜ 最差 instruction_tuning 22/74 = **29.7%**
    接着 llm_reasoning 22.1% / llm_alignment 19.2% / rl_algorithms 18.8%

⚠⚠ ⇒ **处置的优先级随检索深度翻转**：
⛔ 在 `top_k=10` 上做过滤 = 用**每条查询都付**的代价（③ 已量到 +0.6 s）
去换 23/26 条查询**零收益**；
⚗ 值得做的是**深检索档才启用的那条过滤** —— 与 ③ 的顺序结论一致。

#### ⛔ 处置方式**仍未擅自做**（属产品决策 + 要重切重算）

⚠ 目标是那 **1.29% 真残骸**（不是 8.68%），候选做法代价各异：
① **查询期过滤**残骸（与 ③ 同一个子查询思路，代价可复用测量）；
② **重切块时把小节标题并入正文**（治本，但要重切 107 万块 + 重算向量），
   ⚠ 这一条**顺带修掉那 3.37% 标题自成一团的问题**，四个选项里最正的；
③ **入库时就丢弃**过短且不成标题的块（治本，但要重新回填）。

⛔ 拍板前要记住：**`<40 字符` 是临时阈值**，而**任何按长度一刀切的规则
都会连带扔掉 3.37% 的真标题** —— 这是「阈值」这个思路本身的缺陷，
不是阈值没调好。

#### 这解释了什么

* ⚠ 为什么 fp16 会在第 30/31 名上并列 —— 那一片本来就是一堆重复向量；
* ⚠ 为什么用户会感觉「召回相关、但结果没营养」——
  ⚗ 席位里混着 `#Degree`、`> !"#$`、`1 Agents` 这类**真残骸**（约 1.3%）
  和**小节标题**（约 3.4%）—— 后者有信息量，只是不该独占一个席位。

#### ⚠⚠ 由此得到一个**顺序**结论

③「查询期排除 References」的代价 **+0.6 s/条** —— ⚠ **已过期**：同日改成按候选主键查，**0.0002 s**。
⚠⚠ 这个排除**早就实现了**（`dropped_refs`）
⇒ 那个「先修腿，再上排除」的顺序**已不成立**。
⇒ ⛔「索引期排除参考段」**错的**（清单问答要用参考段）。

### ⚠ `tests/scripts` 慢是**结构性的**，不是机器负载（2026-10-15 实测）

实测 **758 passed / 332 s**（`--durations=25`），其中
`tests/scripts/test_doctor_papers.py` 的 **6 条用例直接打真库**
`memory_store/papers.db`（**9.9 GB**），合计 **220.78 s = 全目录 66%**：

| 用例 | 耗时 | 打真库做什么 |
|---|---:|---|
| `test_backup_writes_and_self_checks` | **97.36 s** | `check()` + **整库拷贝** + `PRAGMA integrity_check` |
| `test_render_mentions_all_key_facts` | 28.25 s | `check()` |
| `test_backup_reports_permission_error_…` | 27.71 s | `check()` |
| `test_db_stats_on_real_library` | 25.41 s | `_db_stats()` |
| `test_check_returns_serialisable_dict` | 24.94 s | `check()` |
| `test_regenerable_follows_readable_count` | 17.11 s | `check()` |

⇒ **这些用例的耗时随库大小线性增长**。库从 56.9 万块长到 107.3 万块
（正文回填 + 向量回填）之后，「421 s vs 早前 144 s」就有了确定解释：
⛔ **不是机器负载，也不是谁改慢了，是真库变大了。**

ⓘ 同一文件 `:64-83` 已记着一次同类修复（2026-10-07 把另一条用例搬去
临时夹具，理由是「向量回填一开跑，判据当场判红」）—— **备份那条没跟上**。
⛔ 修它要动「真库守卫」的强度（它是唯一验证 9.9 GB 真库能整库备份的），
属产品判断，**未擅自修改**。

⚠⚠ **排查测试变慢前先跑 `--durations=N`**：本次两个假设里
「`.runtime` 文件多拖慢了 tests/scripts」**不成立**（那 6 条根本不遍历仓库），
差点把属于 `tests/repo_hygiene` 的发现安到 `tests/scripts` 头上。

## ⚠ 本会话环境的操作限制（2026-10-07 实测，下个会话别重踩）

这些是**沙箱环境**的限制，不是项目设计，改代码绕不过去：

| 想做 | 实际 | 怎么办 |
|---|---|---|
| `kill <pid>` 杀实验 llama-server | **EPERM**（TERM/-9 都失败） | 必须用户手动；且 `kill -0` 报「已死」是**权限假象**，要验存活用**端口探测** |
| 写 `~/Library/LaunchAgents`（装 launchd） | **EPERM** | 必须用户手动跑 `install_*.py install` |
| `launchctl bootstrap` | **EIO** | 同上 |
| `crontab -l`（连**只读**都不行） | **EPERM** | ⚠ cron 这条退路**也已封死**，不是备选 |
| 写 `/tmp` | 不可写 | 用 `.runtime/` |
| `ps` / `top` / `timeout` | 不可用 | 用 `.venv/bin/python` 拼；限时用 `perl -e 'alarm N; exec @ARGV'` |
| 远端/脚本里的 `python3` | 可能是 3.10，**与项目 3.12 不一致** | 一律用 `.venv/bin/python` |

⚠ **手动起的 `llama-server`（`nohup`/`&`）不经 launchd ⇒ 随会话/机器重启消失**。
长任务（如向量回填）依赖它时，续跑前**先验端口还通不通**（2026-10-07 就因后端
消失让回填崩在 81.6%）。根治是让用户装 launchd。

**⚠⚠ 三条「无人值守」路径在沙箱里已全部实测封死**（2026-10-07）：

| 路径 | 实测 | 结论 |
|---|---|---|
| launchd | 写 `~/Library/LaunchAgents` **EPERM**、bootstrap **EIO** | 必须用户手动 |
| cron | `crontab -l`（**连只读**）**EPERM**，`/etc/crontab` 不存在 | ⚠ **连退路都没有** |
| nohup / `&` | 不受管 | 随会话/机器重启消失 |

⇒ **「让它自己定期跑」这件事，沙箱内做不到**，只有两条出路：
① 用户手动 `install_*.py install`（launchd）；② 把调度做进**产品内部**
（app 启动时按间隔拉取），⚠ 但那是**改产品行为**，属产品决策不是运维动作。

---
