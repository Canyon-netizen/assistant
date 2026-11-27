r"""Tests for agents.explainer — C-027 explainability."""
from __future__ import annotations

import pytest

from agents.explainer import (
    CheckExplanation,
    CheckExplainer,
    DEFAULT_TEMPLATES,
    ReasonStep,
    Verdict,
)


# ─── ReasonStep / CheckExplanation dataclass ───────────────────────────


class TestDataclasses:
    def test_reasonstep_defaults(self):
        s = ReasonStep(step=1, reasoning="x")
        assert s.evidence == []
        assert s.confidence == 0.5
        assert s.rule_applied == ""

    def test_to_dict_round_trip(self):
        e = CheckExplanation(
            claim="x", verdict="pass", overall_confidence=0.9,
            steps=[ReasonStep(step=1, reasoning="r", confidence=0.8)],
        )
        d = e.to_dict()
        assert d["claim"] == "x"
        assert d["steps"][0]["step"] == 1

    def test_verdict_label_mapping(self):
        """每个 verdict 都应有非空的中文标签。"""
        for v in ("pass", "fail", "uncertain"):
            e = CheckExplanation(claim="x", verdict=v, overall_confidence=0.5)
            label = e._verdict_label()
            assert "判定" in label
            assert len(label) > len("判定")


# ─── explain 单结果 → markdown ───────────────────────────────────────────


class TestExplainSingle:
    def test_pass_accuracy(self):
        e = CheckExplainer()
        result = e.explain([{
            "type": "accuracy", "passed": True,
            "claim": "北京是首都", "source": "维基百科",
            "confidence": 0.95,
        }])
        assert result.verdict == "pass"
        assert "维基百科" in result.steps[0].reasoning

    def test_fail_accuracy(self):
        e = CheckExplainer()
        result = e.explain([{
            "type": "accuracy", "passed": False,
            "claim": "北京人口", "expected": 2000, "actual": 3000,
            "error": 0.5, "source": "统计",
            "confidence": 0.9,
        }])
        assert result.verdict == "fail"
        assert result.recommendation != ""

    def test_uncertain_when_no_passed_field(self):
        e = CheckExplainer()
        result = e.explain([{
            "type": "accuracy", "claim": "某事实",
            "confidence": 0.5,
        }])
        assert result.verdict == "uncertain"


# ─── explain 批量结果 ────────────────────────────────────────────────────


class TestExplainBatch:
    def test_mixed_pass_fail_yields_fail(self):
        e = CheckExplainer()
        results = [
            {"type": "accuracy", "passed": True, "claim": "c1",
             "source": "wiki", "confidence": 0.9},
            {"type": "consistency", "passed": False, "claim": "c2",
             "conflict": "矛盾 X", "location": "p3",
             "confidence": 0.95},
        ]
        result = e.explain(results)
        assert result.verdict == "fail"
        assert len(result.steps) == 2

    def test_all_pass(self):
        e = CheckExplainer()
        results = [
            {"type": "accuracy", "passed": True, "claim": "c1",
             "source": "x", "confidence": 0.9},
            {"type": "hallucination", "passed": True, "claim": "c1",
             "confidence": 0.7},
        ]
        result = e.explain(results)
        assert result.verdict == "pass"
        assert result.recommendation == ""

    def test_uncertain_does_not_downgrade_pass(self):
        """pass + uncertain → 整体 uncertain（不放行到 pass）。"""
        e = CheckExplainer()
        results = [
            {"type": "accuracy", "passed": True, "claim": "c1",
             "source": "x", "confidence": 0.9},
            {"type": "citation", "claim": "c1", "confidence": 0.6,
             # 没 passed 字段 → uncertain
             },
        ]
        result = e.explain(results)
        assert result.verdict == "uncertain"

    def test_empty_results(self):
        e = CheckExplainer()
        result = e.explain([])
        assert result.verdict == "pass"
        assert result.overall_confidence == 1.0


# ─── markdown 渲染 ──────────────────────────────────────────────────────


class TestMarkdown:
    def test_to_markdown_contains_sections(self):
        e = CheckExplainer()
        result = e.explain([{
            "type": "accuracy", "passed": True,
            "claim": "北京是首都", "source": "wiki", "confidence": 0.9,
        }])
        md = result.to_markdown()
        assert "## 事实检查结果" in md
        assert "**声明**: 北京是首都" in md
        assert "**步骤 1**" in md
        assert "`accuracy`" in md

    def test_to_markdown_evidence(self):
        e = CheckExplainer()
        result = e.explain([{
            "type": "citation", "passed": True, "claim": "x",
            "count": 3, "avg_conf": 0.8, "confidence": 0.9,
            "evidence": ["[1] paper A", "[2] paper B"],
        }])
        md = result.to_markdown()
        assert "- 证据: [1] paper A" in md
        assert "- 证据: [2] paper B" in md

    def test_explain_simple_returns_markdown(self):
        e = CheckExplainer()
        md = e.explain_simple([{
            "type": "accuracy", "passed": True, "claim": "x",
            "source": "s", "confidence": 0.9,
        }])
        assert "## 事实检查结果" in md


# ─── 自定义模板 ──────────────────────────────────────────────────────────


class TestCustomTemplate:
    def test_register_template(self):
        e = CheckExplainer()
        e.register_template("custom", "pass", "自定义通过：{claim}")
        result = e.explain([{
            "type": "custom", "passed": True, "claim": "x", "confidence": 0.8,
        }])
        assert "自定义通过" in result.steps[0].reasoning

    def test_register_overrides_default(self):
        e = CheckExplainer()
        e.register_template("accuracy", "pass", "我的覆盖：{claim}")
        result = e.explain([{
            "type": "accuracy", "passed": True, "claim": "x",
            "source": "s", "confidence": 0.9,
        }])
        assert "我的覆盖" in result.steps[0].reasoning

    def test_init_with_templates_extends_defaults(self):
        e = CheckExplainer(templates={
            "mycheck": {"pass": "{claim} ok"}
        })
        # 默认 accuracy 仍可用
        assert "accuracy" in e._templates
        assert "mycheck" in e._templates


# ─── 边缘情况 ────────────────────────────────────────────────────────────


class TestEdges:
    def test_unknown_check_type_falls_back(self):
        e = CheckExplainer()
        result = e.explain([{
            "type": "weird_check", "passed": True, "claim": "x",
            "message": "自定义消息", "confidence": 0.5,
        }])
        assert result.verdict == "pass"
        assert "weird_check" in result.steps[0].rule_applied

    def test_missing_template_fields_safe(self):
        e = CheckExplainer()
        # template 用 {expected} {actual}，result 不提供也不会崩
        result = e.explain([{
            "type": "accuracy", "passed": False,
            "claim": "x", "confidence": 0.5,
        }])
        assert result.steps[0].reasoning  # 不空字符串

    def test_verdict_string_normalized(self):
        e = CheckExplainer()
        result = e.explain([{
            "type": "accuracy", "verdict": "PASS",  # 大小写
            "claim": "x", "source": "s", "confidence": 0.9,
        }])
        assert result.verdict == "pass"

    def test_summary_mentions_counts(self):
        e = CheckExplainer()
        results = [
            {"type": "accuracy", "passed": True, "claim": "x",
             "source": "s", "confidence": 0.9},
            {"type": "citation", "passed": True, "claim": "x",
             "count": 3, "avg_conf": 0.8, "confidence": 0.9},
        ]
        result = e.explain(results)
        # 包含 "accuracy×1" 或 "citation×1" 这种
        assert "accuracy" in result.summary
        assert "citation" in result.summary