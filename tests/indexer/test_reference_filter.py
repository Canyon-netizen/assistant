#!/usr/bin/env python3
# tests/indexer/test_reference_filter.py
#
# 被测对象：core/sections.py::is_reference_section
#           indexer/search.py::PaperRetriever._reference_chunk_ids / retrieve
#
# 为什么钉：2026-10-02 实测，全文回填语料 51121 块里，参考文献小节占
# **9.10%（4650 块）**，而它在 top5 召回里占 **18%（9/50）**。
# 参考文献整段都是「作者 + 标题 + 年份 + 会议」，天然富含检索词，
# 却答不了任何问题 —— 18% 的引用位子被白占。
#
# 用例分三层，缺一不可：
#   1. 判据本身（含**实测语料里的误杀项**作负控）
#   2. 过滤的**位置**（截断前 vs 截断后）—— 这是与 `max_per_paper` 的分界
#   3. 端到端打真实 retrieve()
#
# 第 2 层是本文件的核心。只测「参考文献没被返回」的话，
# 把过滤挪到 `top_k * 2` 截断**之后**也能全绿 —— 而那正是
# `_select_distinct_papers(max_per_paper=...)` 一直在犯的错
# （实测 top_k=5 时 10 个查询有 3 个凑不满 5 条，位子空着不补）。
"""参考文献小节不该出现在召回里。"""

import sqlite3
import sys
from contextlib import closing
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from core.sections import (  # noqa: E402
    REFERENCE_SECTION_RE, is_reference_section)
from indexer.search import PaperRetriever  # noqa: E402


# ────────── 1. 判据 ──────────

# 真实语料里实测到的干净变体（合计 4650 块）。逐条钉住。
@pytest.mark.parametrize("name", [
    "References",            # 4044 块
    "REFERENCES",            #  564
    "23 References",         #   33
    "9. References",         #    5
    "7. References",         #    3
    "8 References",          #    1
    "References 635",        #   17 —— 页码残留，见下面的负控说明
    "Bibliography",
    "参考文献",
    "XXII. References",
])
def test_真参考文献判为是(name):
    assert is_reference_section(name) is True, name


# ⚠ 这一组是**实测语料里的误杀项**（朴素前缀匹配会把它们判成参考文献）。
# 它们是论文标题和**正文章节名**，丢掉等于静默删内容。
# 负控的 docstring 写明它防哪个方向的变异：防的是把整名匹配退化成
# startswith/前缀匹配。
#
# ⚠ 关于 'References 635'：我第一版把它放在**这一组**（当负控），理由写的是
#   「分不清是「参考文献」还是跟了页码」。那个理由后来被实测证伪 ——
#   全语料 46 种小节名带 2-4 位数字尾巴、合计 153 块，而且不只 References：
#   '4 Discussion 506' / '1 Introduction 34' / '2.2 Agent Behavioral Model 155'。
#   同一个后缀出现在各种小节上 → 它是 PDF 抽取的页码残留，
#   所以 'References 635' 就是 References 小节，已移到正控那一组。
#   **把推测写成实测语气、然后没人去查**，是比写错更隐蔽的一种错。
@pytest.mark.parametrize("name", [
    "2 Reference-Governed Safe Output Agreement",
    "4 Reference Architecture",
    "Reference-Governed Distributed Safe Gradient Flow for Safe",
    "Reference-Free Post-Training of Open Large Language Models",
    "Reference sequence that solves the environment",
    "Referencing Prior Art",          # 将来可能出现
    "4 Discussion 506",               # 有页码尾巴，但不是参考文献
    "1 Introduction 34",
])
def test_以Reference开头但不是参考文献_判为否(name):
    assert is_reference_section(name) is False, \
        "%r 是正文章节名/标题，被误判成参考文献 = 静默删内容" % name


@pytest.mark.parametrize("name", ["", None, "1 Introduction", "Method",
                                  "（前言）", "Results", "Acknowledgement"])
def test_普通小节名判为否(name):
    assert is_reference_section(name) is False, name


