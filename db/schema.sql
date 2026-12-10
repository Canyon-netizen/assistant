PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

-- 论文主表
CREATE TABLE IF NOT EXISTS papers (
    id            TEXT PRIMARY KEY,          -- arxiv_id / doi / sha256(pdf) 前16
    title         TEXT NOT NULL,
    abstract      TEXT,
    year          INTEGER,
    venue         TEXT,                      -- 会议/期刊
    url           TEXT,
    pdf_path      TEXT,                      -- 相对 workspace/papers 的路径（可空=仅元数据）
    citation_count INTEGER DEFAULT 0,
    source        TEXT DEFAULT 'arxiv',      -- arxiv / dpr / manual / oa
    added_at      TEXT DEFAULT (datetime('now')),
    meta_json     TEXT DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_papers_year ON papers(year);
CREATE INDEX IF NOT EXISTS idx_papers_venue ON papers(venue);

-- 作者（多对多）
CREATE TABLE IF NOT EXISTS authors (
    id   INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT UNIQUE NOT NULL
);
CREATE TABLE IF NOT EXISTS paper_authors (
    paper_id  TEXT REFERENCES papers(id) ON DELETE CASCADE,
    author_id INTEGER REFERENCES authors(id),
    position  INTEGER,
    PRIMARY KEY (paper_id, author_id)
);

-- 文本块（chunk 后供检索）
--
-- ⚠⚠ 2026-10-20：多了 `chunk_id` 这一列（**虚拟生成列**）。
--
-- 为什么要有它：external content 形状的 `chunks_fts` 声明了
-- `chunk_id UNINDEXED`，而 FTS5 要求**所有列都能在内容表里按名字找到**
-- ⇒ `chunks` 必须真的有一列叫 `chunk_id`。
--
-- ⚖⚠ **为什么是 GENERATED ALWAYS AS (id) VIRTUAL 而不是普通列**：
-- 普通列要**每次插入都手动填**，填错就与 `id` 漂移 ⇒ 索引里那一列
-- 指向别的块 ⇒ 「精确命中」标签挂错 ⇒ **比慢严重得多**。
-- ⇒ 生成列**恒等于 id**、**零维护**、**不占空间**（VIRTUAL 不存）。
-- ⇒ 存量库用 `ALTER TABLE chunks ADD COLUMN chunk_id INTEGER
--    GENERATED ALWAYS AS (id) VIRTUAL` 补（不重写表，秒级）。
CREATE TABLE IF NOT EXISTS chunks (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    paper_id   TEXT REFERENCES papers(id) ON DELETE CASCADE,
    seq        INTEGER,
    text       TEXT NOT NULL,
    section    TEXT,
    tokens     INTEGER,
    chunk_id   INTEGER GENERATED ALWAYS AS (id) VIRTUAL
);
CREATE INDEX IF NOT EXISTS idx_chunks_paper ON chunks(paper_id);

-- Content grade is tied to the current indexed blocks. Writers record it after
-- the blocks are stored. Any later change to their text or membership clears it.
CREATE TABLE IF NOT EXISTS paper_index_content (
    paper_id TEXT PRIMARY KEY REFERENCES papers(id) ON DELETE CASCADE,
    grade    TEXT NOT NULL CHECK (grade IN ('body', 'abstract_only', 'none'))
);

CREATE TRIGGER IF NOT EXISTS paper_index_content_chunks_insert
AFTER INSERT ON chunks
BEGIN
    DELETE FROM paper_index_content WHERE paper_id = NEW.paper_id;
END;

CREATE TRIGGER IF NOT EXISTS paper_index_content_chunks_delete
AFTER DELETE ON chunks
BEGIN
    DELETE FROM paper_index_content WHERE paper_id = OLD.paper_id;
END;

CREATE TRIGGER IF NOT EXISTS paper_index_content_chunks_update
AFTER UPDATE OF id, paper_id, text ON chunks
BEGIN
    DELETE FROM paper_index_content WHERE paper_id IN (OLD.paper_id, NEW.paper_id);
END;


-- 向量（维度由 embedding 选型决定，示例 1024=bge-m3）
CREATE TABLE IF NOT EXISTS embeddings (
    chunk_id   INTEGER PRIMARY KEY REFERENCES chunks(id) ON DELETE CASCADE,
    dim        INTEGER NOT NULL,
    vector     BLOB NOT NULL,                -- float32 packed
    model      TEXT NOT NULL                 -- 记录来源模型（换模型=重建）
);
CREATE INDEX IF NOT EXISTS idx_embeddings_model ON embeddings(model);

-- 检索日志（供 C4 反馈学习）
CREATE TABLE IF NOT EXISTS retrieval_log (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    ts         TEXT DEFAULT (datetime('now')),
    query      TEXT,
    result_ids TEXT,
    clicked    TEXT,
    session_id TEXT
);

-- FTS5 全文索引
--
-- ⚠⚠ 2026-10-20：**external content**（正文不再存第二份）
--
-- 原来这里是普通 FTS5 表 ⇒ 它**自己存了一份正文**
-- （真库 `chunks_fts_content` = **1,473.7 MiB**），
-- 而那份正文与 `chunks.text` **几乎逐块相同**
-- （1,181.5 B/块 vs 1,182.4 B/块）⇒ **纯副本**。
--
-- `content='chunks', content_rowid='id'` ⇒ FTS **不存正文**，
-- 正文从 `chunks` 取 ⇒ 实测省 **40.8%**（真实切片 30,000 块），
-- 折算全库 **≈ 1,474 MiB = 全库 24%**，
-- 且 MATCH 命中集合**逐条一致**、查询延迟**无差异**。
--
-- ⚠⚠ **两个承重的约定**：
-- ① `rowid` == `chunks.id` == `chunk_id`
--    ⇒ 迁移脚本会**一并对齐**（`scripts/align_fts_rowids.py --external-content`），
--    且写入路径显式给 `rowid`。
-- ② **删 `chunks` 必须先删索引** ⇒ 顺序反了直接
--    `database disk image is malformed`。
--    ⇒ 所有删块路径都走 `db.fts_shape.fts_delete_paper()`。
--
-- ⚠ `chunk_id` 列**保留**（它映射到 `chunks.chunk_id` 那个生成列）
-- ⇒ 写入语句的形状**两种建法一样** ⇒ 20+ 处既有代码与测试夹具零改动。
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
    text, chunk_id UNINDEXED, paper_id UNINDEXED,
    content='chunks', content_rowid='id',
    tokenize = 'unicode61'
);

