"""tests/e1/test_meta_rank_order_real_db.py

守卫：**摘要腿与正文腿按同一把尺子排序，且 `top_k` 是个真上限**（真库）。

## 为什么这三条只能在真库上量

`tests/indexer/test_meta_rank_policy.py` 用的是合成库，那里
**摘要腿的分数天花板（1/60 = 0.016667）低于正文腿的分数地板（0.025）**
⇒ 两腿永不重叠 ⇒ 「按分数非增序」恒绿、「最高分那条在首位」恒绿。
**恒绿不是绿，是量不到东西。**

真库里才重叠（实测正文低至 0.013、摘要高至 0.0167），所以这三条落在这里。

## 三个缺陷（2026-10-07 实测）

`_fts_meta()` 的摘要腿是 `top = top + extra` **追加**（`indexer/search.py:2968`），
且 `:2970` 直接 `return top` —— 追加之后**没有再按 top_k 截**。

真库 18142 篇实测：

    仅摘要 17335 篇 (95.55%) · 有正文块 799 篇 (4.40%)
    └─ 有正文的 799 篇里 787 篇 source=arxiv；
       official_proceedings 15207 篇里**只有 6 篇**有正文块

⇒ 「有正文支撑的排在前面」在这份语料上实际执行的是
  「**arXiv 那个子集排在前面**」—— 采集偏斜伪装成排序政策。

    top_k=10 → 实返 中位 20 · 超预算 50/50
    top_k=20 → 实返 中位 30 · 超预算 50/50
    top_k=40 → 实返 中位 45 · 超预算 45/50

## ⚠ 别拿「按分数排会伤到正文命中」否决它

那是个**装置缺陷**：`probe_meta_rank_policy.py` 曾报
「top10 正文命中 A=10.0 / B=7.0」，看着像政策 B 有代价。
**10.0 是平凡值** —— 政策 A 的构造就是「meta 追加末尾」，
`hits[:10]` 定义上必然全是正文命中（实测 `n≥10` 的查询占 50/50、
`n_meta` 中位 10~12 全堆末尾）。那一端是构造出来的，不是量出来的。

逐条差异对照露出的真相是「重复块 vs 新论文」：
问 BatchNorm 时政策 A 的 top10 里同一篇占 **11 格**，问 MoE 占 **6 格**。
实测量：

                              政策 A     政策 B
    top10 不同论文数 中位        7.0  →    9.0
    「查那篇论文」目标在 top10   0/50 →   50/50

⇒ 政策 B 挤掉的不是相关正文，是同一篇文章的不同段落。

## 本文件只钉**性质**，不锁具体数值

所以语料再变（补摘要 / 导入新源）这些判据仍应成立。
若某条红了，先分清是**代码回退了**还是**真库换了一批**。
"""
from __future__ import annotations

import json
import random
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

import pytest

pytestmark = pytest.mark.real_library

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# 真实科研问句：取仓库自带评测集的前 8 条。
# ⚠ 用**真实问句**而不是合成高频词（`controlled` / `denotes` 那种）——
#   那些既不是主题，也代表不了用户会怎么搜，量的是不存在的问题。
_QPATH = ROOT / "benchmarks" / "harness" / "questions.jsonl"


def _questions(k: int = 8):
    if not _QPATH.exists():
        return []
    out = []
    for line in _QPATH.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            d = json.loads(line)
        except ValueError:
            continue
        q = (d.get("question") or "").strip()
        if q:
            out.append(q)
    return out[:k]


QUESTIONS = _questions()
IDS = ["q%02d" % (i + 1) for i in range(len(QUESTIONS))]


def _abstract_only_titles(snapshot: Path, k: int = 8, seed: int = 20261007):
    """从真库里抽「只有摘要、没有正文块」的论文标题当查询。

    标准答案 = 那一篇自己 ⇒ 这正是「用户查某篇论文」那个动作。
    """
    with closing(sqlite3.connect(snapshot.as_uri() + "?mode=ro", uri=True, timeout=5)) as conn:
        rows = conn.execute(
            "SELECT id, title FROM papers p "
            "WHERE length(coalesce(trim(p.abstract),''))>0 "
            "  AND NOT EXISTS (SELECT 1 FROM chunks ch WHERE ch.paper_id=p.id) "
            "  AND length(trim(coalesce(p.title,''))) BETWEEN 20 AND 120"
        ).fetchall()
    rnd = random.Random(seed)
    rnd.shuffle(rows)
    return [{"pid": r[0], "title": (r[1] or "").strip()} for r in rows[:k]]


def _retr(snapshot: Path):
    from indexer.search import PaperRetriever
    return PaperRetriever(db_path=str(snapshot))


def _score(h):
    return float(h.get("score") or 0.0)


