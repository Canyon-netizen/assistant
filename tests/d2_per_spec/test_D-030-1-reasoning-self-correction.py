"""D-030-1-reasoning-self-correction 测试用例。

测试目标：agents/self_reflection.py 的 SelfReflector（自我反思与自我修正）

⚠⚠ **本文件不接 LLM**：
`SelfReflector` 的默认评估器（`_default_evaluate`）是**纯规则**，
默认改进（`_default_improvements` / `_default_apply`）也是纯本地 ⇒ 不依赖 ollama。

⚠ **测的是真实现**（`agents/self_reflection.py`）判定阶梯：
    空输出 → FAILED(0.0)
    含错误关键词 → FAILED(0.2)      ← **无论多长**
    过短(<min_output_length) → NEEDS_IMPROVEMENT(0.4)
    长度 < 2×下限 → GOOD(0.75)
    否则 → EXCELLENT(0.9)

⚠⚠⚠ **本文件与 `agents/tests/test_self_reflection.py` 的分工（别把重复当增量）**
那个文件是**主覆盖**（已存在）⇒ **本文件与其重叠为主**。
⚗ 真正**新增**的是**判定阶梯的五个档位与它们的顺序**：
① 空输出 → FAILED(0.0)；② 命中失败关键词 → FAILED(0.2)
   —— ⚠ **这一档压过长度**（再长也救不回来）；
③ 过短（< `min_output_length`，默认 10）→ NEEDS_IMPROVEMENT(0.4)；
④ 长度 < 2×下限 → GOOD(0.75)；⑤ 其余 → EXCELLENT(0.9)。
⚖ 关键词匹配**忽略大小写**（实现先 `lower()`）。
⚗ **其余断言与主覆盖重叠，是有意保留的** ——
规格文件要能独立读懂「D-030 到底测了什么」。
"""
from __future__ import annotations

import pytest

# ⚠ **直接导入**：import 失败要**响**（收集期报错），⛔ 不能静默 skip
# ⇒ 否则「模块改名 / 依赖缺失」会让整个文件**绿着但一条没跑**
# （本仓 `agents/tests/`、`tests/d5_per_spec/` 都是直接导入 —— 照它）
from agents.self_reflection import (
    ReflectionQuality,
    ReflectionResult,
    SelfReflector,
)

_HAS_REFLECT = True  # 保留标记：各用例里的 `_skip()` 分支读起来统一


class TestReflectionQuality:
    """ReflectionQuality 枚举。"""

    def test_values(self):
        """枚举值（界面按它渲染）。"""
        if not _HAS_REFLECT:
            pytest.skip("agents.self_reflection not available")
        assert ReflectionQuality.EXCELLENT.value == "excellent"
        assert ReflectionQuality.GOOD.value == "good"
        assert ReflectionQuality.NEEDS_IMPROVEMENT.value == "needs_improvement"
        assert ReflectionQuality.FAILED.value == "failed"


class TestReflectionResult:
    """ReflectionResult 数据结构。"""

    def test_defaults(self):
        """默认：issues/improvements 空、revised_output None、confidence 0。"""
        if not _HAS_REFLECT:
            pytest.skip("agents.self_reflection not available")
        r = ReflectionResult(quality=ReflectionQuality.GOOD)
        assert r.quality == ReflectionQuality.GOOD
        assert r.issues == []
        assert r.improvements == []
        assert r.revised_output is None
        assert r.confidence == 0.0
        assert r.iteration == 0

    def test_to_dict_quality_is_string(self):
        """to_dict() 把 quality 转成字符串。"""
        if not _HAS_REFLECT:
            pytest.skip("agents.self_reflection not available")
        d = ReflectionResult(quality=ReflectionQuality.FAILED).to_dict()
        assert d["quality"] == "failed"
        assert isinstance(d["quality"], str)

    def test_passed_property(self):
        """passed：GOOD 及以上算通过，NEEDS_IMPROVEMENT/FAILED 不算。"""
        if not _HAS_REFLECT:
            pytest.skip("agents.self_reflection not available")
        assert ReflectionResult(quality=ReflectionQuality.GOOD).passed is True
        assert ReflectionResult(quality=ReflectionQuality.EXCELLENT).passed is True
        assert ReflectionResult(
            quality=ReflectionQuality.NEEDS_IMPROVEMENT).passed is False
        assert ReflectionResult(quality=ReflectionQuality.FAILED).passed is False


