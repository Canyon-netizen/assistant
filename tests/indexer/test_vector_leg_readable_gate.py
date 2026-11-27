#!/usr/bin/env python3
"""tests/indexer/test_vector_leg_readable_gate.py —— 向量腿的**可读性闸门**（D27）

## 背景（2026-10-22 实测 · 用户拍板）

用户的要求：「检索返回的必须是**能直接读下去、能直接引用**的正文段落，
而不是小节标题碎片、参考文献或公式区标记」。

实测（副本 · 15 条查询 · top_k=10 · 口径 `core/chunk_quality`）：

    能直接读（body）   向量腿 **81.9%**   纯 FTS **96.6%**
    短块（short）      向量腿 **16.8%**   纯 FTS **0%**

⇒ 向量腿**拓宽了召回面**，但**排出来的位次里塞着标题碎片**
⇒ ⇒ 用户拍板：**查询期过滤**（向量腿候选里的短块不进结果）。

## 这条判据钉的三件事

① **闸门真的挡**：短块排第一时也不许进结果
② **`math` 不挡**：账本 D14 实测 401/407（98.5%）的公式区块剥掉标记后
   是**正常散文** ⇒ 挡它等于扔好内容
③ **两条路结果一样**：装没装 numpy **不许**改变结果（慢路 94 秒 / 快路 7 秒）

## ⚠ 判据不许用「长度 < N」当闸门

账本已记：短块里 **3.37%** 是**有信息量**的小节标题（`## 2 Preliminary`），
真残骸只占 **1.29%** ⇒ 一刀切会连真标题一起扔
⇒ 产品用的是仓里**唯一那份**分类（`core/chunk_quality.classify_chunk`）。
"""
from __future__ import annotations

import builtins
import sqlite3
import struct
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

np = pytest.importorskip("numpy", reason="没装 numpy 就没法验矩阵路径")

from indexer.search import PaperRetriever  # noqa: E402

MODEL = "bge-m3"
DIM = 32

#: 一段**正常的正文**（> 40 字符 · 不是标题 ⇒ 分类为 body）
BODY = ("We propose a routing mechanism that dispatches every request to a "
        "specialized model, which keeps the latency low and the cost bounded.")

#: 一段**小节标题碎片**（< 40 字符 ⇒ 分类为 short）
HEADING = "3. Method"

#: 一段**含公式区标记**的正文（分类为 math ⇒ 闸门**不许**挡它）
#: ⚠ 账本 D14：这类块 401/407（98.5%）剥掉标记后是正常散文。
MATH_BLOCK = "We study the policy objective.\x00 sign( \x01) and the update rule."


def _make_db(path, rows):
    """rows: [(chunk_id, text, section)]，每条配一条**同向**的向量。

    ⚠ 向量一律用**同一个方向**（全 0.1）⇒ 余弦全并列 ⇒ 名次由**行序**决定
    （`chunk_id` 升序）⇒ 判据不依赖浮点噪声。
    """
    conn = sqlite3.connect(str(path))
    conn.execute("CREATE TABLE IF NOT EXISTS chunks "
                 "(id INTEGER PRIMARY KEY, paper_id TEXT, seq INTEGER, "
                 "text TEXT, section TEXT, tokens INTEGER)")
    conn.execute("CREATE TABLE IF NOT EXISTS embeddings "
                 "(chunk_id INTEGER PRIMARY KEY, dim INTEGER, vector BLOB, model TEXT)")
    for cid, text, section in rows:
        conn.execute("INSERT INTO chunks VALUES (?,?,?,?,?,?)",
                     (cid, "p:%d" % cid, 0, text, section, len(text)))
        conn.execute("INSERT INTO embeddings VALUES (?,?,?,?)",
                     (cid, DIM, struct.pack("<%df" % DIM, *([0.1] * DIM)), MODEL))
    conn.commit()
    conn.close()
    return str(path)


def _r(dbm):
    return PaperRetriever(db_path=dbm, embed_model=MODEL)