def _hit(retriever, pid):
    """命中判定用的 paper 键 —— 必须**用检索器自己的口径**。

    ⚠ 第一版写成 `SELECT base_id FROM papers WHERE id=?`，而 `papers` 表
      **根本没有 base_id 列**（实测列：id/title/abstract/year/venue/url/
      pdf_path/citation_count/source/added_at/meta_json）⇒ 那条判据是
      在查一个不存在的列，红得毫无道理。
    ⇒ 改成调用检索器自己的 `_base_paper_id`，口径与 `retrieve` 返回的一致。
    """
    try:
        return str(retriever._base_paper_id(str(pid)))
    except AttributeError:                      # 口径改名时的兜底
        return str(pid)


# ═════════════ R1 所有命中按同一把尺子排 ═════════════


@pytest.mark.parametrize("q", QUESTIONS, ids=IDS)
def test_真库_所有命中按分数非增序(q, real_library_snapshot):
    """⚠ 政策 A 的症状：正文腿 0.0130 后面紧跟摘要腿的 0.0167 ——
    而 0.0167 是**全场最高分**。排序与分数自相矛盾。
    """
    hits = _retr(real_library_snapshot).retrieve(q, top_k=10, use_vector=False)
    assert len(hits) >= 2, f"这条查询只召回 {len(hits)} 条，判据成了空跑：{q[:40]}"
    scores = [_score(h) for h in hits]
    bad = [(i, "%.6f" % scores[i], "%.6f" % scores[i + 1])
           for i in range(len(scores) - 1) if scores[i] < scores[i + 1]]
    assert not bad, (
        "命中没有按 score 非增序 —— 存在「低分在前、高分在后」：%s\n"
        "  问句：%s\n"
        "  全部分数：%s\n"
        "  腿序列：%s"
        % (bad, q[:60], ["%.6f" % s for s in scores],
           [h.get("match") for h in hits])
    )


@pytest.mark.parametrize("q", QUESTIONS, ids=IDS)
def test_真库_第一条就是分数最高的那条(q, real_library_snapshot):
    """R1 的可观测形式，比它更直白：**排第一的不是分数最高的那条**。"""
    hits = _retr(real_library_snapshot).retrieve(q, top_k=10, use_vector=False)
    assert len(hits) >= 2, f"只召回 {len(hits)} 条：{q[:40]}"
    best = max(_score(h) for h in hits)
    assert _score(hits[0]) == pytest.approx(best), (
        "第一条 %.6f 不是全场最高分 %.6f —— 第一位的资格不靠分数\n"
        "  问句：%s\n  第一条：match=%s score_basis=%s meta_rank=%s"
        % (_score(hits[0]), best, q[:60], hits[0].get("match"),
           hits[0].get("score_basis"), hits[0].get("meta_rank"))
    )


# ═════════════ R2 top_k 是真上限 ═════════════


@pytest.mark.parametrize("top_k", [4, 8, 10])
def test_真库_top_k是上限(top_k, real_library_snapshot):
    """⚠ 实测真库 50 条真实问句：`top_k=10` 实返中位 **20** 条、
    50/50 全部超预算。调用方通常按 top_k 渲染 ⇒ 拿到的比预期多一倍。

    截断在 `search.py:2268` 的 `ranked` 里，**早于**追加；
    `:2970` 直接 `return top`，追加之后没有再截。
    """
    hits = _retr(real_library_snapshot).retrieve(QUESTIONS[0], top_k=top_k, use_vector=False)
    assert len(hits) <= top_k, (
        "top_k=%d 却交回 %d 条：%r"
        % (top_k, len(hits),
           [(h.get("match"), "%.6f" % _score(h)) for h in hits])
    )


# ═════════════ R3 「查那篇论文」时目标得进 top10 ═════════════


def test_真库_只摘要的论文要能被标题查到(real_library_snapshot):
    """⚠ 这是整件事的落点，也是用户最直接的那个动作：「我要找这篇」。

    实测（50 条真库标题）：政策 A 下目标在 top10 里 **0/50**。
    它明明命中了、分数还是全场最高，却排在第 31~41 位。
    """
    retriever = _retr(real_library_snapshot)
    cases = _abstract_only_titles(real_library_snapshot)
    assert cases, "真实快照没有可供标题检索验证的仅摘要论文"
    for case in cases:
        hits = retriever.retrieve(case["title"], top_k=10, use_vector=False)
        target = _hit(retriever, case["pid"])
        got = [str(h.get("paper_id")) for h in hits]
        assert target in got, (
            "查这篇的**完整标题**，它不在 top10 里：%s\n"
            "  库里有 %d 条命中，第一条是 %s"
            % (case["title"][:60], len(hits),
               (hits[0].get("title") or "")[:50] if hits else "（空）")
        )
