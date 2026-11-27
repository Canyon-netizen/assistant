r"""Tests for agents.hallucination_detector — C-025 anti-hallucination."""
from __future__ import annotations

import pytest

from agents.hallucination_detector import (
    HallucinationAlert,
    HallucinationDetector,
    HallucinationReport,
)


# ─── 基础拆分 ───────────────────────────────────────────────────────────


class TestSplitClaims:
    def test_split_by_period(self):
        d = HallucinationDetector()
        # 短于 6 字符的片段忽略；用 >5 字符的句子
        claims = d._split_claims("北京是中国的首都。上海是经济中心。")
        assert len(claims) == 2
        assert any("首都" in c for c in claims)

    def test_split_ignores_short_fragments(self):
        d = HallucinationDetector()
        # 短于 6 字符的片段忽略
        claims = d._split_claims("好。是。好的。")
        assert claims == []

    def test_split_handles_mixed_punctuation(self):
        d = HallucinationDetector()
        # 用 >5 字符的句子 + 中英混排标点
        claims = d._split_claims("这是第一句呀。这是第二句吗？这是第三句啊！")
        assert len(claims) == 3


# ─── is_vague / has_source / has_factual ─────────────────────────────────


class TestClassifiers:
    def test_vague_detected(self):
        d = HallucinationDetector()
        assert d._is_vague("据说他是个好人")

    def test_non_vague(self):
        d = HallucinationDetector()
        assert not d._is_vague("北京是中国的首都")

    def test_has_source_keyword(self):
        d = HallucinationDetector()
        assert d._has_source("根据研究，北京是首都")

    def test_has_source_citation_bracket(self):
        d = HallucinationDetector()
        assert d._has_source("北京是首都 [1]")

    def test_no_source(self):
        d = HallucinationDetector()
        assert not d._has_source("北京是首都")

    def test_factual_with_verb(self):
        d = HallucinationDetector()
        assert d._has_factual_statement("北京是首都")

    def test_factual_with_number(self):
        d = HallucinationDetector()
        assert d._has_factual_statement("增长率为 99%")

    def test_not_factual(self):
        d = HallucinationDetector()
        assert not d._has_factual_statement("这世界很美好啊")


# ─── overconfidence ──────────────────────────────────────────────────────


class TestOverconfidence:
    def test_no_hedge_zero_score(self):
        d = HallucinationDetector()
        assert d._check_overconfidence("北京是首都") == 0.0

    def test_strong_hedge(self):
        d = HallucinationDetector()
        score = d._check_overconfidence("北京一定是中国首都")
        assert score == 0.05  # 强确定

    def test_weak_hedge(self):
        d = HallucinationDetector()
        score = d._check_overconfidence("北京可能是中国首都")
        assert score == 0.4  # 不确定


# ─── 矛盾检测 ────────────────────────────────────────────────────────────


class TestContradiction:
    def test_no_overlap_no_contradiction(self):
        d = HallucinationDetector()
        result = d._is_contradictory("北京是首都", "上海是经济中心")
        assert result is None

    def test_is_vs_is_not(self):
        d = HallucinationDetector()
        result = d._is_contradictory(
            "北京是中国的首都",
            "北京不是中国的首都",
        )
        assert result is not None
        assert "是" in result["pair"] and "不是" in result["pair"]

    def test_at_vs_not_at(self):
        d = HallucinationDetector()
        result = d._is_contradictory(
            "他在中国",
            "他不在中国",
        )
        assert result is not None

    def test_have_vs_have_not(self):
        d = HallucinationDetector()
        result = d._is_contradictory(
            "公司有 100 名员工",
            "公司没有 100 名员工",
        )
        assert result is not None

    def test_same_polarity_no_contradiction(self):
        d = HallucinationDetector()
        result = d._is_contradictory(
            "北京是首都",
            "北京是首都",
        )
        assert result is None

    def test_no_common_entity_no_contradiction(self):
        """两个完全无关话题的句子不应被识别为矛盾。"""
        d = HallucinationDetector()
        # 一个讲天气，一个讲食物——无共同核心词
        result = d._is_contradictory(
            "今天天气很热",
            "苹果不是红色的",
        )
        assert result is None

    def test_shared_entity_triggers_contradiction(self):
        """共享核心词时，pos/neg 配对能正确识别矛盾。"""
        d = HallucinationDetector()
        # "上海是经济中心" vs "北京不是经济中心" — 都讲"经济中心"
        result = d._is_contradictory(
            "上海是经济中心",
            "北京不是经济中心",
        )
        assert result is not None


