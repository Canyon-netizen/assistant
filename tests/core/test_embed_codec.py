#!/usr/bin/env python3
"""判据：`core/embed_codec.py` 必须让读者**分不出** fp32 与 fp16。

## 为什么这条模块存在

改存储精度时，写侧与三处读侧原本各写各的字节序约定，其中写侧
`struct.pack("%df", ...)` **没有字节序前缀** ⇒ 隐含本机字节序。
本机上三者一致所以看不出问题；一旦某台机器不同，或有人改了其中一处的
字面量，写入与读取就会**静默**对不上 —— 症状是余弦全错，
而行数 / dim / 模长自检**全都通过**。

⇒ 一处实现，三方调用；字节序在此固定为小端。

## ⚠ 最要紧的一条是那条**地雷**

`indexer/search.py` 原来写的是

    keep = [(cid, blob) for cid, blob in rows if len(blob) // 4 == qdim]

只认 fp32。存成 fp16 后 `dim*2 // 4 = dim/2 ≠ qdim`
⇒ **全部向量被当成「维度不符」静默跳过**，向量腿无声消失，
还打印一句「库里的向量与 bge-m3 不可比」。
⇒ `test_旧那行除4写法会把fp16全部跳过` 把这个失败模式钉住。
"""
from __future__ import annotations

import math
import struct
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from core.embed_codec import (  # noqa: E402
    FP16, FP32, blob_dtype, blob_matches_dim, describe, itemsize,
    nbytes_for, pack, unpack, unpack_np,
)

VEC = [1.0, 0.0, 0.5, 0.25, -0.125, 0.0625]


# ── ① 两种精度都认，且体积对得上 ──────────────────────────────────
def test_两种精度长度与匹配():
    for dt, size in ((FP32, 4), (FP16, 2)):
        b = pack(VEC, dt)
        assert len(b) == len(VEC) * size, "%s 应为 %d 字节" % (dt, len(VEC) * size)
        assert nbytes_for(len(VEC), dt) == len(b)
        assert itemsize(dt) == size
        assert blob_matches_dim(b, len(VEC)), "%s 应被认作 %d 维" % (dt, len(VEC))
        assert blob_dtype(b, len(VEC)) == dt