# ───────────────── ① 闸门真的挡 ─────────────────


def test_短块排第一也不许进结果(tmp_path):
    """短块在**最前面**（行序第一 ⇒ 余弦并列时名次第一）⇒ 闸门必须挡掉它。"""
    db = _make_db(tmp_path / "t.db", [
        (1, HEADING, "3. Method"),
        (2, BODY, "Introduction"),
    ])
    got = _r(db)._vector_search([0.1] * DIM, limit=10)
    assert 1 not in got, "小节标题碎片进了结果：%r" % (got,)
    assert 2 in got, "正文块被误伤了：%r" % (got,)


def test_挡掉之后仍然凑得满limit(tmp_path):
    """⚠ 窗口必须比 limit 深 ⇒ 剔完不能把结果凑不满。

    这里 3 个短块 + 2 个正文块，`limit=2` ⇒ 剔完还剩 2 条 ⇒ 必须是 2 条。
    """
    rows = [(1, HEADING, ""), (2, HEADING, ""), (3, HEADING, ""),
            (4, BODY, ""), (5, BODY, "")]
    db = _make_db(tmp_path / "t.db", rows)
    got = _r(db)._vector_search([0.1] * DIM, limit=2)
    assert len(got) == 2, got
    assert set(got) == {4, 5}, got


# ───────────────── ② math 不挡 ─────────────────


def test_公式区标记的块不许被挡(tmp_path):
    """⚠ 账本 D14：401/407（98.5%）剥掉标记后是**正常散文** ⇒ 挡它等于扔好内容。

    ⚠⚠ **要钉两件事，不能只钉结果集**（2026-10-22 补）：
    「剔空就放行」那条退路（`_apply_readable_gate`）让**结果集**在
    「闸门正确」与「闸门把 math 也挡了」两种情况下**一样**
    ⇒ ⇒ 只看结果集就**分辨不出** ⇒ ⇒ 必须另钉**剔除数**：
    正确版剔 0 条 · 错版剔 1 条 ⇒ ⇒ 这才是**有牙齿**的判据。
    """
    db = _make_db(tmp_path / "t.db", [(1, MATH_BLOCK, "Method")])
    r = _r(db)
    got = r._vector_search([0.1] * DIM, limit=10)
    assert got == [1], "公式区块被闸门挡掉了（不该）：%r" % (got,)
    assert r._vector_dropped_unreadable == 0, (
        "公式区块被算进了剔除数（不该）：%r"
        % (r._vector_dropped_unreadable,))


# ───────────────── ③ 两条路结果一样 ─────────────────


def test_有numpy与没numpy结果一样(tmp_path, monkeypatch):
    """⚠ 装没装 numpy **不许**改变结果 —— 慢路 94 秒 / 快路 7 秒，
    但**给用户的答案必须一样**。

    （这一条 2026-10-22 新增：闸门如果只加在快路上，两条路就会分叉。）
    """
    db = _make_db(tmp_path / "t.db", [
        (1, HEADING, "3. Method"),
        (2, BODY, "Introduction"),
        (3, MATH_BLOCK, "Method"),
    ])
    fast = _r(db)._vector_search([0.1] * DIM, limit=10)

    real_import = builtins.__import__

    def fake_import(name, *a, **k):
        if name == "numpy" or name.startswith("numpy."):
            raise ImportError("模拟没有 numpy")
        return real_import(name, *a, **k)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    slow = _r(db)._vector_search([0.1] * DIM, limit=10)
    assert slow == fast, f"两条路结果不同：slow={slow} fast={fast}"


# ───────────────── ④ 剔了多少要说得出来 ─────────────────


