"""D-029-1-reasoning-planning 测试用例。

测试目标：agents/plan_execute.py 的 PlanExecutor（Plan-Execute 计划执行）

⚠⚠ **本文件不接 LLM**：
`PlanExecutor.bind()` 不绑规划器时走 `_default_plan`（分析 → 核心 → 收尾 三步），
工具由 `register_tool` 注入本地函数 ⇒ 纯本地、可判、不依赖 ollama。

⚠ **测的是真实现**（`agents/plan_execute.py`）：
`_normalize_steps` 把规划器输出（dict / str / ExecutionStep）统一成 `ExecutionStep`，
其中 dict 的描述键是 `description` **或** `desc`，输入键是 `action_input` **或** `input`。

⚠⚠⚠ **本文件与 `agents/tests/test_plan_execute.py` 的分工（别把重复当增量）**
那个文件是**主覆盖**（已存在）⇒ **本文件与其重叠为主**。
⚗ 真正**新增**的是**规范化的四条别名规则**：
① `description` **或** `desc`（都认）；
② `action_input` **或** `input`（都认）；
③ **字符串**输入 ⇒ description 用它、action 固定 `execute`、input 空；
④ **非 list**（None / dict / 字符串）⇒ **空列表**（不抛异常）。
⚗ **其余断言与主覆盖重叠，是有意保留的** ——
规格文件要能独立读懂「D-029 到底测了什么」。
"""
from __future__ import annotations

import pytest

# ⚠ **直接导入**：import 失败要**响**（收集期报错），⛔ 不能静默 skip
# ⇒ 否则「模块改名 / 依赖缺失」会让整个文件**绿着但一条没跑**
# （本仓 `agents/tests/`、`tests/d5_per_spec/` 都是直接导入 —— 照它）
from agents.plan_execute import (
    ExecutionPlan,
    ExecutionStep,
    PlanExecutor,
    PlanStatus,
    PlanTrace,
)

_HAS_PLAN = True  # 保留标记：各用例里的 `_skip()` 分支读起来统一


class TestPlanStatus:
    """PlanStatus 枚举。"""

    def test_values(self):
        """枚举值（界面按它渲染）。"""
        if not _HAS_PLAN:
            pytest.skip("agents.plan_execute not available")
        assert PlanStatus.PENDING.value == "pending"
        assert PlanStatus.IN_PROGRESS.value == "in_progress"
        assert PlanStatus.COMPLETED.value == "completed"
        assert PlanStatus.FAILED.value == "failed"
        assert PlanStatus.CANCELLED.value == "cancelled"
        assert PlanStatus.SKIPPED.value == "skipped"


class TestExecutionStep:
    """ExecutionStep 数据结构。"""

    def test_defaults(self):
        """默认：status=PENDING、result/error None、attempts=0。"""
        if not _HAS_PLAN:
            pytest.skip("agents.plan_execute not available")
        s = ExecutionStep(step_id=1, description="做事", action="execute")
        assert s.step_id == 1
        assert s.description == "做事"
        assert s.action == "execute"
        assert s.action_input == {}
        assert s.status == PlanStatus.PENDING
        assert s.result is None
        assert s.error is None
        assert s.attempts == 0
        assert s.elapsed_ms == 0.0

    def test_to_dict_status_is_string(self):
        """to_dict() 把 status 转成字符串。"""
        if not _HAS_PLAN:
            pytest.skip("agents.plan_execute not available")
        s = ExecutionStep(step_id=1, description="d", action="a",
                          status=PlanStatus.COMPLETED)
        d = s.to_dict()
        assert d["status"] == "completed"
        assert isinstance(d["status"], str)


class TestExecutionPlan:
    """ExecutionPlan 数据结构。"""

    def test_defaults(self):
        """默认：steps 空、status=PENDING、current_step=0。"""
        if not _HAS_PLAN:
            pytest.skip("agents.plan_execute not available")
        p = ExecutionPlan(goal="目标")
        assert p.goal == "目标"
        assert p.steps == []
        assert p.status == PlanStatus.PENDING
        assert p.current_step == 0

    def test_to_dict_shape(self):
        """to_dict() 的键齐全，total_steps 是步数。"""
        if not _HAS_PLAN:
            pytest.skip("agents.plan_execute not available")
        p = ExecutionPlan(goal="g", steps=[
            ExecutionStep(step_id=1, description="a", action="execute"),
            ExecutionStep(step_id=2, description="b", action="execute"),
        ])
        d = p.to_dict()
        for key in ("goal", "status", "current_step", "total_steps",
                    "created_at", "updated_at", "steps"):
            assert key in d, f"to_dict() should have '{key}'"
        assert d["total_steps"] == 2
        assert len(d["steps"]) == 2


