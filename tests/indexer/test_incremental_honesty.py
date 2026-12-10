#!/usr/bin/env python3
# tests/indexer/test_incremental_honesty.py
#
# 被测对象：db/indexer/incremental.py
#
# 这个文件是仓库里**第三条**论文入库路径（另两条是 indexer/pipeline.py 与
# db/dpr_source.py）。2026-10-01 逐行对照发现：另两条都做对的三件事，
# 只有它漏了 ——
#
#   1. FTS 写入没做 cjk_segment      → 中文 PDF 走这条路径索引后搜中文恒 0 条，
#                                      而 index_status() 还报 ok
#   2. embedding 失败返回**随机向量** → 随机数被标成 model='bge-m3' 存进库，
#                                      has_embeddings() 返回 True，
#                                      向量检索全程在比随机数且不报错
#   3. 重索引不删 chunks_fts          → 虚表没有外键级联，旧块变幽灵行
#   4. 切块前就写 index_hash          → 扫描件（0 chunk）永久占位、永不重试
#
# 测试模拟嵌入请求失败并运行实际的增量索引，PDF 用 fitz 生成。
"""增量索引路径的诚实性：拿不到就说拿不到，别拿假数据顶上。"""

import json
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

fitz = pytest.importorskip("fitz", reason="本机没装 PyMuPDF，造不了真 PDF")

from core import embed_limits  # noqa: E402
from indexer import search as paper_search  # noqa: E402

from db.indexer.incremental import (  # noqa: E402
    get_embedding, index_single_pdf, needs_reindex, get_schema_sql,
)


@pytest.fixture(autouse=True)
def failing_embedding_backend(monkeypatch):
    """模拟服务可识别、向量请求失败的场景。"""
    backend = embed_limits.Backend(kind="ollama", endpoint="/api/embeddings")
    monkeypatch.setattr(
        paper_search, "resolve_embed_url",
        lambda *args, **kwargs: "http://embedding.fixture.invalid",
    )
    monkeypatch.setattr(embed_limits, "detect_backend", lambda *args, **kwargs: backend)
    monkeypatch.setattr(
        embed_limits, "embed_one",
        lambda *args, **kwargs: (None, False, "fixture embedding request failed"),
    )


@pytest.fixture
def cjk_pdf(tmp_path):
    """一个真的中文 PDF（有文本层）。"""
    p = tmp_path / "cjk.pdf"
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 100), "Diffusion Controllable Generation",
                     fontsize=16, fontname="china-s")
    page.insert_text((72, 140), "本文研究扩散模型的可控生成问题。",
                     fontsize=12, fontname="china-s")
    page.insert_text((72, 170), "可控性一直难以精确控制。",
                     fontsize=12, fontname="china-s")
    doc.save(str(p))
    doc.close()
    return p


@pytest.fixture
def blank_pdf(tmp_path):
    """扫描件的样子：一页，但**没有文本层**，切不出 chunk。"""
    p = tmp_path / "blank.pdf"
    doc = fitz.open()
    doc.new_page()
    doc.save(str(p))
    doc.close()
    return p


def _fresh_db(path, shape="external"):
    """建一个新库。

    ⚖ `shape="regular"` ⇒ 把 `chunks_fts` 换成**普通形状**（自带内容副本）。
    ⚖⚠ **为什么需要这个开关**（2026-10-20 实测）：
    external content 形状下 `SELECT COUNT(*) FROM chunks_fts` 数的是
    **内容表（`chunks`）的行数** ⇒ 那个数**恒等于** chunks 的行数
    ⇒ 用它判「有没有幽灵行」**恒绿**（判据在量一个不存在的东西）。
    ⇒ 判「幽灵行」这种**只有普通形状才量得出来**的事，
    装置就得用**普通形状**造 —— 与「不对齐只存在于老库」同一条道理。
    """
    con = sqlite3.connect(str(path))
    con.executescript(get_schema_sql())
    if shape == "regular":
        con.execute("DROP TABLE IF EXISTS chunks_fts")
        con.execute("CREATE VIRTUAL TABLE chunks_fts USING fts5("
                    "text, chunk_id UNINDEXED, paper_id UNINDEXED, "
                    "tokenize = 'unicode61')")
    return con


