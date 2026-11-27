#!/usr/bin/env python3
# tests/indexer/test_authors_wiring.py
#
# 被测对象：作者从 PDF 抽出来之后，能不能一路走到前端。
#
# 2026-10-01 真机跑「导入 PDF → 出处」时发现：抽到的作者**根本没落地**。
# _parse_pdf 里 `_extract_authors_title(text)` 返回的 fields 里明明有 authors，
# 但返回元组是 (text, title, abstract, title_source, abstract_source) ——
# authors 压根不在里面，直接被丢在地上。
#
# 消费端早就建好了，就等着这个字段：
#   app/backend/library.py:634  读 meta_json['authors']（要求 list[str]）
#   app/frontend/js/papers.js:1608  formatAuthors(o.authors)，
#                              拿不到就显示「（无作者信息）」
#
# 所以这条链的状态是「生产端算了不写、消费端在读、读到的永远是空」。
# 单测只测函数会漏掉这类 —— 本文件测的是**接线**，不是抽取。
"""作者抽取 → 落库 → API 返回 的接线。"""

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

fitz = pytest.importorskip("fitz", reason="本机没装 PyMuPDF，造不了真 PDF")

from tests.indexer.test_papers_db_path import _layout_page  # noqa: E402


@pytest.fixture
def pdf_with_authors(tmp_path):
    """真 PDF：标题一行 + 作者一行 + 摘要。

    照抄 test_papers_db_path 的造法（fitz 现场造，不依赖 TeX），
    两个坑也在那儿踩过：一次写多行会吞空行；不换行写长行会溢出被裁。
    """
    p = tmp_path / "2301.12345.pdf"
    doc = fitz.open()
    page = doc.new_page()
    _layout_page(page, [
        "Cross-Encoder Re-ranking for Dense Retrieval",
        "A. Researcher, B. Scientist, C. Engineer",
        "Abstract",
        "Dense retrieval systems achieve strong recall but miss top-ranked "
        "precision. We present a controlled study of cross-encoder re-ranking "
        "applied on top of bi-encoders across fourteen retrieval benchmarks.",
        "1 Introduction",
        "Dense retrieval replaced sparse lexical matching because dense encoders "
        "capture semantic similarity beyond exact term overlap in practice.",
    ])
    doc.save(str(p))
    doc.close()
    return p


@pytest.fixture
def conn(tmp_path):
    from db.indexer.paper_schema import create_connection
    c = create_connection(str(tmp_path / "authors.db"))
    yield c
    c.close()


# ── ① 拆分：消费端要 list[str]，抽取器给的是一整串 ─────────────────────

class TestAuthorList:
    def test_splits_on_comma(self):
        from indexer.pipeline import _author_list
        got = _author_list({"authors": "A. Researcher, B. Scientist, C. Engineer"})
        assert got == ["A. Researcher", "B. Scientist", "C. Engineer"]

    @pytest.mark.parametrize("raw", [None, "", "   "])
    def test_empty_inputs(self, raw):
        """抽不到作者就是空 list，消费端回落到「（无作者信息）」。"""
        from indexer.pipeline import _author_list
        assert _author_list({"authors": raw}) == []

    def test_missing_key(self):
        from indexer.pipeline import _author_list
        assert _author_list({}) == []
        assert _author_list(None) == []

    def test_always_list_never_string(self):
        """消费端 library.py 只认 list；塞字符串会被 isinstance 判掉、静默回落空。"""
        from indexer.pipeline import _author_list
        got = _author_list({"authors": "A. Researcher, B. Scientist"})
        assert isinstance(got, list)
        assert all(isinstance(x, str) and x.strip() for x in got)


# ── ② 落库：meta_json 里必须有 authors ────────────────────────────────

class TestStoredInMeta:
    def test_meta_json_carries_authors(self, conn, pdf_with_authors):
        from indexer.pipeline import index_pdf
        index_pdf(conn, str(pdf_with_authors), embed=False)
        conn.commit()
        row = conn.execute("SELECT meta_json FROM papers").fetchone()
        meta = json.loads(row[0] or "{}")
        assert meta.get("authors") == ["A. Researcher", "B. Scientist", "C. Engineer"], (
            "作者又没落进 meta_json —— 消费端读的还是空：%r" % meta.get("authors"))

    def test_标题仍完整_别把这次修复改坏(self, conn, pdf_with_authors):
        from indexer.pipeline import index_pdf
        index_pdf(conn, str(pdf_with_authors), embed=False)
        conn.commit()
        title = conn.execute("SELECT title FROM papers").fetchone()[0]
        assert title == "Cross-Encoder Re-ranking for Dense Retrieval", title


# ── ③ 消费：API 真的把它带出来了 ───────────────────────────────────────

class TestApiSurfacesAuthors:
    def test_list_papers_returns_authors(self, conn, pdf_with_authors,
                                         monkeypatch, tmp_path):
        from indexer.pipeline import index_pdf
        from app.backend import library

        index_pdf(conn, str(pdf_with_authors), embed=False)
        conn.commit()

        # library.db_path() 优先读 PAPERS_DB（它是**函数**，调用时才求值，
        # 所以现在设还来得及）。patch 核心的 data_path()/模块级 _DEFAULT_DB
        # 都没用 —— 那些在 import 时就定死了。
        monkeypatch.setenv("PAPERS_DB", str(tmp_path / "authors.db"))
        res = library.list_papers()
        items = res.get("papers") or res.get("items") or []
        assert items, "列表空 —— 索引/查询这条链有问题，不是本用例要测的"
        assert items[0].get("title", "").startswith("Cross-Encoder"), (
            "读到的是别的库：%r" % items[0].get("title"))
        assert items[0].get("authors") == [
            "A. Researcher", "B. Scientist", "C. Engineer"], (
            "API 没把作者带出来，前端只会显示「（无作者信息）」：%r"
            % items[0].get("authors"))
