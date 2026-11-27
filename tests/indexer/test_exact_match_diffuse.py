#!/usr/bin/env python3
# tests/indexer/test_exact_match_diffuse.py
#
# 被测对象：indexer/search.py 的 `match` 第三种取值 `diffuse`
#
# ── 要防的回归 ──
# 2026-10-02 实测（真库 memory_store/papers.db，864 chunk）：
#
#     搜 "a"    → 5 条结果，全部标 match="exact"（精确命中）
#                  而精确路实际命中 826/864 块（95.3%）
#     搜 "的"   → 5 条全部 exact，精确路命中 823/864 块（94.9%）
#     搜 "是"   → 5 条全部 exact，精确路命中 199/864 块（23.0%）
#
# 逐字命中是真的（库里确实写着 "a"），所以 `_matched_exactly` 返回 True
# 一点错都没有。错的是**它被标成了「精确命中」** ——
# 95% 的块都命中时这个标签不传递任何信息，用户只会以为「库里就这几篇写了 a」。
# **不是悄悄放宽，是谎报高精度**，比谎报放宽更坏。
#
# ── 为什么不是「给拉丁词加噪音门控」──
# 那条路实测是错的：17 条真实英文查询里 8 条会失去全部召回，
# 「retrieval augmented generation」三个词全超阈，放宽路直接返回 0 条。
# 本文件守的是**只改标签、不拒绝检索**：召回能力一条不少。
#
# ── 为什么本文件自己造库而不是用 memory_store/papers.db ──
# 真库的块数会随导入变化，`_noise_limit` 又是按比例算的，
# 于是「某个词占多少比例」会漂移。造一个规模确定的库才能钉住边界。
"""精确命中在没有区分度时，不许自称精确。"""

import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from indexer.search import PaperRetriever, _noise_limit  # noqa: E402

# 造库参数：块数 / 泛用词出现的块数 / 特异词出现的块数
N_TOTAL = 800
COMMON_IN = 700      # 占 87.5% —— 远超 7.2% 门控
RARE_IN = 12         # 占 1.5% —— 有区分度


