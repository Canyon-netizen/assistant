#!/usr/bin/env python3
"""向量 blob 的**唯一编解码入口** —— `embeddings.vector` 列怎么存、怎么读。

## 为什么要有这个模块（2026-10-09）

改存储精度（fp32 → fp16）时必须同时看清三处，而它们原本各写各的：

    写  scripts/papers/backfill_embeddings.py::pack   struct.pack("%df", *vec)
                                              ⚠ 没有字节序前缀 ⇒ 隐含**本机**字节序
    读1 scripts/papers/score_papers.py               struct.unpack("<%df", blob)   显式小端
    读2 indexer/search.py                     np.frombuffer(blob, float32)  原生

本机上三者一致，于是看不出问题；但只要有一台机器字节序不同，或有人改了其中
一处的字面量，写入与读取就会**静默**对不上 —— 症状是余弦全错，
而库里的行数、dim、模长检查**全都通过**。

⇒ 一处实现，三方调用。字节序在此**固定为小端**（`"<"`），
不再依赖本机。

## fp32 / fp16 怎么区分（关键设计）

**靠 `len(blob)` 就能无歧义地区分，不需要加列、不需要 flag、不需要停机**：

    len(blob) == dim * 4  → fp32
    len(blob) == dim * 2  → fp16

⇒ 于是 **fp32 与 fp16 的行可以同库共存**，迁移可以一行一行做、
随时中断、随时继续；任何一条读路径都同时认这两种。
这比「加一列 `dtype`」好得多：加列要改 schema、要改所有写入方、
还要处理存量行填 `NULL` 的中间态。

⚠⚠ 但也正因为**没有列**兜底，`blob_matches_dim()` 必须用**两种**长度去判。
`indexer/search.py` 原来写的是 `len(blob) // 4 == qdim` —— 存成 fp16 后
`dim*2//4 = dim/2 ≠ qdim` ⇒ **全部向量被当成「维度不符」静默跳过**，
向量腿无声消失，还打印一句「库里的向量与 bge-m3 不可比」。
⇒ 那正是本项目反复治的那族假绿灯，已由 `tests/core/test_embed_codec.py` 钉住。

## 精度代价（真库实测，见 `.runtime/probe_fp16_embeddings.py`）

67395 条 × 1024 维：fp32 本体 276.0 MB → fp16 138.0 MB（省 138.0 MB = 全库 19.2%）。
检索质量：8 条查询 top-10 重合 **1.00**，余弦漂移最大 **1.51e-05**
（预登记阈值 1e-3，低两个数量级，非擦边）。
"""
from __future__ import annotations

import struct
from typing import Any, List, Sequence

FP32 = "fp32"
FP16 = "fp16"

#: 字节序固定为**小端**。不写前缀的 `"%df"` 是本机字节序 —— 那让库文件
#: 在别的机器上可能读出垃圾，而所有自检都还是绿的。
_FMT = {FP32: "<%df", FP16: "<%de"}
_ITEMSIZE = {FP32: 4, FP16: 2}

#: numpy 的 dtype 名（`np.float16` 的 `.name` 就是 "float16"）
_NP_NAME = {FP32: "float32", FP16: "float16"}


def itemsize(dtype: str) -> int:
    """一个向量分量占几字节。"""
    if dtype not in _ITEMSIZE:
        raise ValueError("未知 dtype %r（支持 %s）" % (dtype, sorted(_ITEMSIZE)))
    return _ITEMSIZE[dtype]


def nbytes_for(dim: int, dtype: str) -> int:
    """`dim` 维向量按 `dtype` 存成 blob 应当有多少字节。"""
    return int(dim) * itemsize(dtype)


