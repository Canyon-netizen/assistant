#!/usr/bin/env python3
# tests/indexer/test_chat_leg_fragments.py
#
# 被测对象：indexer/search.py::PaperRetriever.retrieve
#           core/chunk_quality.py::is_unquotable（同一把尺子）
#
# ## 这一份钉什么
#
# ⚖ 账本 D13：目标里明写「检索返回的必须是**能直接读下去、能直接引用**的正文段落，
#   而不是**小节标题碎片**、参考文献或公式区标记」，
#   而那道闸**只有面板腿有**，聊天腿只剔了「参考段」与「纯引文块」两种。
#
# ⚖⚠ **D14 的实测（真库 1,091,555 块）决定了这一份该怎么写**：
#   · 「公式区标记」那一档**不该剔** —— 那批块（87,049 块 / 7.97%）
#     剥掉 `\x00` 标记后 **401/407（98.5%）是正常散文**
#     ⇒ 正确处置是**剥标记再显示**，不是剔块。
#   · 该剔的是**整块就是一行小节标题**的碎片。
#
# ⚖⚠ **本文件用合成库**（不依赖真库，跑得快、且能**定点**制造每一类形态）
#   ⇒ 真库那条「展示面 0 脏」的判据在
#     `tests/indexer/test_chat_leg_visible_quality.py` 里。
#
# ## 本文件钉住的
#
# ① 整块标题碎片**不进**结果；剔掉的位子由更深的候选**补上**（不减少结果数）
# ② 全是碎片时**退回**未过滤的结果（不返回空 —— 返回空会让调用方以为「库里没有」）
# ③ 剔掉多少**必须透出**（`dropped_fragments`）⇒ 过滤不许静默
# ④ **混块**（正文 + 引文尾巴）**不许**被剔（真库 842 块 / 70.8 万字正文）
# ⑤ **带抽取标记的正文**不许被剔，且**返回的文本里不许再带控制字符**
# ⑥ 用户明说「它引用了哪些工作」时（`keep_references`）**不清单**
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from db.fts_shape import fts_insert_chunk  # noqa: E402
from db.indexer.paper_schema import init_db  # noqa: E402
from indexer.search import PaperRetriever  # noqa: E402

#: 查询词：必须**每块都有**（这样「剔掉碎片」不能靠「它没命中」蒙混过关）
TERM = "sparserouting"

#: 一整块正文（含抽取标记）—— 剥掉标记后是通顺的散文
MARKED_BODY = (
    "\x00{sparserouting} kernel\x01 The sparserouting kernel assigns each "
    "query to a small set of experts, and we evaluate the mixture on the "
    "sparserouting benchmark with five random seeds."
)

#: 混块：前面是**很长**的正文，后面接一条引文
#:
#: ⚖⚠ **必须够长**（首对位置 ≥ 600）：`core/chunk_quality.py` 判「纯引文块」的
#:   口径是 `CITATION_PURE_MAX_HEAD = 600`（首个「作者-首字母对」的位置）
#:   ⇒ 首对位置在 600 以内 ⇒ 判成**纯引文块**（归 `dropped_cites` 那一档）
#:   ⇒ 首对位置在 600 以后 ⇒ 判成**混块**（正文 + 引文尾巴）⇒ 归这一档。
#:   真库实测：混块 842 块 ⇒ 里面是 **70.8 万字正文**。
MIXED_BODY = (
    "The sparserouting kernel assigns each query to a small set of experts and "
    "keeps the routing decision interpretable, which matters for the "
    "sparserouting benchmark where the number of active parameters is the "
    "binding constraint. We therefore study the sparserouting mixture under a "
    "fixed compute budget and report the same protocol for every baseline, "
    "including the dense sparserouting model that we use as the upper bound "
    "and the two sparserouting variants that we ablate one component at a "
    "time. To keep the comparison fair we fix the number of routing steps, "
    "the batch size, and the number of seeds, and we report the mean and the "
    "standard deviation over five seeds for every sparserouting baseline. "
    "The evaluation code, the routing tables, and the exact hyperparameter "
    "ranges are released so that the sparserouting numbers can be reproduced "
    "without consulting the authors of this work."
)
MIXED_BLOCK = (
    MIXED_BODY + "\n\n"
    "Zhang, Q. and Li, M. Robust sparserouting. In Proceedings of NeurIPS, 2020.\n\n"
    "Wang, L. and Chen, H. Sparse attention revisited. In Proceedings of ICML, 2021."
)