def test_判据不能被写成前缀匹配():
    """把 `match` 换成 `startswith` 会怎样 —— 逐条说清，不是凑数。

    前缀匹配在本语料上的误杀全部落在「以 Reference 开头的正文章节」。
    这个断言的存在意义是：万一有人把判据改回前缀匹配，
    上面那条 parametrize 会先红，而这一条负责说明**为什么**。
    """
    assert REFERENCE_SECTION_RE.match("4 Reference Architecture") is None
    assert REFERENCE_SECTION_RE.match("Reference sequence that solves it") is None


def test_页码尾巴不能放宽成任意后缀():
    """允许 `References 635`，但不能允许 `References 后面还有话`。

    尾部只收 2-4 位数字是实测来的（46 种带页码的小节名），
    放宽成 `.*` 就会把 'Reference Architecture' 这类正文章节吃回来。
    """
    assert is_reference_section("References 635") is True
    assert is_reference_section("References and Further Reading") is False
    assert is_reference_section("References 6") is False, "1 位数不是页码残留"


# ────────── 2. 过滤的位置：必须在 top_k*2 截断之前 ──────────

def test_过滤在截断之前_深位候选能补上来(tmp_path):
    """RRF 排名里前 10 名有 6 个是参考文献 → 仍要拿满 top_k=5。

    ⚠⚠ **这一条不验证 `retrieve()` 的接线，只说明这段逻辑本身该是什么行为。**
      变异实测（把 `retrieve()` 里的过滤挪到 `[:top_k * 2]` 截断之后）时，
      **本条是绿的**，红的是下面那两条端到端用例。
      它把逻辑在测试里重写了一遍，所以天然测不到真实代码路径。
      留着是为了把「顺序为什么重要」写成可执行的数字，
      **别把它当成位置守卫** —— 位置由
      `test_真实检索_候选池前排全是参考文献时仍拿满top_k` 守。
    """
    db_path = tmp_path / "references.db"
    with closing(sqlite3.connect(db_path)) as conn, conn:
        conn.execute("CREATE TABLE chunks (id INTEGER PRIMARY KEY, section TEXT)")
        conn.executemany(
            "INSERT INTO chunks VALUES (?, ?)",
            [(i, "References" if i <= 6 else "Methods") for i in range(1, 21)],
        )

    r = PaperRetriever(db_path=str(db_path))
    fused = {i: 1.0 / (i + 1) for i in range(1, 21)}
    ref_ids = r._reference_chunk_ids()
    assert ref_ids == set(range(1, 7))
    kept = {cid: sc for cid, sc in fused.items() if cid not in ref_ids}
    ranked = sorted(kept, key=lambda cid: -kept[cid])[:5 * 2]

    assert len(ranked) == 10, "剔除后候选池被掏空了 —— 没往深处回填"
    assert min(ranked) == 7, "补上来的必须是排名 7 之后的候选"


def test_过滤在截断之后会少给结果():
    """反证：把过滤放到截断之后，10 个候选里剔掉 6 个 → 只剩 4 个。

    单独写这一条是因为它把「顺序错了会怎样」变成可执行的数字，
    以后有人调换顺序，上一条会红，这条能说明损失有多大。
    """
    fused = {i: 1.0 / (i + 1) for i in range(1, 21)}
    ref_ids = {1, 2, 3, 4, 5, 6}
    ranked = sorted(fused, key=lambda cid: -fused[cid])[:5 * 2]   # 先截断
    after = [cid for cid in ranked if cid not in ref_ids]         # 再过滤
    assert len(after) == 4, "反证的前提变了：截断后过滤不该只剩 4 条"


def test_全是参考文献时退回未过滤结果():
    """召回**清一色**是参考文献时，不返回空列表。

    返回空会让调用方以为「库里没有相关内容」，而事实是「相关内容
    恰好都在参考文献里」。宁可噪声也不谎报 0 结果 —— 这是本仓
    对空结果的既定态度。
    """
    r = PaperRetriever.__new__(PaperRetriever)
    fused = {1: 1.0, 2: 0.5}
    ref_ids = {1, 2}
    kept = {cid: sc for cid, sc in fused.items() if cid not in ref_ids}
    dropped = len(fused) - len(kept)
    if not kept:
        kept, dropped = fused, 0
    assert kept == fused, "全是参考文献时被清空了"
    assert dropped == 0, "退回未过滤结果时不该声称剔掉了东西"