def test_剔除数必须能被读到(tmp_path, monkeypatch):
    """⚠ 界面要能说「向量腿剔掉了 N 个不可读的候选」——
    只报「向量腿 ok」是**只说一半**。

    ⇒ 判据钉的是 `retrieve()` 的 `semantic_status`。

    ⚠⚠ **查询向量必须钉住**（`monkeypatch`）：本机 11434 上可能**有活着的**
    嵌入后端 ⇒ 真去问它会拿到 **1024 维**的 bge-m3 向量 ⇒ 与本测试库的
    **32 维**不可比 ⇒ 向量腿会「一条都召不回」⇒ 剔除了 0 条 ⇒
    判据会在**前提不成立**的情况下红（第一版就踩了这个坑）。
    """
    db = _make_db(tmp_path / "t.db", [
        (1, HEADING, "3. Method"),
        (2, HEADING, "4. Experiments"),
        (3, BODY, "Introduction"),
    ])
    monkeypatch.setattr(PaperRetriever, "_embed_query",
                        lambda self, query, timeout=None: [0.1] * DIM)
    r = _r(db)
    r.retrieve("anything", top_k=5)
    st = getattr(r, "semantic_status", None) or {}
    assert "dropped_unreadable" in st, (
        "semantic_status 里没有 dropped_unreadable：%r" % (st,))
    assert st.get("dropped_unreadable", 0) >= 1, st
    assert st.get("state") == "used", st


def test_读不到块正文时不许谎称筛过(tmp_path):
    """⚠ 块表读不到 ⇒ **不筛**，而且**不许**把「没筛」说成「筛过」。

    ⇒ 判据：没有 `chunks` 表时，候选照常返回，且剔除数是 0。
    """
    conn = sqlite3.connect(str(tmp_path / "t.db"))
    conn.execute("CREATE TABLE embeddings "
                 "(chunk_id INTEGER PRIMARY KEY, dim INTEGER, vector BLOB, model TEXT)")
    conn.execute("INSERT INTO embeddings VALUES (?,?,?,?)",
                 (1, DIM, struct.pack("<%df" % DIM, *([0.1] * DIM)), MODEL))
    conn.commit()
    conn.close()
    r = _r(str(tmp_path / "t.db"))
    got = r._vector_search([0.1] * DIM, limit=10)
    assert got == [1], got
    assert r._vector_dropped_unreadable == 0, (
        "读不到块正文时剔除数应是 0（没筛过），实际 %r"
        % (r._vector_dropped_unreadable,))


# ───────────────── ⑤ 变异台：这条判据有牙齿吗 ─────────────────


def test_变异_闸门被关掉时判据必须能分辨(tmp_path, monkeypatch):
    """**变异体**：把闸门换成「原样返回」（= 本轮改动前的行为）。

    ⇒ 判据必须在它上面红：短块会重新进结果。
    """
    db = _make_db(tmp_path / "t.db", [
        (1, HEADING, "3. Method"),
        (2, BODY, "Introduction"),
    ])
    monkeypatch.setattr(PaperRetriever, "_drop_unreadable_candidates",
                        lambda self, ids, limit: list(ids)[:limit])
    got = _r(db)._vector_search([0.1] * DIM, limit=10)
    assert 1 in got, (
        "变异体与产品行为相同 ⇒ 这条判据分辨不出「闸门被关掉」")


def test_变异_把math也一起挡掉时判据必须能分辨(tmp_path, monkeypatch):
    """**变异体**：闸门改成「公式区标记的块也剔掉」。

    ⇒ 这是最容易被写出来的错版本 ⇒ 判据必须能分辨它。

    ⚠⚠ **可观测量换了一个，这是有原因的**（2026-10-22 补）：
    「剔空就放行」那条退路（`_apply_readable_gate`）意味着
    **闸门把候选剔光时会把它们放回来** ⇒ ⇒ 在「math 单独一块」的库上，
    **正确版与变异版的结果集都是 `[1]`** ⇒ ⇒ 结果集**分辨不出** ⇒
    ⇒ 改看**剔除数**：正确版 **0** · 变异版 **1** ⇒ ⇒ 这才是有牙齿的那根钉子。
    ⚖ 另有一条判据 `test_公式区标记的块不许被挡` 同时钉着「结果集 + 剔除数 0」。
    """
    import core.chunk_quality as cq

    real = cq.is_unquotable

    def mutant_unquotable(text, section=None):
        """变异体：把 math 也算成「不可引用」。"""
        if real(text, section):
            return True
        return cq.classify_chunk(text, section) == cq.KIND_MATH

    db = _make_db(tmp_path / "t.db", [(1, MATH_BLOCK, "Method")])
    monkeypatch.setattr("core.chunk_quality.is_unquotable", mutant_unquotable)
    r = _r(db)
    r._vector_search([0.1] * DIM, limit=10)
    assert r._vector_dropped_unreadable >= 1, (
        "变异体与产品行为相同 ⇒ 这条判据分辨不出「math 被一起挡掉」")