class TestPlanTrace:
    """PlanTrace 数据结构。"""

    def test_defaults(self):
        """默认：plan None、final_answer 空、finished_reason='completed'。"""
        if not _HAS_PLAN:
            pytest.skip("agents.plan_execute not available")
        t = PlanTrace(task="任务")
        assert t.task == "任务"
        assert t.plan is None
        assert t.final_answer == ""
        assert t.finished_reason == "completed"
        assert t.tools_used == []

    def test_to_dict_plan_may_be_none(self):
        """plan 为 None 时 to_dict() 给 None（不崩）。"""
        if not _HAS_PLAN:
            pytest.skip("agents.plan_execute not available")
        d = PlanTrace(task="t").to_dict()
        assert d["plan"] is None


class TestPlanExecutorInit:
    """构造与参数校验。"""

    def test_defaults(self):
        """默认：max_retries=2、step_timeout=30、continue_threshold=2。"""
        if not _HAS_PLAN:
            pytest.skip("agents.plan_execute not available")
        ex = PlanExecutor()
        assert ex.max_retries_per_step == 2
        assert ex.step_timeout == 30.0
        assert ex.continue_threshold == 2

    def test_negative_retries_raises(self):
        """max_retries < 0 ⇒ ValueError。"""
        if not _HAS_PLAN:
            pytest.skip("agents.plan_execute not available")
        with pytest.raises(ValueError):
            PlanExecutor(max_retries_per_step=-1)

    def test_zero_retries_allowed(self):
        """max_retries = 0 合法（不重试）。"""
        if not _HAS_PLAN:
            pytest.skip("agents.plan_execute not available")
        assert PlanExecutor(max_retries_per_step=0).max_retries_per_step == 0

    def test_non_positive_timeout_raises(self):
        """step_timeout <= 0 ⇒ ValueError。"""
        if not _HAS_PLAN:
            pytest.skip("agents.plan_execute not available")
        with pytest.raises(ValueError):
            PlanExecutor(step_timeout=0)
        with pytest.raises(ValueError):
            PlanExecutor(step_timeout=-1.0)

    def test_register_tool_is_chainable(self):
        """register_tool() 返回 self。"""
        if not _HAS_PLAN:
            pytest.skip("agents.plan_execute not available")
        ex = PlanExecutor()
        assert ex.register_tool("noop", lambda: "ok") is ex
        assert "noop" in ex._tools


class TestDefaultPlan:
    """_default_plan 的规则降级计划。"""

    @pytest.fixture
    def executor(self):
        if not _HAS_PLAN:
            pytest.skip("agents.plan_execute not available")
        return PlanExecutor()

    def test_three_steps(self, executor):
        """默认计划是三步。"""
        plan = executor._default_plan("找论文")
        assert len(plan.steps) == 3

    def test_goal_is_task(self, executor):
        """goal 就是任务原文。"""
        plan = executor._default_plan("找论文")
        assert plan.goal == "找论文"

    def test_step_actions(self, executor):
        """三步的动作依次是 analyze / execute / finalize。"""
        plan = executor._default_plan("找论文")
        assert [s.action for s in plan.steps] == ["analyze", "execute", "finalize"]

    def test_step_ids_are_sequential(self, executor):
        """step_id 从 1 递增。"""
        plan = executor._default_plan("找论文")
        assert [s.step_id for s in plan.steps] == [1, 2, 3]

    def test_initial_status_is_pending(self, executor):
        """新计划的状态是 PENDING。"""
        plan = executor._default_plan("找论文")
        assert plan.status == PlanStatus.PENDING
        assert all(s.status == PlanStatus.PENDING for s in plan.steps)


