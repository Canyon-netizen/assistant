# ADR-0111：literature_map 接本地全文证据（本地文献腿）

- 状态：已采纳（2026-10-18）
- 相关：ADR-0105/0106（论文解读/整合）· ADR-0109（入库后处理）· 检索层（docs/knowledge/retrieval.md）
- 代码：`skills/local_literature.py` · `skills/local_literature.yaml` · `workflows/templates/literature_map.yaml`

## 背景

审计（`.runtime/audit-synthesis.md` §2.2，2026-10-17）实测：

- `literature_map` 两路检索只拿 arXiv **标题+摘要**，不读本地 107 万全文块；
- 本地库已有全文与混合检索（`indexer.search.PaperRetriever`），但**没有任何 skill
  把「本地正文证据」交出去**；
- 于是「综述这个方向」的产出依据永远停在摘要，而用户明明已经把论文导进本地库。

## 决策

### 1. 新 skill：local_literature（只读证据包）

`skills/local_literature.py`：按 topic 调 `PaperRetriever.retrieve`，把命中的正文块
整理成可引用的证据包：

    {status, topic, papers:[{paper_id,title,source,blocks:[{chunk_id,section,
      basis, match, source, score, text, text_truncated}]}],
     blocks, coverage:{papers_returned,blocks_returned,chars_returned,max_chars,
      truncated,library_papers,papers_only_abstract}, retrieval:{vector_attempted,
      vector_error,fts_error,note}, note}

- **basis** 是核心字段：`section=abstract` 或 `match=abstract_only` 记
  `abstract`，其余记 `fulltext`；摘要块不得被说成全文；
- 预算：`top_k`（篇）/`max_blocks`（块）/`max_chars`（字符）/
  `per_paper_blocks`（每篇上限，保证覆盖面）；超预算截断并标 `truncated`；
- 状态：`ok` / `no_hits` / `no_library` / `empty_index`；
  `no_library/empty_index/no_hits` **不是 error**（用户还没建库/主题没命中都可解释），
  由 `note` 说明「本次没有本地全文证据」；
- 库损坏、检索异常 ⇒ 只返回 `{error, hint}`（引擎判 failed，而不是 partial）；
- 只读：不下载、不索引、不写库。

### 2. 模板：新增 local_fulltext 步，接入 outline

`literature_map.yaml` 在 merge_bib 之后、outline 之前加：

    - id: local_fulltext
      skill: local_literature
      params: {topic: "${topic}", top_k: 6, max_blocks: 24, max_chars: 12000}
      on_error: skip

- **刻意不加 accept**：默认路径（本机没本地库）会把 status=no_library 判红，
  那是把「用户还没建设本地库」误报成「这条腿坏了」；
- outline prompt 引用 `${steps.local_fulltext.result}`，depends_on 加上它；
- prompt 明确要求：
  - status=ok 时优先引用正文块，标 paper_id/小节；basis=abstract 只能当摘要线索；
  - status≠ok 时写「本次没有本地全文证据」及原因，**不得假装读过本地库**；
  - 披露 coverage（篇/块/是否截断）。

## 不做什么

- 不做多轮 rerank、不做引用编号映射（下一步可复用 paper_synthesis 的逐篇引句核验）；
- 不把本地证据当「已读全文」的充分证明：coverage 只报本次返回量，不报全库覆盖率；
- 不在模板里对本地腿加硬阈值：空/缺库是可解释状态，不是失败；
- 不改检索层排序/阈值（该层实测见 docs/knowledge/retrieval.md，改动代价另评）。

## 验证

- `skills/tests/test_local_literature.py`（10 条）：全文召回与分组、每篇上限、
  字符预算截断、摘要 basis、no_library/empty_index/no_hits 三态、
  库损坏失败形状、topic 必填、注册表自动发现；
- `workflows/tests/test_literature_map_local_evidence.py`（4 条）：
  local_fulltext 步存在且调 local_literature、outline 引用且 depends_on 覆盖、
  prompt 要求诚实降级与 basis 区分、skill 可导入；
- `tests/workflows` 整目录 **475 passed**（含 depends_on 覆盖、未解析占位符、
  模板覆盖等既有守卫）。

## 已知限制

- 向量腿是否可用取决于本机嵌入后端；不可用时 retrieval.note 会说明「只用关键词/标题腿」；
- 只返回有限块（默认 24 块/12000 字符），长综述可能需要多次调用或提高预算；
- 摘要块与正文块混排时，模型仍可能把摘要当全文（prompt 已明确，但需人工复核）；
- 未做引用编号映射，导出综述里引用回查仍靠 paper_id/section。
