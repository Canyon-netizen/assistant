#!/usr/bin/env python3
# tests/indexer/test_chat_leg_visible_quality.py
#
# 被测对象：indexer/search.py::PaperRetriever.retrieve
#           core/chunk_quality.py::looks_like_pure_citation
#           app/backend/chat.py::retrieve_sources_detailed（生产展示形状）
#
# ## 为什么要有这一条
#
# ⚠⚠ 2026-10-20 实测（真库 6.5 GB）发现**两处口径错误**，都属于「绿灯说谎」：
#
#   ① 账本把一张表标成「向量腿四类不合格块占比」，
#      而那张表是用 `use_vector=False` 量的 ⇒ `indexer/search.py:801` 明写
#      「`use_vector=False` 的语义是『**不要向量腿**』，得到的是 **FTS-only**」
#      ⇒ **量的不是向量腿**。（ollama 没跑，向量腿当时也跑不了。）
#   ② 那张表用 `top_k=30`（深检索档）代表「用户默认档」，
#      而生产走的是 `chat.py:1571` 的 `fetch_n = min(max(top_k*5, 48), 64)`
#      ⇒ **top_k=48**；`RAG_TOP_K=4` ⇒ 用户最终看到的是**去重后的 4 段**。
#
# ## 真正的污染面在**单篇作用域**（不是全库）
#
# ⚖ 全库场景：用户看到的 4 段里 **0** 条是引文条目 ⇒ 那里没问题。
# ⚖⚠ **单篇作用域**（用户点开一篇论文问）普通提问：
#      「retrieval augmented generation」 → **89.7%** 的命中是引文条目
#      「what does this paper contribute」 → **33.3%**
#   ⇒ 病根：**抽取器把小节名写坏了** ——
#      论文 `2610.01936v2` 的 REFERENCES 段共 55 块，
#      其中只有 **1** 块的小节名是 `'REFERENCES'`，
#      另外 54 块被写成 `'Methods'`(49) / `'evaluation'`(5)
#      ⇒ `is_reference_section` **结构上抓不到它们**。
#
# ## 判据口径
#
# ⚖ 钉的是**展示面**（生产去重后用户真的拿到手的段），不是块级比例。
#   ⚠ 为什么不能钉块级：块级 1.91% 恒红 ⇒ 判据会**永久失败**，
#     而那批脏块来自「文献综述型论文」（正文本身就是一堆引文）
#     ⇒ 剔掉它们是**改召回**（产品决策），不是修 bug
#     ⇒ 块级比例是**事实**，不是判据；**展示面**才是判据。
#
# ⚖ 尺子：**本文件自带**（⛔ 不调 `core.chunk_quality` / `classify_chunk`）。
#   口径：正文里出现 ≥2 处「`, 大写字母.`」（`Zhang, Q.` / `Nachum, S.`）
#   ⇒ 比产品的判据**更宽**（产品还要求逗号前是名字）⇒ 是产品的**超集**
#   ⇒ 产品实现被改弱时本条会先红；产品被改强时本条**不会**误报。
#
# ⛔ 只读真库。⚠ 会留下 WAL 旁文件（`papers.db-wal` 0 B + `-shm` 32 KB），
#    库数据不变（只读查询）。
"""聊天腿：用户**实际看到**的那几段里，不该有读不下去的块。"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from indexer.search import PaperRetriever  # noqa: E402

# ────────── 本文件自己的尺子（⛔ 不调产品函数） ──────────

#: 判「正文是不是文献条目」：`, 大写字母.` 出现 ≥2 处。
#: ⚖ 比产品的 `CITATION_PAIR_RE` **更宽** ⇒ 是产品的**超集**。
_CITATION_SHAPE = re.compile(r", [A-Z]\.")

#: 生产形状：`app/backend/chat.py:1571`
#:   `fetch_n = min(max(top_k * RAG_DEDUPE_FACTOR, RAG_MIN_FETCH), RAG_MAX_FETCH)`
#:   `RAG_TOP_K=4` `RAG_DEDUPE_FACTOR=5` `RAG_MIN_FETCH=48` `RAG_MAX_FETCH=64`
#:   ⇒ **fetch_n 恒为 48**；`RAG_TOP_K=4` ⇒ 用户看到 **4 段**。
FETCH_N = 48
VISIBLE_SOURCES = 4

#: 全库场景的查询（账本上那 25 条的前 8 条：够稳，且跑得快）
QUERIES = [
    "reinforcement learning", "attention mechanism", "graph neural network",
    "large language model", "diffusion model",
    "retrieval augmented generation", "speech recognition", "image segmentation",
]

#: ⚠⚠ **单篇作用域**的对照组（真库实测，2026-10-20）。
#:
#: `2610.01936v2`：163 块，REFERENCES 段是 seq 108~162（**55 块**），
#:   而它们的小节名只有 1 块叫 `'REFERENCES'`，其余 54 块是
#:   `'Methods'`(49) / `'evaluation'`(5) ⇒ 参考段过滤对它们完全失效。
#: `2607.29294v1`：75 块，REFERENCES 段的小节名被继承成 `'7 Discussion'`。
#: `2305.16291v1`：对照组 —— 小节名**没坏**，参考段过滤正常
#:   （实测 `dropped_refs` = 15~17）⇒ 用来验「过滤没坏时不该有变化」。
SCOPED_CASES = [
    ("2610.01936v2", "retrieval augmented generation"),
    ("2610.01936v2", "what does this paper contribute"),
    ("2607.29294v1", "reinforcement learning"),
    ("2607.29294v1", "what is the main contribution"),
    ("2305.16291v1", "reinforcement learning"),
    ("2305.16291v1", "how does the algorithm work"),
]

#: ⚠ **清单问答**：用户明说要看引用 ⇒ 引文**必须保留**。
#:   （这一档不是「用户看到文献清单是 bug」，而是「那正是他要的」。）
CITATION_LIST_QUERIES = [
    ("2607.29294v1", "which works does it cite"),
    ("2607.29294v1", "它引用了哪些工作"),
]


def _is_citation_entry(text: str) -> bool:
    return len(_CITATION_SHAPE.findall(text or "")) >= 2


def _visible_sources(hits):
    """照抄生产去重语义（`chat.py:1983-1999`）⇒ 用户实际看到的那几段。

    ⚖ 每篇留**分数最高**的那个块；顺序按**第一次出现**的位置。
    ⚖ 「标题块」不算可读内容（生产 `is_title_only` 那条语义），
      所以同篇若有非标题块则优先用它。
    """
    best = {}
    first_pos = {}
    for i, h in enumerate(hits):
        pid = h.get("paper_id")
        if not pid:
            continue
        first_pos.setdefault(pid, i)
        cur = best.get(pid)
        title_only = len((h.get("text") or "").strip()) < 40
        if cur is None:
            best[pid] = (h, title_only)
            continue
        cur_title_only = best[pid][1]
        if cur_title_only and not title_only:
            best[pid] = (h, title_only)
            continue
        if not cur_title_only and title_only:
            continue
        s = h.get("score")
        c = best[pid][0].get("score")
        if s is not None and (c is None or float(s) > float(c)):
            best[pid] = (h, title_only)
    ordered = sorted(best.items(), key=lambda kv: first_pos[kv[0]])
    return [kv[1][0] for kv in ordered][:VISIBLE_SOURCES]


@pytest.fixture(scope="module")
def visible(real_library_db: Path):
    """跑一遍**全库**生产形状，把用户实际看到的段收在一起。"""
    if not real_library_db.exists():
        pytest.skip("需要 memory_store/papers.db")
    out = []
    for q in QUERIES:
        r = PaperRetriever(db_path=str(real_library_db))
        hits = r.retrieve(q, top_k=FETCH_N, use_vector=False)
        out.append((q, _visible_sources(hits), len(hits)))
    return out


@pytest.fixture(scope="module")
def scoped_visible(real_library_db: Path):
    """跑一遍**单篇作用域**生产形状。"""
    if not real_library_db.exists():
        pytest.skip("需要 memory_store/papers.db")
    out = []
    for pid, q in SCOPED_CASES:
        r = PaperRetriever(db_path=str(real_library_db))
        hits = r.retrieve(q, top_k=FETCH_N, use_vector=False, paper_scope=pid)
        out.append((pid, q, _visible_sources(hits), hits))
    return out


def test_装置自证_跑的是真库(real_library_db: Path) -> None:
    """⚠ 装置不对 = 后面全白测：打到了沙箱/空库，上面那些断言会**空过**。"""
    import sqlite3

    if not real_library_db.is_file():
        pytest.skip("需要 memory_store/papers.db")

    con = sqlite3.connect(real_library_db.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        n_chunks = con.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        n_papers = con.execute("SELECT COUNT(*) FROM papers").fetchone()[0]
    finally:
        con.close()
    assert n_chunks > 1_000_000, "块数不像真库（%d）⇒ 装置指错了库" % n_chunks
    assert n_papers > 10_000, "论文数不像真库（%d）" % n_papers


def test_每条查询都真的召回了东西(visible) -> None:
    """⚠ 召回为 0 ⇒ 后面那些断言全在**空过** ⇒ 必须先确认召回活着。"""
    for q, srcs, n_hits in visible:
        assert n_hits > 0, "查询 %r 一条都没召回 ⇒ 后面全白测" % q
        assert srcs, "查询 %r 去重后一段都没剩下" % q


def test_全库_用户实际看到的那几段里_没有引文条目(visible) -> None:
    """★ 全库场景：用户看到的 4 段里不该有读不下去的块。

    ⚖ 实测（真库 25 查询 × 生产形状）：块级 1.91%，**展示面 0.00%**。
    ⚠⚠ 为什么**不能**改成块级断言：块级那 20 条脏块排在第 24 名之后，
      而且它们来自「文献综述型论文」—— 论文的正文**本身就是**一堆引文
      ⇒ 剔掉它们是**改召回**（产品决策），不是修 bug
      ⇒ 用块级断言会把一条**事实**错当成**判据**。
    """
    dirty = []
    for q, srcs, _n in visible:
        for h in srcs:
            if _is_citation_entry(h.get("text") or ""):
                dirty.append((q, h.get("paper_id"), h.get("chunk_id"),
                              h.get("section") or ""))
    assert not dirty, (
        "用户实际看到的段里出现了引文条目（%d 条）⇒ "
        "『读不下去的块被当成证据给用户了』：\n%s"
        % (len(dirty), "\n".join("  q=%r paper=%s chunk=%s sec=%r" % d
                                 for d in dirty[:10])))


def test_单篇作用域_展示面里_没有引文条目(scoped_visible) -> None:
    """★★ 这一条是本轮的主角：单篇作用域下污染块**排在 rank 0/1**。

    ⚖⚠ **为什么单篇作用域是重灾区而全库不是**（2026-10-20 实测）：
      · 全库：污染块全排在第 24 名之后，所属论文也排在第 5、6 位
        ⇒ 用户看到的 4 段里 **0** 条脏
      · 单篇：用户只在这一篇里找（`paper_scope`）⇒ 候选池全是这篇的块
        ⇒ 它的 REFERENCES 段（**55 块**）就在池子最前面
        ⇒ 「用户点开一篇论文问『它讲了什么』」，第一眼看到的是文献清单

    ⚖ 病根：**抽取器把小节名写坏** ⇒ 参考段过滤（只认小节名）结构上抓不到
      ⇒ 需要内容侧那一档（`core.chunk_quality.looks_like_pure_citation`）。
    """
    dirty = []
    for pid, q, srcs, _hits in scoped_visible:
        for h in srcs:
            if _is_citation_entry(h.get("text") or ""):
                dirty.append((pid, q, h.get("chunk_id"),
                              h.get("section") or ""))
    assert not dirty, (
        "单篇作用域下用户看到的段里出现了引文条目（%d 条）⇒ "
        "『点开论文第一眼是文献清单』：\n%s"
        % (len(dirty), "\n".join("  paper=%s q=%r chunk=%s sec=%r" % d
                                 for d in dirty[:10])))


def test_单篇作用域_展示面_每段都有可读正文(scoped_visible) -> None:
    """⚠ 另一面：展示的段**不能全是**读不下去的东西。

    ⚖ 这条防的是「过滤过头」—— 若某天有人把短块/公式标记一并剔掉，
      可能出现「一段里只剩标题碎片」⇒ 用户点开是空的。
    """
    for pid, q, srcs, _hits in scoped_visible:
        for h in srcs:
            text = (h.get("text") or "").strip()
            assert len(text) >= 40, (
                "paper=%s q=%r 的展示段（chunk=%s）只有 %d 字 ⇒ "
                "『给用户看的东西读不下去』"
                % (pid, q, h.get("chunk_id"), len(text)))


def test_清单问答_引文必须保留(real_library_db: Path) -> None:
    """★★ 反向守卫：**不能**把「用户要清单」这件事也一起剔掉。

    ⚖ 用户明说「它引用了哪些工作」时，那份清单**正是他要的**
      ⇒ 过滤必须让路（与参考段那档同一个 `keep_references` 闸）。
    ⚠ 缺这条 ⇒ 有人把过滤做过头时，这条会先红。
    """
    if not real_library_db.exists():
        pytest.skip("需要 memory_store/papers.db")
    kept_any = False
    for pid, q in CITATION_LIST_QUERIES:
        r = PaperRetriever(db_path=str(real_library_db))
        hits = r.retrieve(q, top_k=FETCH_N, use_vector=False, paper_scope=pid)
        n_cite = sum(1 for h in hits
                     if _is_citation_entry(h.get("text") or ""))
        if n_cite:
            kept_any = True
    assert kept_any, (
        "清单问答一条引文都没留下 ⇒ 过滤把「用户要清单」这件事也一起剔掉了")


def test_清单问答_过滤整段没跑(real_library_db: Path) -> None:
    """★★ 这一条是「清单问答」那条的**精确版** —— 前一条只查「还有引文」。

    ⚠⚠ **前一条抓不到「过滤也跑了、但清单块恰好没被剔」这种情况**
      （变异 M5 就是这种：把 `if not keep_references` 改成 `if True`
      ⇒ 清单问答也走过滤 ⇒ 但清单块可能仍然留下）
      ⇒ 必须**直接查过滤有没有跑**。
    ⚖ 怎么查：产品自己报的 `dropped_cites`（剔掉了多少纯引文块）。
      清单问答时它**必须是 0** ⇒ 因为这时过滤**整段没跑**。
    ⚖ 这也让「静默过滤」无处藏身：`dropped_cites` 是产品报出来的数，
      判据读的就是它 ⇒ 谎报它也会红。
    """
    if not real_library_db.exists():
        pytest.skip("需要 memory_store/papers.db")
    for pid, q in CITATION_LIST_QUERIES:
        r = PaperRetriever(db_path=str(real_library_db))
        hits = r.retrieve(q, top_k=FETCH_N, use_vector=False, paper_scope=pid)
        dropped = {h.get("dropped_cites") for h in hits}
        assert dropped == {0}, (
            "清单问答（q=%r）时剔掉了 %r 条纯引文块 ⇒ "
            "过滤**不该**在清单问答时跑（用户要的就是那份清单）"
            % (q, dropped))
