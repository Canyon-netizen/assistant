#!/usr/bin/env python3
"""tests/indexer/test_cosine_scores_chunked.py —— 分块余弦**不许改分数**

## 背景（2026-10-22 实测）

真库（96 万向量 × 1024 维）上 `np.linalg.norm(mat, axis=1)` 会再分配一份
**和矩阵一样大**的临时数组（3.94 GB）⇒ 第一次向量检索实测 4.55 s。
改成**分块算范数**后冷启动降到 2.50 s（1.8×），且**峰值临时内存
3.94 GB → 200 MB**（这是 16 GB 机器上 swap 被顶到 15 GB 的元凶）。

## 为什么这条判据钉的是「逐位」而不是「差不多」

名次变了 = 检索结果变了，而 RRF 按名次融合 ⇒ 名次一跳就是用户看到的东西变了。
但**分数差 1e-06 与分数差 0.01 同样是「变了」** —— 前者可能今天不翻页、
明天换台机器就翻页。所以这里钉**逐位相同**。

## ⚠⚠ 本轮实测到的最要紧的一条：点积**不许**分块

    分块大小    点积是否逐位相同
    1          ❌ 最大差 1.07e-06
    7          ❌ 最大差 1.67e-06
    1000+      ✅ 逐位相同

⇒ `block @ q` 与 `mat @ q` **不是同一个数**（BLAS 的 gemv 随矩阵形状换内核
⇒ 求和顺序变了）。所以产品实现只分块**范数**（逐行归约 ⇒ 可证等价），
**点积留在整块**。本文件把这条钉住：变异台里有一个「点积也分块」的变体，
它**必须**与整块结果不同 —— 否则这条判据就没有牙齿。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

np = pytest.importorskip("numpy", reason="没装 numpy 就没法验矩阵路径")

from indexer.search import _cosine_scores, _cosine_scores_block  # noqa: E402

DIM = 64


def _mat(n, seed=7, dim=DIM):
    rng = np.random.default_rng(seed)
    return rng.normal(size=(n, dim)).astype(np.float32)


def _q(seed=11, dim=DIM):
    return np.random.default_rng(seed).normal(size=dim).astype(np.float32)


# ───────────────── ① 分块前后逐位相同 ─────────────────


@pytest.mark.parametrize("chunk", [1, 2, 7, 63, 64, 65, 1000, 50_000])
def test_分块与不分块的分数逐位相同(chunk):
    """**逐位**，不是「差不多」。

    覆盖了：块大小 1（每行一块）、恰好整除、差一行（65 vs 64）、
    以及远大于/远小于矩阵的块。
    """
    mat = _mat(137)
    q = _q()
    ref = _cosine_scores(mat, q, chunk_rows=0)      # 分块前的公式（逐字照抄）
    got = _cosine_scores(mat, q, chunk_rows=chunk)
    assert np.array_equal(ref, got), (
        "分块改了分数（chunk=%d）：最大差 %.3e"
        % (chunk, float(np.abs(ref - got).max())))


def test_名次逐条相同():
    """分数一样还不够 —— 名次也要一样（RRF 按名次融合）。"""
    mat = _mat(500)
    q = _q()
    ref = _cosine_scores(mat, q, chunk_rows=0)
    got = _cosine_scores(mat, q, chunk_rows=64)
    assert list(np.argsort(-ref, kind="stable")[:30]) == \
        list(np.argsort(-got, kind="stable")[:30])


def test_零向量仍记0分而不是nan():
    """分块不许把「零向量记 0」这个修复弄丢（那是 2026-10-01 的修复）。"""
    mat = np.zeros((5, DIM), dtype=np.float32)
    mat[3] = 0.5
    # ⚠ q 用**全 1** 而不是随机向量：随机 q 与 `[0.5]*DIM` 的余弦**可能为负**
    #   （实测 -0.0625）⇒ 断言 `> 0` 会变成在测随机数。
    q = np.ones(DIM, dtype=np.float32)
    for chunk in (0, 2, 64):
        sc = _cosine_scores(mat, q, chunk_rows=chunk)
        assert np.isfinite(sc).all(), sc
        assert sc[0] == 0.0 and sc[4] == 0.0, sc
        assert sc[3] > 0.0, sc


def test_空矩阵与单行不炸():
    empty = np.zeros((0, DIM), dtype=np.float32)
    for chunk in (0, 1, 64):
        sc = _cosine_scores(empty, _q(), chunk_rows=chunk)
        assert sc.shape == (0,), sc.shape
    one = _mat(1)
    for chunk in (0, 1, 64):
        a = _cosine_scores(one, _q(), chunk_rows=0)
        b = _cosine_scores(one, _q(), chunk_rows=chunk)
        assert np.array_equal(a, b)


def test_分块公式本身没有被改写():
    """`_cosine_scores_block` 是「分块前的公式」的逐字副本。

    ⚠ 这条不是形式主义：`chunk_rows=0` 走的就是它 ⇒ 判据拿它当**参照系**。
    如果有人改了块里的公式，参照系就跟着变了 ⇒ 所有「逐位相同」都变成
    自证（拿改过的东西比改过的东西）。
    """
    mat = _mat(20)
    q = _q()
    norms = np.linalg.norm(mat, axis=1) * np.linalg.norm(q)
    safe = np.where(norms > 0, norms, 1.0)
    want = np.where(norms > 0, (mat @ q) / safe, 0.0)
    assert np.array_equal(_cosine_scores_block(mat, q), want)


# ───────────────── ② 变异台：这条判据有牙齿吗 ─────────────────


def test_变异_点积也分块时判据必须能分辨():
    """**变异体**：把点积也分块（产品实现**没有**这么做）。

    ⚠ 这个变异体与产品实现的差别**只有一处**：点积是分块算的。
      公式、范数的分块方式都一模一样 ⇒ 所以两者一旦不同，
      差异就**只能**来自「点积被分块」。

    2026-10-22 实测：chunk=1/7 时点积逐位不同（差 1e-06），
    chunk≥1000 时碰巧相同 ⇒ 这个变体在 chunk=1 上必须**与整块不同**。

    ⇒ 若哪天 BLAS 换了内核、让分块点积也逐位相同，这条变异会失效
    （它会从「能分辨」变成「分辨不出」）—— 那时判据要改成**钉住
    「点积必须留在整块」这个结构**，而不是钉住数值。
    本轮先把它钉住，失效的那天再说。
    """
    mat = _mat(64)
    q = _q()

    def mutant_chunked_dot(mat, q, chunk_rows=1):
        """变异体：范数分块（与产品一致）+ **点积也分块**（产品没有）。"""
        n = mat.shape[0]
        norms = np.empty(n, dtype=np.float32)
        dots = np.empty(n, dtype=np.float32)
        for s in range(0, n, chunk_rows):
            blk = mat[s:s + chunk_rows]
            norms[s:s + blk.shape[0]] = np.linalg.norm(blk, axis=1)
            dots[s:s + blk.shape[0]] = blk @ q
        norms = norms * np.linalg.norm(q)
        safe = np.where(norms > 0, norms, 1.0)
        return np.where(norms > 0, dots / safe, 0.0)

    ref = _cosine_scores(mat, q, chunk_rows=0)
    mutant = mutant_chunked_dot(mat, q, chunk_rows=1)
    assert not np.array_equal(ref, mutant), (
        "变异体与参照系逐位相同 ⇒ 这条判据分辨不出「点积被分块」"
        "（BLAS 内核可能变了 ⇒ 该改钉结构而不是钉数值）")


def test_变异_分块边界错位时判据必须能分辨():
    """**变异体**：分块算范数时把块起点写错（`s+1` 而不是 `s`）。

    这是「分块实现写错了」这一族里最常见的一种 —— 少一行、多一行、
    块边界错位。判据必须在它上面红。
    """
    mat = _mat(137)
    q = _q()

    def mutant_off_by_one(mat, q, chunk_rows=32):
        n = mat.shape[0]
        out = np.zeros(n, dtype=np.float32)
        for s in range(0, n, chunk_rows):
            part = np.linalg.norm(mat[s:s + chunk_rows], axis=1)
            e = min(s + 1 + part.shape[0], n)
            out[s + 1:e] = part[:e - (s + 1)]
        out = out * np.linalg.norm(q)
        safe = np.where(out > 0, out, 1.0)
        return np.where(out > 0, (mat @ q) / safe, 0.0)

    ref = _cosine_scores(mat, q, chunk_rows=0)
    assert not np.array_equal(ref, mutant_off_by_one(mat, q))
