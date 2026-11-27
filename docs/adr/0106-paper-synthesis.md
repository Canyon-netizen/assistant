# ADR-0106：论文整合（多篇对比/综合）

- 状态：已采纳（2026-10-18）
- 相关：ADR-0105（论文解读）· ADR-0012（审稿阅读范围）· ADR-0031（课题文献架）
- 代码：`app/backend/paper_synthesis.py` · `prompts/data/paper_synthesis.yaml` · `app/frontend/js/papers.js`

## 背景

论文库此前能「读一篇」（AI 解读）和「问一篇」，但没有把多篇放在一起看的能力。
审计（`.runtime/audit-synthesis.md`，2026-10-17）实测：

- 唯一真读多篇全文的路径是聊天框手动输入 2–4 个 arXiv ID，证据总量
  `RAG_TOP_K=4` 块 × 1200 字，每篇至少 1 段，产出只是一条聊天消息；
- `literature_map` 工作流只拿 arXiv 题目+摘要，**不读本地全文**；
- 论文库**无多选 UI**；报告只有实验产物整理与日报/周报，没有「多篇论文整合报告」。

⇒ 「论文整合」不是缺一个 prompt，而是缺一条从**本地库正文**出发、
有**逐篇证据核验**、能**落库回显**的产品路径。

## 决策

新增「论文整合」：在论文库列表多选 2~6 篇 → 生成结构化对比/综合 →
按记录保存、可回显、可导出 Markdown。

### 1. 边界（与单篇解读同源，按篇执行）

1. **每篇只送各自的摘录**。复用 `paper_digest.build_scope`，预算按篇分配
   （总 24,000 字符，每篇不低于 3,000）；不联网、不用卡片内容冒充正文。
2. **逐篇核验引句**。每条 entry 的 `quote` 只能在该条 `paper_id` 对应的
   摘录里逐字命中（空白归一化）；未命中标 `verified=false` 并给原因，
   保留但不作为证据。
3. **不允许幽灵论文**。模型给出的 `paper_id` 必须是输入里出现过的；
   指向不存在论文的条目**整体判失败**，不静默丢弃（对比表少一行而界面看不出）。
4. **阅读范围逐篇记录**：选取字符/全部正文比例、已读/未读小节、来源类型。
5. **共识/分歧只是线索**，界面与导出必须写明「不是统计结论」。

### 2. 输出协议

严格 JSON（拒绝重复键/NaN/非对象），字段：

    overview     总体对比（必填）
    dimensions   [{name, entries:[{paper_id, claim, quote, section}]}]
    agreements   [str]
    disagreements[{claim, papers:[>=2 个已提供 id], reason}]
    gaps / reusable / next_steps  [str]
    reading_note 模型自述（不能覆盖代码计算的阅读范围）

上限：维度 8 个、每维 24 条、列表 20 条、单条 2000 字符、引句 6~400 字符。
模型输出被截断或两次校验失败 ⇒ 显式报错，**不保存半份记录**。

### 3. 落库与新旧

- 存储：`data_root()/paper_syntheses.db`，表 `paper_syntheses`
  （`record_id` 主键、`set_fingerprint`、`paper_ids_json`、`record_json`、`created_at`）。
  记录不可变，重跑生成新记录。
- 集合指纹 = 各篇 `sha256(标题 + 正文)` 的排序拼接。
- 读取时逐篇重算指纹：任一篇正文变化（`stale` 标明哪几篇）
  或不可读（`读不到`）⇒ `stale=true` + 原因，不假装旧整合仍有效。
- 端点（**必须注册在 library 的贪婪详情路由之前**）：
  - `POST /api/papers/synthesis` body `{paper_ids:[...]}`
  - `GET  /api/papers/synthesis/{record_id}`
  - `GET  /api/papers/synthesis/{record_id}/export`

### 4. 界面

- 列表每行一个「选择用于整合」复选框；被选行有可见高亮；跨翻页保留选择；
- 已选 ≥2 时出现「整合选中」（本地也守 2~6 篇上限，不只靠后端 422）；
- 结果面板显示：每篇阅读范围、逐条引句 ✅/⚠️、总体对比、各维度、
  共识、分歧、证据缺口、可复用点、下一步、stale 警告、导出 Markdown；
- 模型输出全部经 `esc()` 渲染；清空按钮同时清掉选择、旧结果与在途请求。

## 不做什么

- 不做「全库自动两两整合」（模型成本与上下文预算不允许；按需生成）；
- 不把整合结果当质量评分、真实性认证或统计结论；
- 不替代 `paper_review`（单篇审稿）与 `paper_digest`（单篇解读）。

## 验证

- `tests/app/backend/test_paper_synthesis.py`（16 条）：输入 2~6 篇校验、
  预算按篇分配、逐篇引句核验（命中/未命中）、幽灵论文判失败、分歧至少两篇、
  模型不可用、无效 JSON、截断、3 篇路径、stale、导出、提示词、路由顺序、
  HTTP 创建/读取/导出/422/404。
- `app/frontend/tests/paper_synthesis_ui.test.mjs`（11 条）：多选入口、
  三个动作接线、POST 端点与 paper_ids、超时、URL、逐篇范围与核验、
  共识/分歧/缺口渲染、转义、上限守卫、清空、stale。

## 已知限制

- 总预算 24,000 字符除以篇数：6 篇时每篇约 4,000 字符，只能覆盖正文骨架；
  逐篇 `selected_ratio` 会如实显示，不能当作「读完全文」；
- 引句核验只证明出处，不证明论文结论正确、数值无误或实验可复现；
- 共识/分歧由单次模型调用给出，未做多模型投票或人工校准。
