#!/usr/bin/env python3
"""判据：「研究相关名次」的口径 —— **A 相关优先**（2026-10-19 用户拍板）。

## 拍板的口径

    total = 0.6 × 标签匹配度 + 0.25 × venue 证据强度 + 0.15 × 证据档

⚖ **venue 不再是「有没有名次」的门槛** —— 这是与现状最大的差别：
⚖ 现状要求「标签有分 **且** venue 权重 > 0」才给 `total`
⇒ 标签命中了却因为 venue 未知而**拿不到名次**的论文，实测 **660 篇**。

⚖ **相关性仍是门槛**：没有标签的论文（`tag_score is None`）**不给名次** ——
⚖ 「缺信号 ≠ 0 分」这条老规矩不许破。

## 三条不许省的语义

1. **缺信号 ≠ 0 分**：无标签 ⇒ `total=None`（不是 0）。
2. **每个分量都要能说清**：界面要「逐项显示名次来源」⇒ `reasons` 必须说得出
   标签命中了几个、venue 依据是什么、证据档是哪一档。
3. **venue 缺信号要说清是「缺」而不是「差」**：它现在不参与门槛，
   但 0 权重这件事必须写出来，否则用户会以为 venue 强才排前面。

## 兼容约束（实测踩到的）

⚠ `tests/scripts/test_score_papers.py` 与
`tests/scripts/test_score_papers_ranking.py` 的既有判据钉着**旧口径**
（venue 缺 ⇒ 不给 total）⇒ 那几条**必须改**，且要在文件里留证据。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from scripts.papers.score_papers import (  # noqa: E402
    BASIS_WEIGHT, score_paper,
)

TAGS = ["rl_agents", "llm_reasoning"]


def _m(venue="official", evidence="官方 proceedings 收录（pmlr_official）",
       task=None, method=None):
    # ⚠ 默认**全部命中**（tag_score = 1.0）⇒ 算式最干净；
    # ⚠ 「只命中一半」那条单独用 task=["rl_agents"] 造。
    cats = {"task": task if task is not None else list(TAGS),
            "method": method if method is not None else []}
    vs = None if venue is None else {"level": "accepted", "evidence": evidence}
    return json.dumps({"categories": cats, "venue_status": vs}, ensure_ascii=False)


# ─────────────────── ① 公式本身 ───────────────────

def test_三个分量的权重口径():
    """🔴 主判据：0.6 / 0.25 / 0.15 三档。

    ⚠ 选这组数值的理由（写在这里，免得下一个人以为是随手填的）：
    · 0.6 标签 —— 相关性是主轴；
    · 0.25 venue —— 证据强度是**辅**轴（现状是 0.4，但它曾当过门槛，
      当门槛的代价实测是 660 篇相关论文排不进去）；
    · 0.15 证据档 —— 「能不能直接读」是**产品承诺**（正文优先），
      但它不该压过相关性。
    """
    r = score_paper(_m(), has_fulltext=True, wanted_tags=TAGS,
                    paper_id="p1", chunk_basis="fulltext")
    # 0.6×1.0 + 0.25×1.0 + 0.15×1.0
    assert abs(r.total - 1.0) < 1e-6, r.total


def test_venue缺信号时仍然给名次():
    """🔴 本轮口径变化的**核心**：venue 不再是门槛。

    ⚖ 实测代价：现状下 660 篇「标签命中了却因 venue 未知而拿不到名次」。
    """
    r = score_paper(_m(venue="", evidence=""), has_fulltext=True,
                    wanted_tags=TAGS, paper_id="p1", chunk_basis="fulltext")
    assert r.total is not None, "venue 缺信号不该再让名次消失"
    # 0.6×1.0 + 0.25×0 + 0.15×1.0
    assert abs(r.total - 0.75) < 1e-6, r.total
    assert r.venue_weight == 0.0


def test_没有标签时不给名次():
    """⚠ 负控：「缺信号 ≠ 0 分」这条老规矩**不许破** ——
    标签是相关性主轴，它缺 ⇒ 整条名次就没有依据。"""
    r = score_paper(_m(task=[], method=[]), has_fulltext=True,
                    wanted_tags=TAGS, paper_id="p1", chunk_basis="fulltext")
    assert r.total is None, "无标签必须给 None（不是 0 分），拿到 %r" % r.total
    assert any("不给 total" in x for x in r.reasons), r.reasons


def test_标签命中一半时按比例算():
    r = score_paper(_m(task=["rl_agents"], method=[]), has_fulltext=True,
                    wanted_tags=TAGS, paper_id="p1", chunk_basis="fulltext")
    # tag_score = 1/2 ⇒ 0.6×0.5 + 0.25×1.0 + 0.15×1.0
    assert abs(r.total - 0.70) < 1e-6, r.total


# ─────────────────── ② 证据档这一轴 ───────────────────

def test_证据档三档的权重():
    """⚖ 证据档是第三轴：读过正文 > 只有摘要 > 连摘要块都没有。"""
    assert BASIS_WEIGHT["fulltext"] > BASIS_WEIGHT["abstract"] > BASIS_WEIGHT["metadata"]
    assert BASIS_WEIGHT["fulltext"] == 1.0


def test_摘要档比正文档低但不是零():
    """⚠ 「只有摘要」不是「没读过」⇒ 权重不为 0，
    但必须明显低于正文（产品承诺是「能直接读正文」）。"""
    r = score_paper(_m(), has_fulltext=False, wanted_tags=TAGS,
                    paper_id="p1", chunk_basis="abstract")
    assert abs(r.total - (0.6 + 0.25 + 0.15 * BASIS_WEIGHT["abstract"])) < 1e-6, r.total
    assert 0 < BASIS_WEIGHT["abstract"] < 1


def test_未知证据档按零算但要说清():
    """⚠ `unknown` = **抓取路径没记块来源** ⇒ 不知道能不能读
    ⇒ 权重 0（不能承诺），⛔ 但**不许**当成「读过正文」。"""
    r = score_paper(_m(), has_fulltext=False, wanted_tags=TAGS,
                    paper_id="p1", chunk_basis="unknown")
    assert abs(r.total - (0.6 + 0.25)) < 1e-6, r.total
    assert any("无法判断" in x for x in r.reasons), r.reasons


# ─────────────────── ③ 理由必须逐项说清（界面要靠它） ───────────────────

def test_理由里必须说得出三个分量():
    """🔴 界面要「逐项显示名次来源」⇒ `reasons` 必须带齐三样。"""
    r = score_paper(_m(), has_fulltext=True, wanted_tags=TAGS,
                    paper_id="p1", chunk_basis="fulltext")
    joined = " | ".join(r.reasons)
    assert "标签" in joined or "命中" in joined, joined
    assert "venue" in joined.lower(), joined
    assert "正文" in joined, joined


def test_venue缺信号时理由要说是缺不是差():
    r = score_paper(_m(venue="", evidence=""), has_fulltext=True,
                    wanted_tags=TAGS, paper_id="p1", chunk_basis="fulltext")
    joined = " | ".join(r.reasons)
    assert "venue" in joined.lower(), joined
    assert "未知" in joined or "没有 venue 信号" in joined, joined
    assert "降权" not in joined, "缺信号不是「降权」：%r" % r.reasons


# ─────────────────── ④ 负控：DPR 仍不进 total ───────────────────

def test_dpr_score仍然只做标记():
    """⚠ 负控：上一轮判据钉着的语义不许被这一轮改掉。"""
    meta = json.loads(_m())
    meta["score"] = 0.95
    r = score_paper(json.dumps(meta, ensure_ascii=False), has_fulltext=True,
                    wanted_tags=TAGS, paper_id="p1", chunk_basis="fulltext")
    assert r.dpr_backed is True
    assert abs(r.total - 1.0) < 1e-6, r.total
    assert any("DPR" in x for x in r.reasons), r.reasons
