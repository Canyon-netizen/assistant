"""论文库 Schema（G2）：SQLite 表结构 + embedding 字段。

表结构：
- papers: 论文主表
- authors: 作者表
- paper_authors: 论文-作者多对多
- chunks: 文本块
- embeddings: 向量存储
- retrieval_log: 检索日志
- chunks_fts: FTS5 全文索引
"""
from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional

_HERE = Path(__file__).resolve().parent
SCHEMA_SQL = """
-- 论文主表
CREATE TABLE IF NOT EXISTS papers (
    id            TEXT PRIMARY KEY,
    title         TEXT NOT NULL,
    abstract      TEXT,
    year          INTEGER,
    venue         TEXT,
    url           TEXT,
    pdf_path      TEXT,
    citation_count INTEGER DEFAULT 0,
    source        TEXT DEFAULT 'arxiv',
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

-- 向量（维度由 embedding 模型决定）
CREATE TABLE IF NOT EXISTS embeddings (
    chunk_id   INTEGER PRIMARY KEY REFERENCES chunks(id) ON DELETE CASCADE,
    dim        INTEGER NOT NULL,
    vector     BLOB NOT NULL,
    model      TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_embeddings_model ON embeddings(model);

-- 检索日志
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
-- ⚠⚠ **本仓有两份 schema**（`db/schema.sql` 与本文件），**必须同步** ——
-- 2026-10-03 实测踩过：`papers_fts` 只加进 Python 那份，
-- `db.connect` 建出来的库根本没有那张表 ⇒ 一导入就崩。
-- ⚠ 改这里 ⇒ **同时改 `db/schema.sql`**。
--
-- 原来这里是普通 FTS5 表 ⇒ 它**自己存了一份正文**
-- （真库 `chunks_fts_content` = **1,473.7 MiB**），与 `chunks.text`
-- **几乎逐块相同** ⇒ **纯副本**。
-- `content='chunks', content_rowid='id'` ⇒ FTS **不存正文**
-- ⇒ 实测省 **40.8%**（真实切片 30,000 块），折算全库 **≈ 1,474 MiB**，
-- MATCH 命中集合**逐条一致**、延迟**无差异**。
--
-- ⚠⚠ 承重约定：① `rowid` == `chunks.id` == `chunk_id`（迁移时对齐）
-- ② **删 `chunks` 必须先删索引**（反序 ⇒ 留下**索引残骸** ⇒ 命中数虚高）
--
-- ⚠ `chunk_id` 列**保留**（它映射到 `chunks.chunk_id` 那个**虚拟生成列**
-- ⇒ 恒等于 `id`、零维护、不占空间）
-- ⇒ 写入语句的形状**两种建法一样** ⇒ 20+ 处既有代码与测试夹具零改动。
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
    text, chunk_id UNINDEXED, paper_id UNINDEXED,
    content='chunks', content_rowid='id',
    tokenize = 'unicode61'
);

-- papers_fts: 标题 + 摘要的**独立**全文索引（检索的第三条腿）
--
-- ## 为什么必须有它
-- `chunks_fts` **只有 `text` 一列**，而 `papers` 表里 837/837 有标题、
-- 833/837 有摘要 —— 标题和摘要**一个字都进不了索引**。
-- BM25 只能按正文块排序，于是「正文里顺带提了一次 attention mechanism
-- 的论文」必然排得比「标题就叫 Attention Is All You Need 的论文」高。
--
-- 真库实测（同一查询 "attention mechanism"）：
--     只有 chunks_fts     RING / Otter(下棋) / RL(交通信号灯)   ← 全错
--     加上 papers_fts      **Attention Is All You Need** / Focus Is All You Need
--
-- ## 为什么是**独立表**而不是给 chunks_fts 加列
-- 加列意味着 51958 个 chunk 每个都要**重复存**一遍标题+摘要
-- ⇒ DB 体积翻倍、重建要几分钟。独立表只有 **837 行**、毫秒级建好、
-- 不动现有大表。代价是检索时多一条腿 —— 这正是我们要的。
--
-- ## 为什么用「显式重建」而不是触发器（试过，两个独立的坑）
--   1. `papers.id` 是 TEXT 主键、rowid 自增 ⇒ `INSERT OR REPLACE` 给新行
--      **换一个 rowid**；而 SQLite 的 REPLACE **不触发 DELETE/UPDATE 触发器**
--      （内部是「删旧行+插新行」，只有 INSERT 那步发触发器）⇒ 按 rowid 关联
--      必然留孤儿（实测行数 2→3，旧标题里的词仍查得到）。
--   2. 修好关联键之后还有第二个坑：**SQL 触发器调不到 Python 的
--      `cjk_segment`**。中文标题/摘要必须与查询侧用同一套按字分段
--      （unicode61 把连续汉字当**一个** token，不分段则中文检索直接失效）。
--      要在触发器里分段就得 `create_function` 注册，而**每条写连接都得注册**
--      —— 那正是「靠约定」的漂移源。
-- ⇒ 改为**显式重建**：重建在 Python 侧过分段，一次 837 行、毫秒级。
--   代价是老库要跑一次；换来的是**不在查询时偷偷写库**。
CREATE VIRTUAL TABLE IF NOT EXISTS papers_fts USING fts5(
    title, abstract, paper_id UNINDEXED,
    tokenize = 'unicode61'
);

"""