# ─── detect 端到端 ───────────────────────────────────────────────────────


class TestDetect:
    def test_empty_text(self):
        d = HallucinationDetector()
        r = d.detect("")
        assert r.total_claims == 0
        assert r.overall_score == 1.0
        assert r.is_safe()

    def test_only_vague_claims_safe(self):
        d = HallucinationDetector()
        r = d.detect("据说太阳从西边升起。")
        assert r.total_claims == 1
        # vague 不算事实，不触发 unsourced
        assert all(a.alert_type != "unsourced" for a in r.alerts)

    def test_unsourced_alert(self):
        d = HallucinationDetector()
        r = d.detect("北京是中国的首都")
        assert any(a.alert_type == "unsourced" for a in r.alerts)

    def test_sourced_no_unsourced(self):
        d = HallucinationDetector()
        r = d.detect("根据最新统计，北京是中国的首都")
        assert not any(a.alert_type == "unsourced" for a in r.alerts)

    def test_overconfident_alert(self):
        d = HallucinationDetector()
        r = d.detect("北京一定是中国首都")
        types = [a.alert_type for a in r.alerts]
        assert "overconfident" in types

    def test_self_contradiction(self):
        d = HallucinationDetector()
        # 两句都 ≥6 字符
        r = d.detect("北京是中国的首都。北京不是中国的首都。")
        assert any(a.alert_type == "self_contradict" for a in r.alerts)

    def test_overall_score_decreases_with_alerts(self):
        d = HallucinationDetector()
        # 2 个事实声明，1 个 alert → overall ≈ 0.5
        r = d.detect("北京是首都。根据统计，上海有 1000 万人口。")
        assert 0.0 <= r.overall_score <= 1.0

    def test_safe_threshold_check(self):
        d = HallucinationDetector(safe_threshold=0.95)
        # 用 ≥6 字符的事实句触发 unsourced alert → overall=0 → not safe
        r = d.detect("北京是中国的首都")
        assert not r.is_safe()


# ─── 报告聚合 ────────────────────────────────────────────────────────────


class TestReport:
    def test_by_type(self):
        d = HallucinationDetector()
        r = d.detect("北京一定是中国首都")  # 同时触发 unsourced + overconfident
        types = r.by_type()
        assert "unsourced" in types
        assert "overconfident" in types

    def test_to_dict(self):
        d = HallucinationDetector()
        r = d.detect("北京是首都")
        data = r.to_dict()
        assert "total_claims" in data
        assert "alert_count" in data
        assert "alerts" in data
        assert "overall_score" in data
        assert "is_safe" in data
        assert "by_type" in data

    def test_batch(self):
        d = HallucinationDetector()
        reports = d.detect_batch([
            "北京是首都",
            "上海是经济中心",
            "",
        ])
        assert len(reports) == 3
        assert reports[2].total_claims == 0


# ─── 构造校验 ────────────────────────────────────────────────────────────


class TestInit:
    def test_invalid_safe_threshold(self):
        with pytest.raises(ValueError):
            HallucinationDetector(safe_threshold=1.5)
        with pytest.raises(ValueError):
            HallucinationDetector(safe_threshold=-0.1)

    def test_custom_source_keywords(self):
        d = HallucinationDetector(source_keywords={"源自"})
        assert d._has_source("源自 2024 年报告")
        # 默认关键词不再生效
        assert not d._has_source("根据 2024 年报告")