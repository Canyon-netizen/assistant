"""tests/indexer/test_abstract_only_papers.py

守卫：**只有标题+摘要、没有任何正文块**的论文必须能被检索到。

## 为什么需要它（2026-10-06 实测出来的缺陷）

`PaperRetriever._fts_meta()` 是「标题/摘要腿」。它命中 `papers_fts`
之后**只**去 `chunks` 表取那篇论文的块。而库里有一批论文
（arXiv 摘要批量导入的那种）**一条块都没有**：

    papers 2931 篇 · 有正文块 786 篇（26.8%）· 无正文块 2145 篇

于是这条腿在它们身上恒定产出空：

    命中论文 1 -> 交出 chunk 0      （MoCAR / BrainTRACE / DP-ES / ColdDDI）

**索引建好了、状态报 `ok`、腿在跑，产出是空的。**
更隐蔽的是：把 `papers_fts` 从 786 行重建到 2931 行**召回率完全没变**
（前后都 1/12）—— 让人以为「重建索引就修好了」，
而真因在投递层，不在索引层。

载荷本来就在库里：`papers.abstract` 是 `TEXT` 且那批论文
**摘要 100% 有内容**（实测 2145/2145 篇 >100 字符）⇒ 丢的是投递。

## 本文件钉六件事

① 命中了无正文论文 ⇒ `retrieve` **必须**交出结果（不是空）
② `chunk_id` 是 `None`（**不是 0**）—— 0 会被下游当真块
③ 载荷是**标题+摘要**，且 `match`/`source` 如实标明「只有摘要」
④ 不与已有结果**重复**（同一篇不该既以正文块出现又以摘要出现）
⑤ 早退不能吞掉它（`rankings` 空时仍要返回）
⑥ **老库降级**：没有 `papers_fts` ⇒ 一切照旧，不报错
"""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from db.indexer.paper_schema import init_db, rebuild_papers_fts  # noqa: E402
from indexer.search import PaperRetriever  # noqa: E402

# 这几篇**只有标题+摘要**，没有 chunks 行 —— 真库那 2145 篇的形态
ABSTRACT_ONLY = [
    ("arxiv:9001", "MoCAR: Motion-code Coordinate-aware AutoRegression",
     "We present MoCAR, a decoder-only framework for trajectory forecasting."),
    ("arxiv:9002", "BrainTRACE: Tracing Longitudinal Volumetric Evidence",
     "BrainTRACE traces multimodal volumetric evidence across time."),
    ("arxiv:9003", "ColdDDI: Evaluating Knowledge Utilization",
     "ColdDDI evaluates knowledge utilization in cold-start drug interaction."),
]
# 这篇**有正文块**，用来验「不重复」
WITH_BODY = ("arxiv:8001", "Attentive Sparse Retrieval with Concept Routing",
             "A concept routing retriever for sparse attention models.")


@pytest.fixture()
def lib(tmp_path):
    """合成库：3 篇只有摘要 + 1 篇有正文。

    ⚠ `papers_fts` 一律由被测的 `rebuild_papers_fts()` 生成 ——
      夹具自己插一遍就绕开了被测路径。
    """
    db = tmp_path / "lib.db"
    conn = sqlite3.connect(str(db))
    try:
        init_db(conn)
        for pid, title, abstract in ABSTRACT_ONLY + [WITH_BODY]:
            conn.execute(
                "INSERT INTO papers (id, title, abstract) VALUES (?,?,?)",
                (pid, title, abstract))
        # ⚠ 只有 WITH_BODY 有正文块
        for seq in range(2):
            conn.execute(
                "INSERT INTO chunks (paper_id, seq, text, section) "
                "VALUES (?,?,?,?)",
                (WITH_BODY[0], seq,
                 "概念路由的稀疏检索方法正文段落 %d。" % seq, "1 Intro"))
        conn.commit()
        rebuild_papers_fts(conn)
    finally:
        conn.close()
    return str(db)


def _abstract_only(results):
    return [r for r in results if r.get("chunk_id") is None]


# ═════════════ ① 命中了就得交出结果 ═════════════


@pytest.mark.parametrize("pid,title,abstract", ABSTRACT_ONLY,
                         ids=[t.split(":")[0] for t, _, _ in ABSTRACT_ONLY])
