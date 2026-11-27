"""D-023-1-verifier-safety 测试用例。

测试目标：agents/hallucination_detector.py 的 HallucinationDetector（幻觉检测）

⚠⚠ **为什么它算「Verifier · Safety」**：
规格名是「verifier · safety」，而仓库里**真正做安全核查**的是幻觉检测器：
它对每条事实声明判「无来源 / 过度自信 / 自我矛盾」三类告警。

⚠ **测的是真实现**（`agents/hallucination_detector.py`）的判定阶梯：
    模糊声明（据说/研究表明…）⇒ **直接返回空**（不算事实声明）
    事实声明（带数字 或 含事实动词）且无来源 ⇒ unsourced
    无缓和词 且 是事实声明 ⇒ overconfident
    与本文档其它句矛盾 ⇒ self_contradict（一句最多报一次）

⚠⚠ **`overall_score` 的口径**（实现的真实算法，钉住它）：
    `safe_count = len(claims) - len(distinct alert_ids)`
    ⇒ ① 分子按**去重后的告警 id**数 ⇒ 同一条声明命中两类告警时**减 2**
    ⇒ ② ⇒ **一条声明可产生负分**（1 − 2 = −1）⇒ 见 `test_score_can_go_negative`
    ⇒ ③ 空文本 ⇒ 无声明 ⇒ score = 1.0（不是 0）

⚠ **纯本地、无网络、无 LLM**（只做正则匹配）⇒ 任何环境都能跑。

⚠⚠⚠ **本文件与 `agents/tests/test_hallucination_detector.py` 的分工（别把重复当增量）**
那个文件是**主覆盖**（33 条，模块级单测，已存在）。
本文件是 **D-023 的规格可追溯入口**，其中**真正新增**（主覆盖没钉）的只有这几条：

| 本文件的断言 | 主覆盖里有没有 |
|---|---|
| `test_score_can_go_negative` | ❌ **没有** —— 一条声明命中两类告警 ⇒ 分数能越过 0.0 |
| `test_score_is_one_when_no_alerts` | ❌ 没有 —— 主覆盖那条是**范围断言**（`0<=x<=1`），查不出 1.0 与 0.99 的差别 |
| `test_hedged_claim_is_not_overconfident` | ❌ 没有 —— 主覆盖只单测了 `_check_overconfidence`，没验**端到端抑制** |
| `test_same_text_same_alert_id` | ❌ 没有 —— `alert_id` 的跨调用稳定性 |
| `test_is_safe_uses_threshold` | ❌ 没有 —— `>=` 边界（等于阈值算安全） |
| `test_by_type_counts` | ⚠ 主覆盖只断言 `"x" in types`，**没验精确计数** |

⚗ **其余断言与主覆盖重叠，是有意保留的** ——
规格文件要能独立读懂「D-023 到底测了什么」，
⛔ 而**不应当**把「本文件有 26 条」说成「新增 26 条覆盖」。
"""
from __future__ import annotations

import pytest

# ⚠ **直接导入**：import 失败要**响**（收集期报错），⛔ 不能静默 skip
# ⇒ 否则「模块改名 / 依赖缺失」会让整个文件**绿着但一条没跑**
# （本仓 `agents/tests/`、`tests/d5_per_spec/` 都是直接导入 —— 照它）
from agents.hallucination_detector import (
    HallucinationAlert,
    HallucinationDetector,
    HallucinationReport,
)

_HAS_HD = True  # 保留标记：各用例里的 `_skip()` 分支读起来统一


class TestHallucinationReport:
    """HallucinationReport 的聚合方法。"""

    def _report(self, score=0.5, threshold=0.8, alerts=None):
        if not _HAS_HD:
            pytest.skip("agents.hallucination_detector not available")
        return HallucinationReport(
            total_claims=2,
            alerts=alerts or [],
            overall_score=score,
            safe_threshold=threshold,
        )

    def test_is_safe_uses_threshold(self):
        """is_safe：score >= threshold（**含等于**）。"""
        assert self._report(score=0.9, threshold=0.8).is_safe() is True
        assert self._report(score=0.8, threshold=0.8).is_safe() is True
        assert self._report(score=0.79, threshold=0.8).is_safe() is False

    def test_by_type_counts(self):
        """by_type() 按 alert_type 计数。"""
        if not _HAS_HD:
            pytest.skip("agents.hallucination_detector not available")
        alerts = [
            HallucinationAlert(alert_id="a1", claim="c", alert_type="unsourced",
                               confidence=0.7, severity=0.6, reason="r", suggestion="s"),
            HallucinationAlert(alert_id="a2", claim="c", alert_type="unsourced",
                               confidence=0.7, severity=0.6, reason="r", suggestion="s"),
            HallucinationAlert(alert_id="a3", claim="c", alert_type="overconfident",
                               confidence=1.0, severity=0.7, reason="r", suggestion="s"),
        ]
        counts = self._report(alerts=alerts).by_type()
        assert counts == {"unsourced": 2, "overconfident": 1}

    def test_to_dict_shape(self):
        """to_dict() 的键齐全。"""
        d = self._report().to_dict()
        for key in ("total_claims", "alert_count", "alerts", "overall_score",
                    "safe_threshold", "is_safe", "by_type"):
            assert key in d, f"to_dict() should have '{key}'"


