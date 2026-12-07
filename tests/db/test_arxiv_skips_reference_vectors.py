# -*- coding: utf-8 -*-
"""arXiv 入库路径**不得**给参考文献段生成向量（2026-10-12）。

## 病

`db/arxiv_source.py` 原来对 `pieces` **逐块** `_embed` 并逐块 INSERT，
References 段（装的是「1. 作者, 题名, 刊名, 年份」这类引用串）也被向量化
⇒ 换来的只是「这里引用了 [12]」这种召回噪声。

⚠ `scripts/papers/backfill_embeddings.py::NON_SEMANTIC_SECTIONS`（`360dbaa0` 加的）
**只管回填脚本**，管不到入库路径 ⇒ 实测库里这类噪声向量从 6,252 条
一路涨到 **64,691 条（占全部向量 12.2%）**，涨的来源就是每次 arXiv pull。

## ⚠⚠ 这组判据最要紧的一条：**向量不许错位**

`vecs` 是**压缩后**的列表（只含要向量化的那些块）。若插入循环里还用
`vecs[i]`（`i` 是 `pieces` 的下标），那么一篇论文里只要**有一块**
References，从它之后每一块都会拿到**别段**的向量。

⚠ 那个 bug **不会报错**：维数对、`chunk_id` 对得上、`model` 也对，
只是**内容错了** ⇒ 一篇论文的检索结果会被另一段的内容污染。
⇒ 所以判据必须**按内容比对**，不能只断言「有向量 / 没向量」。

## 判别力来自哪

`_embed` 桩返回**由文本本身算出**的向量（长度 + 首字符码），
于是「某块的向量与自己的文本对不对得上」可以被逐条验。
⚠ 若桩返回常量，这组判据就只剩「有没有向量」那一层 ⇒ 分辨力砍半。
"""
from __future__ import annotations

import sqlite3
import struct
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_ROOT))


def _conn(tmp_path) -> sqlite3.Connection:
    from db import connect
    return connect(str(tmp_path / "p.db"))


def _paper(aid="2601.00001v1"):
    return {
        "arxiv_id": aid,
        "title": "A Paper With A References Section",
        "abstract": ("This paper studies retrieval augmented generation for "
                     "scientific literature. " * 4),
        "authors": ["Alice Zhang"],
        "published": "2026-01-02T00:00:00Z",
        "categories": ["cs.IR"],
        "pdf_url": "https://arxiv.org/pdf/%s" % aid,
        "arxiv_url": "https://arxiv.org/abs/%s" % aid,
    }


# ⚠⚠ References **必须夹在中间**，后面还得有正文块。
#
# 第一版把它放在**最后**（Introduction / Methods / References），
# 于是「压缩后的 `vecs` 用 `pieces` 下标」这个 bug 在结构上**碰不到任何块**
# —— 错位只影响 References **之后**的块，后面没块了 ⇒ r4 平凡满足、恒绿。
# 这与「判据坏在 fixture 上」同族：断言写得再严，只要被测的错误落在
# 判据够不着的角落，它就永远绿。
#
# ⚠ 而这不是纯理论洁癖。**真库实测**（2026-10-12，`memory_store/papers.db`
# 569,239 块全扫）：
#     有 references 块的论文 9,396，其中 References **之后还有块**的
#     **4,658 篇 = 49.6%**，后继段名 top5 是
#     Method 11252 / Appendix 6023 / Related Work 2339 / Evaluation 1940 /
#     Methods 1696
# ⇒ 拿 `pieces` 下标去索引压缩后的 `vecs`，在这半数论文上是**可及错误**。
#
# ⚠ 段名必须是 `iter_by_heading` **真认**的：实测 'Appendix A'、
#   'Ethics Statement'、'Acknowledgment'、'Broader Impact' 都不认
#   （只有 'Appendix'、'Acknowledgement' 和带编号的认）⇒ fixture
#   写不出来的段会**静默丢掉**，段数不够，判据又一次空转。
_FULLTEXT = """1 Introduction

This paper studies sparse retrieval over scientific corpora.

2 Methods

We build a hybrid index and evaluate on twelve datasets.

References

1. Smith, J. and Doe, A. A Very Real Paper Title. In Proceedings of ICML, 2020.
2. Brown, K. Another Real Citation. In NeurIPS, 2021.
3. Green, L. Yet Another Reference. In ACL, 2019.

Appendix

Implementation details follow: we used a two-stage ranking cascade.

6 Limitations

Our evaluation covers twelve corpora only and omits code-only venues.
"""