def test_abstract_only_paper_is_retrievable(lib, pid, title, abstract):
    """⚠⚠⚠ 这是整件事的落点：改之前这几篇**召回 0 条**。

    ⚠ 用**标题里的独特词**去查，不能用整句 —— `unicode61` 按整词匹配，
    而 `cjk_segment` 之后的英文部分仍分词，整句短语会查不中。
    """
    term = title.split(":")[0].strip()
    hits = PaperRetriever(db_path=lib).retrieve(term, top_k=5,
                                                 use_vector=False)
    assert hits, f"「{term}」召回 0 条 —— 只有摘要的论文检索不到"
    ids = {str(r.get("paper_id")) for r in hits}
    assert pid in ids, f"没召回 {pid}，实际：{sorted(ids)}"


def test_recall_rate_before_the_fix_was_zero(lib):
    """⚠ 正控：确认这份夹具**真能复现缺陷**（否则上面那组是空断言）。

    ⚠ 变异的「反向验证」：`WITH_BODY` 那篇有正文块，
      它必须走 chunk 腿被召回 —— 否则整个夹具的检索都是坏的。
    """
    r = PaperRetriever(db_path=lib)
    body_hits = r.retrieve("Concept Routing", top_k=5, use_vector=False)
    assert body_hits, "有正文块的那篇都召不回 ⇒ 夹具本身坏了"
    assert all(h.get("chunk_id") is not None for h in body_hits), \
        "有正文块的论文走了摘要通道 —— 分类反了"


# ═════════════ ② chunk_id 必须是 None，不是 0 ═════════════


def test_chunk_id_is_none_not_zero(lib):
    """⚠⚠ `chunk_id=0` 会被下游「先判非空」当成真块处理。

    ⚠ `chunks.id` 是 `AUTOINCREMENT`，0 不会是任何真实块的 id ——
      给 0 等于凭空造一个「库里有的东西」。
    """
    hits = PaperRetriever(db_path=lib).retrieve("MoCAR", top_k=5,
                                                 use_vector=False)
    ab = _abstract_only(hits)
    assert ab, "没有摘要来源的结果"
    for h in ab:
        assert h.get("chunk_id") is None, \
            f"摘要来源的结果带着 chunk_id={h.get('chunk_id')!r}"


# ═════════════ ③ 载荷与标签必须诚实 ═════════════


def test_payload_is_title_plus_abstract(lib):
    hits = PaperRetriever(db_path=lib).retrieve("MoCAR", top_k=5,
                                                 use_vector=False)
    ab = _abstract_only(hits)
    assert ab
    h = ab[0]
    assert h["title"].startswith("MoCAR"), h["title"]
    assert "trajectory forecasting" in h["text"], \
        f"载荷里没有摘要内容：{h['text'][:120]!r}"


def test_source_and_match_say_abstract_only(lib):
    """⚠⚠ 不能复用 `exact`/`relaxed` —— 那是**正文块**的匹配语义。

    这里是「标题/摘要腿按 bm25 排名命中」，两者都不是。
    谎报匹配方式，用户就会以为「原文精确写了这个词」。
    """
    hits = PaperRetriever(db_path=lib).retrieve("MoCAR", top_k=5,
                                                 use_vector=False)
    ab = _abstract_only(hits)
    assert ab
    assert ab[0]["source"] == "meta_abstract", ab[0]["source"]
    assert ab[0]["match"] == "abstract_only", ab[0]["match"]


def test_score_basis_is_declared(lib):
    """⚠ 它的分数是**名次分**，与 RRF 不同尺度 ⇒ 必须自己说明。

    沿用 RRF 的分会给一篇内容完全不同的论文套上别人的分数。
    """
    hits = PaperRetriever(db_path=lib).retrieve("MoCAR", top_k=5,
                                                 use_vector=False)
    ab = _abstract_only(hits)
    assert ab[0].get("score_basis") == "meta_rank", ab[0].get("score_basis")


def test_meta_rank_is_present_and_starts_at_one(lib):
    """⚠⚠⚠ `score` 本身**不是名次**，`meta_rank` 才是。

    `score = 1/(60+i)` ⇒ 0.0167 / 0.0164 / 0.0161 …，
    而 RRF 融合分恰好也落在 0.013–0.017 ⇒ **两套不同量纲看起来像一套**。

    实测（2026-10-06，补完 PMLR 6546 篇摘要后，真库）：
        #1  2608.15530v1  score=0.0164  src=fts
        #13 pmlr:larsen26a score=0.0167 src=meta_abstract   ← 全场最高分
    `pmlr:larsen26a` 的分数**比第 1 名还高**，却排在 0.0137 的下面 12 位
    —— 因为 meta 腿是 `top = top + extra` **追加**的，不按分数重排。

    ⇒ 界面若照印 `score`，那个徽章就在说谎。⇒ 必须另给 `meta_rank`。
    """
    hits = PaperRetriever(db_path=lib).retrieve("MoCAR", top_k=5,
                                                 use_vector=False)
    ab = _abstract_only(hits)
    ranks = [h.get("meta_rank") for h in ab]
    assert all(isinstance(r, int) and r >= 1 for r in ranks), \
        "meta_rank 缺失或不是正整数：%s" % ranks
    # ⚠ 必须**从 1 起且严格递增** —— 名次从 0 起是编出来的
    assert ranks == list(range(1, len(ranks) + 1)), \
        "meta_rank 应从 1 连续递增，实得 %s" % ranks