# ───────────────── ⑥ 闸门不许拿「长度」当判据（2026-10-22 补）─────────────────
#
# ⚠⚠ 这一组是**补上上游那笔（`e96b56a3`）漏掉的一条**：
# 闸门当时写的是 `classify_chunk(...) in (KIND_SHORT, KIND_EMPTY)`
# ⇒ 而 `KIND_SHORT` 那一档是**长度驱动**的（`len < 40`）
# ⇒ ⇒ 闸门实际在做的是「**长度 < 40 就剔**」
# ⇒ ⇒ **账本明令不许**：⛔「不许用『长度 < N』当闸门 …… 一刀切会连真标题一起扔」
# ⇒ ⇒ 而且 `core/chunk_quality.py` 自己写着：
#   「`KIND_SHORT` 把两件事合在一起：①「太短（< 40 字）」②「像编号小节标题」
#     …… 目标里点名要剔的是**小节标题碎片**，**不是**「所有短块」」
# ⇒ ⇒ **可测证据**：按旧规则，`tests/indexer/` 有 6 条判据变红
#   ⇒ 被剔掉的正是「Inputs are perturbed observations.」这种**真句子**。


def test_短的真句子不许被剔(tmp_path):
    """⚠⚠ 一句 34 字的真句子**是能引用的** ⇒ 闸门不许拿长度当判据。

    ⚖ 这条是**长度代理的照妖镜**：`SHORT_CHARS = 40`
    ⇒ 「Inputs are perturbed observations.」（34 字）**短于阈值**
    ⇒ ⇒ 旧规则会把它剔掉 ⇒ ⇒ 那就是**误伤正文**。
    """
    sentence = "Inputs are perturbed observations."
    assert len(sentence) < 40, "这条判据的前提变了（句子不再短于阈值）"
    db = _make_db(tmp_path / "t.db", [(1, sentence, "Method")])
    r = _r(db)
    got = r._vector_search([0.1] * DIM, limit=10)
    assert got == [1], "短的真句子被闸门剔掉了（误伤正文）：%r" % (got,)
    assert r._vector_dropped_unreadable == 0, r._vector_dropped_unreadable


def test_整块就是一行标题的必须被剔(tmp_path):
    """⚖ 用户点名的就是它：「**小节标题碎片**」⇒ 必须剔掉。"""
    db = _make_db(tmp_path / "t.db", [
        (1, HEADING, "3. Method"),
        (2, "## 2 Preliminary", "Preliminary"),
        (3, BODY, "Introduction"),
    ])
    r = _r(db)
    got = r._vector_search([0.1] * DIM, limit=10)
    assert 1 not in got, "编号式小节标题进了结果：%r" % (got,)
    assert 2 not in got, "markdown 小节标题进了结果：%r" % (got,)
    assert 3 in got, "正文块被误伤了：%r" % (got,)
    assert r._vector_dropped_unreadable == 2, r._vector_dropped_unreadable


# ───────────────── ⑦ 闸门不许把这一腿剔空（2026-10-22 补）─────────────────