# ── 1. embedding 拿不到就返回 None ──

def test_embedding不可用时返回None而不是随机向量():
    """嵌入请求失败时应返回 None。

    旧实现返回 `[random.random() for _ in range(EMBED_DIM)]`，
    注释写着「仅用于测试」，但它就在生产路径上。
    """
    v = get_embedding("测试文本", "bge-m3")
    assert v is None, "embedding 失败却返回了 %r" % (str(v)[:60],)


def test_embedding失败两次不会给出两个不同的假向量():
    """旧实现每次返回的随机数都不同 —— 这正是它危险的地方：
    同一段文本在两次索引里得到完全不同的向量，且都无法追溯。"""
    assert get_embedding("同一段文本", "bge-m3") is None
    assert get_embedding("同一段文本", "bge-m3") is None


# ── 2. 中文 PDF 走这条路径索引后要能搜到 ──

def test_中文PDF索引后能搜到中文(tmp_path, cjk_pdf):
    """另两条写入路径都写了 `cjk_segment(ctext)`，只有这条漏了。

    漏了的后果：中文进 FTS 时没按字分段，搜「扩散模型」恒 0 条，
    而 `index_status()` 仍然返回 ok —— 自检说可用、实际搜不出来。
    """
    db = tmp_path / "cjk.db"
    con = _fresh_db(db)
    pid, n = index_single_pdf(con, str(cjk_pdf))
    con.commit()
    try:
        assert n > 0, "中文 PDF 切不出 chunk"
        # ⚠⚠ 2026-10-20：**不能**再读 `chunks_fts.text` 看有没有分段。
        #
        # 起因：第八轮起 `chunks_fts` 是 **external content** 形状
        # ⇒ 它的 `text` 列读出来的是**内容表（`chunks`）里的原文**
        # ⇒ 原文里当然没有那些空格 ⇒ 旧断言**恒绿**（实测：它一直是绿的，
        # 而它本该证明「索引是按字分段的」）。
        # ⇒ 判据改成**问行为**：用**分段后的短语**去查，
        #    命中才说明索引是按字分段的
        #    （不分段 ⇒ 连续汉字是**一个 token** ⇒ 逐字短语查不中 ⇒ 0 条）。
        from indexer.search import cjk_segment
        短语 = '"%s"' % cjk_segment("扩散模型").strip()
        命中 = con.execute(
            "SELECT COUNT(*) FROM chunks_fts WHERE chunks_fts MATCH ?", (短语,)
        ).fetchone()[0]
        assert 命中 > 0, (
            "用分段短语 %r 查不到 ⇒ 索引里存的是**未分段的原文**"
            "（中文按字分不了段 ⇒ 搜「扩散模型」恒 0 条）" % 短语)
    finally:
        con.close()

    from indexer.search import PaperRetriever
    r = PaperRetriever(db_path=str(db), embed_model="bge-m3")
    r._embed_query = lambda q: None          # 隔离掉 ollama，只测 FTS
    for q in ("扩散模型", "可控生成"):
        assert r.retrieve(q, top_k=3), "中文查询 %r 命中 0 条" % q