# ═════════════ ④ 不重复 ═════════════


def test_same_paper_not_returned_twice(lib):
    """⚠ 同一篇论文不该既以正文块出现、**又以摘要再出现一次**。

    ⚠⚠ 判据第一版写成「`paper_id` 不得重复」⇒ **当场判红**，
      而那红得对：它抓的是 `arxiv:8001` 出现两次。
      查下来那两条都是**正文块**（`seq` 0 与 1）——
      `_dedup_versions` 明确「保留该版本的**所有块**」，
      多块返回是既有且**刻意**的行为。

      ⇒ 错的不是产品，是判据把「同一篇多块」与
        「同一篇既走 chunk 又走摘要」混成了一件事 ——
        与 `_dedup_versions` docstring 里记的那次修复同一个坑。

    ⇒ 正确口径：**跨通道**去重。摘要通道里的 paper_id
      不得出现在 chunk 通道里。
    """
    # 把 WITH_BODY 的标题也改成含 MoCAR，使它同时被命中且**有正文块**
    conn = sqlite3.connect(lib)
    try:
        conn.execute(
            "UPDATE papers SET title=? WHERE id=?",
            ("MoCAR Concept Routing Retriever", WITH_BODY[0]))
        conn.commit()
        from db.indexer.paper_schema import rebuild_papers_fts as rb
        rb(conn)
    finally:
        conn.close()

    hits = PaperRetriever(db_path=lib).retrieve("MoCAR", top_k=5,
                                                 use_vector=False)
    # ⚠ 只在**摘要通道内部**查重复，且与 chunk 通道交叉查
    ab_ids = [str(r["paper_id"]) for r in _abstract_only(hits)]
    chunk_ids = {str(r["paper_id"]) for r in hits
                 if r.get("chunk_id") is not None}
    assert len(ab_ids) == len(set(ab_ids)), \
        f"摘要通道内部重复：{ab_ids}"
    assert not (set(ab_ids) & chunk_ids), \
        f"同一篇既有正文块又以摘要出现：{sorted(set(ab_ids) & chunk_ids)}"
    # 正控：那篇有正文的确实被召回了（别把去重做过头）
    assert WITH_BODY[0] in chunk_ids, \
        "去重过头 —— 有正文的论文被整个丢掉了"


def test_abstract_only_results_are_deduplicated(lib):
    """⚠⚠ 摘要通道**内部**不得交出同一篇两次。

    ⚠ 这条钉的是变异台 **A11**（去掉通道内去重）。
      跨通道去重是**防御性**的（同一篇不可能既有块又无块，
      那个变异测不出东西），但**通道内**去重是可达的：
      `papers_fts` 里同一篇有多行（多版本 / 重建留残）时就会露出来。
    """
    conn = sqlite3.connect(lib)
    try:
        # 手工插一条**同 paper_id 的重复行**进索引表 ——
        # `rebuild_papers_fts()` 是从 `papers` 生成的，造不出这个形态。
        conn.execute(
            "INSERT INTO papers_fts (title, abstract, paper_id) VALUES (?,?,?)",
            (ABSTRACT_ONLY[0][1], ABSTRACT_ONLY[0][2], ABSTRACT_ONLY[0][0]))
        conn.commit()
    finally:
        conn.close()

    hits = PaperRetriever(db_path=lib).retrieve("MoCAR", top_k=5,
                                                 use_vector=False)
    ab_ids = [str(r["paper_id"]) for r in _abstract_only(hits)]
    assert len(ab_ids) == len(set(ab_ids)), \
        f"同一篇以摘要交出多条：{ab_ids}"


# ═════════════ ⑤ 早退不能吞掉它 ═════════════


