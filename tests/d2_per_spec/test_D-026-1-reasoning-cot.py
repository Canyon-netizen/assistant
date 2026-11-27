"""D-026-1-reasoning-cot 测试用例。

测试目标：agents/cot.py 的 CoTReasoner（Chain of Thought 推理链）

⚠⚠ **本文件不接 LLM**：
`CoTReasoner.bind()` 不绑生成器时走**规则降级**（`_fallback_thought`）⇒
纯本地、可判、不依赖 ollama 在不在。
⚗ 断言的是**规则行为**（分类优先级、降级文本、动作抽取），
⛔ 不是「LLM 回答得好不好」。

⚠ **测的是真实现**（`agents/cot.py`）：
`_classify_kind` 的优先级是「结论 > 动作 > 分析 > 计划」，
且 **step_id 只在无法判定时兜底**（第 1 步 → ANALYZE；第 max_steps 步 → CONCLUDE）。

⚠⚠⚠ **本文件与 `agents/tests/test_cot.py` 的分工（别把重复当增量）**
那个文件是**主覆盖**（已存在）⇒ **本文件与其重叠为主**。
⚗ 真正**新增**的是**判定阶梯的边界值**与**优先级**：
① `_classify_kind` 的**优先级次序**（结论 > 动作 > 分析 > 计划）——
   ⚠ 一句话里同时含结论词与动作词时**必须**判 CONCLUDE；
② **兜底路径**（step_id == 1 → ANALYZE；step_id == max_steps → CONCLUDE；
   中间步 → PLAN）—— ⚠ **优先级全命中后才轮到 step_id 兜底**；
③ `_fallback_thought` 的**三段文案**（首步 / 末步 / 中间步）。
⚗ **其余断言与主覆盖重叠，是有意保留的** ——
规格文件要能独立读懂「D-026 到底测了什么」。
"""
from __future__ import annotations

import pytest

# ⚠ **直接导入**：import 失败要**响**（收集期报错），⛔ 不能静默 skip
# ⇒ 否则「模块改名 / 依赖缺失」会让整个文件**绿着但一条没跑**
# （本仓 `agents/tests/`、`tests/d5_per_spec/` 都是直接导入 —— 照它）
from agents.cot import (
    CoTReasoner,
    ReasoningTrace,
    StepKind,
    ThoughtStep,
)

_HAS_COT = True  # 保留标记：各用例里的 `_skip()` 分支读起来统一


class TestStepKind:
    """StepKind 枚举。"""

    def test_values_are_stable(self):
        """枚举值是接口的一部分（前端按它渲染）。"""
        if not _HAS_COT:
            pytest.skip("agents.cot not available")
        assert StepKind.ANALYZE.value == "analyze"
        assert StepKind.PLAN.value == "plan"
        assert StepKind.ACT.value == "act"
        assert StepKind.OBSERVE.value == "observe"
        assert StepKind.REFLECT.value == "reflect"
        assert StepKind.CONCLUDE.value == "conclude"


class TestThoughtStep:
    """ThoughtStep 数据结构。"""

    def test_defaults(self):
        """默认字段：kind=ANALYZE、action/observation/confidence=None、elapsed=0。"""
        if not _HAS_COT:
            pytest.skip("agents.cot not available")
        s = ThoughtStep(step_id=1, thought="想一下")
        assert s.step_id == 1
        assert s.thought == "想一下"
        assert s.kind == StepKind.ANALYZE
        assert s.action is None
        assert s.observation is None
        assert s.confidence is None
        assert s.elapsed_ms == 0.0
        assert s.metadata == {}

    def test_to_dict_kind_is_string(self):
        """to_dict() 把 kind 转成字符串（JSON 友好）。"""
        if not _HAS_COT:
            pytest.skip("agents.cot not available")
        s = ThoughtStep(step_id=2, thought="x", kind=StepKind.ACT)
        d = s.to_dict()
        assert d["kind"] == "act"
        assert isinstance(d["kind"], str), "kind must be a plain string in to_dict"