def test_embedding失败时不写向量但要留痕(tmp_path, cjk_pdf):
    """没建向量这件事必须可查，否则「为什么这次没走语义检索」无从查起。"""
    db = tmp_path / "noemb.db"
    con = _fresh_db(db)
    pid, n = index_single_pdf(con, str(cjk_pdf))
    con.commit()
    try:
        assert con.execute("SELECT COUNT(*) FROM embeddings").fetchone()[0] == 0, \
            "embedding 失败却还是往 embeddings 表写了行（写进去的是随机数）"
        meta = json.loads(con.execute(
            "SELECT meta_json FROM papers WHERE id=?", (pid,)).fetchone()[0])
        assert meta.get("embedded", "").startswith("0/"), \
            "meta_json 没记 embedded 计数：%r" % meta
        assert not meta.get("embed_model"), \
            "没建向量却记了 embed_model：%r" % meta
    finally:
        con.close()


# ── 3. 重索引不许留幽灵行 ──

def test_重索引不留下幽灵FTS行(tmp_path, cjk_pdf):
    """chunks_fts 是 FTS5 虚表，**没有外键级联**。

    旧实现只删 chunks/embeddings，于是重索引后旧块留在 FTS 里。
    幽灵行会被噪音门控 `_count_fts` 一起计数，可能把真块顶过阈值整条丢弃。
    另两条路径（pipeline.py:166、dpr_source.py:454）都显式删了。
    """
    db = tmp_path / "re.db"
    # ⚠ 用**普通形状**造装置：external content 形状下
    #   `COUNT(*) FROM chunks_fts` 数的是**内容表**的行数 ⇒ 恒等于 chunks
    #   ⇒ 那个数**量不到幽灵**（判据会恒绿）。理由见 `_fresh_db` 的 docstring。
    con = _fresh_db(db, shape="regular")
    try:
        index_single_pdf(con, str(cjk_pdf))
        con.commit()
        index_single_pdf(con, str(cjk_pdf))
        con.commit()
        n_chunks = con.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        n_fts = con.execute("SELECT COUNT(*) FROM chunks_fts").fetchone()[0]
        assert n_chunks == n_fts, \
            "chunks_fts 多出 %d 行幽灵（chunks=%d / fts=%d）" % (
                n_fts - n_chunks, n_chunks, n_fts)
    finally:
        con.close()


# ── 4. 切不出 chunk 必须留痕且可重试 ──

def test_扫描件不记index_hash以便重试(tmp_path, blank_pdf):
    """原来 index_hash 是**切块之前**写进 papers 的，而 0 chunk 时直接
    `return pid, 0` —— 于是 needs_reindex() 永远返回 False。

    扫描件（没有文本层，最常见的 0 chunk 成因）就永久占着位置：
    不可搜、**不算失败**、再也不重试。
    """
    db = tmp_path / "blank.db"
    con = _fresh_db(db)
    try:
        pid, n = index_single_pdf(con, str(blank_pdf))
        con.commit()
        assert n == 0
        meta = json.loads(con.execute(
            "SELECT meta_json FROM papers WHERE id=?", (pid,)).fetchone()[0])
        assert "index_hash" not in meta, \
            "0 chunk 却记了 index_hash -> 再也不会重试：%r" % meta
        assert meta.get("index_failed"), "没写失败原因：%r" % meta
        assert needs_reindex(con, pid, str(blank_pdf)) is True, \
            "必须仍判为「需要重索引」，否则这篇永久出局"
    finally:
        con.close()


def test_正常索引成功后才记index_hash(tmp_path, cjk_pdf):
    """反向钉：切块成功的那一篇**必须**记 index_hash，
    否则每一轮都会重复索引（另一个方向的假成功）。"""
    db = tmp_path / "ok.db"
    con = _fresh_db(db)
    try:
        pid, n = index_single_pdf(con, str(cjk_pdf))
        con.commit()
        assert n > 0
        meta = json.loads(con.execute(
            "SELECT meta_json FROM papers WHERE id=?", (pid,)).fetchone()[0])
        assert meta.get("index_hash"), "成功的索引没记 index_hash：%r" % meta
        assert needs_reindex(con, pid, str(cjk_pdf)) is False, \
            "刚索引完就该判为「不需要重试」"
    finally:
        con.close()