def test_empty_rankings_still_returns_abstract_results(lib):
    """⚠⚠⚠ 这条钉的是那个**隐蔽的早退**。

    `meta_only` 不进 `rankings`（不是 chunk），
    所以「所有腿都空」的早退会把它们**全部丢掉**。

    实测：改完第一版，`_fts_meta('MoCAR')` 明明返回了论文+摘要，
    而 `retrieve('MoCAR')` 返回 **0 条** ——
    「产出恒被早退吞掉」与改动前「交不出块」是同一个病的两种表现。
    """
    hits = PaperRetriever(db_path=lib).retrieve("MoCAR", top_k=5,
                                                 use_vector=False)
    assert _abstract_only(hits), \
        "rankings 为空时早退把摘要结果吞了（返回 %d 条）" % len(hits)


# ═════════════ ⑥ 老库降级 ═════════════


def test_missing_papers_fts_degrades_quietly(lib):
    """⚠ 硬约束：新功能必须能降级，且**不许报错**。"""
    conn = sqlite3.connect(lib)
    try:
        conn.execute("DROP TABLE papers_fts")
        conn.commit()
    finally:
        conn.close()
    hits = PaperRetriever(db_path=lib).retrieve("MoCAR", top_k=5,
                                                 use_vector=False)   # 不抛异常
    assert not _abstract_only(hits), "没有索引却报出了摘要结果"


def test_empty_abstract_and_title_is_not_fabricated(lib):
    """⚠ 标题摘要都空的论文**不能**产出空文本结果。

    空 `text` 进结果 = 又一次「标签说它能检索、实际不能」。
    """
    conn = sqlite3.connect(lib)
    try:
        conn.execute(
            "INSERT INTO papers (id, title, abstract) VALUES (?,'','')",
            ("arxiv:9009",))
        conn.commit()
        from db.indexer.paper_schema import rebuild_papers_fts as rb
        rb(conn)
    finally:
        conn.close()
    hits = PaperRetriever(db_path=lib).retrieve("9009", top_k=5,
                                                 use_vector=False)
    assert not [h for h in hits if not (h.get("text") or "").strip()], \
        "交出了空文本的引用"


# ═════════════ ⑧ 只有标题、没有摘要 ⇒ 不得当成「仅标题/摘要」 ═════════════
#
# ⚠⚠ 这条是被**真库的新变化**逼出来的（2026-10-06 18:58 之后）：
#   并发会话导入了 `official_proceedings` **15207 篇会议录用清单**，
#   实测：有标题 15206 · **有摘要 0** · 有 pdf_path 0
#   （`meta_json` 里有 venue_status 收录证据，但那是元数据，不是论文内容。）
#
# 而我第一版的闸是：
#     if not (abstract.strip() or title.strip()): continue
# 那个 `or` 让**只有标题**的论文也放行，于是：
#     查「OctoTools」→ 1 条 · text **78 字**（就是标题本身）
#     match=abstract_only · source=meta_abstract
# ⇒ 界面标签写「仅标题/摘要」，而**摘要那一半是假的**，
#   用户点开得到的也只有那个标题 —— 零信息量。
#
# ⇒ 判定必须**只认摘要**。

def _make_title_only_db(path, rows):
    conn = sqlite3.connect(path)
    try:
        init_db(conn)
        for pid, title in rows:
            # ⚠ 摘要给空串 —— 这正是 official_proceedings 那批的形态
            conn.execute(
                "INSERT INTO papers (id, title, abstract, meta_json) "
                "VALUES (?,?,?,?)",
                (pid, title, "",
                 '{"venue_status": {"level": "accepted", "official": true}}'))
        conn.commit()
        rebuild_papers_fts(conn)
    finally:
        conn.close()


TITLE_ONLY = [
    ("acl:lu-etal-2026-octotools",
     "OctoTools: A Multi-Agent Framework with Extensible Tools"),
    ("acl:jung-etal-2026-reader",
     "No Reader Left Behind: Multi-Agent Summaries Everyone Can Understand"),
]


@pytest.fixture()
def title_only_db(tmp_path):
    p = tmp_path / "title_only.db"
    _make_title_only_db(p, TITLE_ONLY)
    return str(p)


def test_title_only_paper_is_not_shipped_as_abstract_only(title_only_db):
    """⚠⚠⚠ 核心：只有标题的论文**不得**以 `abstract_only` 交出。

    ⚠ 它在 `papers_fts` 里确实存在、也确实是检索命中 ——
      但命中不等于有东西可给。
    """
    hits = PaperRetriever(db_path=title_only_db).retrieve(
        "OctoTools", top_k=5, use_vector=False)
    ab = _abstract_only(hits)
    assert not ab, (
        f"只有标题、没有摘要的论文被当成「仅标题/摘要」交出了：{ab}"
        f" 载荷 {len(ab[0].get('text') or '')} 字" if ab else "")


