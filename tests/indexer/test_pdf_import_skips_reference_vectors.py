# -*- coding: utf-8 -*-
"""用户导入 PDF 的两条路径**不得**给参考文献段生成向量（2026-10-12）。

## 为什么是「这两条」而不是「所有 ingest 路径」

真库实测（`memory_store/papers.db`，569,239 块全扫，按论文来源拆）：

| 来源 | references 块 | 其中带向量 |
|---|---:|---:|
| official_proceedings | 97,228 | 59,404 |
| arxiv | 7,458 | 5,298 |
| manual / biorxiv | 65 | **65** |

⇒ 96.5% 的噪声来自 `db/arxiv_source._replace_chunks`（已单独修，
判据见 `tests/db/test_arxiv_skips_reference_vectors.py`）。
**剩下这 65 条正是本文件要钉的那条路径**：`index_pdf`（用户导入 PDF）
与 `db/indexer/incremental.py`（增量索引）。

⚠ 别顺手把 `db/dpr_source.py` 也改掉：它走 `chunk_text`，
  **一篇论文恰好 1 块**（median 1935 / max 4930 < 8192，实测设计的，
  `RAG_TOP_K=4` 能给 4 篇不同论文就靠这个前提），单块的小节名多半是空串
  ⇒ 按小节排除在结构上是空操作，加上去只是**看着像防护的死代码**。
  真库也确实**一篇 DPR 论文都没有**（source 只有 official_proceedings /
  arxiv / manual / biorxiv），没数据可验。
⚠ `db/indexer/paper_schema.insert_embedding` 更是零调用方的死 helper
  （全仓 grep 只有它自己的 def）—— 「所有 INSERT embeddings 的地方」
  这种清单**必须逐个查调用方**，别把死代码算进去。

## ⚠ 本组判据最容易假绿的地方

`index_pdf` 里 `vecs` 是**压缩后**的列表（只含要向量化的块）。
插入循环若还用 `chunks` 的下标 ⇒ References **之后**的每一块都拿到别段的
向量，而真库实测 **4,658 篇（49.6%）论文的 References 后面还有块**
（后继段名 top5：Method 11252 / Appendix 6023 / Related Work 2339 /
Evaluation 1940 / Methods 1696）⇒ 那不是理论洁癖，是可及错误。
⇒ 判据必须**按内容比对**（向量由文本本身算出），不能只断言有无向量。

⚠ 两条路径的形状**不同**，判据不能照抄：
  · `index_pdf`        —— 压缩列表 + 游标（与 `_replace_chunks` 同形）
  · `db/indexer/incremental.py` —— 与 `chunks` 一一对齐、失败填 None
    ⇒ 它**不需要游标**，把 references 段置 None 即可（下标不变）。
"""
from __future__ import annotations

import sqlite3
import struct
import sys
from pathlib import Path
from typing import List

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

fitz = pytest.importorskip("fitz", reason="本机没装 PyMuPDF，造不了真 PDF")

# ⚠ References **必须夹在中间**，后面还得有正文块（否则错位够不着）。
#   段名必须是 `iter_by_heading` 真认的：实测 'Appendix A'、
#   'Ethics Statement'、'Acknowledgment' 都不认，写不出来会**静默丢掉**。
_BODY = """1 Introduction

This paper studies sparse retrieval over scientific corpora.

2 Methods

We build a hybrid index and evaluate on twelve datasets.

References

1. Smith, J. and Doe, A. A Very Real Paper Title. In Proceedings of ICML, 2020.
2. Brown, K. Another Real Citation. In NeurIPS, 2021.

Appendix

Implementation details follow: we used a two-stage ranking cascade.

6 Limitations

Our evaluation covers twelve corpora only and omits code-only venues.
"""

_STUB_DIM = 8


def _vec_for(text: str) -> list:
    """由**文本本身**算出的向量（float 列表）—— 用来验「有没有配错块」。

    ⚠⚠ 别写成 `list(struct.pack(...))`：`list(bytes)` 给的是 **int 列表**，
    下游按 8 个 float 打包会变成 32 维/128 字节 ⇒ 与期望永远对不上，
    而症状看着像「桩没生效」。判据红 ≠ 被测代码错，**先看红的原因**。
    """
    vals = [float(len(text)), float(ord(text[0]) if text else 0)]
    vals += [0.0] * (_STUB_DIM - len(vals))
    return vals


