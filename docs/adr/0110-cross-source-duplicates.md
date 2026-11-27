# ADR-0110：跨源重复检测（只读提示，不自动删除）

- 状态：已采纳（2026-10-18）
- 相关：ADR-0108（PDF 上传撞库）· ADR-0109（入库后处理）· `scripts/dedupe_arxiv.py`
- 代码：`app/backend/paper_duplicates.py` · `app/frontend/js/papers.js`

## 背景

审计（`.runtime/audit-collection.md` §2.2，2026-10-17）实测真库：

- **13 组同基 arXiv id 重复**（如 `2305.16291` 与 `2305.16291v2` 各占一行）；
- **717 组 arxiv ↔ official_proceedings 同题两行**；
- `scripts/dedupe_arxiv.py` 默认 dry-run，且全仓**没有让用户看见重复的入口**。

重复本身不会让检索报错，但会让「库里 1.8 万篇」这个数虚高，也让同一篇论文
的 chunks/向量分成两份。删除/合并是破坏性动作，不应由检测逻辑顺手做。

## 决策

### 1. 只读检测，两条款式

新增 `GET /api/papers/duplicates?limit=200`（limit 1..500，默认 200）：

| kind | 判据 | 说明 |
|---|---|---|
| `same_arxiv_base` | 主键匹配 `^(arxiv:)?\d{4}\.\d{4,5}(v\d+)?$` 后取基号 | 同基号的版本/前缀重复 |
| `cross_source_title` | 标题归一化（压空白+小写+前 60 字符，与 ADR-0108 同口径）相同，且 **source 至少两种** | 跨来源同题；同源同题**不报**（更可能是版本记录） |

- 数据库以 SQLite **read-only URI** 打开；只有 SELECT，不建表、不写台账；
- 同一组 id 集合若同时命中两款，只报先命中的 `same_arxiv_base`；
- 返回 `groups/total_groups/scanned_papers/truncated` 与固定提示
  「仅提示，不自动删除；合并或删除需人工确认后另走脚本」；
- 检测失败返回结构化 `status=error`，不删/不改任何行。

### 2. 界面

- 论文库工具栏新增「查重复」，点开才发请求（默认隐藏，不拖慢首屏）；
- 面板列出组：同基 arXiv 号 / 跨来源同题，每组列出论文标题、来源、年份；
- 点标题走正常论文详情；**论文 id 不进 HTML**，列表只带组/篇下标，
  点击时从数据里取真实 id（沿用 papers.js 的防注入纪律）；
- 文案明确「仅提示，不自动删除」「合并或删除需人工确认」。

### 3. 路由顺序

`/api/papers/duplicates` 必须注册在 library 贪婪 `/api/papers/{paper_id:path}`
之前，否则会被吞成 `paper_id="duplicates"`（与 digest/synthesis/import 同一纪律）。

## 不做什么

- 不自动删除、不自动合并、不改 chunks/向量；
- 不在列表页对每篇都做重复标记（N 次查询，代价大且信息价值低）；
- 不覆盖「同源同题」：那可能是同一来源的版本记录，本入口承诺的是跨源；
- 不把 `truncated` 藏起来：749 组时只说「共 749 组」会让人以为全在屏幕上。

## 验证

- `tests/app/backend/test_paper_duplicates.py`（9 条）：同基号、跨源同题、
  同源同题不报、互异不报、limit/truncated、只读不写、空库/缺库、
  HTTP 与路由顺序、检测失败不删行；
- `app/frontend/tests/paper_duplicates_ui.test.mjs`（5 条）：入口与默认隐藏、
  只读 GET、提示语义、两种分组、id 不进 HTML；
- 真库冒烟：18870 篇 → 749 组（limit=5 时 truncated=true），路由在贪婪路由之前。

## 已知限制

- 标题只取前 60 字符归一化，极少数同前缀不同论文会误报（只提示，不动作）；
- 真库 749 组 > 审计时的 730，说明检测口径略宽（同基号 13 + 跨源 717 是审计
  当时口径）；差额来自后来新增入库与同基号分支，属预期；
- 没有「忽略这一组」的持久化（每次重新检测仍会出现），避免引入需清理的状态。