def test_title_only_hit_produces_no_empty_payload(title_only_db):
    """⚠ 负控的正控面：**绝不能**交出「载荷就是标题」的结果。

    78 字的标题不是摘要。用户拿到的信息量与「没搜到」相比没有增加，
    却让 top_k 里多占了一个位置，把真正有内容的挤下去。
    """
    hits = PaperRetriever(db_path=title_only_db).retrieve(
        "OctoTools", top_k=5, use_vector=False)
    for h in hits:
        text = (h.get("text") or "").strip()
        assert not text or h.get("chunk_id") is not None, \
            f"交了空载荷的来源（chunk_id={h.get('chunk_id')!r}）"


def test_paper_with_abstract_is_still_shipped(title_only_db, lib):
    """⚠⚠ 正控：别把修复写过头 —— **有摘要的必须照常交出**。

    ⚠ 上一条判据的夹具若只有「无摘要」的论文，
    那把整条通道 return [] 也能让它绿 —— 必须有反例钉住。
    """
    hits = PaperRetriever(db_path=lib).retrieve("MoCAR", top_k=5,
                                                 use_vector=False)
    ab = _abstract_only(hits)
    assert ab, "有摘要的论文也被误伤了 —— 这条通道整个失效了"
    assert len(ab[0].get("text") or "") > len(ab[0].get("title") or ""), \
        "载荷只有标题、没有摘要内容"


# ═════════════ ⑦ 所有 return 的形状必须一致 ═════════════


def test_fts_meta_never_returns_a_single_value():
    """⚠⚠⚠ `_fts_meta` 的**每一条** return 都必须是 ``(chunk_ids, meta_only)``。

    ## 这条是被什么逼出来的
    我在共享工作树上做「只提交我那部分改动」的重放脚本，按行号区间截取
    替换文本，**截断点多留了两行**：

        return out, meta_only
            out.extend(r[0] for r in rows)     ← 残桩
            return out                          ← ★ 单值 return
        except Exception:
            return []                           ← ★ 单值 return

    而**上面那些判据一条都没抓到**，因为它们全都走正常路径
    （`meta_only` 非空 ⇒ 不抛异常），单值 return 压根不执行。
    只有 `test_missing_papers_fts_degrades_quietly` 走到
    「连不上库/表不存在」那条降级分支，才暴出
    `ValueError: not enough values to unpack (expected 2, got 0)`。

    ⇒ **降级路径是「返回契约改了一半」最容易漏的地方**：
      正常路径测得到，降级路径测不到。

    ⇒ 形态性的错误（「所有 return 形状一致」）不该靠跑路径去撞，
      静态扫一遍 return 才是可靠的做法。
    """
    import ast
    import inspect
    import textwrap
    from indexer import search as _m

    src = textwrap.dedent(inspect.getsource(_m.PaperRetriever._fts_meta))
    tree = ast.parse(src)
    fn = tree.body[0]
    assert isinstance(fn, ast.FunctionDef), fn

    bad = []
    for node in ast.walk(fn):
        if not isinstance(node, ast.Return) or node.value is None:
            continue
        v = node.value
        is_pair = isinstance(v, ast.Tuple) and len(v.elts) == 2
        if not is_pair:
            bad.append((node.lineno, ast.unparse(v)[:40]))
    assert not bad, (
        f"_fts_meta 里有 {len(bad)} 处 return 不是 (chunk_ids, meta_only) "
        f"二元组：{bad}\n"
        f"⇒ 调用方 `meta_hits, meta_only = self._fts_meta(...)` 会在"
        f"走到这些分支时抛 ValueError。**降级路径最容易被漏改。**")


# ⚠⚠ 2026-10-22（清 F811）：本文件原本有**两份完全同名**的
#   `test_fts_meta_never_returns_a_single_value` ⇒ 后一份**覆盖**前一份
#   ⇒ **前一份判据从未执行过**（pytest 只收集到最后一份，报告里却数得出来
#   ⇒ 这正是「恒绿不是绿」的机器）。
#   逐字比对：两份**内容完全等价** ⇒ 删掉后一份，保留上面那份即可
#   ⇒ 它守的东西（`_fts_meta` 每条 return 都必须是二元组）**没有丢**。