_STUB_DIM = 8


def _vec_for(text: str) -> list:
    """由**文本本身**算出的向量（float 列表）—— 用来验「向量有没有配错块」。

    ⚠ 维数固定 8；前两个 float 装 (len(text), ord(text[0]))。

    ⚠⚠ 第一版这里是 `list(struct.pack(...))` —— **`list(bytes)` 给出的是
    int 列表**（32 个字节值），不是 8 个 float。下游再按 32 个 float 打包
    ⇒ 128 字节/32 维 ⇒ 与期望的 32 字节永远对不上。
    那次我还据此判成「monkeypatch 没生效、生产 `_embed` 真跑了」——**错的**，
    桩一直在用，是桩自己写错了。判据红 ≠ 被测代码错，先看红的原因。
    """
    vals = [float(len(text)), float(ord(text[0]) if text else 0)]
    vals += [0.0] * (_STUB_DIM - len(vals))
    return vals


def _pack(vec) -> bytes:
    """按生产口径打包（`indexer.pipeline._vec_blob` 的 `%df`）。"""
    return struct.pack("%df" % len(vec), *vec)


def _vec_blob(text: str) -> bytes:
    return _pack(_vec_for(text))


def _decode(blob: bytes):
    """解包成 float 元组 —— ⚠ 不能对 bytes 直接取下标（那是字节值 int）。"""
    n = len(blob) // 4
    return struct.unpack("<%df" % n, blob[: n * 4])


def _assert_tail_reachable(rows, label):
    """**前提断言**：References 之后**确实还有块**（详见判据文件头）。

    ⚠ 没有这一条，r4 就是恒绿：第一版 fixture 把 References 放最后，
    错位只影响它之后的块，而后面没块了 ⇒ 断言写得再严也够不着。
    真库实测 4,658 篇（49.6%）论文的 References 之后还有块，不是理论风险。
    """
    from core.sections import is_reference_section
    idx = [i for i, r in enumerate(rows) if is_reference_section(r[0])]
    assert idx, "%s：fixture 没切出 References 段，判据会空转" % label
    assert idx[-1] < len(rows) - 1, (
        "%s：References 是最后一段，后面没有块 ⇒ 错位判据结构上恒绿" % label)


@pytest.fixture
def stub_embed(monkeypatch):
    """把 `_embed` 换成「按文本算出可辨识向量」的桩。

    ⚠ 返回它收到过的文本列表，便于断言「References 的文本压根没被送去嵌入」。
    """
    seen = []

    def fake_embed(texts):
        texts = list(texts)
        seen.append(texts)
        return [_vec_for(t) for t in texts]

    import indexer.pipeline as pl
    monkeypatch.setattr(pl, "_embed", fake_embed)
    return seen