#: 纯引文块（归 `dropped_cites` 那一档管，**不归**这一档）
PURE_CITE = (
    "Zhang, Q. and Li, M. Robust sparserouting. In Proceedings of NeurIPS, 2020.\n\n"
    "Wang, L. and Chen, H. Sparse attention revisited. In Proceedings of ICML, 2021."
)


def _make_db(tmp_path, chunks, paper_id="arxiv:7001"):
    """合成库：一张 papers 行 + 若干 chunks（**FTS 索引同步建好**）。"""
    db = tmp_path / "lib.db"
    conn = sqlite3.connect(str(db))
    try:
        init_db(conn)
        conn.execute(
            "INSERT INTO papers (id, title, abstract) VALUES (?,?,?)",
            (paper_id, "Sparse Routing Kernel", "A sparserouting kernel."))
        for seq, (text, section) in enumerate(chunks):
            cur = conn.execute(
                "INSERT INTO chunks (paper_id, seq, text, section) VALUES (?,?,?,?)",
                (paper_id, seq, text, section))
            # ⚠ external content 形状下，`INSERT INTO chunks` 必须**先于**索引写入
            fts_insert_chunk(conn, cur.lastrowid, text, paper_id)
        conn.commit()
    finally:
        conn.close()
    return str(db)


@pytest.fixture()
def lib(tmp_path):
    """一块标题碎片 + 一块正文 + 一块带标记的正文 + 一块混块。"""
    return _make_db(tmp_path, [
        ("3. sparserouting Method", "3 Method"),            # ← 标题碎片
        ("The sparserouting kernel assigns each query to a small set of experts, "
         "which we evaluate on the sparserouting benchmark with five seeds. "
         "This paragraph is long enough to count as a readable body passage.",
         "3 Method"),
        (MARKED_BODY, "3 Method"),
        (MIXED_BLOCK, "3 Method"),
    ])


def _texts(hits):
    return [(h.get("text") or "") for h in hits]


# ═════════════ ① 标题碎片不进结果，且位子会被补上 ═════════════


def test_整块标题碎片_不进结果(lib):
    """⚠ 这一条是本文件的主角：聊天腿以前会把「3. sparserouting Method」当证据给用户。"""
    hits = PaperRetriever(db_path=lib).retrieve(TERM, top_k=10, use_vector=False)
    texts = _texts(hits)
    assert not any(t.strip() == "3. sparserouting Method" for t in texts), (
        "标题碎片仍被当成命中给了用户：%r" % texts)


def test_剔掉碎片后_结果数不减少_位子被补上(lib):
    """⚖ 剔的位置必须在**截断之前** ⇒ 剔掉的位子由更深的候选顶上。

    ⚖ 与参考段/纯引文那两档同一个道理（`indexer/search.py` 里的注释）：
      截断之后再剔 ⇒ 位子空着不回填 ⇒ 用户看到的条数变少。
    """
    r = PaperRetriever(db_path=lib)
    hits = r.retrieve(TERM, top_k=10, use_vector=False)
    # 三块「有正文」的块都该在（标题碎片那 1 块被剔 ⇒ 剩 3）
    assert len(hits) == 3, (
        "剔掉 1 块碎片后应剩 3 块，实际 %d ⇒ 位子没有被补上" % len(hits))


def test_剔掉多少_必须透出(lib):
    """⚖ 静默过滤等于让用户以为「库里就这些」⇒ 计数必须能对照。"""
    hits = PaperRetriever(db_path=lib).retrieve(TERM, top_k=10, use_vector=False)
    dropped = {h.get("dropped_fragments") for h in hits}
    assert dropped == {1}, (
        "剔掉碎片的数量应恒为 1，实际 %r ⇒ 计数没透出或算错了" % dropped)


# ═════════════ ② 全是碎片时退回未过滤的结果 ═════════════


