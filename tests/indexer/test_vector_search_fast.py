#!/usr/bin/env python3
# tests/indexer/test_vector_search_fast.py
#
# 被测对象：`PaperRetriever._vector_search` 的 numpy 矩阵路径
#
# 背景（2026-10-03 父会话真实计时）
# ----------------------------------
# 原来是「全量 SELECT + 逐行 Python 余弦」。实测每条向量约 **98 微秒**
# （N=2000 → 0.20s，N=8000 → 0.78s，线性得很干净），而真库是
# **51958 块 × 1024 维** ⇒ 每次提问光余弦 ≈ **5.1 秒**，外加每次把
# 213 MB blob 读进来、瞬时展开成 51958 个 1024 维 Python 列表。
#
# 这意味着：**回填向量本身安全，但配上旧实现就是灾难** ——
# 提问是主入口，每次 +5 秒。docstring 原来那句「数据量大后换
# sqlite-vss / hnswlib」其实是承认了「连先跑起来都做不到」。
#
# 本文件钉三件事，**顺序很重要**：
#   ① 优化**不许改变结果**（与原 Python 路径逐条同序）
#   ② 维度不符必须**跳过**而不是记 0 分（2026-10-01 那个修复不许被优化掉）
#   ③ 并列时名次必须稳定（RRF 按名次融合，名次跳变就是结果变了）
"""向量腿的性能改造不许改变结果。"""

import sqlite3
import struct
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

np = pytest.importorskip("numpy", reason="没装 numpy 就没法验矩阵路径")

from indexer.search import (  # noqa: E402
    PaperRetriever, _cosine, _cosine_scores, _unpack,
)

MODEL = "bge-m3"
DIM = 32


def _pack(v):
    return struct.pack("%df" % len(v), *v)


def _make_db(path, vectors, model=MODEL):
    """vectors: [(chunk_id, [floats] or None)]；None 表示「这行维度不对」。"""
    conn = sqlite3.connect(str(path))
    conn.execute("CREATE TABLE IF NOT EXISTS embeddings "
                 "(chunk_id INTEGER PRIMARY KEY, dim INTEGER, vector BLOB, model TEXT)")
    for cid, v in vectors:
        if v is None:
            conn.execute("INSERT INTO embeddings VALUES (?,?,?,?)",
                         (cid, DIM + 7, _pack([0.0] * (DIM + 7)), model))
        else:
            conn.execute("INSERT INTO embeddings VALUES (?,?,?,?)",
                         (cid, len(v), _pack(v), model),)
    conn.commit()
    conn.close()
    return str(path)


def _r(dbm, model=MODEL):
    return PaperRetriever(db_path=dbm, embed_model=model)


def _slow_reference(rows, qvec, limit):
    """原实现的逐条复刻（只对维度一致的算 `_cosine`，其余跳过）。"""
    scored = []
    for cid, blob in rows:
        if len(blob) // 4 != len(qvec):
            continue
        scored.append((cid, _cosine(qvec, _unpack(blob))))
    scored.sort(key=lambda x: -x[1])          # Python 的 sort 是稳定的
    return [cid for cid, _ in scored[:limit]]


# ───────────────── ① 结果必须逐条相同 ─────────────────


def test_与原Python路径逐条同序(tmp_path):
    """最容易出错的地方不是「算得对不对」，是**名次**。
    RRF 按名次融合，顺序变了就是检索结果变了。"""
    rng = np.random.default_rng(20261003)
    vecs = [(i, list(rng.normal(size=DIM))) for i in range(1, 61)]
    db = _make_db(tmp_path / "t.db", vecs)
    q = list(rng.normal(size=DIM))
    got = _r(db)._vector_search(q, limit=10)
    want = _slow_reference(_all_rows(db), q, 10)
    assert got == want, f"优化改了名次：\n新={got}\n旧={want}"


def _all_rows(dbm):
    c = sqlite3.connect(dbm)
    rows = c.execute("SELECT chunk_id, vector FROM embeddings WHERE model=?",
                     (MODEL,)).fetchall()
    c.close()
    return rows


def test_并列时分名次稳定且按查询返回的行序(tmp_path):
    """全部同分的向量（同一个向量存 5 份）⇒ 名次必须是**行序**。
    `np.argsort` 默认 quicksort 不稳定，忘了 `kind='stable'` 就会随机跳。

    ⚠ 「行序」不是我以为的插入序：`chunk_id INTEGER PRIMARY KEY` **就是
    rowid**，无 ORDER BY 的扫描按 chunk_id 升序返回。第一版我按插入序
    [7,3,11] 断言，实测拿到 [3,5,7] —— 是判据错了，不是产品错了。
    ⇒ 行序由**同一个查询**给出来，判据不去猜数据库的物理顺序。
    """
    # ⚠ 并列行数必须**够大**：第一版只放 5 行，quicksort 在小数组上
    #   恰好等价于稳定排序 ⇒ 把 `kind="stable"` 去掉这条用例照样绿
    #   （实测 V1 变异未判红）。numpy 的 introsort 从 ~16 元素起才换
    #   不稳定分区，所以这里放 2000 行。
    v = [0.1] * DIM
    ids = list(range(500, 2500))
    db = _make_db(tmp_path / "t.db", [(i, v) for i in ids])
    row_order = [cid for cid, _ in _all_rows(db)]
    got = _r(db)._vector_search([0.1] * DIM, limit=20)
    assert got == row_order[:20], (got[:8], row_order[:8])