class TestSelfReflectorInit:
    """构造与参数校验。"""

    def test_defaults(self):
        """默认：max_iterations=3、threshold=0.7、min_output_length=10。"""
        if not _HAS_REFLECT:
            pytest.skip("agents.self_reflection not available")
        r = SelfReflector()
        assert r.max_iterations == 3
        assert r.quality_threshold == 0.7
        assert r.min_output_length == 10

    def test_max_iterations_zero_raises(self):
        """max_iterations < 1 ⇒ ValueError。"""
        if not _HAS_REFLECT:
            pytest.skip("agents.self_reflection not available")
        with pytest.raises(ValueError):
            SelfReflector(max_iterations=0)

    def test_threshold_out_of_range_raises(self):
        """threshold 不在 [0,1] ⇒ ValueError。"""
        if not _HAS_REFLECT:
            pytest.skip("agents.self_reflection not available")
        with pytest.raises(ValueError):
            SelfReflector(quality_threshold=1.5)
        with pytest.raises(ValueError):
            SelfReflector(quality_threshold=-0.1)

    def test_custom_fail_keywords(self):
        """自定义失败关键词覆盖默认。"""
        if not _HAS_REFLECT:
            pytest.skip("agents.self_reflection not available")
        r = SelfReflector(fail_keywords=("BOOM",))
        assert r.fail_keywords == ("BOOM",)

    def test_history_starts_empty(self):
        """反思历史初始为空。"""
        if not _HAS_REFLECT:
            pytest.skip("agents.self_reflection not available")
        r = SelfReflector()
        assert r.get_reflection_history() == []
        assert r.get_last_result() is None

    def test_reset_history_clears(self):
        """reset_history() 清空历史。"""
        if not _HAS_REFLECT:
            pytest.skip("agents.self_reflection not available")
        r = SelfReflector()
        r._reflection_history.append(
            ReflectionResult(quality=ReflectionQuality.GOOD))
        assert len(r.get_reflection_history()) == 1
        r.reset_history()
        assert r.get_reflection_history() == []


