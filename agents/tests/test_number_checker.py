r"""Tests for agents.number_checker — C-023 numeric consistency."""
from __future__ import annotations

import pytest

from agents.number_checker import NumberCheckResult, NumberChecker, NumberFact


# ─── NumberFact / NumberCheckResult dataclass ──────────────────────────────


class TestDataclasses:
    def test_number_fact_basic(self):
        f = NumberFact(raw="99.5%", value=99.5, unit="%",
                       ntype="percentage", position=10)
        assert f.raw == "99.5%"

    def test_check_result_to_dict(self):
        f = NumberFact(raw="99.5%", value=99.5, unit="%",
                       ntype="percentage", position=0)
        r = NumberCheckResult(fact=f, expected=99.0, passed=False,
                               error_margin=0.005, message="x")
        d = r.to_dict()
        assert d["raw"] == "99.5%"
        assert d["passed"] is False
        assert d["error_margin"] == 0.005


# ─── extract_numbers ──────────────────────────────────────────────────────


class TestExtractNumbers:
    def test_percentages(self):
        c = NumberChecker()
        facts = c.extract_numbers("用户增长率为99.5%，去年为85%")
        assert len(facts) == 2
        assert facts[0].raw == "99.5%"
        assert facts[0].value == 99.5
        assert facts[0].unit == "%"
        assert facts[1].raw == "85%"

    def test_currency_cny(self):
        c = NumberChecker()
        facts = c.extract_numbers("收入 ¥1,234.56，比去年 ¥1,000 增长")
        assert any(f.unit == "CNY" and f.value == 1234.56 for f in facts)
        assert any(f.unit == "CNY" and f.value == 1000 for f in facts)

    def test_currency_usd(self):
        c = NumberChecker()
        facts = c.extract_numbers("budget is $50,000")
        assert any(f.unit == "USD" and f.value == 50000 for f in facts)

    def test_chinese_count(self):
        c = NumberChecker()
        facts = c.extract_numbers("团队有 5 个人，去年 3 人")
        count_facts = [f for f in facts if f.ntype == "count"]
        assert len(count_facts) == 2

    def test_year(self):
        c = NumberChecker()
        facts = c.extract_numbers("成立于 2023 年，至 2024 年扩张")
        years = [f for f in facts if f.ntype == "year"]
        assert len(years) == 2
        assert {y.value for y in years} == {2023, 2024}

    def test_mixed_types(self):
        c = NumberChecker()
        text = "2024 年公司增长 99.5%，全球有 100 人"
        facts = c.extract_numbers(text)
        ntypes = {f.ntype for f in facts}
        assert {"year", "percentage", "count"} <= ntypes

    def test_empty_text(self):
        c = NumberChecker()
        assert c.extract_numbers("") == []

    def test_results_sorted_by_position(self):
        c = NumberChecker()
        text = "first 10% then 50%"
        facts = c.extract_numbers(text)
        assert len(facts) == 2
        assert facts[0].position < facts[1].position


# ─── 容差校验 ─────────────────────────────────────────────────────────────


class TestCheck:
    def test_percentage_exact_match(self):
        c = NumberChecker()
        f = NumberFact(raw="99.5%", value=99.5, unit="%",
                       ntype="percentage", position=0)
        r = c.check(f, 99.5)
        assert r.passed is True
        assert r.error_margin == 0.0

    def test_percentage_within_tolerance(self):
        c = NumberChecker(rel_tolerance=0.01)
        f = NumberFact(raw="99%", value=99.0, unit="%",
                       ntype="percentage", position=0)
        r = c.check(f, 99.5)  # 1% 误差
        assert r.passed is True

    def test_percentage_outside_tolerance(self):
        c = NumberChecker(rel_tolerance=0.01)
        f = NumberFact(raw="90%", value=90.0, unit="%",
                       ntype="percentage", position=0)
        r = c.check(f, 99.5)  # ~10% 误差
        assert r.passed is False

    def test_zero_ground_truth_no_division_blowup(self):
        """ground_truth=0 时不应该被错误地算成无穷大误差。"""
        c = NumberChecker(rel_tolerance=0.01)
        f = NumberFact(raw="0.001%", value=0.001, unit="%",
                       ntype="percentage", position=0)
        r = c.check(f, 0.0)
        # 0.001 / max(0, 1e-9) = 1e6，远超 1% 容限 → fail
        assert r.passed is False
        # 关键：error_margin 应该是有限值（不是 inf）
        assert r.error_margin < float("inf")

    def test_currency_within_tolerance(self):
        c = NumberChecker(rel_tolerance=0.01)
        f = NumberFact(raw="¥100", value=100, unit="CNY",
                       ntype="currency", position=0)
        r = c.check(f, 100.5)
        assert r.passed is True

    def test_count_uses_absolute_tolerance(self):
        c = NumberChecker(abs_tolerance=0.5)
        f = NumberFact(raw="5 个", value=5, unit="count",
                       ntype="count", position=0)
        r = c.check(f, 5.3)
        assert r.passed is True  # 绝对误差 0.3 < 0.5
        r2 = c.check(f, 6.0)
        assert r2.passed is False

    def test_year_uses_absolute_tolerance(self):
        c = NumberChecker(abs_tolerance=0.5)
        f = NumberFact(raw="2023", value=2023, unit="year",
                       ntype="year", position=0)
        r = c.check(f, 2024)
        assert r.passed is False  # 1 ≠ 0.5


