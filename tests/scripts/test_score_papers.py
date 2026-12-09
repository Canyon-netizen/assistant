#!/usr/bin/env python3
"""判据：打分器的三条语义 —— 缺信号不给分、依据必须可见、正文/摘要必须分开。

## 守的是什么

`scripts/papers/score_papers.py` 一旦上线，它产出的就是一个**会被当真的数字**。
所以要钉住三条，否则会出现本项目反复治的那族：
**界面完全正常、排序其实错位**。

1. **缺信号 ≠ 0 分**：`None`（没测过）与 `0.0`（测过、不匹配）
   在界面上可能长得一样，但处方完全相反。
2. **依据必须可见**：`total` 旁边必须带 `venue_level` / `basis` / `reasons`。
3. **正文级与摘要级必须分开**：全库只有 4.4% 有正文块。

⚠ 判别力放在**纯函数层**（`tag_match` / `venue_evidence_level`），
不放在「真库现在长什么样」——后者是会变的状态。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from scripts.papers.score_papers import (  # noqa: E402
    VENUE_WEIGHT, venue_evidence_level, score_paper, tag_match,
)


def _m(**kw):
    base = {"categories": {"task": ["activation_steering"],
                           "method": ["reinforcement_learning"]},
            "venue_status": {"level": "accepted",
                             "evidence": "官方 proceedings 收录（pmlr_official）"}}
    base.update(kw)
    return json.dumps(base, ensure_ascii=False)


# ── 1. 缺信号不给 0 分 ───────────────────────────────────────────

def test_无标签时是None而不是0():
    """⚠ 本条是整个打分器最重要的一条。

    0 分意味着「测过了，不匹配」；None 意味着「没测过」。
    若把缺失渲染成 0，界面上「这论文不相关」与「我们不知道它相不相关」
    完全一样 —— 而这两个结论该做的事完全不同。
    """
    s, matched, note = tag_match([], ["activation_steering"])
    assert s is None, "无标签必须返回 None，拿到 %r" % (s,)
    assert not matched
    assert "未测" in note, "必须说清是「未测」不是「不匹配」"


def test_没指定关注方向也不给0分():
    s, _, note = tag_match(["activation_steering"], [])
    assert s is None
    assert "未评分" in note


def test_有标签且不匹配才给0分():
    """⚠ 这是 0 分**唯一**合法的场景：测过了，确实没有。"""
    s, matched, _ = tag_match(["diffusion_models"], ["activation_steering"])
    assert s == 0.0, "测过且不匹配 ⇒ 0 分，拿到 %r" % (s,)
    assert matched == []


def test_缺标签信号时total为None():
    """⚠ 不给一个「看起来能排序」的数字。

    ⚠⚠ 2026-10-19 **改了这条的判据内容**（原来叫「缺任一档信号」），
    证据留在这里：

    - **原来**：任何一档缺信号 ⇒ 不给 `total`。
      代价实测是 **660 篇「标签命中了却因 venue 未知而拿不到名次」** ——
      ⛔ 而那些论文恰恰是**最相关的**。
    - **后来**（2026-10-19，用户拍板「A 相关优先」）：
      `total = 0.6×标签 + 0.25×venue + 0.15×证据档`，
      **venue 不再是门槛**，只是辅轴（缺 ⇒ 权重 0，且理由要说清是「缺」）。
    - ⚖ **相关性仍是门槛**：没有标签 ⇒ `total=None`
      （「缺信号 ≠ 0 分」这条老规矩不许破）✅
    """
    # 无标签 ⇒ 整条名次没有相关性依据 ⇒ 不给数字
    r = score_paper(_m(categories={"task": [], "method": []}),
                    has_fulltext=True, wanted_tags=["activation_steering"],
                    paper_id="p1")
    assert r.total is None, "缺标签信号却给了 total=%r" % r.total
    assert any("不给 total" in x for x in r.reasons)


def test_缺venue信号仍然给名次但权重为零():
    """⚠⚠ 2026-10-19 新增：venue 缺信号**不再**让名次消失。

    ⚖ 判别力放在**行为**上：名次在（相关性说了算），
    ⚖ 但 venue 那一项的权重必须是 0，且理由要说清是「缺」不是「差」。
    """
    r = score_paper(_m(venue_status={"level": "unknown", "evidence": ""}),
                    has_fulltext=True, wanted_tags=["activation_steering"],
                    paper_id="p1")
    assert r.total is not None, "缺 venue 信号不该再让名次消失"
    assert r.venue_weight == 0.0
    assert abs(r.total - (0.6 * 1.0 + 0.25 * 0.0 + 0.15 * 1.0)) < 1e-6, r.total


def test_两档都有信号才给total():
    r = score_paper(_m(), has_fulltext=True,
                    wanted_tags=["activation_steering"], paper_id="p1")
    assert r.total is not None
    assert 0.0 < r.total <= 1.0
    # 0.6*1.0 + 0.25*1.0 + 0.15*1.0 = 1.0（2026-10-19 新口径）
    assert abs(r.total - 1.0) < 1e-6, r.total


# ── 2. 依据必须可见 ──────────────────────────────────────────────

def test_venue按证据分档而不是按level布尔():
    assert venue_evidence_level(
        {"level": "accepted", "evidence": "官方 proceedings 收录（pmlr_official）"}
    ) == "official"
    assert venue_evidence_level(
        {"level": "accepted", "evidence": "Accepted by CVPR2026"}
    ) == "self_reported"
    assert venue_evidence_level(None) == "none"
    assert venue_evidence_level({"level": "accepted", "evidence": ""}) == "unknown"
    # ⚠ 两个 accepted 必须是不同档，否则降权没意义
    assert VENUE_WEIGHT["official"] > VENUE_WEIGHT["self_reported"]
    assert VENUE_WEIGHT["unknown"] == 0.0, "未知不惩罚，只是没信号"


def test_自述venue必须被降权且写进reasons():
    r = score_paper(
        _m(venue_status={"level": "accepted",
                         "evidence": "Accepted by CVPR2026"}),
        has_fulltext=True, wanted_tags=["activation_steering"], paper_id="p1")
    assert r.venue_level == "self_reported"
    assert r.venue_weight < 0.5, "自述档权重应显著低于官方档"
    assert any("自述" in x for x in r.reasons), \
        "降权必须**说出来**，否则用户以为它与官方收录同权"


def test_dpr_score只做标记不进total():
    """⚠ 实测：786 篇有 DPR score 的论文，与官方收录**交集为 0**。
    它是另一批异质数据，加进数值合成没有意义。

    ⚠⚠ 这条判据改过两次才变红，两次都是**样例选错**：
      ① 最初比「score 0.95 vs 10.0」—— 两篇都有 DPR，
         变异加的 `(0.2 if dpr else 0)` 是同一个数 ⇒ total 自然相等 ⇒ 全绿。
      ② 改成「有 DPR vs 无 DPR」，但两篇 **tag 全中 + venue 官方**
         ⇒ total 都饱和在 1.0 ⇒ 差异同样被 round 吃掉 ⇒ 还是全绿。
      ⇒ 现在用「tag 命中一半 + venue 自述档」，total ≈ 0.42，远离饱和。
    ⚠ 一般规律：**判别力的前提是让被测值离开饱和区**。
    """
    def mk(**kw):
        base = {"categories": {"task": ["llm_alignment", "reinforcement_learning"]},
                "venue_status": {"level": "accepted",
                                 "evidence": "Accepted by CVPR2026"}}
        base.update(kw)
        return json.dumps(base, ensure_ascii=False)

    wanted = ["activation_steering", "reinforcement_learning"]
    a = score_paper(mk(score="0.95"), has_fulltext=True,
                    wanted_tags=wanted, paper_id="a")
    c = score_paper(mk(), has_fulltext=True, wanted_tags=wanted, paper_id="p3")
    assert a.dpr_backed and not c.dpr_backed
    # 前提自证：total 必须离开饱和区，否则这条判据没有判别力
    assert a.total is not None and a.total < 0.9, \
        "样例 total 饱和在 %.3f —— 本用例会失去判别力，请换样例" % a.total
    assert a.total == c.total, (
        "有 DPR 的 %.4f vs 无 DPR 的 %.4f —— DPR 标记被算进 total 了"
        % (a.total, c.total))
    assert any("不计入 total" in x for x in a.reasons)


# ── 3. 正文 / 摘要必须分开 ───────────────────────────────────────

def test_有无正文必须在basis上区分():
    a = score_paper(_m(), has_fulltext=True, wanted_tags=["x"], paper_id="p1")
    b = score_paper(_m(), has_fulltext=False, wanted_tags=["x"], paper_id="p2")
    assert a.basis == "fulltext" and b.basis == "metadata"
    assert any("未读正文" in x for x in b.reasons)
    assert not any("未读正文" in x for x in a.reasons)


def test_两轴标签都参与匹配():
    """task 与 method 正交，不该二选一。"""
    s, matched, _ = tag_match(
        ["llm_alignment", "activation_steering"],
        ["activation_steering", "reinforcement_learning"])
    assert matched == ["activation_steering"]
    assert 0 < s < 1, "命中 1/2 应给部分分，拿到 %r" % (s,)


def test_权重分母不能随库增长():
    """⚠ 分母用「关注标签数」而非「全库标签数」——
    否则库越大、标签越多，得分被越拉越低，而那与相关性无关。
    """
    _, _, _ = tag_match(["a"], ["a", "b", "c", "d", "e", "f"])
    s, _, _ = tag_match(["a"], ["a"])
    assert s == 1.0


if __name__ == "__main__":
    import pytest
    raise SystemExit(pytest.main([__file__, "-v"]))