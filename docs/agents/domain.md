# Domain docs

**布局：single-context** —— 一个 `CONTEXT.md` + `docs/adr/` 都在仓库根目录。

（探查确认：本仓库无 `pnpm-workspace.yaml`、无 `packages/*`，是单上下文项目。）

## 消费规则

### 读 CONTEXT.md 的时机

- 改动某个领域的**数据契约**之前（`meta_json` 的键、papers 表的列、检索腿的定义）
- 引入新的领域概念或术语之前
- 不确定一个字段该放哪、该由谁读的时候

### 写 CONTEXT.md 的时机

- 新增/重命名 `meta_json` 的键
- 新增检索腿（`fts` / `meta` / `ref` / `vector` …）或改它们的融合方式
- 新增对外 API 的请求参数

**不要**把实现细节、函数签名、临时笔记写进去 —— 那些属于代码注释与 ADR。

### ADR（`docs/adr/`）

写 ADR 的判据：**决策会让人在不知情的情况下做出相反的选择**。

本项目已发生过的典型：

- `meta_json.venue_status` 为什么是三级（accepted/mentioned/unknown）而不是二元
- `sort=date` 为什么用 `substr(pub,1,4)` 而不是 `date(pub)`
- 为什么官方 proceedings 与 arXiv 扫描的数据要分开记 `list_source`

文件名：`NNNN-short-slug.md`，H1 写标题，正文分 Context / Decision / Consequences。

## 与 CLAUDE.md 的关系

`CLAUDE.md` 是**项目宪法**（工作方式、约定、已知失效）。
`CONTEXT.md` 是**领域词汇表与数据契约**。两者不重复：前者说「怎么做事」，后者说「东西叫什么、长什么样」。