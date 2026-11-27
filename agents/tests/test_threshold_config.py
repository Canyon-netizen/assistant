r"""Tests for agents.threshold_config — C-028 user threshold."""
from __future__ import annotations

import pytest

from agents.threshold_config import (
    ThresholdConfig,
    ThresholdManager,
    Verdict,
)


# ─── ThresholdConfig 基础 ───────────────────────────────────────────────


class TestThresholdConfig:
    def test_defaults(self):
        c = ThresholdConfig()
        assert c.overall_pass == 0.80
        assert c.accuracy_threshold == 0.80
        assert c.min_citations == 1

    def test_get_dimension_threshold(self):
        c = ThresholdConfig()
        assert c.get_dimension_threshold("accuracy") == 0.80
        assert c.get_dimension_threshold("consistency") == 0.85

    def test_get_dimension_threshold_unknown_falls_back_to_overall(self):
        c = ThresholdConfig()
        assert c.get_dimension_threshold("unknown_dim") == c.overall_pass


# ─── validate ──────────────────────────────────────────────────────────


class TestValidate:
    def test_valid_default(self):
        assert ThresholdConfig().validate() == []

    def test_overall_out_of_range(self):
        c = ThresholdConfig(overall_pass=1.5)
        errors = c.validate()
        assert any("overall_pass" in e for e in errors)

    def test_negative_citations(self):
        c = ThresholdConfig(min_citations=-1)
        assert any("min_citations" in e for c in [c] for e in c.validate())

    def test_hallucination_tolerance_out_of_range(self):
        c = ThresholdConfig(hallucination_tolerance=1.2)
        assert any("hallucination_tolerance" in e for e in c.validate())


# ─── 序列化 ────────────────────────────────────────────────────────────


class TestSerialization:
    def test_to_dict_includes_all_fields(self):
        c = ThresholdConfig()
        d = c.to_dict()
        assert "overall_pass" in d
        assert "accuracy_threshold" in d
        assert "min_citations" in d

    def test_roundtrip(self):
        c1 = ThresholdConfig(
            overall_pass=0.85, accuracy_threshold=0.9,
            min_citations=2,
        )
        d = c1.to_dict()
        c2 = ThresholdConfig.from_dict(d)
        assert c2.overall_pass == 0.85
        assert c2.accuracy_threshold == 0.9
        assert c2.min_citations == 2

    def test_from_dict_filters_unknown_fields(self):
        """from_dict 应忽略未知字段（不抛错）。"""
        d = {"overall_pass": 0.9, "unknown_field": "garbage"}
        c = ThresholdConfig.from_dict(d)
        assert c.overall_pass == 0.9


# ─── Presets ───────────────────────────────────────────────────────────


class TestPresets:
    def test_builtin_presets_have_higher_strictness_than_creative(self):
        m = ThresholdManager()
        m.use_preset("strict")
        s_overall = m.get().overall_pass
        m.use_preset("creative")
        c_overall = m.get().overall_pass
        assert s_overall > c_overall

    def test_preset_names(self):
        m = ThresholdManager()
        names = m.list_presets()
        for n in ("strict", "standard", "creative", "realtime"):
            assert n in names

    def test_unknown_preset_raises(self):
        m = ThresholdManager()
        with pytest.raises(ValueError):
            m.use_preset("nonexistent")

    def test_strict_requires_more_citations(self):
        m = ThresholdManager()
        m.use_preset("strict")
        s_cites = m.get().min_citations
        m.use_preset("creative")
        c_cites = m.get().min_citations
        assert s_cites > c_cites


# ─── Override ──────────────────────────────────────────────────────────


class TestOverride:
    def test_override_single_field(self):
        m = ThresholdManager()
        m.override(overall_pass=0.5)
        assert m.get().overall_pass == 0.5
        # 其它字段不变
        assert m.get().accuracy_threshold == 0.80

    def test_override_validates(self):
        m = ThresholdManager()
        with pytest.raises(ValueError):
            m.override(overall_pass=1.5)

    def test_override_negative_citations_rejected(self):
        m = ThresholdManager()
        with pytest.raises(ValueError):
            m.override(min_citations=-1)


# ─── 自定义预设 ─────────────────────────────────────────────────────────