def test_全是碎片时_退回未过滤而不是返回空(tmp_path):
    """⚖ 与参考段/纯引文那两档**同一个方向**。

    ⚖ 返回空列表会让调用方以为「库里没有」⇒ 那比给一个读不下去的碎片更坏。
    """
    db = _make_db(tmp_path, [
        ("3. sparserouting Method", "3 Method"),
        ("4. sparserouting Results", "4 Results"),
    ])
    hits = PaperRetriever(db_path=db).retrieve(TERM, top_k=10, use_vector=False)
    assert len(hits) == 2, (
        "全是碎片时应退回未过滤的结果（2 块），实际 %d" % len(hits))
    assert {h.get("dropped_fragments") for h in hits} == {0}, (
        "退回时不该报剔掉了东西")


# ═════════════ ③ 混块不许被剔 ═════════════


def test_混块_不许被剔(lib):
    """⚖⚠ 真库实测：混块 842 块 ⇒ 里面是 **70.8 万字正文**。

    ⚖ 剔了它 = 扔掉那 70.8 万字里的一部分 ⇒ 这道闸必须**只**剔
      「没有正文可引」的块。
    """
    hits = PaperRetriever(db_path=lib).retrieve(TERM, top_k=10, use_vector=False)
    assert any("Zhang, Q." in t for t in _texts(hits)), (
        "混块被剔掉了 ⇒ 里面的正文丢了")


# ═════════════ ④ 带抽取标记的正文：留着，且文本里不再有控制字符 ═════════════


def test_带标记的正文_留着(lib):
    """⚖ D14 的核心更正：剥掉标记就是好正文 ⇒ 不许剔。"""
    hits = PaperRetriever(db_path=lib).retrieve(TERM, top_k=10, use_vector=False)
    assert any("sparserouting kernel assigns each query" in t for t in _texts(hits)), (
        "带抽取标记的正文被剔掉了 ⇒ 误杀好内容")


def test_取数层必须保留原文_偏移是负荷的(lib):
    """⚠⚠ **回归守卫**：取数层（`retrieve()` 的 `text`）**不许**剥标记。

    ⚖ `indexer/formula_evidence.py` / `parameter_evidence.py` /
      `symbol_evidence.py` / `named_parameters.py` 都用**原文的字符偏移**
      去定位公式与参数 ⇒ 标记是**偏移的一部分**
      （实测：参数片段是 `'prefix\\x00 a batch size of 19 and a learning rate of 3e-5.'`）
    ⇒ 在 `_hydrate` 剥 ⇒ 偏移全错 ⇒ 实测**当场 8 条判据变红**。
    ⇒ ⇒ 剥标记只能发生在**展示层**（`app/backend/chat.py` 的来源载荷）。
    """
    hits = PaperRetriever(db_path=lib).retrieve(TERM, top_k=10, use_vector=False)
    marked = [t for t in _texts(hits) if "\x00" in t]
    assert marked, (
        "取数层把抽取标记剥掉了 ⇒ 公式/参数证据的原文偏移会被破坏"
        "（实测 8 条判据当场变红）")


# ═════════════ ⑤ 清单问答不清单 ═════════════


def test_清单问答_碎片那一档让路(tmp_path):
    """⚖ 用户明说「它引用了哪些工作」时，那份清单**正是他要的**。

    ⚖ 参考段那一档有 `keep_references` 闸；这一档必须**同一个闸**，
      否则清单里的**标题块**（例如 References 小节自己的标题）
      会被当成碎片剔掉 ⇒ 清单被打散。

    ⚠⚠ **夹具里必须真的有一块「碎片闸会剔的东西」**：
      只放引文条目的话，那道闸根本不会碰它们 ⇒ 变异 M14（去掉
      `keep_references` 判断）就**咬不到** ⇒ 那条变异会假装有牙口。
      ⇒ 这里放**一块 References 标题块**（真库里它就在参考段里）。
    """
    db = _make_db(tmp_path, [
        ("References", "References"),                      # ← 参考段自己的标题块
        ("Prior references to sparserouting are listed below, "
         "together with the venues and the years of publication.",
         "References"),
    ])
    r = PaperRetriever(db_path=db)
    hits = r.retrieve("references", top_k=10, use_vector=False,
                      paper_scope="arxiv:7001", section="References")
    assert hits, "清单问答一条都没召回"
    assert {h.get("dropped_fragments") for h in hits} == {0}, (
        "清单问答时碎片那一档不该跑（用户要的就是那份清单）")
    assert any((h.get("text") or "").strip() == "References" for h in hits), (
        "参考段自己的标题块被剔掉了 ⇒ 清单被打散")