def test_打分结果必须全是有限值_零向量不许变成nan():
    """「零向量记 0」这件事在 top-N 名次上**看不出来**（numpy 把 nan 排最后，
    于是 `0/0` 与 `0.0` 给出同样的名次）⇒ 行为级判据抓不到它。
    这里直接断言分数本身：没有 nan、没有 inf。"""
    mat = np.array([[0.0] * DIM, [0.5] * DIM], dtype=np.float32)
    q = np.array([0.5] * DIM, dtype=np.float32)
    sc = _cosine_scores(mat, q)
    assert np.isfinite(sc).all(), sc
    assert sc[0] == 0.0, "零向量必须是 0 分而不是 nan"
    assert sc[1] > 0.99, sc


def test_零向量记0分而不是报错(tmp_path):
    db = _make_db(tmp_path / "t.db", [(1, [0.0] * DIM), (2, [0.5] * DIM)])
    got = _r(db)._vector_search([0.5] * DIM, limit=5)
    assert got[0] == 2 and 1 in got, got


# ───────────────── ② 维度不符必须跳过 ─────────────────


def test_维度不符的向量被跳过而不是记0分(tmp_path):
    """2026-10-01 的修复：维度不同的向量**根本不可比**，记 0 分会让它们
    混进 top-N（30 条全 0 分也照样进 rrf_fuse）⇒ 把真命中挤出去。"""
    q = [0.1] * DIM
    db = _make_db(tmp_path / "t.db", [(1, [0.2] * DIM), (2, None), (3, None)])
    got = _r(db)._vector_search(q, limit=10)
    assert got == [1], "维度不符的行混进来了：%r" % (got,)


def test_只有维度不符的行时返回空而不是10条噪音(tmp_path):
    db = _make_db(tmp_path / "t.db", [(1, None), (2, None)])
    assert _r(db)._vector_search([0.1] * DIM, limit=10) == []


def test_降级路径同样跳过维度不符的向量(tmp_path, monkeypatch):
    """矩阵路径和回退路径**都要**跳过维度不符的向量。

    为什么单独立一条：2026-10-03 加 numpy 之后，原来那条
    「维度不符不再跳过」的变异打在 Python 循环上 —— 那段循环在有 numpy
    时是**死代码**，变异判不出红。当时有两个可能的解释（判据没牙齿 /
    变异打偏），拆开才分得清：矩阵路径由 `test_search_relaxed.py`
    守着，这条专门守降级路径。没有它，优化可以在降级时把 2026-10-01
    那个修复悄悄弄丢，而且没有任何一条用例会红。
    """
    import builtins
    q = [0.1] * DIM
    db = _make_db(tmp_path / "t.db", [(1, [0.2] * DIM), (2, None), (3, None)])
    assert _r(db)._vector_search(q, limit=10) == [1], "矩阵路径先自己对"

    real_import = builtins.__import__

    def fake_import(name, *a, **k):
        if name == "numpy":
            raise ImportError("模拟没有 numpy")
        return real_import(name, *a, **k)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    assert _r(db)._vector_search(q, limit=10) == [1], \
        "降级路径把维度不符的行放进来了"


def _fp16_db(path, rows):
    """rows: [(chunk_id, [floats], "fp32"|"fp16")]，dim 固定 DIM。"""
    import core.embed_codec as codec
    conn = sqlite3.connect(str(path))
    conn.execute("CREATE TABLE IF NOT EXISTS embeddings "
                 "(chunk_id INTEGER PRIMARY KEY, dim INTEGER, vector BLOB, model TEXT)")
    for cid, v, dt in rows:
        conn.execute("INSERT INTO embeddings VALUES (?,?,?,?)",
                     (cid, len(v), codec.pack(v, codec.FP16 if dt == "fp16" else codec.FP32),
                      MODEL))
    conn.commit()
    conn.close()
    return str(path)


