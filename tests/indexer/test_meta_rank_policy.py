"""tests/indexer/test_meta_rank_policy.py

守卫：**所有检索腿的命中必须按同一把尺子排序，且 `top_k` 是个真的上限。**

## 为什么需要它（2026-10-07 实测出来的三个缺陷）

`_fts_meta()` 的摘要腿命中是 `top = top + extra` **追加**在融合结果之后的
（`indexer/search.py:2968`），不是并进去。这一个「追加」动作同时坏了三件事。

### ① 摘要腿被系统性排到末尾

真库实测（18142 篇）：

    仅摘要（abstract-only）  17335 篇  95.55%
    有正文块                   799 篇   4.40%   ← 其中 787 篇 source=arxiv
    official_proceedings 15207 篇里**只有 6 篇**有正文块

⇒ 「有正文支撑的排在前面」在这份语料上实际执行的是
  「**arXiv 那个子集排在前面**」。这是采集偏斜伪装成排序政策。

实测（「查那篇论文」，标准答案 = 那一篇自己，50 条真实标题）：

    政策 A（现状：追加末尾）  目标在 top10 里找得到   **0/50**
    政策 B（按 score 全局重排）目标在 top10 里找得到  **50/50**

### ② `top_k` 不是上限

截断发生在 `search.py:2268` 的 `ranked` 里，**早于**追加；而 `:2970`
直接 `return top`，追加之后没有再截。实测（50 条真实问句）：

    top_k=10  → 实返 中位=20 最小=11 最大=22 · 超预算 **50/50**
    top_k=20  → 实返 中位=30 最小=21 最大=32 · 超预算 **50/50**
    top_k=40  → 实返 中位=45 最小=35 最大=52 · 超预算 45/50

⇒ 调用方按 `top_k` 拿到的条数是**不确定的**，而它通常按 top_k 渲染。

### ③ 两套量纲重叠，看起来像一套

`score = 1/(60+i)` 落在 0.0167→0.0139，而 RRF 融合分恰好也落在
0.013–0.017。⇒ 最该命中的摘要论文分数全场最高，却排在第 38 位。
（呈现层已由 `score_basis`/`meta_rank` 修好，见 `6551cc4`；本文件只管排序。）

## 为什么会误以为「按分数排会伤到正文命中」——那是个装置缺陷

`probe_meta_rank_policy.py` 曾报「top10 正文命中 A=10.0 / B=7.0」，
看着像政策 B 有代价。**10.0 是平凡值**：政策 A 的构造就是「meta 追加末尾」，
于是 `hits[:10]` 定义上必然全是正文命中。分布数据证实 `n ≥ 10` 的查询
占 50/50、`n_meta` 中位 10~12 全堆在末尾。**那一端是构造出来的。**

逐条差异对照露出的真相是「**重复块 vs 新论文**」：

    问 BatchNorm → 政策 A 的 top10 里同一篇占 **11 格**
    问 MoE      → 同一篇占 **6 格**
    问 DPO      → 同一篇占 **4 格**

⇒ 政策 B 挤掉的不是「相关正文」，是同一篇文章的不同段落。实测量：

                              政策 A     政策 B
    top10 不同论文数 中位        7.0  →    9.0
    同一篇最多占几格 最大        10   →     5

## 本文件钉两件事 + 一条负控（**排序那三条在真库判据里**，理由见 ①）

① `top_k` 是真上限：`len(hits) <= top_k`，且不被摘要腿撑破
② （回归）`meta_rank` 仍从 1 起连续 —— 散落后语义不变
③ （负控）同一份输入两次检索顺序相同 ⇒ 排序是稳定的

⚠ 「所有命中按 score 非增序」「最高分那条必须在首位」这两条**刻意不在这里**：
  合成库里摘要腿分数天花板（0.0167）低于正文腿地板（0.025），
  **两腿永不重叠**，这两条在合成夹具下恒绿 —— 恒绿不是绿，是量不到东西。
  它们落在 `tests/e1/test_meta_leg_retrieval.py`（真库，两腿确实重叠）。

⚠ 本文件**不**钉「meta 命中必须进 top_k」—— 那是排序政策，不是性质。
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

# ⚠⚠⚠ 全部 7 篇标题里都带 `Spanning` 这个**两条腿都会命中**的词。
#
#   第一版夹具让摘要腿用 `Zephyrusine` 这种独特词、正文腿用另一批词 ——
#   于是查 `Zephyrusine` 时**正文腿召回 0 条**，结果里只剩摘要腿那一条。
#   后果是判据在空跑，而且**红得毫无道理**：
#     · `test_top_k_is_an_upper_bound` 恒绿（只有 1 条，怎么都 ≤ top_k）
#     · `test_no_meta_hit_leaks_past_top_k` 红的原因是「交回 1 条」而不是
#       「追加撑破了 top_k」
#   ⇒ 「交回条数」这个性质，**必须有一条查询能让两条腿都召回才量得到**。
#     这是仪器缺陷：红不等于钉到了想钉的东西。
SHARED = "Spanning"

META_ONLY_PAPERS = [
    ("meta:1", "Zephyrusine: Spanning Substrate Drift in Photonic Lattices",
     "Zephyrusine calibrates substrate drift in photonic lattices."),
    ("meta:2", "Quorlinth: Spanning Recursive Provenance for Tidal Cartography",
     "Quorlinth tracks recursive provenance in tidal cartography."),
    ("meta:3", "Vantablack: Spanning Ensemble Distillation for Sparse Decoders",
     "Vantablack ensemble distillation targets sparse decoders."),
]

# 正文腿：每篇 **3 个块** —— 复现「同一篇的多个 chunk 填满 top10」那个形态
BODY_PAPERS = [
    ("body:1", "Spanning Sparse Routing Under Perturbed Budgets",
     "Sparse routing under perturbed budgets."),
    ("body:2", "Spanning Curriculum Schedules for Tiny Corpora",
     "Curriculum schedules for tiny corpora."),
    ("body:3", "Spanning Thermal Drift in Analog Inference Accelerators",
     "Thermal drift in analog inference accelerators."),
    ("body:4", "Spanning Provenance Compression for Streamed Tables",
     "Provenance compression for streamed tables."),
]

ALL_META_ONLY_TITLES = [t for _, t, _ in META_ONLY_PAPERS]


def _hit_word(title: str) -> str:
    """取标题里那个最独特的词当查询 —— 用标题首词（FTS5 按整词匹配）。"""
    return title.split()[0]


@pytest.fixture()
def mixed_lib(tmp_path):
    """3 篇只有摘要 + 4 篇有正文（每篇 3 块）。

    ⚠ `papers_fts` 一律由被测的 `rebuild_papers_fts()` 生成 ——
      夹具自己插一遍就绕开了被测路径。
    """
    db = tmp_path / "mixed.db"
    conn = sqlite3.connect(str(db))
    try:
        init_db(conn)
        for pid, title, abstract in META_ONLY_PAPERS + BODY_PAPERS:
            conn.execute(
                "INSERT INTO papers (id, title, abstract) VALUES (?,?,?)",
                (pid, title, abstract))
        for pid, title, _ in BODY_PAPERS:
            for seq in range(3):
                conn.execute(
                    "INSERT INTO chunks (paper_id, seq, text, section) "
                    "VALUES (?,?,?,?)",
                    (pid, seq,
                     "%s 的正文段落 %d，展开论证与实验细节。" % (title, seq),
                     "%d Method" % (seq + 1)))
        conn.commit()
        rebuild_papers_fts(conn)
    finally:
        conn.close()
    return str(db)


def _score(h) -> float:
    return float(h.get("score") or 0.0)


# ═════════════ ① 所有命中按同一把尺子排 ═════════════
#
# ⚠⚠⚠ 下面这三条**本来写在这个合成夹具里**，实测发现它们在合成库里
#   **恒绿 / 假红**，已移到真库判据 `tests/e1/test_meta_leg_retrieval.py`。
#   原因是**装置**：合成库里两腿的分数不可能重叠。
#
#   实测（40 篇×3 块 … 60 篇×1 块，top_k 从 8 到 60 全扫过）：
#       正文腿分数区间 0.0250 ~ 0.0328
#       摘要腿分数区间 0.0161 ~ 0.0167
#
#   ⇒ **摘要腿的分数天花板（1/60=0.016667）低于正文腿的分数地板（0.025）**
#     ⇒ 合成库里永远造不出「低分在前、高分在后」那个形态。
#   ⇒ 判据「非增序」在这个夹具下**恒绿**（不是绿，是量不到东西）。
#   ⇒ 而判据「最高分 meta 必须在前 2 位」会**假红**：它红是因为正文分数
#     确实更高，meta 排在后面是合理的，不是缺陷。
#
#   真库里才重叠（实测正文低至 0.013、摘要高至 0.0167）⇒ 只有真库量得到。


# ═════════════ 筛选力判定：摘要腿不得缺席 ═════════════


def test_abstract_hit_carries_diffuse_flag(mixed_lib):
    """⚠⚠⚚ 切全局重排**之后**，结果里必然混进摘要命中，于是暴露出一个
    既有缺陷：摘要腿从不做「有没有筛选力」的判定。

    实测（真库，查 "the"）：精确命中 40539 块（≈全库）
        正文腿 → `match="diffuse"`
        摘要腿 → `match="abstract_only"`，**从不提筛选力**
    而 `chat.py` 的 diffuse 条件是 `n_diffuse == len(out)`
    ⇒ 混进一条摘要命中就**永远不成立**
    ⇒ 「搜 the 时提示『结果没筛选力』」静默失效。

    `match` 那个字段被「只到摘要」占着、放不下筛选力
    ⇒ 检索器另给一个布尔字段 `diffuse`，本条钉它**存在**。
    """
    hits = PaperRetriever(db_path=mixed_lib).retrieve(
        SHARED, top_k=30, use_vector=False)
    meta = [h for h in hits if h.get("match") == "abstract_only"]
    assert meta, "夹具没召回摘要腿：%r" % [h.get("title") for h in hits]
    for h in meta:
        assert "diffuse" in h, (
            "摘要命中没带 `diffuse` 字段（拿不到就是缺席，不是 False）："
            "%r" % {k: h.get(k) for k in ("match", "diffuse", "exact_hits")}
        )
        assert isinstance(h["diffuse"], bool), \
            "diffuse 必须是布尔，不能是 None/0：%r" % (h["diffuse"],)


def test_abstract_and_body_agree_on_diffuseness(mixed_lib):
    """⚠ 筛选力是**查询级**的，不是逐条的 ⇒ 同一次检索里必须**一致**。

    判据在正文 `diffuse=False` 时只能验「一致」；
    「正文 diffuse=True 时摘要也必须 True」那一半合成库造不出来
    （只有 7 篇，精确命中数远低于 `_exact_match_facts` 的阈值），
    由真库判据 `tests/e1/test_chat_citation_loop_e2e.py::
    test_检索过泛时_local_search_status_带_diffuse` 守 ——
    那条会在真库上把摘要与 diffuse 正文混在同一个结果里。
    """
    hits = PaperRetriever(db_path=mixed_lib).retrieve(
        SHARED, top_k=30, use_vector=False)
    flags = set()
    for h in hits:
        if h.get("match") == "abstract_only":
            assert "diffuse" in h, "摘要命中缺席，集合本身就不可比"
            flags.add(("abstract_only", h["diffuse"]))
        elif h.get("match") in ("exact", "relaxed", "diffuse"):
            flags.add(("body", h["match"] == "diffuse"))
    vals = {v for _, v in flags}
    assert len(vals) == 1, \
        "同一次检索里两条腿对「有没有筛选力」给出了不同答案：%s" % sorted(flags)


# ═════════════ ④ top_k 是真上限 ═════════════


@pytest.mark.parametrize("top_k", [1, 2, 3, 5, 8])
def test_top_k_is_an_upper_bound(mixed_lib, top_k):
    """⚠ 实测真库（50 条真实问句）：`top_k=10` 实返中位 **20** 条，
    50/50 条查询全部超预算 ⇒ 调用方按 top_k 渲染会拿到比预期多一倍的东西。

    这条在 `top_k=1` 时尤其重要：调用方明确只要 1 条。
    """
    hits = PaperRetriever(db_path=mixed_lib).retrieve(
        SHARED, top_k=top_k, use_vector=False)
    assert len(hits) <= top_k, (
        "top_k=%d 却交回 %d 条（%r）"
        % (top_k, len(hits), [h.get("match") for h in hits])
    )


def test_no_meta_hit_leaks_past_top_k(mixed_lib):
    """追加不能把 top_k 撑破 —— 换个说法：条数不是「正文腿的 top_k + 摘要腿的全部」。"""
    hits = PaperRetriever(db_path=mixed_lib).retrieve(
        SHARED, top_k=2, use_vector=False)
    assert len(hits) == 2, f"top_k=2 交回 {len(hits)} 条：{hits}"


# ═════════════ ⑤ 回归保护：meta_rank 散落后语义不变 ═════════════


def test_meta_rank_is_positive_and_increasing(mixed_lib):
    """⚠ `meta_rank` 记的是「这条腿**内**的名次」，**不是**结果里的位置。

    第一版这里断言「`meta_rank == [1,2,3,…]` 连续」，全局重排 + 按 top_k
    截断之后**必然红** —— 截掉前几条，剩下的 3,4,5 就是腿内名次，
    而它们在结果里确实排第 1,2,3 位。

    ⇒ 那条判据把「腿内名次」写成了「结果内名次」，是我的解释错了，不是代码错。
    ⇒ 改成钉真正的不变量：**正整数、且随结果顺序严格递增** ——
      这一条在「名次被搞反」「从 0 起」「散落后乱序」时都会红。

    回归保护：这条在政策 A 下也绿，是用来钉「改排序没顺手把它改坏」。

    ⚠ `top_k` 必须给**够**（这里 30 ≫ 15 条命中），否则这条判据量的
      不是它声称的东西：合成库里摘要腿分数天花板 0.0167 低于正文腿地板
      0.0294，**全局重排后摘要命中会整条被挤出 top_k** ⇒ `ranks` 为空
      ⇒ 判据变成「没有摘要命中」的空跑（第一版写 `top_k=6` 就是这样红的）。
      真库里两腿重叠（正文低至 0.013），摘要腿才进得了 top_k。
    """
    hits = PaperRetriever(db_path=mixed_lib).retrieve(
        SHARED, top_k=30, use_vector=False)
    ranks = [h.get("meta_rank") for h in hits
             if h.get("match") == "abstract_only"]
    assert ranks, "没有摘要命中：%r" % [h.get("title") for h in hits]
    assert all(isinstance(r, int) and r >= 1 for r in ranks), \
        "meta_rank 必须是正整数（名次从 0 起是编出来的）：%s" % ranks
    assert ranks == sorted(set(ranks)) and \
        ranks == sorted(ranks) and len(ranks) == len(set(ranks)), \
        "meta_rank 必须随结果顺序严格递增且不重复：%s" % ranks


# ═════════════ ⑥ 负控：正文腿内部顺序不被全局排序打乱 ═════════════


def test_body_leg_relative_order_is_preserved(mixed_lib):
    """⚠ 负控：**改排序不能把同一腿内部的关系搞乱**。

    全局排序是按分数，同分的相对次序必须保持稳定 ——
    否则同一份输入两次检索会给出不同顺序，那不可复现。

    这条在政策 A 下也绿（政策 A 本来就没重排），所以它**不是**用来
    区分两个政策的，它是用来钉「重排必须是稳定排序」的。
    """
    r = PaperRetriever(db_path=mixed_lib)
    a = r.retrieve("Sparse Routing Under Perturbed Budgets", top_k=6,
                   use_vector=False)
    b = r.retrieve("Sparse Routing Under Perturbed Budgets", top_k=6,
                   use_vector=False)
    ka = [(h.get("paper_id"), h.get("chunk_id")) for h in a]
    kb = [(h.get("paper_id"), h.get("chunk_id")) for h in b]
    assert ka == kb, "同一份输入两次检索顺序不同 ⇒ 排序不稳定：\n%r\n%r" % (ka, kb)