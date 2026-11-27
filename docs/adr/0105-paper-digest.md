# ADR-0105：论文解读（paper digest）

- 状态：已采纳（2026-10-17）
- 相关：ADR-0012（审稿阅读范围）· ADR-0031（课题文献架）· 用户手册「论文管理」
- 代码：`app/backend/paper_digest.py` · `prompts/data/paper_digest.yaml` · `app/frontend/js/papers.js`

## 背景

论文详情页此前只有三种「读」的出口：看全文、「问这一篇」（作用域问答）、
记摘录。三者都要求用户**自己先提出问题或自己读**。真库实测（2026-10-17）：

- 18,834 篇论文里只有 763 篇（4.05%）在首块文本里带 DPR 的中文卡片
  （研究动机/方法/结果/结论），其余 95.9% 的详情页没有结构化摘要字段；
- 没有任何「按 paper_id 生成本篇解读」的端点；
- `/paper_review`（审稿）与 `/paper_summarizer`（规则抽取）都不接受
  paper_id，斜杠命令拿不到「当前正在读的那一篇」；
- 工作流产出的审稿落在 `data/workflow_runs/<run>/`，与论文资产不关联。

⇒ 「读一篇论文并理解它」在产品里缺一个入口：不是提问，而是**先把论文讲清楚**。

## 决策

新增「论文解读」：按 `paper_id` 从本地论文库取正文，生成一份结构化解读，
与论文资产关联落库，可回显、可导出 Markdown。

### 1. 边界（三条硬约束）

1. **只依据本次实际选取并送进模型的原文摘录**。不联网、不读外部知识、
   不拿 `meta_json` 的卡片内容冒充正文。没有正文时退回摘要并标注
   `source_kind=abstract`；两者都没有则 404「没有可读正文或摘要」。
2. **引句由代码逐字核验**。模型给的 `quote` 必须在同一份摘录中逐字命中
   （空白归一化）；未命中的引句保留但 `verified=false`，并给出原因，
   **不作为证据**。模型不能自己声明「已核对」。
3. **阅读范围由代码算**。选取了哪些小节、多少字符、排除了哪些参考文献，
   由 `build_scope()` 计算并随解读一起落库；模型的 `reading_note`
   只是自述，不能覆盖代码计算的 `coverage`。

### 2. 阅读范围选取

- 按小节切分（`core.sections.iter_by_heading`），**排除参考文献小节**
  （`is_reference_section`）——30 页 bibliography 不是论文内容；
- 小节超过 12 个时均匀抽样，被抽掉的名字进 `sections_omitted`；
- 预算 24,000 字符，水位分配到各小节；单节被截断时保留**首尾**两段连续原文；
- 覆盖信息含 `source_kind / selected_chars / corpus_chars / selected_ratio /
  sections_included / sections_omitted / references_excluded_chars /
  fulltext_truncated`。

不声称「语义原子化」：所选片段只是原文的连续区间；未覆盖的小节、附录、
图表与实验细节可能影响结论，界面与导出都必须说出来。

### 3. 模型输出与校验

- 提示词注册在 `prompts/data/paper_digest.yaml`（`paper_digest.digest` v1），
  版本与 digest 随解读落库；
- 严格 JSON：拒绝重复键、NaN、非对象；字段/条数/长度有上限；
- 模型输出被截断或两次校验失败 ⇒ **显式报错，不保存半份 JSON**；
- 模型不可用 ⇒ `status=unavailable` 并给出原因，不落库、不渲染成
  「这篇没有可解读内容」。

### 4. 落库与 API

- 存储：`data_root()/paper_digests.db`，表 `paper_digests`
  （`paper_id` 主键、`revision`、`source_fingerprint`、`record_json`、`created_at`）。
  每篇保留最新一条；`revision` 递增，便于判断是否被替换。
- `source_fingerprint` = `sha256(标题 + 正文)`。读取时若当前正文指纹不同，
  返回 `stale=true` + 原因，不假装旧解读仍对应当前正文。
- 端点（**必须注册在 `library` 的贪婪详情路由之前**）：
  - `GET  /api/papers/{paper_id:path}/digest` 读取（`record` 可为 null）
  - `POST /api/papers/{paper_id:path}/digest` 生成并保存
  - `GET  /api/papers/{paper_id:path}/digest/export` 导出 Markdown
- 生成串行：同一篇同时只允许一个生成请求（`status=busy`）。

### 5. 界面

- 详情页动作区新增「🧠 AI 解读」；不设可读性门控（后端会退回摘要并标注）；
- 面板显示：阅读范围（字符比例 + 已读/未读小节）、引句核验计数、
  未核验引句原因、`stale` 警告、生成时间与模型、导出按钮；
- 模型输出全部经 `esc()` 渲染；
- 切篇/关详情清空状态并作废在途请求，避免 A 的解读画在 B 上。

## 不做什么

- 不自动为全库 18,834 篇预生成解读（模型成本与上下文预算都不允许；
  本功能是按需生成）；
- 不用论文解读替换审稿（`paper_review`）或作用域问答（`chat`）——
  三者目的不同，证据边界也不同；
- 不把解读结果当作「论文质量评分」或「结论正确性认证」。

## 验证

离线判据：`tests/app/backend/test_paper_digest.py`（20 条）覆盖范围选取、
参考文献排除、摘要退化、引句核验（命中/未命中/空白归一化）、落库与
revision、stale、模型不可用、无效 JSON、截断输出、导出、路由顺序
（贪婪详情不得吞掉 `/digest`）。

前端判据：`app/frontend/tests/paper_digest_ui.test.mjs`（10 条）覆盖入口、
点击接线、状态投递、URL、转义、未核验标记、阅读范围、stale、切篇清理、
模型不可用降级。

## 已知限制

- 24,000 字符预算对 60 页以上的长文仍只能覆盖局部；`selected_ratio` 会如实显示；
- 引句核验只证明「这句话出现在本次摘录里」，不证明论文结论正确、数值无误
  或实验可复现；
- 单篇解读与多篇整合（对比/综述）是两件事：后者尚未实现（见后续工作）。