class TestReasoningTrace:
    """ReasoningTrace 数据结构。"""

    def test_defaults(self):
        """默认：steps 空、answer None、finished_reason='max_steps'、used_llm=False。"""
        if not _HAS_COT:
            pytest.skip("agents.cot not available")
        t = ReasoningTrace(query="问题")
        assert t.query == "问题"
        assert t.steps == []
        assert t.answer is None
        assert t.finished_reason == "max_steps"
        assert t.total_elapsed_ms == 0.0
        assert t.used_llm is False
        assert t.used_skills == []

    def test_to_dict_shape(self):
        """to_dict() 的键齐全，steps 逐个转 dict。"""
        if not _HAS_COT:
            pytest.skip("agents.cot not available")
        t = ReasoningTrace(query="q", steps=[ThoughtStep(step_id=1, thought="a")])
        d = t.to_dict()
        for key in ("query", "steps", "answer", "finished_reason",
                    "total_elapsed_ms", "used_llm", "used_skills"):
            assert key in d, f"to_dict() should have '{key}'"
        assert d["steps"][0]["thought"] == "a"


class TestCoTReasonerInit:
    """构造与参数校验。"""

    def test_default_max_steps(self):
        """默认 max_steps=8。"""
        if not _HAS_COT:
            pytest.skip("agents.cot not available")
        assert CoTReasoner().max_steps == 8

    def test_max_steps_zero_raises(self):
        """max_steps < 1 ⇒ ValueError（不是静默跑 0 步）。"""
        if not _HAS_COT:
            pytest.skip("agents.cot not available")
        with pytest.raises(ValueError):
            CoTReasoner(max_steps=0)

    def test_max_steps_negative_raises(self):
        """负数同样拒绝。"""
        if not _HAS_COT:
            pytest.skip("agents.cot not available")
        with pytest.raises(ValueError):
            CoTReasoner(max_steps=-1)

    def test_custom_keywords_override(self):
        """自定义关键词覆盖默认。"""
        if not _HAS_COT:
            pytest.skip("agents.cot not available")
        r = CoTReasoner(conclusion_keywords=("DONE",), action_keywords=("GO",))
        assert r.conclusion_keywords == ("DONE",)
        assert r.action_keywords == ("GO",)

    def test_bind_is_chainable(self):
        """bind() 返回 self（支持链式）。"""
        if not _HAS_COT:
            pytest.skip("agents.cot not available")
        r = CoTReasoner()
        assert r.bind(generate_thought=lambda c, q, i: "t") is r


class TestClassifyKind:
    """_classify_kind 的分类优先级。"""

    @pytest.fixture
    def reasoner(self):
        if not _HAS_COT:
            pytest.skip("agents.cot not available")
        return CoTReasoner(max_steps=4)

    def test_conclusion_wins_over_action(self, reasoner):
        """同时含结论词与动作词 ⇒ **结论优先**。"""
        # "综上" 是结论词，"搜索" 是动作词
        assert reasoner._classify_kind("综上，需要搜索更多资料", 2) == StepKind.CONCLUDE

    def test_action_keyword_gives_act(self, reasoner):
        """只含动作词 ⇒ ACT（即便 step_id==1）。"""
        assert reasoner._classify_kind("我需要搜索一下", 1) == StepKind.ACT

    def test_first_step_defaults_to_analyze(self, reasoner):
        """第 1 步且无关键词 ⇒ ANALYZE。"""
        assert reasoner._classify_kind("随便想想", 1) == StepKind.ANALYZE

    def test_last_step_defaults_to_conclude(self, reasoner):
        """第 max_steps 步且无关键词 ⇒ CONCLUDE。"""
        assert reasoner._classify_kind("随便想想", reasoner.max_steps) == StepKind.CONCLUDE

    def test_middle_step_defaults_to_plan(self, reasoner):
        """中间步且无关键词 ⇒ PLAN。"""
        assert reasoner._classify_kind("随便想想", 2) == StepKind.PLAN

    def test_conclusion_keyword_alone(self, reasoner):
        """结论词单独出现即 CONCLUDE（不受 step_id 影响）。"""
        assert reasoner._classify_kind("所以答案是 42", 1) == StepKind.CONCLUDE
        assert reasoner._classify_kind("所以答案是 42", 3) == StepKind.CONCLUDE