def _build_db(path, total=N_TOTAL, common_in=COMMON_IN, rare_in=RARE_IN,
              with_fts=True):
    """一个规模确定的真库：chunks + papers + chunks_fts。

    `common` 这个词出现在 common_in 个块里（模拟 "a"/"的"），
    `rare` 只出现在 rare_in 个块里（模拟 "可控生成"）。
    其余块是互不相同的填充文本 —— **内容必须互不相同**，
    否则命中数统计会被重复内容掩盖，测出来的比例是假的。
    """
    con = sqlite3.connect(str(path))
    con.executescript("""
        CREATE TABLE papers (id TEXT PRIMARY KEY, title TEXT);
        CREATE TABLE chunks (
            id INTEGER PRIMARY KEY, paper_id TEXT, seq INTEGER,
            text TEXT, section TEXT, tokens INTEGER);
    """)
    con.execute("INSERT INTO papers VALUES ('p1','测试论文')")
    from indexer.search import cjk_segment
    rows = []
    for i in range(total):
        if i < common_in:
            body = "the common %s token appears in this chunk number %d" % (
                "a", i)
        elif i < common_in + rare_in:
            body = "rare 可控生成 term in chunk number %d" % i
        else:
            body = "filler sentence number %d with unique words xyzzy%d" % (i, i)
        rows.append(("p1", i, body, "S%d" % i))
    con.executemany("INSERT INTO chunks (paper_id,seq,text,section,tokens) "
                    "VALUES (?,?,?,?,?)",
                    [(p, s, t, sec, len(t) // 4) for p, s, t, sec in rows])
    if with_fts:
        con.execute("CREATE VIRTUAL TABLE chunks_fts "
                    "USING fts5(text, chunk_id UNINDEXED, paper_id UNINDEXED)")
        con.executemany("INSERT INTO chunks_fts (text,chunk_id,paper_id) "
                        "VALUES (?,?,?)",
                        [(cjk_segment(t), i + 1, "p1")
                         for i, (_p, _s, t, _sec) in enumerate(rows)])
    con.commit()
    con.close()
    return str(path)


@pytest.fixture
def retriever(tmp_path):
    db = _build_db(tmp_path / "papers.db")
    r = PaperRetriever(db_path=db)
    r._embed_query = lambda q: None   # 不碰本地模型
    return r


class TestGenericTermIsNotCalledExact:
    def test_命中面过大时标diffuse(self, retriever):
        """"a" 出现在 700/800 块里 → 绝不能标 exact。"""
        hits = retriever.retrieve("a", top_k=5)
        assert hits, "造出来的库应有命中"
        assert all(h["match"] == "diffuse" for h in hits), \
            "占 87.5% 全库的命中被标成了精确：%s" % [h["match"] for h in hits]

    def test_命中数一并透出(self, retriever):
        """不带数字的「无区分度」只是个玄学标签。"""
        hits = retriever.retrieve("a", top_k=3)
        assert hits
        assert all(h["exact_hits"] == COMMON_IN for h in hits), \
            "exact_hits 与真实命中数不符：%s" % [h["exact_hits"] for h in hits]

    def test_中文泛用词同样处理(self, tmp_path):
        """判据是命中面，不是「是不是拉丁词」——中文虚词一样会泛用。

        造一个 800 块、其中 700 块含「的」的库。必须先把词写进 **chunks**，
        只往 chunks_fts 塞会得到空结果：`retrieve()` 的 `_hydrate` 从
        chunks 表取正文，chunk_id 对不上就整条被丢掉 —— 那测的是
        「FTS 里有孤儿行」，不是标签。
        """
        db = _build_db(tmp_path / "zh.db", common_in=0, rare_in=0)
        con = sqlite3.connect(db)
        for i in range(700):
            con.execute("UPDATE chunks SET text=text || ' 的' WHERE id=?",
                        (i + 1,))
        con.execute("DELETE FROM chunks_fts")
        from indexer.search import cjk_segment
        for cid, text in con.execute("SELECT id, text FROM chunks"):
            con.execute("INSERT INTO chunks_fts (text,chunk_id,paper_id) "
                        "VALUES (?,?,?)", (cjk_segment(text), cid, "p1"))
        con.commit()
        con.close()

        r = PaperRetriever(db_path=db)
        r._embed_query = lambda q: None
        hits = r.retrieve("的", top_k=5)
        assert hits, "造出来的库应有命中"
        assert all(h["match"] == "diffuse" for h in hits), \
            "700/800 的中文虚词被标成了精确：%s" % [h["match"] for h in hits]


class TestSpecificTermStillExact:
    def test_低命中面仍是exact(self, retriever):
        """这是最关键的反向钉：不能为了修谎报而把真命中也降级。"""
        hits = retriever.retrieve("可控生成", top_k=3)
        assert hits
        assert all(h["match"] == "exact" for h in hits), \
            "12/800 的特异词被误降级：%s" % [h["match"] for h in hits]

    def test_exact_hits与真实命中数一致(self, retriever):
        hits = retriever.retrieve("可控生成", top_k=3)
        assert hits[0]["exact_hits"] == RARE_IN


class TestThresholdScalesWithLibrary:
    """阈值必须是**比例**，不能是写死的条数。

    816c2a7 已经因为「写死 60」踩过一次（阈值与切块粒度耦合）。
    同一个错不能在隔壁再犯 —— 所以这条不是重复测试，是防复发。
    """

    def test_同样比例在大库上判据一致(self, tmp_path):
        # 小库：10% 命中
        small = PaperRetriever(db_path=_build_db(
            tmp_path / "small.db", total=100, common_in=10, rare_in=3))
        small._embed_query = lambda q: None
        # 大库：同样 10% 命中
        big = PaperRetriever(db_path=_build_db(
            tmp_path / "big.db", total=2000, common_in=200, rare_in=30))
        big._embed_query = lambda q: None
        s = small.retrieve("a", top_k=3)
        b = big.retrieve("a", top_k=3)
        assert s and b
        assert all(h["match"] == "diffuse" for h in s), "小库 10% 应判 diffuse"
        assert all(h["match"] == "diffuse" for h in b), "大库 10% 应判 diffuse"

    def test_低比例在大库上不被误伤(self, tmp_path):
        # 1% 命中，在 2000 块的库上；写死阈值 60 的话 20 < 60 恰好也对，
        # 所以再取一个写死阈值会判错的点：1.5% × 2000 = 30 < 60 → 写死也过。
        # 真正能分开的是反向：2000 块里 5% = 100 块 > 60（写死值），
        # 但 5% < 7.2%（比例值）→ 比例判据放行、写死判据误杀。
        big = PaperRetriever(db_path=_build_db(
            tmp_path / "big2.db", total=2000, common_in=100, rare_in=30))
        big._embed_query = lambda q: None
        hits = big.retrieve("a", top_k=3)
        assert hits
        assert all(h["match"] == "exact" for h in hits), \
            "5% 命中被写死阈值误杀成 diffuse：%s" % [h["match"] for h in hits]
        assert _noise_limit(2000) == 144, "2000 块的门控阈值应为 144"


class TestFailureStaysConservative:
    def test_统计失败不得翻成diffuse(self, tmp_path):
        """查不出命中数时**不改标签**。

        反向的失败更坏：统计一失败就把所有命中标成「无区分度」，
        等于用一次基础设施故障否定了整次检索的结论。
        """
        db = _build_db(tmp_path / "broken.db", with_fts=False)
        r = PaperRetriever(db_path=db)
        # 手工塞一个能召回的精确路结果，再让它在统计时炸掉
        #
        # ⚠ 第三个参数 `paper_scope` 是后加的（作用域过滤，两路都要透传）。
        # 替身写成 2 参时它不报错、也不召回，而是**在这里先炸**
        # （`<lambda>() takes 2 positional arguments but 3 were given`），
        # 于是这条判据从 2026-10-02 起一直是红的，却一直被当成「已知基线红」
        # 挂着 —— 也就是说它在**没守住任何东西**的状态下待了这些天。
        # 教训与本项目另一处同源：判据红先问「它断言的性质对不对、还是它自己
        # 坏了」，别先怀疑产品。带默认值写，两个调用点都兼容。
        # ⚠ 2026-10-04 小节作用域：`section` 参数加在 `paper_scope` 之后。
        #   替身漏了它 ⇒ TypeError 直接从 indexer/search.py 里抛出来，
        #   而那里有 `except Exception: return []` ⇒ 症状是「检索退化」，
        #   报错完全指不到「替身过期」。（本会话已栽第三次，规律见下。）
        r._fts_exact = lambda q, limit, paper_scope="", section="": [1, 2, 3]
        r._fts_relaxed = lambda q, limit, paper_scope="", section="": []
        # ⚠⚠ 2026-10-20：**接缝换了**。精确判定从逐条 `_matched_exactly`
        #   改成批量 `_matched_exactly_bulk`（`chunks_fts` 的 `chunk_id` 是
        #   UNINDEXED ⇒ 逐条判 = 每条全扫 2.1 GB 索引 ⇒ 生产形状
        #   `retrieve(top_k=48)` 实测 18.850 s）。
        #   ⇒ 替身必须跟着换，否则它换的是一个**没人再调**的方法
        #   ⇒ 断言会以「relaxed」这种看不懂的样子红（本条已栽过一次）。
        # ⚖ 下面记下「替身被调用过」，让接缝再变时红得**指向接缝**
        #   而不是指向标签。
        _被问到的 = []

        def _假的批量判定(q, cids):
            _被问到的.append(list(cids))
            return set(cids)

        r._matched_exactly_bulk = _假的批量判定
        r._hydrate = lambda ids, scores: [
            {"chunk_id": i, "paper_id": "p1", "text": "t", "section": "",
             "title": "测试", "score": 1.0} for i in ids]
        r._embed_query = lambda q: None
        hits = r.retrieve("a", top_k=3)
        assert hits
        assert _被问到的, (
            "精确判定的接缝没人调了 ⇒ 替身过期（本条断言的是标签，"
            "红的却是接缝）—— 查 `retrieve()` 现在走的是哪个方法")
        assert all(h["match"] == "exact" for h in hits), \
            "统计失败却把命中改判成无区分度：%s" % [h["match"] for h in hits]
        assert r._fts_error, "统计失败了必须留下痕迹"


class TestCapabilityNotLost:
    def test_只改标签不减少召回(self, retriever):
        """本轮修法的核心承诺：结果一条不少，标签变诚实而已。"""
        hits = retriever.retrieve("a", top_k=20)
        assert len(hits) == 20, "召回被削减了：只拿到 %d 条" % len(hits)
        assert all(h["match"] == "diffuse" for h in hits)
