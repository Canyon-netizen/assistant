#!/usr/bin/env python3
# tests/indexer/test_incremental_chunker_alignment.py
#
# 被测对象：db/indexer/incremental.py:index_single_pdf 的**切块器选择**
#
# 为什么单独一个文件：这个文件在修之前是**完全裸的** ——
# 没有任何用例覆盖 index_single_pdf 的小节行为，所以把
# `chunk_by_section` 改回 `chunk_text` 全绿通过。断言不是给现在的实现
# 看的，是为了让下一次同样的漂移**变红**。
#
# 要钉住的事实（都是实测出来的，不是推的）：
#   1. indexer/pipeline.py:_pair_id(path) = sha256(pdf_path)[:16]
#      db/indexer/incremental.py 里的 paper_id = sha256(str(pdf))[:16]
#      **逐字相同** —— 同一个 PDF 走两条路是同一行 id，不是两篇论文
#   2. 于是「先 pipeline 后 incremental」不是新增，是**覆写**：
#      实测 7 个小节块 → 1 个大块，section 从 7/7 → 1/1
#   3. 修法只对齐切块器这一个点。chunk_text 本身**不能动** ——
#      db/dpr_source.py:312 的 chunk_source 依赖它「1 篇论文恰好 1 块」，
#      那是 RAG_TOP_K=4 能给出 4 篇不同论文的前提
#
# 环境里没有 ollama，embedding 必然失败 —— 但这与本文件无关：
# 被断言的块数与 section 在纯 FTS 路径下就已经确定。
"""两条入库路径的切块器必须对齐 —— 否则同一行 paper_id 会被覆写降级。"""

import sqlite3
import sys
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

fitz = pytest.importorskip("fitz", reason="本机没装 PyMuPDF，造不了真 PDF")

from db.indexer.incremental import index_single_pdf, get_schema_sql  # noqa: E402
from indexer.pipeline import _pair_id, index_pdf, connect  # noqa: E402

# 一个 7 小节的英文论文。标题写成 "N Title" 形式 —— core/sections.py 的
# 英文编号式正则认这个形状，实测 7/7 全部落名。
SECTIONS = [
    ("1 Introduction", "Temporal drift is the phenomenon whereby a benchmark "
     "score decays over time as the evaluation set ages."),
    ("2 Related Work", "Earlier work on benchmark decay focused on single "
     "datasets rather than composite harnesses."),
    ("3 Method", "Our harness follows a two stage design where stage one "
     "retrieves candidate passages from the corpus."),
    ("4 Experiments", "We evaluate on fourteen public benchmarks and report "
     "the decay rate observed for each one."),
    ("5 Results", "Decay rates range from zero point three percent to four "
     "point one percent per calendar quarter."),
    ("6 Limitations", "Our results are limited to English benchmarks and to "
     "a two year observation window only."),
    ("7 Conclusion", "Temporal drift is measurable and predictable and is "
     "not yet accounted for in published comparisons."),
]


@pytest.fixture(scope="module")
def multi_sec_pdf(tmp_path_factory):
    """真 PDF，7 个具名小节，每个小节正文各不相同。"""
    p = tmp_path_factory.mktemp("pdf") / "drift.pdf"
    doc = fitz.open()
    for name, body in SECTIONS:
        page = doc.new_page()
        y = 60
        page.insert_text((60, y), name, fontsize=14)
        y += 30
        for line in textwrap.wrap(body, width=72):
            page.insert_text((60, y), line, fontsize=10)
            y += 14
    doc.save(str(p))
    doc.close()
    return p


def _rows(con, pid):
    return con.execute(
        "SELECT seq, section, text FROM chunks WHERE paper_id=? ORDER BY seq",
        (pid,)).fetchall()


def test_多小节PDF经incremental索引后每块都带真小节名(tmp_path, multi_sec_pdf):
    """回归钉：incremental 必须用小节感知切块，而不是按空行切段落。

    PDF 抽出的文本几乎没有空行，chunk_text 会把整篇当成 1 块。
    """
    db = tmp_path / "incr.db"
    con = sqlite3.connect(str(db))
    con.executescript(get_schema_sql())
    try:
        pid, n = index_single_pdf(con, str(multi_sec_pdf), _pair_id(str(multi_sec_pdf)))
        con.commit()
        rows = _rows(con, pid)
        assert n == len(SECTIONS), \
            "7 小节的论文应该切出 %d 块，实测 %d 块" % (len(SECTIONS), n)
        named = [r[1] for r in rows if r[1]]
        assert len(named) == len(rows), \
            "有 %d 块 section 为空：%r" % (len(rows) - len(named), named)
        # 必须是**真小节名**，不是 PREAMBLE 之类的占位
        for _, sec, _ in rows:
            assert any(sec.startswith(t) for t, _ in SECTIONS), \
                "section=%r 不是 7 个具名小节之一" % sec
    finally:
        con.close()


def test_两条路径对同一paper_id产出的块数一致(tmp_path, multi_sec_pdf):
    """核心回归钉：先 pipeline 后 incremental，**不得**把块数打回 1。

    这条测试是整个文件存在的理由：修之前它实测 7 → 1。
    """
    db = tmp_path / "both.db"
    pid = _pair_id(str(multi_sec_pdf))
    con = connect(str(db))
    con.executescript(get_schema_sql())
    try:
        p_pid, n_pipeline = index_pdf(
            con, str(multi_sec_pdf), paper_id=pid, embed=False)
        con.commit()
        i_pid, n_incremental = index_single_pdf(con, str(multi_sec_pdf), pid)
        con.commit()

        assert p_pid == i_pid == pid, \
            "两条路径的 paper_id 必须相同才能谈覆写：%r vs %r" % (p_pid, i_pid)
        assert n_pipeline == n_incremental, \
            "同一行 paper_id 被覆写成 %d 块（原来是 %d 块）" % (
                n_incremental, n_pipeline)
        rows = _rows(con, pid)
        assert len(rows) == n_pipeline, \
            "库里实际 %d 块，与先写入的 %d 块不一致" % (len(rows), n_pipeline)
        assert all(r[1] for r in rows), "覆写后出现了 section 为空的块"
    finally:
        con.close()


def test_两条路径产出的section集合一致(tmp_path, multi_sec_pdf):
    """更强的钉：不只是块数，section 也得是同一组。

    只断言块数的话，「用 chunk_text 但恰好也切出 7 块」能混过去
    （例如正文里刚好有空行）。
    """
    pid = _pair_id(str(multi_sec_pdf))

    db_a = tmp_path / "a.db"
    con = connect(str(db_a))
    con.executescript(get_schema_sql())
    try:
        index_pdf(con, str(multi_sec_pdf), paper_id=pid, embed=False)
        con.commit()
        secs_pipeline = [r[1] for r in _rows(con, pid)]
    finally:
        con.close()

    db_b = tmp_path / "b.db"
    con = sqlite3.connect(str(db_b))
    con.executescript(get_schema_sql())
    try:
        index_single_pdf(con, str(multi_sec_pdf), pid)
        con.commit()
        secs_incremental = [r[1] for r in _rows(con, pid)]
    finally:
        con.close()

    assert secs_pipeline == secs_incremental, \
        "两条路径的 section 序列不同：\n pipeline=%r\nincremental=%r" % (
            secs_pipeline, secs_incremental)
