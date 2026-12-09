"""Zotero PDF 导入的判据。

**核心风险**：`indexer/pipeline.index_pdf` 对 papers 表用 `INSERT OR REPLACE`，
而 Zotero 里有 7 篇**已由官方 proceedings / arXiv 入库**（带 `venue_status`、
`published`、`doi`）。直接灌会把 meta_json 整个换成 `{} + index_*`，
把这些查了 18131 篇才写出来的字段**全冲掉**。

⇒ 已入库的必须走「只补正文块 + pdf_path」的旁路，且 meta_json **只增不改**。
"""
import sqlite3

import pytest

from scripts.papers import import_zotero_pdfs as z


@pytest.fixture
def conn():
    c = sqlite3.connect(":memory:")
    c.executescript("""
        CREATE TABLE papers (id TEXT PRIMARY KEY, title TEXT, abstract TEXT,
            pdf_path TEXT, source TEXT, meta_json TEXT);
        CREATE TABLE chunks (id INTEGER PRIMARY KEY, paper_id TEXT, seq INTEGER,
            text TEXT, section TEXT, tokens INTEGER);
        CREATE TABLE chunks_fts (text TEXT, chunk_id INTEGER, paper_id TEXT);
    """)
    return c


# ---------- 标题匹配 ----------

def test_norm_title_collapses_whitespace_and_case():
    assert z.norm_title("  A  Study\tOf  RL ") == z.norm_title("a study of rl")


def test_existing_hit_is_detected(conn):
    con = conn
    con.execute("INSERT INTO papers VALUES ('acl:x1','Compositional Steering of LLMs with Tokens',"
                "'abs',NULL,'official_proceedings','{}')")
    con.execute("INSERT INTO papers VALUES ('acl:x2','How Controllable Are LLMs',"
                "'abs',NULL,'official_proceedings','{}')")
    idx = z.build_index(con)
    hits = z.find_existing(idx, "Compositional Steering of LLMs with Tokens")
    assert hits == ["acl:x1"], f"应命中 acl:x1，实得 {hits}"


def test_no_false_hit_for_similar_prefix(conn):
    """⚠ 退化匹配（互为前缀）不能把不同论文判成同一篇。"""
    con = conn
    con.execute("INSERT INTO papers VALUES ('p1','Abstraction Agent for Robotics',"
                "'a',NULL,'x','{}')")
    idx = z.build_index(con)
    # 'Abstraction Agent' 是 'Abstraction Agent for Robotics' 的前缀
    assert z.find_existing(idx, "Abstraction Agent") == ["p1"]
    assert z.find_existing(idx, "Totally Different Paper") == []


# ---------- meta_json 只增不改 ----------

def test_merge_does_not_clobber_existing_fields(conn):
    con = conn
    con.execute("INSERT INTO papers VALUES ('pmlr:t1','T',"
                "'abs',NULL,'official_proceedings',"
                "'{\"venue_status\":{\"level\":\"accepted\",\"venue\":\"ICML 2026\"},"
                "\"published\":\"2026\"}')")
    import json
    added = z._merge_meta(con, 'pmlr:t1', {
        "title_source": "pdf_meta",      # 新键
        "authors": ["A", "B"],           # 新键
        "published": "1999",             # ⚠ 已有键，不得覆盖
        "venue_status": {"level": "junk"},  # ⚠ 已有键，不得覆盖
    })
    m = json.loads(con.execute("SELECT meta_json FROM papers WHERE id='pmlr:t1'").fetchone()[0])
    assert m["venue_status"]["venue"] == "ICML 2026", "已有 venue_status 被覆盖了"
    assert m["published"] == "2026", "已有 published 被覆盖了"
    assert m["title_source"] == "pdf_meta" and m["authors"] == ["A", "B"], "新键没写进去"
    assert added == {"title_source", "authors"}, f"added 应只含新键，实得 {added}"


def test_merge_survives_corrupt_meta_json(conn):
    """meta_json 是坏 JSON 时不能抛异常，要能恢复成 dict。"""
    con = conn
    con.execute("INSERT INTO papers VALUES ('p1','T','a',NULL,'x','{not json')")
    added = z._merge_meta(con, 'p1', {"authors": ["A"]})
    assert "authors" in added
    import json
    m = json.loads(con.execute("SELECT meta_json FROM papers WHERE id='p1'").fetchone()[0])
    assert m["authors"] == ["A"]