def rebuild_papers_fts(conn: sqlite3.Connection) -> int:
    """全量重建 `papers_fts`，返回行数。

    ## 谁需要它
    老库（在本表加进来之前建的）跑一次即可。

    ## 为什么不自动跑
    这是**显式的、会改写索引的动作**，不该在每次查询或每次启动时偷偷做。
    """
    # ⚠⚠ 中文必须与查询侧用**同一套分段**（`indexer.search.cjk_segment`）。
    #   FTS5 的 unicode61 把连续汉字当**一个** token；不分段时
    #   「注意力机制」在标题里就只是一个 5 字长 token，
    #   而查询侧发的是 `"注 意 力 机 制"`（逐字加引号）⇒ **中文一条都搜不到**。
    #   这与 `chunks_fts` 的写入路径是同一个坑（写入侧不分词、查询侧按短语查，
    #   两边对不上就静默命中 0 条）。
    #   ⚠ 惰性导入：`indexer.pipeline` 会 import 本模块，顶层导入会成环
    #   （`db/dpr_source.py` 也是这么绕的）。
    from indexer.search import cjk_segment
    rows = conn.execute(
        "SELECT id, COALESCE(title,''), COALESCE(abstract,'') FROM papers"
    ).fetchall()
    conn.execute("DELETE FROM papers_fts")
    conn.executemany(
        "INSERT INTO papers_fts (title, abstract, paper_id) VALUES (?,?,?)",
        [(cjk_segment(t), cjk_segment(a), pid) for pid, t, a in rows])
    conn.commit()
    return int(conn.execute("SELECT count(*) FROM papers_fts").fetchone()[0])


def upsert_paper_meta_fts(conn: sqlite3.Connection, paper_id: str,
                          title: str, abstract: str) -> bool:
    """把**一篇**论文写进 `papers_fts`（增量 upsert）。成功返回 True。

    ## 为什么不能只有 `rebuild_papers_fts`
    全仓往这张表写的出口**只有那一个全量重建**（实测 grep：写 `papers_fts`
    的 INSERT 只在 rebuild 里）。于是用户跑过一次重建之后，**之后每导入
    一篇新论文，标题/摘要这条腿就又缺一篇** —— 与「索引建好了但新的进不来」
    是同一族失效，而且没有任何东西会报它。

    ## 表不存在时怎么办：**显式降级，不崩**
    这张表是 2026-10-02 才加的，老库里没有（实测真库就是）。
    少一条可选索引不该让整篇论文导入失败 —— 但也**不许静默跳过**：
    打印一行「检索会退化成只查正文」+ 重建命令。界面上同一件事由
    `PaperRetriever.index_status()` 的 `meta_fts` 字段披露。
    """
    # 与 rebuild 同一个坑：写入侧必须与查询侧共用同一套中文分段，
    # 否则 unicode61 把连续汉字当一个 token，中文标题一条都搜不到。
    from indexer.search import cjk_segment
    try:
        stale = conn.execute(
            "SELECT rowid FROM papers_fts WHERE paper_id = ?", (paper_id,)).fetchall()
    except sqlite3.OperationalError as e:
        if "no such table" not in str(e):
            raise
        print("⚠️ papers_fts 不存在（%s）：这篇的标题/摘要没进索引，"
              "检索会退化成只查正文。重建：python3 -m scripts.papers.rebuild_meta_fts" % e)
        return False
    for (rid,) in stale:
        conn.execute("DELETE FROM papers_fts WHERE rowid = ?", (rid,))
    conn.execute(
        "INSERT INTO papers_fts (title, abstract, paper_id) VALUES (?,?,?)",
        (cjk_segment(title or ""), cjk_segment(abstract or ""), paper_id))
    return True