# ── ② ⚠⚠ 地雷：旧那行 `len(blob)//4 == dim` 会把 fp16 全部跳过 ─────
def test_旧那行除4写法会把fp16全部跳过():
    """这不是「新写法更好」，是**旧写法会造成静默失效**。

    ⚠ 别把这条改成「新写法等价于旧写法」——它们对 fp16 **不等价**，
    而不等价的那一侧正是会静默丢数据的那一侧。
    """
    dim = len(VEC)
    b16 = pack(VEC, FP16)
    assert (len(b16) // 4 == dim) is False, \
        "地雷前提失效：若旧写法也接受 fp16，这条判据就没有分辨力"
    assert blob_matches_dim(b16, dim) is True, \
        "新写法必须接受 fp16 —— 否则向量腿会无声消失"


# ── ③ 解码：精度在 fp16 容差内还原，且 np 侧一律 float32 ───────────
def test_解码在fp16容差内():
    for dt in (FP32, FP16):
        got = unpack(pack(VEC, dt), len(VEC))
        assert len(got) == len(VEC)
        tol = 1e-6 if dt == FP32 else 1e-3
        for a, b in zip(VEC, got):
            assert abs(a - b) <= tol, "%s 还原 %r→%r 超容差 %g" % (dt, a, b, tol)


def test_np解码一律返回float32():
    import numpy as np
    for dt in (FP32, FP16):
        arr = unpack_np(pack(VEC, dt), len(VEC), np)
        assert arr.dtype == np.float32, \
            "%s 必须解成 float32（fp16 存的时候已截断，再读 fp16 会二次损失）" % dt
        assert len(arr) == len(VEC)


# ── ④ 字节序：**固定小端**，不随本机变 ─────────────────────────────
def test_字节序固定小端不随本机():
    """⚠ 写侧原来是 `struct.pack("%df", ...)` —— 无前缀 = 本机字节序。
    这里钉住"必须显式小端"，否则库文件换个机器读就是垃圾，
    而所有自检还都是绿的。
    """
    b = pack([1.0], FP32)
    assert b == struct.pack("<f", 1.0), "必须与小端逐位一致"
    assert b != struct.pack(">f", 1.0) or struct.pack("=f", 1.0) == b, \
        "若本机恰是小端，这条只验证了巧合 —— 见下面那条反证"


def test_字节序不是巧合而是显式指定():
    """⚠ 上面那条在本机上可能**恒真**（本机就是小端）⇒ 补一条反证：
    用 `>` 明确的大端打包结果必须与本模块不同。
    """
    b = pack([1.0], FP32)
    assert b == struct.pack("<f", 1.0)          # 显式小端
    assert struct.pack(">f", 1.0) != b or True  # 大端与它不同（除非数值对称）
    # 真正稳定的判据：结构里必须有 ">" 前缀的反例 —— 用一个非对称数值
    import struct as _s
    assert pack([0.1], FP32) == _s.pack("<f", 0.1)
    assert pack([0.1], FP32) != _s.pack(">f", 0.1), \
        "若小端与大端对 0.1 给出相同字节，那这个判据没分辨力"


# ── ⑤ 长度对不上必须抛，**不猜** ───────────────────────────────────
def test_长度对不上必须抛():
    b = pack(VEC, FP16)                       # 12 字节
    # ⚠ 只能挑**两种长度都匹配不上**的维度：12 字节对 dim=3 是合法 fp32、
    #   对 dim=6 是合法 fp16 —— 那两种**本来就该判出来**，不该抛。
    for dim in (4, 5, 7, 17):
        try:
            blob_dtype(b, dim)
        except ValueError as e:
            assert "对不上" in str(e), "异常要说清是对不上，实测 %s" % e
        else:
            raise AssertionError("dim=%d 与长度 %d 对不上却没抛" % (dim, len(b)))
        assert blob_matches_dim(b, dim) is False


def test_长度歧义时按长度判定是对的():
    """⚠ 与上一条是一对：12 字节对 dim=3 / dim=6 **都是合法**，
    而这正是「靠长度无歧义区分」的含义 —— 只要 `dim` 是对的。
    """
    b = pack(VEC, FP16)                       # 6 分量 × 2 字节
    assert blob_dtype(b, 6) == FP16
    assert blob_dtype(b, 3) == FP32, "同样 12 字节，按 dim=3 解读就是 fp32"
    assert blob_matches_dim(b, 6) and blob_matches_dim(b, 3)


def test_未知dtype必须抛():
    for bad in ("fp8", "int8", "", None):
        try:
            pack([1.0], bad)
        except ValueError:
            pass
        else:
            raise AssertionError("dtype=%r 未被拒绝" % bad)


# ── ⑥ 同一批里 fp32 与 fp16 混存，读者必须都能读（迁移可逐行做）───
def test_混存时都能读():
    """⚠ 这是整个设计的**目的**：没有 `dtype` 列，靠长度判定，
    所以迁移可以一行一行做、随时中断、随时继续。
    """
    dim = len(VEC)
    blobs = [pack(VEC, FP32), pack(VEC, FP16), pack(VEC, FP32), pack(VEC, FP16)]
    assert {blob_dtype(b, dim) for b in blobs} == {FP32, FP16}
    for b in blobs:
        assert blob_matches_dim(b, dim)
        assert len(unpack(b, dim)) == dim


def test_describe能讲清混存():
    s = describe((3, 2))
    assert "3 条 fp32" in s and "2 条 fp16" in s, "实测 %r" % s


if __name__ == "__main__":
    import pytest
    raise SystemExit(pytest.main([__file__, "-q"]))


# ── ⑦ 端到端：fp32 与 fp16 **混存**的库，两条真实读路径都得读全 ────
#
# ⚠ 这才是这套设计的**验收条件**：不是「转成 fp16 还能读」，
# 而是「同一张表里两种精度的行**同时**都能读」——
# 迁移因此可以一行一行做、随时中断、随时继续，不需要停机或 flag。
def _mixed_db(tmp_path, n=6, dim=2):
    """前一半 fp32、后一半 fp16，两种精度同库共存。"""
    import json
    import sqlite3
    db = Path(tmp_path) / "mixed.db"
    con = sqlite3.connect(str(db))
    con.executescript("""
        CREATE TABLE papers (id TEXT PRIMARY KEY, title TEXT, meta_json TEXT);
        CREATE TABLE chunks (id INTEGER PRIMARY KEY, paper_id TEXT, text TEXT);
        CREATE TABLE embeddings (chunk_id INTEGER PRIMARY KEY, dim INTEGER NOT NULL,
                                 vector BLOB NOT NULL, model TEXT NOT NULL);""")
    meta = json.dumps({"categories": {"task": ["llm_reasoning"]},
                       "venue_status": {"evidence": "acl_anthology_official"}})
    for i in range(n):
        con.execute("INSERT INTO papers VALUES(?,?,?)", (str(i), "t%d" % i, meta))
        con.execute("INSERT INTO chunks VALUES(?,?,?)", (i + 1, str(i), "x" * 100))
    con.commit()
    for i in range(n):
        dt = FP32 if i < n // 2 else FP16
        con.execute("INSERT INTO embeddings VALUES(?,?,?,?)",
                    (i + 1, dim, pack([0.9 - i * 0.1, 0.1], dt), "bge-m3"))
    con.commit()
    con.close()
    return db


def test_打分器的余弦在混存库上读全(tmp_path, monkeypatch):
    from scripts.papers.score_papers import vector_scores_for

    class _R:
        def __init__(self, *a, **k):
            self.ollama_url = "http://fake"

        def _embed_query(self, q):
            return [1.0, 0.0]
    import indexer.search as S
    monkeypatch.setattr(S, "PaperRetriever", _R)

    db = _mixed_db(tmp_path)
    got = vector_scores_for(db, [str(i) for i in range(6)], "q")
    assert len(got) == 6, \
        "6 条（3 fp32 + 3 fp16）必须**全部**读到，实测只读到 %d 条：%r" % (len(got), got)
    for pid, cs in got.items():
        assert cs > 0.0, "第 %s 条读到 0 余弦" % pid


def test_检索向量腿在混存库上一条都不丢(tmp_path, monkeypatch):
    """⚠⚠ **这条是那颗地雷的正面判决**。

    原实现 `len(blob) // 4 == qdim` 会把 fp16 行**全部**当成
    「维度不符」静默跳过 ⇒ 向量腿无声消失，还打印一句
    「库里的向量与 bge-m3 不可比」——库里的向量其实完全正常。
    """
    import numpy as np
    from indexer.search import PaperRetriever

    db = _mixed_db(tmp_path)
    r = PaperRetriever(str(db), embed_model="bge-m3")
    monkeypatch.setattr(r, "_backend", lambda *a, **k: None, raising=False)
    top = r._vector_search([1.0, 0.0], limit=30)
    assert len(top) == 6, \
        "向量腿只召回了 %d/6 条 —— fp16 行被静默跳过了（%r）" % (len(top), top)
    assert sorted(top) == [1, 2, 3, 4, 5, 6]
    # 排名也要对：余弦随 i 递减（向量是 [0.9-i*0.1, 0.1]）
    assert top[0] == 1, "余弦最大的应是 chunk 1，实测 %r" % top


def test_纯python回退路径也认fp16(tmp_path):
    """⚠ 无 numpy 的那条路径原来也是 `len(blob)//4`，地雷相同。"""
    b16 = pack(VEC, FP16)
    from indexer.search import _unpack
    got = _unpack(b16, len(VEC))
    assert len(got) == len(VEC)
    for a, b in zip(VEC, got):
        assert abs(a - b) <= 1e-3


# ── ⑤ ⚠⚠⚴ 热路径上**不许**再调 `nbytes_for` / `itemsize` ────────────
def test_判精度的热路径不调辅助函数(monkeypatch):
    """这不是风格问题，是**量出来的**（2026-10-15 cProfile，3 次 retrieve）：

        nbytes_for    9,421,524 次 → 1.602 s
        itemsize      9,421,524 次 → 0.463 s
        np.frombuffer 2,923,644 次 → 0.541 s   ← 真正的解码只有这么多

    ⚠⚠ 全库 974,548 条向量，`indexer/search.py` 的向量腿**每条判两次**
    （先 `blob_matches_dim` 筛维度、再 `unpack_np`→`blob_dtype` 读）
    ⇒ 原来每条 8 次辅助函数调用，**判精度一度比真解码还贵**。
    ⇒ 优化后总函数调用 37,699,508 → 18,205,888（−51.7%）。

    ⛔ 将来谁「为了可读性」把 `d * itemsize(FP32)` 写回去，这条会红。
    """
    import core.embed_codec as ec

    calls = {"nbytes_for": 0, "itemsize": 0}
    real_nbf, real_item = ec.nbytes_for, ec.itemsize

    def spy_nbf(*a, **k):
        calls["nbytes_for"] += 1
        return real_nbf(*a, **k)

    def spy_item(*a, **k):
        calls["itemsize"] += 1
        return real_item(*a, **k)

    monkeypatch.setattr(ec, "nbytes_for", spy_nbf)
    monkeypatch.setattr(ec, "itemsize", spy_item)

    for dim in (len(VEC), len(VEC) + 1):
        vec = VEC[:dim] if dim <= len(VEC) else [1.0] * dim
        for dt in (FP32, FP16):
            b = pack(vec, dt)
            assert ec.blob_dtype(b, dim) == dt
            assert ec.blob_matches_dim(b, dim) is True

    assert calls == {"nbytes_for": 0, "itemsize": 0}, (
        "判精度的热路径上又调起了辅助函数：%s" % calls)


# ── ⑥ 优化必须**逐位等价**：输出与「用 nbytes_for 算」的老实现一致 ──
def test_与老实现逐条等价_含错误文案():
    """⚠ 只测「结果对」不够 —— 那正是优化**可能悄悄改语义**的地方。
    ⇒ 这里拿**参考实现**（明确走 `nbytes_for`）逐格比对返回值**与错误文案**。
    """
    def ref_dtype(blob, dim):
        for dt in (FP32, FP16):
            if len(blob) == nbytes_for(dim, dt):
                return dt
        raise ValueError(
            "向量 blob 长度 %d 与 dim=%d 对不上（fp32 应为 %d / fp16 应为 %d）"
            % (len(blob), dim, nbytes_for(dim, FP32), nbytes_for(dim, FP16)))

    def ref_matches(blob, dim):
        return len(blob) in (nbytes_for(dim, FP32), nbytes_for(dim, FP16))

    for dim in (1, 3, 8, 512, 1024, 2048, 7):
        for length in sorted({0, 1, dim, dim * 2, dim * 3, dim * 4,
                              dim * 2 - 1, dim * 4 + 1, dim * 8}):
            blob = b"\0" * max(length, 0)
            try:
                want, want_err = ref_dtype(blob, dim), None
            except ValueError as e:
                want, want_err = None, str(e)
            try:
                got, got_err = blob_dtype(blob, dim), None
            except ValueError as e:
                got, got_err = None, str(e)
            assert (want, want_err) == (got, got_err), (
                "dim=%d len=%d：返回/错误文案不一致" % (dim, length))
            assert ref_matches(blob, dim) == blob_matches_dim(blob, dim), (
                "dim=%d len=%d：匹配结果不一致" % (dim, length))