# ---------- 补正文块 ----------

def test_chunks_only_does_not_touch_identity_columns(conn):
    """补正文块**不得**动 papers 表的身份列（source / title / abstract）。"""
    con = conn
    con.execute("INSERT INTO papers VALUES ('pmlr:t1','Original Title','orig abs',"
                "NULL,'official_proceedings','{}')")
    n, err = z._index_chunks_only(con, 'pmlr:t1', "Intro\n\nbody text here " * 200, "/x/y.pdf")
    row = con.execute("SELECT title, abstract, source, pdf_path FROM papers "
                      "WHERE id='pmlr:t1'").fetchone()
    assert row[0] == "Original Title", "title 被改了"
    assert row[1] == "orig abs", "abstract 被改了"
    assert row[2] == "official_proceedings", "source 被改了"
    assert row[3] == "/x/y.pdf", "pdf_path 应被写入"
    assert n > 0 and err is None


def test_chunks_only_is_idempotent(conn):
    """重复跑同一篇不应让块数翻倍（先删后建）。"""
    con = conn
    con.execute("INSERT INTO papers VALUES ('p1','T','a',NULL,'x','{}')")
    text = "Sec\n\n" + "lorem ipsum dolor " * 300
    n1, _ = z._index_chunks_only(con, 'p1', text, "/a.pdf")
    n2, _ = z._index_chunks_only(con, 'p1', text, "/a.pdf")
    cnt = con.execute("SELECT COUNT(*) FROM chunks WHERE paper_id='p1'").fetchone()[0]
    fts = con.execute("SELECT COUNT(*) FROM chunks_fts WHERE paper_id='p1'").fetchone()[0]
    assert n1 == n2 == cnt, f"块数应稳定：n1={n1} n2={n2} 表里={cnt}"
    assert fts == cnt, f"chunks_fts 应与 chunks 同步：{fts} vs {cnt}"


def test_chunks_only_clears_stale_blocks_when_no_text_layer(conn):
    """0 块时要清掉旧块（否则换扫描件后检索命中的是已不存在的内容）。"""
    con = conn
    con.execute("INSERT INTO papers VALUES ('p1','T','a','/a.pdf','x','{}')")
    con.execute("INSERT INTO chunks (paper_id,seq,text,section,tokens) VALUES ('p1',0,'old',NULL,1)")
    con.execute("INSERT INTO chunks_fts VALUES ('old',1,'p1')")
    n, err = z._index_chunks_only(con, 'p1', "", "/a.pdf")
    assert n == 0 and err == "no_text_layer"
    assert con.execute("SELECT COUNT(*) FROM chunks WHERE paper_id='p1'").fetchone()[0] == 0
    assert con.execute("SELECT COUNT(*) FROM chunks_fts WHERE paper_id='p1'").fetchone()[0] == 0


def test_chunks_use_pipeline_shape(conn):
    """⚠ 补的块形状必须与 `index_pdf` 一致：`(seq, section, text)` 三元组
    + FTS 过 `cjk_segment`。口径不一致**不报错**，只是检索行为不同。"""
    con = conn
    con.execute("INSERT INTO papers VALUES ('p1','T','a',NULL,'x','{}')")
    from indexer.search import cjk_segment
    z._index_chunks_only(con, 'p1',
                         "研究动机：x。方法：y。\n\n结果：z。" * 120, "/a.pdf")
    rows = con.execute("SELECT seq, section, text FROM chunks WHERE paper_id='p1'").fetchall()
    assert rows, "应有块"
    seqs = [r[0] for r in rows]
    assert seqs == sorted(seqs), "seq 应有序"
    fts = con.execute("SELECT text FROM chunks_fts WHERE paper_id='p1'").fetchall()
    assert fts, "chunks_fts 应有条目"
    # FTS 文本应是 cjk_segment 后的形态（按字切分），不是原文
    assert any(len(f[0]) != len(r[2]) for f, r in zip(fts, rows)), \
        "FTS 文本未过 cjk_segment"