class TestReferencesNotEmbedded:
    def test_r1_references段不得有向量(self, tmp_path, stub_embed):
        conn = _conn(tmp_path)
        from db.arxiv_source import ingest_arxiv
        ingest_arxiv(conn, [_paper()], fulltexts={_paper()["arxiv_id"]: _FULLTEXT},
                     embed=True)
        rows = conn.execute(
            "SELECT c.section, e.vector FROM chunks c "
            "LEFT JOIN embeddings e ON e.chunk_id=c.id").fetchall()
        conn.close()
        ref_rows = [r for r in rows if (r[0] or "").strip().lower() == "references"]
        assert ref_rows, "fixture 没切出 References 段，判据会空转"
        for sec, vec in ref_rows:
            assert vec is None, "References 段不该有向量，却有（section=%r）" % sec

    def test_r2_references文本压根没被送去嵌入(self, tmp_path, stub_embed):
        """比「没有向量」更强一格：**压根没进 `_embed` 的入参**。

        ⚠ 这样才能证明算力也省下来了，而不是算了再丢。
        """
        conn = _conn(tmp_path)
        from db.arxiv_source import ingest_arxiv
        ingest_arxiv(conn, [_paper()], fulltexts={_paper()["arxiv_id"]: _FULLTEXT},
                     embed=True)
        conn.close()
        sent = [t for batch in stub_embed for t in batch]
        assert sent, "_embed 一次都没被调用 ⇒ 判据空转"
        assert not any("A Very Real Paper Title" in t for t in sent), \
            "参考文献的正文被送去嵌入了"

    def test_r3_非references段仍然有向量(self, tmp_path, stub_embed):
        """排除不能**误伤正文** —— 否则「少了一堆向量」会被当成成功。"""
        conn = _conn(tmp_path)
        from db.arxiv_source import ingest_arxiv
        ingest_arxiv(conn, [_paper()], fulltexts={_paper()["arxiv_id"]: _FULLTEXT},
                     embed=True)
        rows = conn.execute(
            "SELECT c.section, e.vector FROM chunks c "
            "LEFT JOIN embeddings e ON e.chunk_id=c.id").fetchall()
        conn.close()
        body = [r for r in rows if (r[0] or "").strip().lower() != "references"]
        assert body, "fixture 没切出正文段"
        missing = [r[0] for r in body if r[1] is None]
        assert not missing, "这些非 references 段被误伤地丢了向量：%s" % missing

    def test_r4_向量不许错位(self, tmp_path, stub_embed):
        """**这条是本组的核心。**

        每一条**有向量**的块，它的向量必须与**自己的文本**对得上
        （长度、首字符码），而不是拿到邻段的。

        ⚠ 若插入循环误用 `vecs[i]`（`pieces` 下标）而 `vecs` 是压缩后的，
        这里会**逐条**报错 —— 而且不会报「维数错」这种明显的错，
        它只会安静地让每篇论文的检索内容被别段污染。
        """
        conn = _conn(tmp_path)
        from db.arxiv_source import ingest_arxiv
        ingest_arxiv(conn, [_paper()], fulltexts={_paper()["arxiv_id"]: _FULLTEXT},
                     embed=True)
        all_rows = conn.execute(
            "SELECT c.section, c.text FROM chunks c ORDER BY c.seq").fetchall()
        _assert_tail_reachable(all_rows, "r4")
        rows = conn.execute(
            "SELECT c.text, e.vector FROM chunks c "
            "JOIN embeddings e ON e.chunk_id=c.id").fetchall()
        conn.close()
        assert rows, "一条向量都没有 ⇒ 判据空转"
        bad = []
        for text, blob in rows:
            want = _vec_for(text)
            got = _decode(blob)
            if len(got) != len(want) or tuple(got) != tuple(want):
                # ⚠ 两侧都必须先解码成 float 再比。原第一版直接对 bytes
                # 取下标，打出来永远是「期望(0,0) 实得(0,0)」——
                # **真错位时文案一模一样**，判据自己的诊断信息在骗人。
                bad.append("len=%d 期望(%.0f,%.0f) 实得(%.0f,%.0f) 首段=%r"
                           % (len(got), want[0], want[1], got[0], got[1],
                              text[:40]))
        assert not bad, ("⚠ 向量与自己的文本对不上（=%d/%d 条错位）：\n  %s"
                         % (len(bad), len(rows), "\n  ".join(bad[:5])))

    def test_r5_embed关掉时不受影响(self, tmp_path, stub_embed):
        """降级路径（FTS-only）不能因为这次改动而炸。"""
        conn = _conn(tmp_path)
        from db.arxiv_source import ingest_arxiv
        ingest_arxiv(conn, [_paper()], fulltexts={_paper()["arxiv_id"]: _FULLTEXT},
                     embed=False)
        n = conn.execute("SELECT COUNT(*) FROM embeddings").fetchone()[0]
        chunks = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        conn.close()
        assert chunks > 0, "块都没入库"
        assert n == 0, "embed=False 却写了 %d 条向量" % n