class TestNormalizeSteps:
    """_normalize_steps 的输入规范化。"""

    def test_non_list_returns_empty(self):
        """不是 list ⇒ 空列表（不抛）。"""
        if not _HAS_PLAN:
            pytest.skip("agents.plan_execute not available")
        assert PlanExecutor._normalize_steps(None) == []
        assert PlanExecutor._normalize_steps("not a list") == []
        assert PlanExecutor._normalize_steps({"a": 1}) == []

    def test_empty_list(self):
        """空 list ⇒ 空。"""
        if not _HAS_PLAN:
            pytest.skip("agents.plan_execute not available")
        assert PlanExecutor._normalize_steps([]) == []

    def test_dict_with_description(self):
        """dict 的 `description` 被采纳。"""
        if not _HAS_PLAN:
            pytest.skip("agents.plan_execute not available")
        out = PlanExecutor._normalize_steps([{"description": "做 A", "action": "tool_x"}])
        assert len(out) == 1
        assert out[0].description == "做 A"
        assert out[0].action == "tool_x"
        assert out[0].step_id == 1

    def test_dict_with_short_desc_key(self):
        """dict 的 `desc` 短键也被采纳。"""
        if not _HAS_PLAN:
            pytest.skip("agents.plan_execute not available")
        out = PlanExecutor._normalize_steps([{"desc": "做 B"}])
        assert out[0].description == "做 B"

    def test_dict_missing_description_gets_default(self):
        """dict 缺描述 ⇒ 兜底成「步骤 N」。"""
        if not _HAS_PLAN:
            pytest.skip("agents.plan_execute not available")
        out = PlanExecutor._normalize_steps([{"action": "x"}])
        assert out[0].description == "步骤 1"

    def test_dict_action_defaults_to_execute(self):
        """dict 缺 action ⇒ execute。"""
        if not _HAS_PLAN:
            pytest.skip("agents.plan_execute not available")
        out = PlanExecutor._normalize_steps([{"description": "d"}])
        assert out[0].action == "execute"

    def test_dict_input_aliases(self):
        """`action_input` 与 `input` 都被认。"""
        if not _HAS_PLAN:
            pytest.skip("agents.plan_execute not available")
        a = PlanExecutor._normalize_steps([{"description": "d", "action_input": {"k": 1}}])
        b = PlanExecutor._normalize_steps([{"description": "d", "input": {"k": 1}}])
        assert a[0].action_input == {"k": 1}
        assert b[0].action_input == {"k": 1}

    def test_string_becomes_execute_step(self):
        """字符串 ⇒ description + action=execute。"""
        if not _HAS_PLAN:
            pytest.skip("agents.plan_execute not available")
        out = PlanExecutor._normalize_steps(["第一步", "第二步"])
        assert len(out) == 2
        assert out[0].description == "第一步"
        assert out[0].action == "execute"
        assert out[1].step_id == 2

    def test_execution_step_passthrough(self):
        """已是 ExecutionStep ⇒ 原样保留（不重包装）。"""
        if not _HAS_PLAN:
            pytest.skip("agents.plan_execute not available")
        s = ExecutionStep(step_id=7, description="保留我", action="my_action")
        out = PlanExecutor._normalize_steps([s])
        assert out[0] is s
        assert out[0].step_id == 7

    def test_mixed_list_keeps_order(self):
        """混合输入按原顺序保留。"""
        if not _HAS_PLAN:
            pytest.skip("agents.plan_execute not available")
        out = PlanExecutor._normalize_steps([
            {"description": "一"},
            "二",
            ExecutionStep(step_id=3, description="三", action="a"),
        ])
        assert len(out) == 3
        assert out[0].description == "一"
        assert out[1].description == "二"
        assert out[2].step_id == 3


class TestStringify:
    """_stringify 的结果字符串化。"""

    def test_string_passthrough(self):
        """str 原样返回。"""
        if not _HAS_PLAN:
            pytest.skip("agents.plan_execute not available")
        assert PlanExecutor._stringify("hi") == "hi"

    def test_dict_becomes_json(self):
        """dict ⇒ JSON。"""
        if not _HAS_PLAN:
            pytest.skip("agents.plan_execute not available")
        out = PlanExecutor._stringify({"k": "v"})
        assert out.startswith("{")

    def test_other_becomes_str(self):
        """其它类型 ⇒ str()。"""
        if not _HAS_PLAN:
            pytest.skip("agents.plan_execute not available")
        assert PlanExecutor._stringify(7) == "7"


class TestGetPlanStatus:
    """get_plan_status / get_last_trace 在未跑过时的行为。"""

    def test_no_plan_yet_returns_none(self):
        """没跑过 ⇒ None（不编一个空计划）。"""
        if not _HAS_PLAN:
            pytest.skip("agents.plan_execute not available")
        ex = PlanExecutor()
        assert ex.get_plan_status() is None

    def test_no_trace_yet_returns_none(self):
        """没跑过 ⇒ None。"""
        if not _HAS_PLAN:
            pytest.skip("agents.plan_execute not available")
        ex = PlanExecutor()
        assert ex.get_last_trace() is None