class TestCustomPreset:
    def test_register_and_use(self):
        m = ThresholdManager()
        custom = ThresholdConfig(overall_pass=0.5, accuracy_threshold=0.5)
        m.register_preset("loose", custom)
        m.use_preset("loose")
        assert m.get().overall_pass == 0.5

    def test_cannot_override_builtin(self):
        m = ThresholdManager()
        with pytest.raises(ValueError):
            m.register_preset("strict", ThresholdConfig())

    def test_custom_invalid_rejected(self):
        m = ThresholdManager()
        with pytest.raises(ValueError):
            m.register_preset("bad", ThresholdConfig(overall_pass=1.5))

    def test_custom_preset_isolated_from_mutations(self):
        """使用预设后修改管理器，不应污染原始预设模板。"""
        m = ThresholdManager()
        m.use_preset("strict")
        m.override(overall_pass=0.5)
        # 新建管理器用同一预设应仍是原始值
        m2 = ThresholdManager()
        m2.use_preset("strict")
        assert m2.get().overall_pass == 0.95  # 严格预设原值


# ─── evaluate 三档决策 ──────────────────────────────────────────────────


class TestEvaluate:
    def test_overall_pass(self):
        m = ThresholdManager()
        # overall_pass 默认 0.80
        assert m.evaluate(0.85) == "pass"
        assert m.evaluate(0.80) == "pass"

    def test_overall_fail(self):
        m = ThresholdManager()
        # 0.80 * 0.9 = 0.72；score=0.5 < 0.72 → fail
        assert m.evaluate(0.5) == "fail"

    def test_overall_warn(self):
        m = ThresholdManager()
        # 0.72 <= score < 0.80 → warn
        assert m.evaluate(0.75) == "warn"

    def test_dimension_specific(self):
        m = ThresholdManager()
        # consistency_threshold = 0.85
        assert m.evaluate(0.90, "consistency") == "pass"
        assert m.evaluate(0.80, "consistency") == "warn"
        assert m.evaluate(0.7, "consistency") == "fail"

    def test_zero_threshold(self):
        """threshold=0 时任何分都 pass（无要求的语义）。"""
        m = ThresholdManager()
        m.override(overall_pass=0.0)
        # score=0 ≥ 0 → pass
        assert m.evaluate(0.0) == "pass"
        # 任何正分仍 ≥ 0 → pass
        assert m.evaluate(0.1) == "pass"
        assert m.evaluate(0.5) == "pass"


# ─── evaluate_batch + routing_summary ──────────────────────────────────


class TestEvaluateBatch:
    def test_batch_basic(self):
        m = ThresholdManager()
        scores = {"accuracy": 0.9, "completeness": 0.75, "consistency": 0.7}
        verdicts = m.evaluate_batch(scores)
        # accuracy=0.9 ≥ 0.80 → pass
        assert verdicts["accuracy"] == "pass"
        # completeness=0.75 ≥ 0.70 → pass
        assert verdicts["completeness"] == "pass"
        # consistency=0.7 < 0.85*0.9=0.765 → fail
        assert verdicts["consistency"] == "fail"

    def test_routing_summary_with_overall(self):
        m = ThresholdManager()
        scores = {"accuracy": 0.9, "completeness": 0.9, "overall": 0.85}
        summary = m.routing_summary(scores)
        assert summary["overall"] == "pass"
        assert summary["passed_all"] is True
        assert summary["any_fail"] is False
        assert summary["any_warn"] is False

    def test_routing_summary_any_fail(self):
        m = ThresholdManager()
        scores = {"accuracy": 0.9, "consistency": 0.5}
        summary = m.routing_summary(scores)
        assert summary["any_fail"] is True
        # 没提供 overall → 兜底用最差维度
        assert summary["overall"] == "fail"

    def test_routing_summary_any_warn(self):
        m = ThresholdManager()
        # accuracy=0.9 (≥0.80 pass) + completeness=0.65 (0.63 ≤ 0.65 < 0.70 → warn)
        scores = {"accuracy": 0.9, "completeness": 0.65}
        summary = m.routing_summary(scores)
        assert summary["any_warn"] is True
        assert summary["any_fail"] is False
        # 没 overall → 兜底用最差维度 = warn
        assert summary["overall"] == "warn"


# ─── 隔离与深拷贝 ────────────────────────────────────────────────────────


class TestIsolation:
    def test_get_returns_deepcopy(self):
        """修改 get() 返回值不应污染管理器内部。"""
        m = ThresholdManager()
        cfg = m.get()
        cfg.overall_pass = 0.0
        assert m.get().overall_pass == 0.80  # 仍是默认值

    def test_use_preset_returns_fresh_instance(self):
        """同一预设多次切换，每次都应得到独立的 dataclass。"""
        m = ThresholdManager()
        m.use_preset("strict")
        c1 = m.get()
        c1.overall_pass = 0.1
        m.use_preset("strict")
        c2 = m.get()
        assert c2.overall_pass == 0.95  # 不被前次修改污染