def _pack(vec) -> bytes:
    return struct.pack("%df" % len(vec), *vec)


def _decode(blob: bytes):
    """解包成 float 元组 —— ⚠ 不能对 bytes 直接取下标（那是字节值 int）。"""
    n = len(blob) // 4
    return struct.unpack("<%df" % n, blob[: n * 4])


def _pdf_with_body(path: Path, body: str = _BODY) -> Path:
    """造一份能抽出 `_BODY` 全文的真 PDF。

    ## ⚠⚠ 为什么必须按行插入，不能把 900 字当一行塞进去

    第一版是 `page.insert_text((60, 80), body[i:i+900], fontsize=9)` ——
    PyMuPDF **不换行**，超出页面右边界的字符被**裁掉**，而且**不报错**。
    实测抽出 449 字 vs 原文 458 字 ⇒ **正文少了一段** ⇒ 段数随字体度量漂移。
    这正是本项目反复吃亏的「载荷正确 ≠ 投递发生」：夹具悄悄少给内容，
    判据就会在一个**够不着被测错误**的形状上跑，而且**照样绿**。

    ⇒ 这里按 ≤ 句长 换行（贴近 PDF 硬换行的真实形态），
      并把 `insert_textbox` 的返回值**断言掉**：负值 = 文字没装下。
    """
    doc = fitz.open()
    lines: List[str] = []
    for raw in body.split("\n"):
        while len(raw) > 70:
            lines.append(raw[:70])
            raw = raw[70:]
        lines.append(raw)
    per_page = 46                      # 46 行 × 13pt 行高 < A4 页高
    for i in range(0, len(lines), per_page):
        page = doc.new_page()
        rect = fitz.Rect(50, 50, page.rect.width - 50, page.rect.height - 50)
        rc = page.insert_textbox(rect, "\n".join(lines[i:i + per_page]),
                                 fontsize=9, lineheight=1.35)
        assert rc >= 0, ("第 %d 页的文字**没装下**（insert_textbox 返回 %s）"
                         "⇒ 夹具在悄悄丢正文，判据会空转" % (i // per_page, rc))
    doc.save(str(path))
    doc.close()
    return path


def _pdf_text(path) -> str:
    """按 `index_single_pdf` 的同一口径抽文本（`\n\n` 连页）。

    ⚠ 必须一致：判据要用**切块器的真实输入**算期望段数，
    抽法不同 ⇒ 期望段数不同 ⇒ 判据在比一个不相干的数。
    """
    import fitz
    doc = fitz.open(str(path))
    try:
        return "\n\n".join(p.get_text() for p in doc)
    finally:
        doc.close()


def _conn(tmp_path) -> sqlite3.Connection:
    from db import connect
    return connect(str(tmp_path / "p.db"))


@pytest.fixture
def stub_embed(monkeypatch):
    """把 `_embed` 换成「按文本算出可辨识向量」的桩，返回它收到过的文本。"""
    seen = []

    def fake_embed(texts):
        texts = list(texts)
        seen.append(texts)
        return [_vec_for(t) for t in texts]

    import indexer.pipeline as pl
    monkeypatch.setattr(pl, "_embed", fake_embed)
    return seen


def _rows(conn):
    return conn.execute(
        "SELECT c.section, c.text, e.vector FROM chunks c "
        "LEFT JOIN embeddings e ON e.chunk_id=c.id").fetchall()


def _assert_tail_reachable(rows, label):
    """**前提断言**：References 之后**确实还有块**。

    ⚠ 没有这一条，「向量不许错位」就是恒绿 —— 错位只影响 References
    **之后**的块，后面没块了，那条判据就在一个够不着错误的形状上空跑。
    这不是洁癖：真库实测 4,658 篇（49.6%）论文的 References 之后还有块。
    """
    from core.sections import is_reference_section
    idx = [i for i, r in enumerate(rows) if is_reference_section(r[0])]
    assert idx, "%s：fixture 没切出 References 段，判据会空转" % label
    assert idx[-1] < len(rows) - 1, (
        "%s：References 是**最后**一段，后面没有块 ⇒ 错位判据够不着，"
        "结构上恒绿（fixture 坏了，不是实现对了）" % label)


class TestIndexPdf:
    """`indexer/pipeline.index_pdf` —— 用户导入 PDF。"""

    def _index(self, tmp_path, stub_embed, embed=True):
        from indexer.pipeline import index_pdf
        conn = _conn(tmp_path)
        pdf = _pdf_with_body(tmp_path / "p.pdf")
        index_pdf(conn, str(pdf), embed=embed)
        return conn

    def test_p1_references段不得有向量(self, tmp_path, stub_embed):
        conn = self._index(tmp_path, stub_embed)
        rows = _rows(conn)
        conn.close()
        ref = [r for r in rows if (r[0] or "").strip().lower() == "references"]
        assert ref, "fixture 没切出 References 段，判据会空转"
        for sec, _t, vec in ref:
            assert vec is None, "References 段不该有向量（section=%r）" % sec

    def test_p2_references文本压根没被送去嵌入(self, tmp_path, stub_embed):
        conn = self._index(tmp_path, stub_embed)
        conn.close()
        sent = [t for b in stub_embed for t in b]
        assert sent, "_embed 一次都没被调用 ⇒ 判据空转"
        assert not any("A Very Real Paper Title" in t for t in sent), \
            "参考文献的正文被送去嵌入了"

    def test_p3_正文仍然有向量且不误伤(self, tmp_path, stub_embed):
        conn = self._index(tmp_path, stub_embed)
        rows = _rows(conn)
        conn.close()
        body = [r for r in rows if (r[0] or "").strip().lower() != "references"]
        assert body, "fixture 没切出正文段"
        missing = [r[0] for r in body if r[2] is None]
        assert not missing, "这些正文段被误伤地丢了向量：%s" % missing

    def test_p4_向量不许错位(self, tmp_path, stub_embed):
        """**这条是本组的核心**：References 之后的块最容易拿到别段的向量。"""
        conn = self._index(tmp_path, stub_embed)
        all_rows = _rows(conn)
        _assert_tail_reachable(all_rows, "p4")
        rows = [(t, v) for _s, t, v in all_rows if v is not None]
        conn.close()
        assert rows, "一条向量都没有 ⇒ 判据空转"
        bad = []
        for text, blob in rows:
            want, got = _vec_for(text), _decode(blob)
            if tuple(got) != tuple(want):
                bad.append("len=%d 期望(%.0f,%.0f) 实得(%.0f,%.0f) 首段=%r"
                           % (len(got), want[0], want[1], got[0], got[1], text[:40]))
        assert not bad, ("⚠ 向量与自己的文本对不上（=%d/%d 条错位）：\n  %s"
                         % (len(bad), len(rows), "\n  ".join(bad[:5])))

    def test_p5_embed关掉时不写向量(self, tmp_path, stub_embed):
        conn = self._index(tmp_path, stub_embed, embed=False)
        n = conn.execute("SELECT COUNT(*) FROM embeddings").fetchone()[0]
        chunks = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        conn.close()
        assert chunks > 0, "块都没入库"
        assert n == 0, "embed=False 却写了 %d 条向量" % n


class TestIncremental:
    """`db/indexer/incremental.py` —— 增量索引（形状不同：不压缩、不用游标）。"""

    def _index(self, tmp_path, monkeypatch, seen):
        import db.indexer.incremental as inc

        def fake_get(text, model="bge-m3"):
            seen.append(text)
            return _vec_for(text)
        monkeypatch.setattr(inc, "get_embedding", fake_get)

        conn = _conn(tmp_path)
        pdf = _pdf_with_body(tmp_path / "inc.pdf")
        # ⚠ 真实签名是 `index_single_pdf(conn, pdf_path, paper_id=None)` ——
        #   **没有 embed 开关**（它总是尝试向量化，失败则该块为 None）。
        #   别照 `index_pdf` 的形状调。
        inc.index_single_pdf(conn, str(pdf))
        return conn, pdf

    def test_i1_references段不得有向量(self, tmp_path, monkeypatch):
        seen = []
        conn, _pdf = self._index(tmp_path, monkeypatch, seen)
        rows = _rows(conn)
        conn.close()
        ref = [r for r in rows if (r[0] or "").strip().lower() == "references"]
        assert ref, "fixture 没切出 References 段，判据会空转"
        for sec, _t, vec in ref:
            assert vec is None, "References 段不该有向量（section=%r）" % sec

    def test_i2_references文本压根没被送去嵌入(self, tmp_path, monkeypatch):
        seen = []
        conn, _pdf = self._index(tmp_path, monkeypatch, seen)
        conn.close()
        assert seen, "get_embedding 一次都没被调用 ⇒ 判据空转"
        assert not any("A Very Real Paper Title" in t for t in seen), \
            "参考文献的正文被送去嵌入了"

    def test_i3_正文仍然有向量且不误伤(self, tmp_path, monkeypatch):
        seen = []
        conn, _pdf = self._index(tmp_path, monkeypatch, seen)
        rows = _rows(conn)
        conn.close()
        body = [r for r in rows if (r[0] or "").strip().lower() != "references"]
        assert body, "fixture 没切出正文段"
        missing = [r[0] for r in body if r[2] is None]
        assert not missing, "这些正文段被误伤地丢了向量：%s" % missing

    def test_i4_向量不许错位(self, tmp_path, monkeypatch):
        """这条路径 `vecs` 与 `chunks` 对齐，**本不该**出现错位 ——
        正是这一点值得钉住：有人照抄另两条路径的「压缩 + 游标」形状过来时，
        这里会立刻报出来。"""
        seen = []
        conn, _pdf = self._index(tmp_path, monkeypatch, seen)
        rows = [(t, v) for _s, t, v in _rows(conn) if v is not None]
        conn.close()
        assert rows, "一条向量都没有 ⇒ 判据空转"
        bad = []
        for text, blob in rows:
            want, got = _vec_for(text), _decode(blob)
            if tuple(got) != tuple(want):
                bad.append("len=%d 期望(%.0f,%.0f) 实得(%.0f,%.0f) 首段=%r"
                           % (len(got), want[0], want[1], got[0], got[1], text[:40]))
        assert not bad, ("⚠ 向量与自己的文本对不上（=%d/%d 条错位）：\n  %s"
                         % (len(bad), len(rows), "\n  ".join(bad[:5])))

    def test_i5_不许静默丢块(self, tmp_path, monkeypatch):
        """**这条是变异台 IM3 臂逼出来的**，前四条全都发现不了它。

        IM3 那个错（照抄另两条路径的「压缩列表 + 对齐 zip」）会让
        `zip(chunks, vecs)` 按短的截断 ⇒ **末尾的块整块丢掉**：
        实测 5 段只写进 4 段，最后一段凭空消失。而
        i1（references 有没有向量）、i3（正文有没有向量）、
        i4（向量配没配错块）**全部发现不了** —— 因为那块根本不在库里。

        ⇒ 判据必须直接问「切块器切出几块，库里就该有几块」。
        """
        seen = []
        conn, pdf = self._index(tmp_path, monkeypatch, seen)
        from indexer.chunker import chunk_by_section
        want = chunk_by_section(_pdf_text(pdf))
        got = conn.execute(
            "SELECT COUNT(*) FROM chunks WHERE paper_id="
            "(SELECT id FROM papers WHERE pdf_path=?)", (str(pdf),)).fetchone()[0]
        secs = [r[0] for r in conn.execute(
            "SELECT section FROM chunks ORDER BY seq").fetchall()]
        conn.close()
        assert want, "切块器自己就没切出东西"
        assert got == len(want), (
            "⚠ 静默丢块：切块器切出 %d 段，库里只有 %d 段" % (len(want), got))
        want_secs = [c[1] for c in want]
        assert secs == want_secs, (
            "⚠ 段的顺序/集合与切块器不一致：\n  期望 %s\n  实得 %s"
            % (want_secs, secs))