class TestDetectorInit:
    """构造与参数校验。"""

    def test_default_threshold(self):
        """默认 safe_threshold=0.8。"""
        if not _HAS_HD:
            pytest.skip("agents.hallucination_detector not available")
        assert HallucinationDetector().safe_threshold == 0.8

    def test_threshold_out_of_range_raises(self):
        """threshold 不在 [0,1] ⇒ ValueError。"""
        if not _HAS_HD:
            pytest.skip("agents.hallucination_detector not available")
        with pytest.raises(ValueError):
            HallucinationDetector(safe_threshold=1.5)
        with pytest.raises(ValueError):
            HallucinationDetector(safe_threshold=-0.1)

    def test_custom_source_keywords(self):
        """自定义来源关键词**整体替换**默认集（不是追加）。"""
        if not _HAS_HD:
            pytest.skip("agents.hallucination_detector not available")
        d = HallucinationDetector(source_keywords={"出处"})
        assert d.source_keywords == {"出处"}


class TestSplitClaims:
    """_split_claims 的拆句规则。"""

    @pytest.fixture
    def detector(self):
        if not _HAS_HD:
            pytest.skip("agents.hallucination_detector not available")
        return HallucinationDetector()

    def test_splits_on_punctuation(self, detector):
        """中英文句号/叹号/问号都切。"""
        got = detector._split_claims("这是第一句话。这是第二句话！第三句话有四个字。")
        assert len(got) == 3

    def test_drops_too_short_fragments(self, detector):
        """⚠ 短于 6 字的碎片被丢掉（规则是 `len(s) > 5`）。

        ⇒ 「第三句话」（4 字）也会被丢 —— 长度门槛对中文短句很敏感。
        """
        got = detector._split_claims("好的。")
        assert got == []
        assert detector._split_claims("第三句话。") == []

    def test_empty_text_gives_no_claims(self, detector):
        """空文本 ⇒ 无声明。"""
        assert detector._split_claims("") == []


