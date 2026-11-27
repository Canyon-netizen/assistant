"""D-025-1-verifier-custom 测试用例。

测试目标：agents/scorer.py 的 MultiDimScorer（多维度评分 · 规则可自定义）

⚠⚠ **为什么它算「Verifier · Custom」**：
规格名是「verifier · custom」= **规则由使用方自定义的验证器**。
仓库里真正满足这条的是 `MultiDimScorer`：
    ① `dimensions=` —— 维度与权重**由调用方给**（不是写死的清单）
    ② `score_methods=` —— **每个维度的判定函数可注入**
       ⇒ 传进来的 callable 优先于内置的 `_score_<dim>`
⚗ `FactChecker` 的开关（check_citations / check_urls）是**硬编码的 4 个**、
⛔ 不是可扩展规则集 ⇒ 那才是「不是 custom」的反例。

⚠ **测的是真实现**（`agents/scorer.py`）的关键行为：
    维度权重之和必须为 1.0（容差 1e-6）⇒ 否则 ValueError
    维度没有对应方法 ⇒ 该维度 0.0，details 里带 "no scoring method"
    方法抛异常 ⇒ 该维度 0.0，details 里带 "error"（**不让异常冒出去**）
    `Score.score` 与 `MultiDimScore.overall` 都被夹到 [0,1]
⚠ **纯本地、无网络、无 LLM** ⇒ 任何环境都能跑。

⚠⚠⚠ **本文件与 `agents/tests/test_scorer.py` 的分工（别把重复当增量）**
那个文件是**主覆盖**（21 条，模块级单测，已存在）。
本文件是 **D-025 的规格可追溯入口**，其中**真正新增**的只有这几条：

| 本文件的断言 | 主覆盖里有没有 |
|---|---|
| `test_empty_dimensions_falls_back_to_defaults` | ❌ **没有** —— 空 dict 是 falsy ⇒ 回落到默认维度（不是「零维度」）|
| `test_custom_method_is_called_with_content_and_facts` | ❌ 没有 —— 注入函数的**调用契约**（两个位置参数）|
| `test_other_dimensions_survive_a_raising_one` | ❌ 没有 —— 一个维度炸了**不牵连**其它维度 |
| `test_custom_score_is_clamped_in_result` | ❌ 没有 —— 注入方法返回 >1 时**结果里**被夹到 1.0 |
| `test_weight_is_coerced_to_float` | ❌ 没有 |
| `test_details_defaults_to_empty_dict` | ❌ 没有 |
| `test_default_dimensions` | ⚠ 主覆盖只验权重**和**，没验**维度名清单** |

⚗ **其余断言与主覆盖重叠，是有意保留的** ——
规格文件要能独立读懂「D-025 到底测了什么」，
⛔ 而**不应当**把「本文件有 21 条」说成「新增 21 条覆盖」。
"""
from __future__ import annotations

import pytest

# ⚠ **直接导入**：import 失败要**响**（收集期报错），⛔ 不能静默 skip
# ⇒ 否则「模块改名 / 依赖缺失」会让整个文件**绿着但一条没跑**
# （本仓 `agents/tests/`、`tests/d5_per_spec/` 都是直接导入 —— 照它）
from agents.scorer import (
    DEFAULT_DIMENSIONS,
    MultiDimScore,
    MultiDimScorer,
    Score,
)

_HAS_SCORER = True  # 保留标记：各用例里的 `_skip()` 分支读起来统一


def _skip():
    pytest.skip("agents.scorer not available")