-- 标题/摘要索引（检索的第三条腿）
--
-- ⚠⚠ 本仓有**两份 schema**：`db/schema.sql`（`db.connect` 用的）与
--   `db/indexer/paper_schema.py:SCHEMA_SQL`（`init_db` / `create_connection`
--   用的）。两份必须同步 —— 2026-10-03 实测踩过：`papers_fts` 只加进了
--   Python 那份，于是 `db.connect` 建出来的库**根本没有这张表**，
--   而 `indexer.pipeline`（CLI / onboarding 都走 `db.connect`）一导入
--   就 `no such table: papers_fts` 崩掉。
--   加任何表时**两份都要加**（`tests/indexer/test_zero_chunk_is_not_success.py`
--   里有一条判据专门盯这个：走 `db.connect` 新建的库必须有这张表）。
--
--   为什么必须是独立表而不是给 chunks_fts 加列：chunks_fts 只有 `text`
--   一列，而 papers 表 837/837 有标题、833/837 有摘要 —— 标题和摘要
--   一个字都进不了索引，于是「正文里顺带提了一次 attention mechanism
--   的论文」必然排得比「标题就叫 Attention Is All You Need 的论文」高
--   （真库实测：同一查询 top1 从 RING 变成 Attention Is All You Need）。
--   加列则要把标题摘要重复存进 51958 个 chunk，体积翻倍。
CREATE VIRTUAL TABLE IF NOT EXISTS papers_fts USING fts5(
    title, abstract, paper_id UNINDEXED,
    tokenize = 'unicode61'
);