class TestDefaultEvaluate:
    """_default_evaluate 的判定阶梯。"""

    @pytest.fixture
    def reflector(self):
        if not _HAS_REFLECT:
            pytest.skip("agents.self_reflection not available")
        return SelfReflector()

    def _eval(self, reflector, output):
        return reflector._default_evaluate("任务", output, {})

    def test_empty_output_is_failed(self, reflector):
        """空输出 ⇒ FAILED + 明确 issue。"""
        r = self._eval(reflector, "")
        assert r.quality == ReflectionQuality.FAILED
        assert r.confidence == 0.0
        assert r.issues, "empty output should report an issue"

    def test_whitespace_only_is_failed(self, reflector):
        """只有空白 ⇒ 也是 FAILED（先 strip）。"""
        r = self._eval(reflector, "   \n  ")
        assert r.quality == ReflectionQuality.FAILED

    def test_error_keyword_is_failed(self, reflector):
        """含错误关键词 ⇒ FAILED。"""
        r = self._eval(reflector, "这里出现了 Error 需要排查")
        assert r.quality == ReflectionQuality.FAILED
        assert r.confidence == 0.2

    def test_error_keyword_wins_over_long_output(self, reflector):
        """⚠ 含错误词 ⇒ FAILED，**无论多长**（长度好也救不回来）。"""
        long_ok = "这是一段很长很长很长很长很长很长很长很长很长很长很长很长很长很长很长的输出内容没有任何问题"
        assert len(long_ok) > 20

        r = self._eval(reflector, long_ok + " 但是有 error")
        assert r.quality == ReflectionQuality.FAILED, "error keyword must dominate"

    def test_too_short_needs_improvement(self, reflector):
        """过短（<10 字）⇒ NEEDS_IMPROVEMENT。"""
        r = self._eval(reflector, "短")
        assert r.quality == ReflectionQuality.NEEDS_IMPROVEMENT
        assert r.confidence == 0.4

    def test_medium_length_is_good(self, reflector):
        """长度在 [10, 20) ⇒ GOOD。"""
        r = self._eval(reflector, "0123456789")   # 正好 10 字
        assert r.quality == ReflectionQuality.GOOD
        assert r.confidence == 0.75

    def test_long_output_is_excellent(self, reflector):
        """长度 ≥ 20 ⇒ EXCELLENT。"""
        r = self._eval(reflector, "0123456789" * 3)   # 30 字
        assert r.quality == ReflectionQuality.EXCELLENT
        assert r.confidence == 0.9

    def test_error_keyword_matched_case_insensitively(self, reflector):
        """失败关键词匹配**忽略大小写**（实现里 lower() 过）。"""
        r = self._eval(reflector, "有 ERROR 在这里")
        assert r.quality == ReflectionQuality.FAILED

    def test_chinese_fail_keyword(self, reflector):
        """中文失败关键词也认（"失败"/"错误"）。"""
        assert self._eval(reflector, "执行失败").quality == ReflectionQuality.FAILED
        assert self._eval(reflector, "出现错误").quality == ReflectionQuality.FAILED

    def test_length_threshold_is_configurable(self):
        """min_output_length 可配 ⇒ 判定跟着变。"""
        if not _HAS_REFLECT:
            pytest.skip("agents.self_reflection not available")
        r = SelfReflector(min_output_length=100)
        out = r._default_evaluate("任务", "短输出", {})
        assert out.quality == ReflectionQuality.NEEDS_IMPROVEMENT

    def test_issues_are_reported(self, reflector):
        """有问题时 issues 非空且说清原因。"""
        r = self._eval(reflector, "有 error")
        assert r.issues
        assert any("error" in i for i in r.issues)


class TestDefaultImprovements:
    """_default_improvements 的建议生成。"""

    def test_no_issues_gives_generic_suggestions(self):
        """没 issue ⇒ 给通用建议（不空着）。"""
        if not _HAS_REFLECT:
            pytest.skip("agents.self_reflection not available")
        out = SelfReflector._default_improvements([])
        assert out, "should still suggest something"
        assert len(out) >= 1

    def test_each_issue_becomes_a_fix_suggestion(self):
        """每个 issue ⇒ 一条「修复: ...」建议。"""
        if not _HAS_REFLECT:
            pytest.skip("agents.self_reflection not available")
        issues = ["输出为空", "输出过短"]
        out = SelfReflector._default_improvements(issues)
        assert any("输出为空" in s for s in out)
        assert any("输出过短" in s for s in out)

    def test_extra_suggestion_appended(self):
        """末尾追加一条通用建议。"""
        if not _HAS_REFLECT:
            pytest.skip("agents.self_reflection not available")
        out = SelfReflector._default_improvements(["x"])
        assert len(out) >= 2


class TestDefaultApply:
    """_default_apply 的修订输出。"""

    def test_no_improvements_returns_output_unchanged(self):
        """没建议 ⇒ 原样返回（不追加噪音）。"""
        if not _HAS_REFLECT:
            pytest.skip("agents.self_reflection not available")
        assert SelfReflector._default_apply("任务", "原输出", []) == "原输出"

    def test_with_improvements_marks_them(self):
        """有建议 ⇒ 追加标记块，且**保留原内容**。"""
        if not _HAS_REFLECT:
            pytest.skip("agents.self_reflection not available")
        out = SelfReflector._default_apply("任务", "原输出", ["改进一", "改进二"])
        assert "原输出" in out, "original output must be preserved"
        assert "改进一" in out
        assert "本次反思已记录 2 项改进" in out

    def test_at_most_three_markers(self):
        """标记只取前 3 条（改进再多也不刷屏）。"""
        if not _HAS_REFLECT:
            pytest.skip("agents.self_reflection not available")
        many = [f"改进{i}" for i in range(10)]
        out = SelfReflector._default_apply("任务", "原输出", many)
        assert "改进0" in out
        assert "改进3" not in out, "only first 3 improvements should be marked"