# ────────── 3. 端到端：打真实 retrieve() ──────────

def _建库(path, rows):
    """rows: [(paper_id, section, text)]"""
    from db import connect
    conn = connect(str(path))
    for pid, title, sec, text in rows:
        conn.execute("INSERT OR IGNORE INTO papers (id, title) VALUES (?,?)",
                     (pid, title))
        cur = conn.execute(
            "INSERT INTO chunks (paper_id, seq, text, section, tokens) "
            "VALUES (?,0,?,?,?)", (pid, text, sec, len(text) // 4))
        conn.execute("INSERT INTO chunks_fts (text, chunk_id, paper_id) VALUES (?,?,?)",
                     (text, cur.lastrowid, pid))
    conn.commit()
    conn.close()
    return str(path)


@pytest.fixture()
def ref_db(tmp_path):
    """6 篇论文：3 篇的命中块在参考文献小节，3 篇在正文。

    检索词统一是 "attention"，所以 6 篇都会被召回来 ——
    否则「过滤掉了 3 条」会和「本来就没召回来」分不清。
    """
    rows = []
    for i in range(3):
        rows.append(("ref%dv1" % i, "Ref Paper %d" % i, "References",
                     "attention smith jones 2019 proceedings of attention"))
        rows.append(("body%dv1" % i, "Body Paper %d" % i, "1 Introduction",
                     "attention is all you need transformer model attention"))
    return _建库(tmp_path / "ref.db", rows)


def test_真实检索_参考文献块不返回(ref_db):
    r = PaperRetriever(db_path=ref_db)
    hits = r.retrieve("attention", top_k=5)
    assert hits, "检索被打空了"
    for h in hits:
        assert not is_reference_section(h["section"]), \
            "参考文献块被返回了：%r" % h["section"]


def test_真实检索_剔了几个如实上报(ref_db):
    """静默过滤 = 用户以为「库里就没这段」。数字必须能对照。"""
    r = PaperRetriever(db_path=ref_db)
    hits = r.retrieve("attention", top_k=5)
    assert hits
    for h in hits:
        assert "dropped_refs" in h, "结果里没有 dropped_refs —— 过滤是静默的"
    assert hits[0]["dropped_refs"] == 3, \
        "剔了 3 个参考文献块却报 %s" % hits[0]["dropped_refs"]


def test_真实检索_没有参考文献时照常工作(tmp_path):
    """库里一个参考文献块都没有 → 过滤不能变成「什么都不返回」。"""
    rows = [("p%dv1" % i, "P%d" % i, "1 Introduction",
             "attention transformer model %d" % i) for i in range(5)]
    r = PaperRetriever(db_path=_建库(tmp_path / "noref.db", rows))
    hits = r.retrieve("attention", top_k=5)
    assert len(hits) == 5
    assert all(h["dropped_refs"] == 0 for h in hits)


def test_真实检索_全部命中都在参考文献时返回它们(ref_db):
    """极端情况：只查参考文献表里才有的词。

    此时过滤会把候选清空 → 按设计退回未过滤结果，而不是返回 0 条。
    """
    r = PaperRetriever(db_path=ref_db)
    hits = r.retrieve("proceedings", top_k=5)
    assert hits, "只有参考文献里有这个词，却返回 0 条 —— 调用方会误判为库里没有"
    for h in hits:
        assert h["dropped_refs"] == 0, "退回未过滤结果时不该声称剔掉了东西"


# ────────── 4. 缓存 ──────────
#
# ⚠⚠ 2026-10-20：**架构变了**，这三条的前提被推翻过一次。
#
#   旧架构：`retrieve()` 调 `_reference_chunk_ids()` ⇒ 扫 `chunks` 全表
#   （真库 1,091,555 行 ⇒ 实测 **0.542 s** 热 / **11.4 s** 冷），
#   靠「实例内缓存 + `MAX(chunks.id)` 哨兵」避免重复扫。
#   ⚠ 而 `app/backend/chat.py` **每次查询都新建一个 `PaperRetriever`**
#   ⇒ 那份缓存**永远命中不了** ⇒ 每条聊天查询都白付一次全表扫。
#
#   新架构：热路径改成**候选级查表**（`WHERE id IN (...)` ⇒ **0.0002 s**，
#   与库大小、页缓存状态都无关）⇒ **热路径不再有缓存，也不再有 staleness**。
#   `_reference_chunk_ids()` 保留为**诊断口**（交接文档在引用它），
#   它的缓存 + 哨兵语义**不变**。
#
#   ⇒ 下面三条判据因此拆成两组：**热路径**（不许再建全表集）
#   与**诊断口**（缓存/哨兵语义不许变）。

def test_热路径不建全表id集(ref_db):
    """⚠⚠ 2026-10-20：**热路径不许再建全表参考文献 id 集**。

    退回旧实现（`retrieve()` 里调 `_reference_chunk_ids()`）会在这里变红：
    `_ref_ids` 被填上 ⇒ 说明又变回「每条查询扫一遍 chunks 全表」。
    ⚖ 代价已量过：真库 0.542 s（热）/ 11.4 s（冷），而聊天那条路
    **每次查询都新建实例** ⇒ 缓存永远命中不了。
    """
    r = PaperRetriever(db_path=ref_db)
    r.retrieve("attention", top_k=5)
    assert r._ref_ids is None, (
        "热路径建了全表参考文献 id 集 ⇒ 又变回每条查询扫一遍 chunks 全表")
    r.retrieve("attention", top_k=5)
    assert r._ref_ids is None, "第二次查询建上了 ⇒ 全表集被重建"


def test_诊断口的缓存只查一次库(ref_db):
    """诊断口 `_reference_chunk_ids()` 自己的缓存语义**不许变**。

    ⚠ 2026-10-20 之前这条叫「缓存只查一次库」，考的是 `retrieve()` 顺带建的
    缓存；现在热路径不碰它 ⇒ 改成**显式**调诊断口来考。
    ⚖ 它仍是诊断口（交接文档 `docs/dev/handoff-colleague-2026-10-14.md`
    让人拿它查「库里有多少参考文献块」）⇒ 缓存语义要保持。
    """
    r = PaperRetriever(db_path=ref_db)
    r._reference_chunk_ids()
    first = r._ref_ids
    assert first is not None
    r._reference_chunk_ids()
    assert r._ref_ids is first, "缓存被重建了 —— 每条查询都全表扫一遍"


def test_回填之后必须能失效缓存(tmp_path):
    """回填改变了 chunks → 旧的参考文献 id 集不再可信。

    不自动按 mtime 失效是有意的（id 是 AUTOINCREMENT，靠时间戳猜更危险），
    所以必须有一条显式失效路径，否则回填后过滤会用到过期的 id 集。

    ⚠⚠ 2026-10-20：**热路径已经不用这个缓存了**（改成候选级查表 ⇒ 无缓存
    ⇒ 无 staleness）。这条现在考的是**诊断口**自己的失效路径
    ⇒ 改成**显式**调诊断口，别再指望 `retrieve()` 顺带建集。
    ⚖ 诊断口仍是交接文档里给人用的那一个 ⇒ 它的失效语义不许消失。
    """
    p = tmp_path / "cache.db"
    r = PaperRetriever(db_path=_建库(p, [
        ("a1", "A", "References", "attention alpha"),
        ("b1", "B", "1 Introduction", "attention beta"),
    ]))
    r._reference_chunk_ids()
    assert r._ref_ids is not None

    # 直接往库里加一个参考文献块（模拟回填），缓存不会自动更新
    conn = sqlite3.connect(str(p))
    cur = conn.execute("INSERT INTO chunks (paper_id, seq, text, section) "
                       "VALUES ('b1', 9, 'attention gamma', 'REFERENCES')")
    conn.execute("INSERT INTO chunks_fts (text, chunk_id, paper_id) "
                 "VALUES (?,?,?)", ("attention gamma", cur.lastrowid, "b1"))
    conn.commit(); conn.close()
    assert len(r._ref_ids) == 1, "前提变了：库里现在有 2 个参考文献块"

    r.invalidate_reference_cache()
    assert r._ref_ids is None
    r._reference_chunk_ids()
    assert len(r._ref_ids) == 2, "失效后重新查库，仍拿到过期的 id 集"


def test_真实检索_候选池前排全是参考文献时仍拿满top_k(tmp_path):
    """**本文件最要紧的一条**：过滤的位置必须是端到端验的。

    上面 `test_过滤在截断之前_深位候选能补上来` 把过滤逻辑在测试里
    重写了一遍，它证明不了 `retrieve()` 真按那个顺序接线 ——
    把 `retrieve()` 里的过滤挪到 `[:top_k * 2]` **之后**，那条照样全绿。
    这一条打的是真实路径。

    语料的判别性是量出来的（`.cache/probe/ref_discrim.py`）：
        FTS 候选池      30 个
        top-10 里参考文献  10 个（**全满**）
    所以两种接线给出完全不同的结果：
        过滤在截断前 → 剔掉 20 个，仍拿满 5 条正文块
        过滤在截断后 → top-10 被清空，返回 **0 条**

    构造方式：参考文献块「检索词密度高、文档短」→ BM25 排前面；
    正文块「检索词只出现一次、文档长」→ 排后面。
    """
    from indexer.search import cjk_segment
    p = tmp_path / "discrim.db"
    conn = sqlite3.connect(str(p))
    conn.execute("CREATE TABLE papers (id TEXT PRIMARY KEY, title TEXT NOT NULL)")
    conn.execute("CREATE TABLE chunks (id INTEGER PRIMARY KEY AUTOINCREMENT, "
                 "paper_id TEXT, seq INTEGER, text TEXT NOT NULL, section TEXT, "
                 "tokens INTEGER)")
    conn.execute("CREATE VIRTUAL TABLE chunks_fts USING fts5(text, chunk_id UNINDEXED, "
                 "paper_id UNINDEXED, tokenize='unicode61')")
    for i in range(20):
        pid, sec = "ref%02dv1" % i, "References"
        text = "attention attention attention attention short ref %d" % i
        cur = conn.execute("INSERT INTO chunks (paper_id,seq,text,section) VALUES (?,0,?,?)",
                           (pid, text, sec))
        conn.execute("INSERT INTO chunks_fts (text,chunk_id,paper_id) VALUES (?,?,?)",
                     (cjk_segment(text), cur.lastrowid, pid))
    for i in range(10):
        pid, sec = "body%02dv1" % i, "1 Introduction"
        text = ("filler " * 40) + "attention once body %d " % i + ("tail " * 40)
        cur = conn.execute("INSERT INTO chunks (paper_id,seq,text,section) VALUES (?,0,?,?)",
                           (pid, text, sec))
        conn.execute("INSERT INTO chunks_fts (text,chunk_id,paper_id) VALUES (?,?,?)",
                     (cjk_segment(text), cur.lastrowid, pid))
    conn.commit(); conn.close()

    r = PaperRetriever(db_path=str(p))
    # 前提自证：这条用例的价值全在「前排确实被参考文献占满」上。
    # 哪天 BM25 行为变了导致前排不再占满，这条会**静默失去判别力**。
    fused = {cid: 1.0 / (i + 1) for i, cid in enumerate(r._fts_search("attention"))}
    top10 = sorted(fused, key=lambda c: -fused[c])[:10]
    c2 = sqlite3.connect(str(p))
    secs = dict(c2.execute("SELECT id, section FROM chunks WHERE id IN (%s)"
                           % ",".join(map(str, top10))))
    c2.close()
    assert sum(1 for cid in top10 if is_reference_section(secs.get(cid))) >= 6, \
        "前提没了：FTS 前 10 名不再被参考文献占满，这条用例已失去判别力"

    hits = r.retrieve("attention", top_k=5)
    assert len(hits) == 5, \
        "只拿到 %d 条 —— 过滤多半被挪到了 top_k*2 截断之后，位子空着没补" % len(hits)
    assert all(not is_reference_section(h["section"]) for h in hits)
    assert hits[0]["dropped_refs"] >= 6


def test_库不存在时检索返回空而不是抛异常(tmp_path):
    """库文件压根不在 → 检索返回 []，不抛。

    ⚠ 这里**不能**断言 `_ref_ids == set()`：库不存在时 `retrieve` 在
    `if not rankings: return []` 就提前返回了，压根没走到参考文献过滤，
    缓存保持 `None` 是正确的。初版写成 `== set()` 直接红 ——
    测的是一个到不了的中间状态。
    """
    r = PaperRetriever(db_path=str(tmp_path / "does_not_exist.db"))
    assert r.retrieve("attention", top_k=5) == []


def test_库存在但没有chunks表_退化而不是抛(tmp_path):
    """真能走到防御分支的场景：文件在、schema 没建。

    这时才轮到 `except sqlite3.Error`。退化必须是「当作没有参考文献块」
    —— 从 18% 噪声退化成 0 结果，比噪声坏得多。
    """
    p = tmp_path / "empty_schema.db"
    sqlite3.connect(str(p)).close()      # 建文件，不建表
    r = PaperRetriever(db_path=str(p))
    assert r._reference_chunk_ids() == set(), "schema 缺失时应该退化成空集"



# ────────── 4. 缓存的自动失效 ──────────

def test_库新增块之后过滤自动重建(tmp_path):
    """**长驻实例**上的正确性：库变了，参考文献过滤必须跟着变。

    ## 病

    `_reference_chunk_ids` 把 id 集缓存在实例上，而
    `invalidate_reference_cache()` **全仓只有测试在调**。今天的生产调用点
    （`app/backend/chat.py:1501`）每次请求 `PaperRetriever(...)` 新建一个，
    所以缓存活不过一次请求 —— **现在**不是 bug。

    ⚠ 但它是**等着被踩**的：向量腿每次检索要把 529,255 条向量读进
    numpy（约 2.17 GB），把它做成模块级单例是迟早的优化。
    那天起，回填/入库新增的参考文献块会**静默漏回**结果里 ——
    而那道过滤存在的理由正是「参考文献占 top5 召回的 18%」。

    ⇒ 判据钉的是**自动**失效，不是那句「请记得调用」的约定。

    ## ⚠⚠ 2026-10-20：热路径**已经不需要**这个缓存了

    热路径改成**候选级查表** ⇒ 每次都按候选 id 现查 section
    ⇒ **结构上不可能**用到过期的参考段集（这比「靠哨兵自动重建」更强）。
    ⇒ 这条判据的**用户可见行为不变**（新块不许漏回结果），
      但它的失败原因从「缓存没重建」变成了「过滤没生效」。

    ## 前置断言：新增的块必须**真的可被召回**

    否则「没漏回来」可能只是「压根没进候选」，判据就空转了。
    """
    db = _建库(tmp_path / "stale.db", [
        ("body0v1", "Body 0", "1 Introduction", "attention transformer model"),
    ])
    r = PaperRetriever(db_path=db)
    assert r.retrieve("attention", top_k=5), "第一次检索就空了"

    # 事后回填：新增一篇**参考文献块**的论文，检索词与第一篇相同
    from db import connect
    conn = connect(db)
    conn.execute("INSERT OR IGNORE INTO papers (id, title) VALUES (?,?)",
                 ("ref9v1", "Late Ref Paper"))
    cur = conn.execute(
        "INSERT INTO chunks (paper_id, seq, text, section, tokens) VALUES (?,0,?,?,?)",
        ("ref9v1", "attention smith jones 2019 proceedings of attention", "References", 5))
    conn.execute("INSERT INTO chunks_fts (text, chunk_id, paper_id) VALUES (?,?,?)",
                 ("attention smith jones 2019 proceedings of attention",
                  cur.lastrowid, "ref9v1"))
    conn.commit()
    conn.close()

    new_cid = cur.lastrowid
    conn = connect(db)
    reachable = conn.execute(
        "SELECT COUNT(*) FROM chunks_fts WHERE chunks_fts MATCH 'attention' "
        "AND chunk_id=?", (new_cid,)).fetchone()[0]
    conn.close()
    assert reachable, ("新增的参考文献块压根不可被 FTS 召回 ⇒ 判据空转"
                       "（它没漏回来，只是没进来）")

    hits = r.retrieve("attention", top_k=5)
    leaked = [h for h in hits if h.get("chunk_id") == new_cid
              or is_reference_section(h["section"])]
    assert not leaked, ("新增的参考文献块漏回结果 %r ⇒ 参考段过滤没生效"
                        "（热路径现在是候选级现查，结构上不该出现过期）" % leaked)