class TestFallbackThought:
    """_fallback_thought 的规则降级文本。"""

    @pytest.fixture
    def reasoner(self):
        if not _HAS_COT:
            pytest.skip("agents.cot not available")
        return CoTReasoner(max_steps=4)

    def test_first_step_mentions_query(self, reasoner):
        """第 1 步的降级文本含原问题。"""
        out = reasoner._fallback_thought("什么是 DPR", 1)
        assert "什么是 DPR" in out
        assert "分析" in out

    def test_last_step_is_conclusion(self, reasoner):
        """第 max_steps 步的降级文本是结论语气。"""
        out = reasoner._fallback_thought("什么是 DPR", reasoner.max_steps)
        assert "综上" in out or "结论" in out

    def test_middle_step_is_generic(self, reasoner):
        """中间步的降级文本是通用推进语。"""
        out = reasoner._fallback_thought("什么是 DPR", 2)
        assert "进一步推理" in out


class TestPlanAction:
    """_plan_action 的 skill 抽取。"""

    @pytest.fixture
    def reasoner(self):
        if not _HAS_COT:
            pytest.skip("agents.cot not available")
        return CoTReasoner()

    def test_arxiv_keyword_maps_to_arxiv_search(self, reasoner):
        """含「论文/文献/搜索/arxiv」⇒ arxiv_search。"""
        for text in ("我需要找论文", "查一下文献", "搜索相关工作", "看看 arxiv 上有什么"):
            action = reasoner._plan_action(text)
            assert action is not None, f"expected an action for {text!r}"
            assert "arxiv_search" in action, f"got {action!r}"

    def test_github_keyword_maps_to_github_search(self, reasoner):
        """含「github/代码/仓库/复现」⇒ github_search。"""
        action = reasoner._plan_action("去 github 找代码仓库")
        assert action is not None
        assert "github_search" in action

    def test_citation_keyword_maps_to_citation_network(self, reasoner):
        """含「引用/网络」⇒ citation_network。"""
        action = reasoner._plan_action("查一下引用网络")
        assert action is not None
        assert "citation_network" in action

    def test_no_keyword_gives_none(self, reasoner):
        """无匹配 ⇒ None（不硬编一个动作）。"""
        assert reasoner._plan_action("随便聊聊") is None

    def test_action_format(self, reasoner):
        """动作格式是 `skill:<name>.query='...'`。"""
        action = reasoner._plan_action("搜索论文")
        assert action is not None
        assert action.startswith("skill:")
        assert ".query=" in action


class TestConclusionHelpers:
    """_is_conclusion / _extract_answer / _finalize_answer。"""

    @pytest.fixture
    def reasoner(self):
        if not _HAS_COT:
            pytest.skip("agents.cot not available")
        return CoTReasoner()

    def test_is_conclusion_true(self, reasoner):
        """含结论词 ⇒ True。"""
        assert reasoner._is_conclusion("综上，这是答案") is True

    def test_is_conclusion_false(self, reasoner):
        """不含结论词 ⇒ False。"""
        assert reasoner._is_conclusion("随便说说") is False

    def test_extract_answer_returns_thought(self, reasoner):
        """_extract_answer 原样返回 thought。"""
        assert reasoner._extract_answer("答案是 42") == "答案是 42"

    def test_finalize_answer_empty_trace(self, reasoner):
        """空 trace ⇒ 空答案（不编一个）。"""
        assert reasoner._finalize_answer(ReasoningTrace(query="q")) == ""

    def test_finalize_answer_mentions_step_count(self, reasoner):
        """答案里带步数与最后一步的思考。"""
        trace = ReasoningTrace(query="q", steps=[
            ThoughtStep(step_id=1, thought="第一步"),
            ThoughtStep(step_id=2, thought="第二步"),
        ])
        out = reasoner._finalize_answer(trace)
        assert "2" in out
        assert "第二步" in out