# ⚠⚠⚴ 2026-10-15：**热路径上不要调函数。**
# `indexer/search.py` 的向量腿对每条向量做**两次**精度判定
# （先 `blob_matches_dim` 筛维度、再 `unpack_np`→`blob_dtype` 读），
# 而全库 974,548 条 ⇒ 判精度一度**比真解码还贵**：
#     cProfile（3 次 retrieve 合计 17.3 s）
#         nbytes_for    9,421,524 次 → 1.602 s
#         itemsize      9,421,524 次 → 0.463 s
#         np.frombuffer 2,923,644 次 → 0.541 s   ← 真正的解码只有这么多
# ⇒ 原来每次判定要 4 层 Python 调用（`nbytes_for` → `itemsize`），
#   每行 8 次。⚗ 现在直接用 `_ITEMSIZE` 的值算，**输出逐位不变**
#   （判据 T1–T4 与错误文案都逐条比对）。
# ⚠ 单一事实来源仍是 `_ITEMSIZE` —— 这里只是把它读进局部名，不再每次查表。
_F32_B = _ITEMSIZE[FP32]
_F16_B = _ITEMSIZE[FP16]


def blob_dtype(blob: bytes, dim: int) -> str:
    """由**长度**判定 blob 的精度。长度对不上就抛，不猜。"""
    n = len(blob)
    d = int(dim)
    if n == d * _F32_B:
        return FP32
    if n == d * _F16_B:
        return FP16
    raise ValueError(
        "向量 blob 长度 %d 与 dim=%d 对不上（fp32 应为 %d / fp16 应为 %d）"
        % (n, d, d * _F32_B, d * _F16_B))


def blob_matches_dim(blob: bytes, dim: int) -> bool:
    """这条向量是不是 `dim` 维的（fp32 或 fp16 都认）。

    ⚠ 这是 `indexer/search.py` 原来那行 `len(blob) // 4 == qdim` 的替代品：
    那个写法只认 fp32，fp16 行会被当成「维度不符」**静默跳过**。
    """
    n = len(blob)
    d = int(dim)
    return n == d * _F32_B or n == d * _F16_B


def pack(vec: Sequence[float], dtype: str = FP32) -> bytes:
    """向量 → blob。默认 fp32（保持既有行为不变）。"""
    fmt = _FMT.get(dtype)
    if fmt is None:
        raise ValueError("未知 dtype %r（支持 %s）" % (dtype, sorted(_FMT)))
    return struct.pack(fmt % len(vec), *vec)


def unpack(blob: bytes, dim: int) -> List[float]:
    """blob → 向量（纯 python，没有 numpy 也能用）。

    ⚠ 精度由 `len(blob)` 自动判定，调用方**不需要**知道自己读的是哪种。
    """
    return list(struct.unpack(_FMT[blob_dtype(blob, dim)] % int(dim), blob))


def unpack_np(blob: bytes, dim: int, np: Any) -> Any:
    """blob → `np.ndarray`（fp32，读出来就是 float32，供点积直接用）。

    ⚠ fp16 走 `astype(np.float32)` —— 存的时候已经截断过，
    再读成 float16 反而会在点积里二次损失。
    """
    dtype = blob_dtype(blob, dim)
    if dtype == FP32:
        return np.frombuffer(blob, dtype=np.float32, count=int(dim))
    return np.frombuffer(blob, dtype=np.float16, count=int(dim)).astype(np.float32)


def dtype_of_array(np: Any, arr: Any) -> str:
    """由 numpy 数组的 dtype 反推本模块的精度名（写侧用）。"""
    name = np.dtype(arr.dtype).name if hasattr(np, "dtype") else arr.dtype.name
    for dt, npn in _NP_NAME.items():
        if name == npn:
            return dt
    raise ValueError("numpy dtype %r 不认识（支持 %s）"
                     % (name, sorted(_NP_NAME.values())))


def describe(counts: Sequence[int]) -> str:
    """把 `(fp32条数, fp16条数)` 讲成人话，写迁移脚本的输出用。"""
    n32, n16 = int(counts[0]), int(counts[1])
    return " · ".join("%d 条 %s" % (n, dt) for n, dt in
                      ((n32, FP32), (n16, FP16)))
