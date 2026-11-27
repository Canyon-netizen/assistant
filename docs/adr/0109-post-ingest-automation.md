# ADR-0109：入库后处理自动化（自动打标 + 向量决策）

- 状态：已采纳（2026-10-18）
- 相关：ADR-0108（PDF 上传）· 每日拉取（arxiv_pull）· 受控词表 tagger · 向量腿回填
- 代码：`scripts/tag_papers.py` · `db/arxiv_source.py` · `db/arxiv_pull.py` · `app/backend/arxiv_pull_api.py` · `scripts/arxiv_pull.py`

## 背景

审计（`.runtime/audit-collection.md`，2026-10-17）实测两个「入库了但没人处理」：

1. **打标不自动**：`scripts/tag_papers.py` 是唯一写入点，ingest 路径零调用
   ⇒ 新论文没有 `categories` / `venue_status`，筛选项里看不到它们；
2. **向量默认不跑**：`arxiv_pull_api` 的 `embed` 默认 `false`，
   而 `_replace_chunks` 后端不可用时又是**静默降级**
   ⇒ app 拉的新论文只有 FTS，界面还会说「语义检索还搜不到」但不说为什么。

## 决策

### 1. 打标：只处理本批 id，失败不连累入库

- `scripts/tag_papers.py` 抽出 `apply_tags(con, paper_ids, apply=True)`：
  与 CLI 共用同一套清理/合并逻辑（`_tag_one`），**绝不顺手扫全库**；
- `ingest_arxiv` 返回新增 `ids`（本轮实际写入/更新的论文 id）；
- `run_pull` 新增可选 `post_ingest(conn, ids)` 回调：
  - 回调成功 ⇒ `report["post_ingest"]`；
  - 回调抛异常 ⇒ `{"state":"error","reason":...}`，但 `report["ok"]`
    仍由入库结果决定（已经入库成功不许被判失败）；
- app 注入 `_auto_tag_after_ingest`：导入 `scripts.tag_papers` 失败
  （打包版可能不带 scripts/）⇒ `state="unavailable"` 并说明原因，
  不静默；
- CLI 的 `scripts/arxiv_pull.py` 同样传 `apply_tags` 回调并打印打标结果。

### 2. 向量：显式优先，缺省按后端可达性自动决定

`embed` 参数改为 `Optional[bool]`：

| 值 | 行为 | 报告 state |
|---|---|---|
| `True` | 请求向量 | `ok` / 请求了但 0 条 ⇒ `degraded` |
| `False` | 不请求 | `disabled` |
| `None`（缺省） | 探针探测嵌入后端 | `ok` / `unavailable` / `busy` / `unknown` |

- 探针复用 `library._probe_embed_backend()`（连不上 / 太慢分开）；
- 请求了向量但本批 0 条向量 ⇒ `state="degraded"`（不把「请求过」当「算成了」）；
- 报告写入 `embedding={requested,state,detail,vectors}` 与 `embed_done`；
- 状态端点把 `embedding` / `autotag` 单列，并把原因写进 `notice`：
  「本轮未算向量（嵌入后端不可用：…）」「本批已自动打标 N 篇」「自动打标未执行：…」。

### 3. 兼容

- 既有 `ingest_arxiv` 返回字典**只加 `ids` 键**，按名取用的消费方不受影响；
  严格契约测试按同一「契约扩展」原则更新（断言新键显式存在）；
- `run_pull` 旧调用不传 `post_ingest` ⇒ 行为与以前完全一致；
- `start/start_many` 旧调用不传 `embed` ⇒ 由原来的 `False` 变为**自动决定**
  —— 这是本轮有意改变：默认应尽量让新论文进语义腿，且原因可见。

## 不做什么

- 不自动删除/合并重复论文（跨源去重仍是待办，属破坏性操作）；
- 不对全库重打标（入库后只处理本批 id；全量重打仍是 CLI 显式行为）；
- 不在向量请求失败时反复重试（一次降级 + 报告，重试要用户显式发起）；
- 不把 `degraded` 说成成功：`embed_done=false` 与 `state=degraded` 同时出现。

## 验证

- `tests/app/backend/test_post_ingest_autotag.py`（14 条）：
  只处理给定 id、清旧轴不碰 method 外部值、未知 id 不报错；
  ingest 返回 ids；run_pull 回调成功/异常不连累入库；`_auto_tag_after_ingest`
  真打标；`_embed_decision` 四态与显式优先；payload 的 embedding/autotag/notice；
- 既有 `tests/db/test_arxiv_source.py` / `test_arxiv_pull.py` /
  `tests/app/test_arxiv_pull_api_truth.py` / 收集/自动入库判据回归（115 passed）；
- 契约测试 `test_新论文写进papers_chunks_fts` 按契约扩展更新为断言 `ids`。

## 已知限制

- 打包版若未包含 `scripts/`，自动打标会报 `unavailable`（界面可见），
  需要把 tagger 挪进包内或给打包配置加文件；
- `apply_tags` 的 id 列表按 400 分块查询（SQLite 变量上限）；
- 自动向量只决定「是否请求」，后端中途挂掉仍可能部分论文没有向量
  （报告给的是本批总向量数，不逐篇断言）；
- 跨源重复（arXiv ↔ official_proceedings 同题）仍未处理。