class TestScore:
    """Score 数据结构。"""

    def test_to_dict_shape(self):
        """to_dict() 的键齐全。"""
        if not _HAS_SCORER:
            _skip()
        d = Score(dimension="accuracy", score=0.8, weight=0.5).to_dict()
        for key in ("dimension", "score", "weight", "details"):
            assert key in d, f"to_dict() should have '{key}'"

    def test_score_is_clamped_to_unit_range(self):
        """⚠ `score` 被夹到 [0,1]（超过 1 会被拉回来）。"""
        if not _HAS_SCORER:
            _skip()
        assert Score(dimension="d", score=1.5, weight=0.5).score == 1.0
        assert Score(dimension="d", score=-0.5, weight=0.5).score == 0.0

    def test_weight_is_coerced_to_float(self):
        """weight 会被转成 float。"""
        if not _HAS_SCORER:
            _skip()
        assert isinstance(Score(dimension="d", score=0.5, weight=1).weight, float)

    def test_details_defaults_to_empty_dict(self):
        """details 默认空 dict（不是 None）。"""
        if not _HAS_SCORER:
            _skip()
        assert Score(dimension="d", score=0.5, weight=1.0).details == {}


class TestMultiDimScore:
    """MultiDimScore 汇总结构。"""

    def test_overall_is_clamped(self):
        """⚠ `overall` 也被夹到 [0,1]（直接构造时可越界）。"""
        if not _HAS_SCORER:
            _skip()
        s = MultiDimScore(overall=1.5, dimensions=[])
        assert s.overall == 1.0
        s2 = MultiDimScore(overall=-1.0, dimensions=[])
        assert s2.overall == 0.0

    def test_by_dimension_finds_score(self):
        """by_dimension() 按维度名取。"""
        if not _HAS_SCORER:
            _skip()
        sc = Score(dimension="accuracy", score=0.7, weight=1.0)
        m = MultiDimScore(overall=0.7, dimensions=[sc])
        assert m.by_dimension("accuracy") is sc

    def test_by_dimension_unknown_returns_none(self):
        """未知维度 ⇒ None（不是 KeyError）。"""
        if not _HAS_SCORER:
            _skip()
        m = MultiDimScore(overall=0.5, dimensions=[])
        assert m.by_dimension("nope") is None

    def test_to_dict_shape(self):
        """to_dict() 的键齐全。"""
        if not _HAS_SCORER:
            _skip()
        d = MultiDimScore(overall=0.5, dimensions=[]).to_dict()
        for key in ("overall", "dimensions", "metadata"):
            assert key in d, f"to_dict() should have '{key}'"


class TestScorerInit:
    """构造与权重校验。"""

    def test_default_dimensions(self):
        """默认 5 个维度（accuracy/completeness/consistency/verifiability/coherence）。"""
        if not _HAS_SCORER:
            _skip()
        s = MultiDimScorer()
        assert set(s.dimensions) == set(DEFAULT_DIMENSIONS)
        assert abs(sum(s.dimensions.values()) - 1.0) < 1e-6

    def test_weights_must_sum_to_one(self):
        """⚠ 权重之和 ≠ 1.0 ⇒ ValueError。"""
        if not _HAS_SCORER:
            _skip()
        with pytest.raises(ValueError):
            MultiDimScorer(dimensions={"a": 0.5, "b": 0.2})

    def test_custom_dimensions_accepted(self):
        """权重和为 1 的自定义维度被接受。"""
        if not _HAS_SCORER:
            _skip()
        s = MultiDimScorer(dimensions={"novelty": 0.6, "rigor": 0.4})
        assert set(s.dimensions) == {"novelty", "rigor"}

    def test_empty_dimensions_falls_back_to_defaults(self):
        """⚠ 传空 dict ⇒ **回落到默认维度**（不是「零维度」）。

        ⛔ 因为实现写的是 `dict(dimensions) if dimensions else dict(DEFAULT_DIMENSIONS)`
        ⇒ 空 dict 是 falsy ⇒ 走默认。
        """
        if not _HAS_SCORER:
            _skip()
        s = MultiDimScorer(dimensions={})
        assert set(s.dimensions) == set(DEFAULT_DIMENSIONS)