def test_剔空了也不许返回空(tmp_path):
    """⚠⚠ 闸门剔到**一个不剩**时，向量腿**不许返回空**。

    ⚖ 为什么：返回空 ⇒ **整次检索归零**（FTS 腿也没命中的那次）
    ⇒ ⇒ 用户问了一个明明有语义匹配的问题，界面却显示「没找到」
    ⇒ ⇒ 那比给几个短块糟糕得多（没有来源的回答等于编）。
    ⚖ 退路：放行剔之前那份（按分数序）。
    """
    db = _make_db(tmp_path / "t.db", [
        (1, "#Degree", "Method"),
        (2, "1 Agents", "Method"),
    ])
    r = _r(db)
    got = r._vector_search([0.1] * DIM, limit=10)
    assert got, "闸门把这一腿剔空了 ⇒ 整次检索会归零：%r" % (got,)
    assert r._vector_gate_relaxed is True, (
        "放行了却没有上报 ⇒ 界面会把「给的是短块」说成「给的是筛过的正文」")


def test_放行状态必须能被界面读到(tmp_path, monkeypatch):
    """⚠ `semantic_status` 必须带 `gate_relaxed` ⇒ 界面才说得出「剔空后放行了」。"""
    db = _make_db(tmp_path / "t.db", [(1, "#Degree", "Method")])
    monkeypatch.setattr(PaperRetriever, "_embed_query",
                        lambda self, query, timeout=None: [0.1] * DIM)
    r = _r(db)
    r.retrieve("anything", top_k=5)
    st = getattr(r, "semantic_status", None) or {}
    assert "gate_relaxed" in st, (
        "semantic_status 里没有 gate_relaxed：%r" % (st,))
    assert st.get("gate_relaxed") is True, st


def test_没剔过的时候不许谎称放行(tmp_path, monkeypatch):
    """⚠⚠ 正常路径（剔掉几个、还剩很多）⇒ `gate_relaxed` 必须是 **False**。

    ⚖ 不许「一律说放行了」—— 那又是一句**没人核实的谎**。
    """
    db = _make_db(tmp_path / "t.db", [
        (1, HEADING, "3. Method"),
        (2, BODY, "Introduction"),
        (3, BODY, "Method"),
    ])
    monkeypatch.setattr(PaperRetriever, "_embed_query",
                        lambda self, query, timeout=None: [0.1] * DIM)
    r = _r(db)
    r.retrieve("anything", top_k=5)
    st = getattr(r, "semantic_status", None) or {}
    assert st.get("dropped_unreadable") == 1, st
    assert st.get("gate_relaxed") is False, (
        "没剔空却报了放行 ⇒ 界面会把「给的是筛过的正文」说成「剔空后放行」：%r" % (st,))


def test_向量腿没命中时不许说成库里没有向量(tmp_path, monkeypatch):
    """⚠⚠ 状态不许谎报。

    ⚖ 原写法：向量腿没命中 ⇒ `semantic_status` 停在 `{"state": "no_vectors"}`
    ⇒ ⇒ 那句话在说「**库里没有向量**」⇒ ⇒ 而走到这一步说明
    **向量是有的**（`has_embeddings` 为真、查询向量也拿到了）⇒ 只是没命中
    ⇒ ⇒ 那是一句**会误导人的假话**（真库 98 万条向量）。
    """
    # 库里有**向量**（`has_embeddings` 为真）、查询向量也拿到了，
    # 但**一条块都召不回**（候选为空）⇒ 这就是「有向量却没命中」。
    db = _make_db(tmp_path / "t.db", [])
    monkeypatch.setattr(PaperRetriever, "_embed_query",
                        lambda self, query, timeout=None: [0.1] * DIM)
    monkeypatch.setattr(PaperRetriever, "has_embeddings", lambda self, **kw: True)
    r = _r(db)
    r.retrieve("anything", top_k=5)
    st = getattr(r, "semantic_status", None) or {}
    assert st.get("state") != "no_vectors", (
        "没命中被说成「库里没有向量」：%r" % (st,))
    assert st.get("state") == "empty", st