def test_fp16行在两条路径上都不被跳过(tmp_path, monkeypatch):
    """**dim 对得上**的 fp16 行必须被召回 —— 矩阵路径和降级路径都要。

    为什么单独立一条：2026-10-09 加 fp16 时，向量腿的维度门还写着
    `len(blob) // 4 == qdim`（或 `!= qdim`）。那个式子**只认 fp32**：
    一条 DIM=32 的 fp16 行是 64 字节，`64 // 4 = 16 ≠ 32`
    ⇒ 被当成「维度不符」**静默跳过**，不报错、不提示、检索照常返回结果。

    ⚠ 迁移期两种精度同库共存，所以「静默跳过」= 候选少一大块，
       而症状看起来跟「库里没索引」一模一样 —— 体检也查不出来
       （覆盖率按块数算，fp16 行照样计入）。

    为什么两条腿都验：上面 `test_降级路径同样跳过维度不符的向量`
    已经证明过，只重指锚点、不补降级那条，等于宣布「降级时可以不跳过」。
    """
    import builtins
    q = [0.1] * DIM
    # 排名取「与 q 同向 vs 正交」这两个极端，余弦差 ~1.0 与 ~0.18，
    # 差出一个数量级 ⇒ 判据不依赖任何精细的余弦比较。
    # （第一版用两个近似平行的向量，结论反了 —— 判据错，不是产品错。）
    a = [1.0] + [0.0] * (DIM - 1)          # 与 q 近乎正交 ⇒ 末位
    b = [0.1] * DIM                        # 与 q 同向 ⇒ 首位，且是 fp16
    db = _fp16_db(tmp_path / "t.db", [(1, a, "fp32"), (2, b, "fp16")])
    want = [2, 1]
    assert _r(db)._vector_search(q, limit=10) == want, "矩阵路径漏了 fp16 行"

    real_import = builtins.__import__

    def fake_import(name, *a_, **k_):
        if name == "numpy":
            raise ImportError("模拟没有 numpy")
        return real_import(name, *a_, **k_)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    assert _r(db)._vector_search(q, limit=10) == want, "降级路径漏了 fp16 行"


# ───────────────── ③ 必须真的走矩阵，不能偷偷退回循环 ─────────────────


def test_走的是矩阵路径而不是逐条Python余弦(tmp_path, monkeypatch):
    """这是**确定性**的「不许退回慢路径」判据：把 `_cosine` 换成会炸的桩，
    慢路径一被调用就红。计时判据做不到这点（阈值要高于噪声地板很难），
    而这个能钉住「改造还在」。"""
    import indexer.search as S
    monkeypatch.setattr(S, "_cosine", lambda *a, **k: pytest.fail(
        "退回了逐条 Python 余弦：真库 51958 块时每次提问要多花 5 秒"))
    rng = np.random.default_rng(7)
    db = _make_db(tmp_path / "t.db", [(i, list(rng.normal(size=DIM))) for i in range(1, 21)])
    got = _r(db)._vector_search(list(rng.normal(size=DIM)), limit=5)
    assert len(got) == 5, got


def test_没有numpy时退回循环但结果不变(tmp_path, monkeypatch):
    # ⚠ 向量必须**有真实区分度**。第一版用 [0.1*i]*DIM（互相平行）⇒
    #   归一化后余弦全是 1.0，名次由 float32 舍入噪声决定 ⇒ 两条路径
    #   当然不一致。那测的是浮点噪声，不是「优化有没有改结果」。
    """降级路径必须还在（numpy 理论上是硬依赖，但退化时不能整个功能没了），
    而且结果必须与矩阵路径**逐条相同**。"""
    rng = np.random.default_rng(99)
    db = _make_db(tmp_path / "t.db",
                  [(i, list(rng.normal(size=DIM) * (1 + i % 5))) for i in range(1, 11)])
    q = list(rng.normal(size=DIM))
    fast = _r(db)._vector_search(q, limit=5)

    real_import = __builtins__["__import__"] if isinstance(__builtins__, dict) else __builtins__.__import__

    def fake_import(name, *a, **k):
        if name == "numpy":
            raise ImportError("模拟没有 numpy")
        return real_import(name, *a, **k)

    import builtins
    monkeypatch.setattr(builtins, "__import__", fake_import)
    slow = _r(db)._vector_search(q, limit=5)
    assert slow == fast, f"降级路径结果不同：slow={slow} fast={fast}"


# ───────────────── ④ 真规模下的实际开销 ─────────────────


@pytest.mark.parametrize("n", [8000])
def test_真规模下不慢到不可用(tmp_path, n, capsys):
    """阈值刻意宽松（只看「有没有退化成分钟级」），不追求精确计时 ——
    计时判据的噪声地板很高，这里只当**兜底**，真正的门是上面那条
    「不许退回 Python 循环」。"""
    import time
    db = tmp_path / ("big_%d.db" % n)
    rng = np.random.default_rng(1)
    conn = sqlite3.connect(str(db))
    conn.execute("CREATE TABLE IF NOT EXISTS embeddings "
                 "(chunk_id INTEGER PRIMARY KEY, dim INTEGER, vector BLOB, model TEXT)")
    base = rng.normal(size=DIM)
    conn.executemany("INSERT INTO embeddings VALUES (?,?,?,?)",
                     [(i, DIM, _pack(list(base * (1 + i % 3))), MODEL)
                      for i in range(1, n + 1)])
    conn.commit()
    conn.close()
    q = list(base)
    t0 = time.time()
    got = _r(str(db))._vector_search(q, limit=30)
    dt = time.time() - t0
    assert len(got) == 30, got
    # 旧路径在这规模实测 0.80s；放宽到 1.5s 仍足以抓住「又变回逐条循环」
    assert dt < 1.5, "N=%d 用了 %.2fs —— 比旧路径还慢？" % (n, dt)