class TestScorerScoring:
    """score() 的行为。"""

    def test_no_facts_gives_full_marks(self):
        """⚠ 没有 facts ⇒ 每个默认维度都返回 1.0（**不是 0**）。"""
        if not _HAS_SCORER:
            _skip()
        r = MultiDimScorer().score(content="任意内容")
        assert r.overall == 1.0
        assert all(d.score == 1.0 for d in r.dimensions)

    def test_overall_is_weighted_sum(self):
        """overall = Σ score × weight。"""
        if not _HAS_SCORER:
            _skip()
        facts = [
            {"verdict": True, "covered": True, "contradiction": False, "source": "s"},
        ]
        r = MultiDimScorer().score(content="x", facts=facts)
        expected = sum(d.score * d.weight for d in r.dimensions)
        assert abs(r.overall - expected) < 1e-9

    def test_contradiction_lowers_consistency(self):
        """⚠ 有矛盾事实 ⇒ consistency 维度掉下来。"""
        if not _HAS_SCORER:
            _skip()
        clean = MultiDimScorer().score(content="x", facts=[
            {"verdict": True, "covered": True, "contradiction": False, "source": "s"}])
        dirty = MultiDimScorer().score(content="x", facts=[
            {"verdict": True, "covered": True, "contradiction": True, "source": "s"}])
        assert dirty.by_dimension("consistency").score < clean.by_dimension("consistency").score

    def test_custom_score_method_overrides_default(self):
        """⚠ 注入的 `score_methods` **优先于**内置实现。"""
        if not _HAS_SCORER:
            _skip()
        s = MultiDimScorer(score_methods={"accuracy": lambda content, facts: 0.25})
        r = s.score(content="x", facts=[])
        assert r.by_dimension("accuracy").score == 0.25

    def test_custom_method_is_called_with_content_and_facts(self):
        """注入的判定函数收到 (content, facts) 两个位置参数。"""
        if not _HAS_SCORER:
            _skip()
        seen = {}

        def probe(content, facts):
            seen["content"] = content
            seen["facts"] = facts
            return 1.0

        s = MultiDimScorer(score_methods={"accuracy": probe})
        s.score(content="内容A", facts=[{"verdict": True}])
        assert seen["content"] == "内容A"
        assert seen["facts"] == [{"verdict": True}]

    def test_dimension_without_method_scores_zero(self):
        """⚠ 自定义维度**没有对应方法** ⇒ 该维度 0.0，并说清原因。"""
        if not _HAS_SCORER:
            _skip()
        s = MultiDimScorer(dimensions={"novelty": 1.0})
        r = s.score(content="x", facts=[])
        d = r.by_dimension("novelty")
        assert d.score == 0.0
        assert "no scoring method" in d.details.get("warning", "")

    def test_raising_method_is_contained(self):
        """⚠ 判定函数抛异常 ⇒ 该维度 0.0 + error，**不冒出去**。"""
        if not _HAS_SCORER:
            _skip()

        def boom(content, facts):
            raise ValueError("炸了")

        s = MultiDimScorer(score_methods={"accuracy": boom})
        r = s.score(content="x", facts=[])
        d = r.by_dimension("accuracy")
        assert d.score == 0.0
        assert "炸了" in d.details.get("error", "")

    def test_other_dimensions_survive_a_raising_one(self):
        """⚠ 一个维度炸了 ⇒ **其它维度照常评分**（不整体失败）。"""
        if not _HAS_SCORER:
            _skip()

        def boom(content, facts):
            raise RuntimeError("x")

        s = MultiDimScorer(score_methods={"accuracy": boom})
        r = s.score(content="x", facts=[])
        assert r.by_dimension("completeness").score == 1.0

    def test_metadata_is_passthrough(self):
        """metadata 透传（默认空 dict）。"""
        if not _HAS_SCORER:
            _skip()
        r = MultiDimScorer().score(content="x", metadata={"src": "test"})
        assert r.metadata["src"] == "test"
        assert MultiDimScorer().score(content="x").metadata == {}

    def test_custom_score_is_clamped_in_result(self):
        """⚠ 注入的方法返回 >1 ⇒ 结果里被夹到 1.0。"""
        if not _HAS_SCORER:
            _skip()
        s = MultiDimScorer(score_methods={"accuracy": lambda content, facts: 3.0})
        r = s.score(content="x", facts=[])
        assert r.by_dimension("accuracy").score == 1.0