def papers_fts_is_stale(conn: sqlite3.Connection) -> bool:
    """`papers_fts` 是否缺建、与 `papers` 行数不一致、或**内容落后**。

    ⚠⚠⚠ 第一版**只比行数**。2026-10-06 补完 6546 篇摘要后跑重建脚本，
      它打印「重建前：**已是最新**」——
      而当时索引里 `abstract` 列只有 **2939** 行非空，库里已经有 **9485**
      篇带摘要。**行数 18142 == 18142 完全对得上，内容却是 12 小时前的。**
      ⇒「行数对」根本不是内容新鲜的证据。

    ⇒ 现在多比一项**内容证据**：两边「`abstract` 非空」的篇数。
      这不是内容哈希（那要全表扫），但足以抓住「补了摘要没重建」这一类 ——
      而那正是补摘要流程里最常发生、也最伤的一种：
      库里有内容、界面搜不到，而所有行数检查都是绿的。

    ⚠ **仍然查不出的**（已知边界，别让下一个人误以为它万能）：
      标题被**就地改写**、或同一篇的摘要被换成另一个长度相同的摘要。
      要抓那些得比对内容摘要值，代价是全表扫。
    """
    try:
        n_fts = int(conn.execute("SELECT count(*) FROM papers_fts").fetchone()[0])
    except sqlite3.Error:
        return True                      # 表根本不存在 ⇒ 一定需要重建
    n_papers = int(conn.execute("SELECT count(*) FROM papers").fetchone()[0])
    if n_fts != n_papers:
        return True
    # ⚠ 内容证据：补了摘要却没重建时，行数照样对得上 —— 这一项才抓得住
    try:
        n_fts_ab = int(conn.execute(
            "SELECT count(*) FROM papers_fts "
            "WHERE trim(coalesce(abstract,'')) <> ''").fetchone()[0])
        n_papers_ab = int(conn.execute(
            "SELECT count(*) FROM papers "
            "WHERE trim(coalesce(abstract,'')) <> ''").fetchone()[0])
    except sqlite3.Error:
        return True
    return n_fts_ab != n_papers_ab


def get_schema_sql() -> str:
    """返回完整 schema SQL。"""
    return SCHEMA_SQL


def init_db(conn: sqlite3.Connection) -> None:
    """初始化数据库表结构。"""
    conn.executescript(SCHEMA_SQL)
    conn.commit()


def create_connection(db_path: str = ":memory:") -> sqlite3.Connection:
    """创建数据库连接（默认内存库）。"""
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    init_db(conn)
    return conn


def insert_paper(conn: sqlite3.Connection, paper: Dict[str, Any]) -> None:
    """插入或更新论文（ON CONFLICT DO UPDATE 避免触发 ON DELETE CASCADE 误删 chunks）。"""
    conn.execute("""
        INSERT INTO papers
        (id, title, abstract, year, venue, url, pdf_path, citation_count, source)
        VALUES (?,?,?,?,?,?,?,?,?)
        ON CONFLICT(id) DO UPDATE SET
            title = excluded.title,
            abstract = excluded.abstract,
            year = excluded.year,
            venue = excluded.venue,
            url = excluded.url,
            pdf_path = excluded.pdf_path,
            citation_count = excluded.citation_count,
            source = excluded.source
    """, (
        paper.get("id"), paper.get("title"), paper.get("abstract"),
        paper.get("year"), paper.get("venue"), paper.get("url"),
        paper.get("pdf_path"), paper.get("citation_count", 0),
        paper.get("source", "arxiv")
    ))
    conn.commit()


def insert_chunk(conn: sqlite3.Connection, paper_id: str, seq: int,
                text: str, section: str = "", tokens: int = 0) -> int:
    """插入文本块，返回 chunk_id。"""
    cur = conn.execute("""
        INSERT INTO chunks (paper_id, seq, text, section, tokens)
        VALUES (?,?,?,?,?)
    """, (paper_id, seq, text, section, tokens))
    return cur.lastrowid


def insert_embedding(conn: sqlite3.Connection, chunk_id: int, vector: bytes,
                    dim: int, model: str) -> None:
    """插入向量。"""
    conn.execute("""
        INSERT INTO embeddings (chunk_id, dim, vector, model)
        VALUES (?,?,?,?)
    """, (chunk_id, dim, vector, model))
    conn.commit()


def search_by_text(conn: sqlite3.Connection, query: str, limit: int = 5) -> List[Dict]:
    """FTS5 全文搜索。"""
    cur = conn.execute("""
        SELECT c.id, c.paper_id, c.text, c.section,
               bm25(chunks_fts) as rank
        FROM chunks_fts
        JOIN chunks c ON chunks_fts.rowid = c.id
        WHERE chunks_fts MATCH ?
        ORDER BY rank
        LIMIT ?
    """, (query, limit))
    return [
        {"id": r[0], "paper_id": r[1], "text": r[2], "section": r[3], "rank": r[4]}
        for r in cur.fetchall()
    ]


def get_paper_count(conn: sqlite3.Connection) -> int:
    """获取论文总数。"""
    cur = conn.execute("SELECT COUNT(*) FROM papers")
    return cur.fetchone()[0]


def get_chunk_count(conn: sqlite3.Connection) -> int:
    """获取 chunk 总数。"""
    cur = conn.execute("SELECT COUNT(*) FROM chunks")
    return cur.fetchone()[0]


if __name__ == "__main__":
    # 测试
    conn = create_connection()
    print(f"数据库初始化成功，论文数: {get_paper_count(conn)}")