# ─── check_all：模式匹配 ──────────────────────────────────────────────────


class TestCheckAll:
    def test_dict_input(self):
        c = NumberChecker()
        text = "用户增长率为99.5%，去年为85%"
        results = c.check_all(text, {"用户增长率": 99.5, "去年": 85.0})
        assert len(results) == 2
        assert all(r.passed for r in results)

    def test_list_input(self):
        c = NumberChecker()
        text = "用户增长率为99.5%"
        results = c.check_all(text, [("用户增长率", 99.5)])
        assert len(results) == 1

    def test_unmatched_facts_dropped(self):
        c = NumberChecker()
        text = "99.5%"  # 没有 ground_truth 关联
        results = c.check_all(text, {"用户增长率": 99.5})
        # "99.5%" 里没有"用户增长率"，上下文窗口也找不到 → 不返回
        assert results == []

    def test_context_match_within_20_chars(self):
        c = NumberChecker()
        text = "这家公司的用户增长率为 99.5%"
        results = c.check_all(text, {"用户增长率": 99.5})
        assert len(results) == 1

    def test_partial_match_via_raw(self):
        c = NumberChecker()
        text = "Total revenue was $50,000 USD"
        # "$50,000" 包含在 raw 里
        results = c.check_all(text, [("$50,000", 50000)])
        assert len(results) == 1

    def test_failed_check_included(self):
        c = NumberChecker(rel_tolerance=0.01)
        results = c.check_all("增长率为 90%", {"增长率为": 99.5})
        assert len(results) == 1
        assert results[0].passed is False


# ─── 构造校验 ────────────────────────────────────────────────────────────


class TestInitValidation:
    def test_negative_rel_rejected(self):
        with pytest.raises(ValueError):
            NumberChecker(rel_tolerance=-0.01)

    def test_negative_abs_rejected(self):
        with pytest.raises(ValueError):
            NumberChecker(abs_tolerance=-0.5)

    def test_zero_tolerance_allowed(self):
        c = NumberChecker(rel_tolerance=0.0, abs_tolerance=0.0)
        assert c.rel_tolerance == 0.0


# ─── summary ──────────────────────────────────────────────────────────────


class TestSummary:
    def test_summary_all_passed(self):
        c = NumberChecker()
        text = "99.5% 与 85%"
        results = c.check_all(text, {"99.5%": 99.5, "85%": 85.0})
        s = c.summary(results)
        assert s["total"] == 2
        assert s["passed"] == 2
        assert s["failed"] == 0
        assert s["pass_rate"] == 1.0

    def test_summary_empty(self):
        c = NumberChecker()
        s = c.summary([])
        assert s["total"] == 0
        assert s["pass_rate"] == 1.0  # 空视为通过

    def test_summary_mixed(self):
        c = NumberChecker(rel_tolerance=0.01)
        results = c.check_all("90% 与 99%", {"90%": 99.5, "99%": 99.0})
        s = c.summary(results)
        assert s["total"] == 2
        assert s["passed"] == 1
        assert s["failed"] == 1
        assert s["pass_rate"] == 0.5