class TestDetectBasics:
    """detect() 的整体行为。"""

    @pytest.fixture
    def detector(self):
        if not _HAS_HD:
            pytest.skip("agents.hallucination_detector not available")
        return HallucinationDetector()

    def test_empty_text_is_safe(self, detector):
        """⚠ 空文本 ⇒ score=1.0、is_safe=True（不报错、不当幻觉）。"""
        r = detector.detect("")
        assert r.total_claims == 0
        assert r.alerts == []
        assert r.overall_score == 1.0
        assert r.is_safe() is True

    def test_sourced_claim_has_no_unsourced_alert(self, detector):
        """有来源的事实声明 ⇒ 不报 unsourced。"""
        r = detector.detect("根据 Smith 等人的研究，该模型有 100 个参数。")
        unsourced = [a for a in r.alerts if a.alert_type == "unsourced"]
        assert not unsourced, f"got {unsourced}"

    def test_unsourced_claim_is_flagged(self, detector):
        """⚠ 无来源的事实声明（带数字）⇒ unsourced。"""
        r = detector.detect("该模型有 100 个参数。")
        unsourced = [a for a in r.alerts if a.alert_type == "unsourced"]
        assert unsourced, "expected an unsourced alert"
        assert unsourced[0].severity > 0

    def test_bracket_citation_counts_as_source(self, detector):
        """`[1]` 形式的引用**算来源**（不查 SOURCE_KEYWORDS 也能过 unsourced）。"""
        r = detector.detect("该模型有 100 个参数 [1]。")
        unsourced = [a for a in r.alerts if a.alert_type == "unsourced"]
        assert not unsourced, f"got {unsourced}"

    def test_vague_claim_is_not_flagged(self, detector):
        """⚠ 模糊声明（据说/研究表明）⇒ **一条告警都没有**。

        ⇒ 模糊声明本身不算「事实声明」，因此不触发 unsourced，
        ⛔ **也不触发 overconfident**（检查在模糊判定之后直接 return）。
        """
        r = detector.detect("据说该模型效果很好。")
        assert r.alerts == [], f"vague claims must not be flagged, got {r.alerts}"

    def test_overconfident_claim_is_flagged(self, detector):
        """⚠ 无缓和词的事实声明 ⇒ overconfident。"""
        r = detector.detect("该模型有 100 个参数。")
        over = [a for a in r.alerts if a.alert_type == "overconfident"]
        assert over, "expected an overconfident alert"

    def test_hedged_claim_is_not_overconfident(self, detector):
        """⚠ 带缓和词（可能/似乎/大概/应该）⇒ **不报** overconfident。"""
        for hedge in ("可能", "似乎", "大概", "应该"):
            r = detector.detect("该模型%se有 100 个参数。" % hedge)
            over = [a for a in r.alerts if a.alert_type == "overconfident"]
            assert not over, f"hedge {hedge!r} should suppress overconfident, got {over}"

    def test_self_contradiction_is_flagged(self, detector):
        """⚠ 两句「有 / 没有」⇒ self_contradict（severity=1.0）。"""
        r = detector.detect("该模型有 100 个参数。该模型没有 100 个参数。")
        contra = [a for a in r.alerts if a.alert_type == "self_contradict"]
        assert contra, "expected a self_contradict alert"
        assert contra[0].severity == 1.0

    def test_no_contradiction_without_shared_core_words(self, detector):
        """⚠ **没有共同核心词 ⇒ 不报矛盾**（哪怕一正一反）。

        ⇒ 判据是「2 字以上中文子串有交集」+「一正一反」**两个条件都要**。
        ⛔ 只满足「一正一反」⇒ 报不出矛盾。
        """
        r = detector.detect("该模型有 100 个参数。苹果不是红色的。")
        contra = [a for a in r.alerts if a.alert_type == "self_contradict"]
        assert not contra, f"got {contra}"

    def test_score_is_one_when_no_alerts(self, detector):
        """⚠ 零告警 ⇒ overall_score == 1.0（有来源 + 有缓和词 ⇒ 两类告警都不触发）。"""
        r = detector.detect("根据 Smith 的研究，该模型可能有 100 个参数。")
        assert r.alerts == [], f"expected no alerts, got {r.alerts}"
        assert r.overall_score == 1.0
        assert r.is_safe() is True

    def test_score_can_go_negative(self, detector):
        """⚠⚠ **一条声明能产生多条告警 ⇒ overall_score 可能为负**。

        ⚗ 实现是 `safe_count = len(claims) - len(distinct alert_ids)`，
        而**一条声明可以同时命中 unsourced + overconfident**（两类各自计数）
        ⇒ 「1 条声明 − 2 条告警 = −1」⇒ 分数 **< 0**。

        ⚠ 而 `overall_score` 的字段注释写的是「0.0 = 全是幻觉；1.0 = 无幻觉」
        ⇒ **实际取值能越过 0.0** ⇒ 本条把真实行为**钉住**：
        将来若改成 clamp 到 [0,1]，这条会红（那正是要改的时候）。
        """
        r = detector.detect("该模型有 100 个参数。")
        assert len(r.alerts) >= 2, "one claim can trigger unsourced + overconfident"
        assert r.overall_score < 0.0

    def test_detect_batch(self, detector):
        """detect_batch 逐条给报告。"""
        reports = detector.detect_batch(["该模型有 100 个参数。", "据说很好。"])
        assert len(reports) == 2


class TestAlertIds:
    """alert_id 的稳定性。"""

    def test_same_text_same_alert_id(self):
        """⚠ 同一段文本 ⇒ 同一个 alert_id（跨进程稳定，用 md5 不是 hash()）。"""
        if not _HAS_HD:
            pytest.skip("agents.hallucination_detector not available")
        d = HallucinationDetector()
        a = d.detect("该模型有 100 个参数。").alerts
        b = d.detect("该模型有 100 个参数。").alerts
        assert a and b
        assert a[0].alert_id == b[0].alert_id

    def test_different_text_different_alert_id(self):
        """不同文本 ⇒ 不同 alert_id。"""
        if not _HAS_HD:
            pytest.skip("agents.hallucination_detector not available")
        d = HallucinationDetector()
        a = d.detect("该模型有 100 个参数。").alerts
        b = d.detect("该模型有 200 个参数。").alerts
        assert a and b
        assert a[0].alert_id != b[0].alert_id
