#!/usr/bin/env python3
"""判据：venue 档位**必须听权威的**，不许从 `evidence` 残片重新推断。

## 守的是什么

`db/venue_status.py::classify` 是**生产方**：它把 arXiv comment 判成
L1/L2/L3，并把结论落在 `venue_status.level` / `venue_status.pending`。
`scripts/papers/score_papers.py::venue_evidence_level` 是**消费方**。

⚠⚠ 2026-10-19 真库实测：消费方**根本不读** `level`，
而是从 `evidence` 字符串里找官方标记来**重新推断**档位。
⇒ 于是生产方明说「这是 pending，不算 venue 信号」，
消费方看到一句残片就说「有弱信号」⇒ **25 篇「还在审稿中」的论文
拿到了 venue 分**（占有 `venue_status` 的 0.14%）。

⚠⚠ **为什么这不只是「一个小 bug」**：那 25 篇在界面上会显示
一个具体数字（0.12 / 0.32 / 0.52）**加一句假的理由**
（「venue 依据是作者自述，已降权」），
而诚实的答案是「**没有分数**」——
`score_papers.py:230-239` 本来就故意不给。

⚗ **判别式**：**凡有权威判定的字段，消费方就不该重推** ——
重推不是「兜底」，是**开一条不受测的旁路**。

## ⛔ 两条不能碰的既有契约（实测踩到的，不是设想的）

`tests/scripts/test_score_papers_ranking.py:84` 与
`tests/scripts/test_score_papers_vector_tiebreak.py:63` 的夹具写的是
`{"evidence": evidence}` —— **完全没有 `level` 字段**。

⇒ **`level` 缺席时必须回退到按 `evidence` 推断的现状**，
⛔ 不能一律当 unknown（否则把这两条既有判据打红）。

## 变异台（每条判据都要有一条对应的变异，见文件末尾）
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from scripts.papers.score_papers import (  # noqa: E402
    VENUE_WEIGHT, score_paper, venue_evidence_level,
)


# ── 真库里那 25 篇的**原样** venue_status 形态 ─────────────────────
# ⚠ 逐字取自真库（`SELECT meta_json FROM papers WHERE id=…`），
#   ⛔ 不做「简化」—— 简化掉的正是判据要量的那部分。
_PENDING = {
    "level": "unknown",
    "venue": None,
    "evidence": "comment=9 pages, 8 figures. Under review at ACM RecSys 2026",
    "pending": True,
}

# ⚠ `level` 缺席的**真库形态**（`db/arxiv_pull.py` 早期写入的）
_NO_LEVEL = {"evidence": "acl_anthology_official"}


def _paper(venue_status):
    return json.dumps({
        "categories": {"task": ["llm_evaluation", "rl_agents"],
                       "method": [], "type": ["benchmark_eval"]},
        "venue_status": venue_status,
    }, ensure_ascii=False)


# ── 1. 权威说「不是信号」⇒ 消费方不许说有 ────────────────────────

def test_pending论文不是venue信号():
    """🔴 本条是本文件的主判据：修之前它返回 `self_reported`（权重 0.30）。

    ⚠ 判别力放在**纯函数层**，不放「真库现在长什么样」——
    后者是会变的状态（库一变就判红，判据就变成测状态而不是测语义）。
    """
    assert venue_evidence_level(_PENDING) == "unknown", (
        "权威判它是 pending（level=unknown + pending=True），"
        "消费方却判成了 %r ⇒ 在给「还在审稿中」的论文发 venue 分"
        % venue_evidence_level(_PENDING))


def test_pending论文的venue权重是0():
    assert VENUE_WEIGHT[venue_evidence_level(_PENDING)] == 0.0


def test_level_unknown即使evidence非空也不是信号():
    """⚠ 这一条与上一条**不是同一支**：`pending` 缺席、只有 `level=unknown`，
    而 `evidence` 里明明有会议名（生产方把 pending 文案保留在 evidence 里）。

    ⛔ 变异台要能分开这两支 —— 否则「只判 pending」也能骗过上一条。
    """
    vs = {"level": "unknown", "evidence": "Under review at ACM RecSys 2026",
          "pending": False}
    assert venue_evidence_level(vs) == "unknown", (
        "level=unknown 就该是 unknown，拿到 %r" % venue_evidence_level(vs))


# ── 2. 权威说有 ⇒ 消费方不许一律 unknown ──────────────────────────

def test_accepted加官方标记仍是official():
    """⛔ **别把修法写成「一律当 unknown」** —— 那会把真证据也废掉。"""
    vs = {"level": "accepted",
          "evidence": "官方 proceedings 收录（pmlr_official）"}
    assert venue_evidence_level(vs) == "official"


def test_accepted加非官方证据仍是self_reported():
    """⚠ `level=accepted` + 无官方标记 ⇒ 维持现状（自述档 0.30）。"""
    vs = {"level": "accepted", "evidence": "Accepted by CVPR2026"}
    assert venue_evidence_level(vs) == "self_reported"


def test_mentioned维持自述档():
    """⚠ `level=mentioned`（真库 6 篇）⇒ 维持现状 0.30，⛔ 不改成 0。"""
    vs = {"level": "mentioned", "evidence": "presented at RecSys 2026",
          "pending": False}
    assert venue_evidence_level(vs) == "self_reported"


# ── 3. 权威缺席 ⇒ 回退现状（既有判据的兼容约束） ─────────────────

def test_level缺席时回退到按evidence推断():
    """⛔ **这条是变异台的目标**：焊死「回退」那一支必须变红。

    ⚠ 兼容约束不是设想的：`tests/scripts/test_score_papers_ranking.py:84`
    与 `tests/scripts/test_score_papers_vector_tiebreak.py:63`
    的夹具**只有 `evidence`，没有 `level`**。
    """
    assert venue_evidence_level(_NO_LEVEL) == "official", (
        "level 缺席时必须回退到现状（官方标记 ⇒ official），"
        "拿到 %r" % venue_evidence_level(_NO_LEVEL))


def test_level缺席且evidence非空非官方时回退到self_reported():
    vs = {"evidence": "Accepted by CVPR2026"}
    assert venue_evidence_level(vs) == "self_reported"


# ── 4. 端到端：分数与理由都必须诚实 ──────────────────────────────

def test_pending论文不给venue权重且理由不是自述():
    """🔴 本条守的是**界面上真正看到的东西**。

    ⚠⚠ 2026-10-19 **改了这条的后半句**（原来断言 `total is None`），
    证据留在这里：

    - **原来**（venue 档位修好那天）：`total` 只在「标签有分 **且**
      venue 权重 > 0」时才有 ⇒ pending 论文（venue 权重 0）**拿不到名次**。
    - **后来**（同日晚，用户拍板「A 相关优先」）：
      `total = 0.6×标签 + 0.25×venue + 0.15×证据档`，
      **venue 不再是门槛** ⇒ pending 论文**照常有名次**
      （相关性说了算），只是 venue 那一项权重为 0。
    - ⚖ **本条要守的性质没变**：它**不得**拿到 venue 分、
      ⛔ 理由里**不许**出现「自述」（它不是自述，是**还没中**）、
      ⚖ 且理由必须说得出「pending」。
    """
    r = score_paper(_paper(_PENDING), has_fulltext=False,
                    wanted_tags=["llm_evaluation"], paper_id="2606.28925v1")
    assert r.venue_weight == 0.0, "pending 论文不该有 venue 权重"
    assert not any("自述" in x for x in r.reasons), (
        "理由里不能出现「自述」——它不是自述，是**还没中**，拿到 %r"
        % r.reasons)
    assert any("审稿" in x for x in r.reasons), r.reasons


def test_accepted论文仍然给total():
    """⚠ 负控：修法不能把**真信号**也打死。"""
    r = score_paper(
        _paper({"level": "accepted",
                "evidence": "官方 proceedings 收录（pmlr_official）"}),
        has_fulltext=False, wanted_tags=["llm_evaluation"], paper_id="p1")
    assert r.total is not None, "真 venue 证据不该被打成无分"
    assert r.venue_weight == 1.0


def test_none仍然是none():
    """⛔ 没有 venue_status 本身 ≠ unknown —— 两者在 reasons 里措辞不同。"""
    assert venue_evidence_level(None) == "none"


def test_pending与level自相矛盾时按无信号处理():
    """⚠ 这条是**防御性**判据，但它让「pending 那一支」有牙齿。

    ⚖ 真库里 `level=unknown ⟺ pending=True`（`classify` 就是这么产的），
    ⇒ 两条判据在真库上**永远同进同出** ⇒ 少写一条也测不出来。
    ⚗⇒ 必须造一条**真库造不出来**的记录（level=accepted + pending=True），
    才能证明「pending 那一支真的被读了」。

    ⚖ 语义选择：数据自相矛盾时，**保守**（不给 venue 分）——
    宁可少给一个信号，也不要在一个自相矛盾的记录上发分。
    """
    vs = {"level": "accepted", "pending": True,
          "evidence": "官方 proceedings 收录（pmlr_official）"}
    assert venue_evidence_level(vs) == "unknown", (
        "pending 与 level 矛盾时应当按无信号处理，拿到 %r"
        % venue_evidence_level(vs))


def test_pending论文的理由要说清是审稿中():
    """⚠ 理由文案也要有判据 —— 否则「venue 未知」与「还在审稿中」会混成一句。

    ⚖ 混成一句的后果：用户以为这 25 篇是「**没查过**」，
    而真相是「**查过了**，作者自己说还没中」⇒ 处方完全不同。
    """
    r = score_paper(_paper(_PENDING), has_fulltext=False,
                    wanted_tags=["llm_evaluation"], paper_id="p1")
    assert any("审稿" in x for x in r.reasons), (
        "理由里必须说得出「还在审稿中」，拿到 %r" % r.reasons)


# ── 5. 反假绿灯：判据必须能看见「production 与消费方不一致」 ──────

def test_权威与消费方在pending上必须一致():
    """⚠ 这一条是**双路径互证**：拿生产方自己的 `classify` 重算一遍。

    ⚗ 为什么要双路径：只测消费方，只能证明「消费方改成了听 level」，
    ⛔ 证不了「level 本身就是对的」。生产方与消费方必须给出同一结论，
    才说明**洞在消费方**（而不是数据脏）。
    """
    from db.venue_status import classify

    # 生产方：从 comment 重新判定
    comment = "9 pages, 8 figures. Under review at ACM RecSys 2026"
    auth = classify(comment)
    assert auth["level"] == "unknown", auth
    assert auth["pending"] is True, auth

    # 消费方：拿生产方给的 level/pending 去问
    consumer = venue_evidence_level({
        "level": auth["level"], "pending": auth["pending"],
        "evidence": auth["evidence"],
    })
    assert consumer == "unknown", (
        "生产方判 unknown，消费方判 %r ⇒ 两边不一致" % consumer)
