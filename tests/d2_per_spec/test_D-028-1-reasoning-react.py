"""D-028-1-reasoning-react 测试用例。

测试目标：agents/react.py 的 ReActLoop（Reason + Act 循环）

⚠⚠ **本文件不接 LLM**：
`ReActLoop.bind()` 不绑推理函数时走**规则降级**（`_fallback_reason`），
工具也由 `register_tool` 注入本地函数 ⇒ 纯本地、可判、不依赖 ollama。

⚠ **测的是真实现**（`agents/react.py`）：
- `_extract_action` 支持四种形态：JSON 花括号 / kv 风格 / 无参数 / 中文「行动：」「动作：」
- `_parse_kv_args` 的值类型推断：int / float / bool / 引号串 / 原样字符串
- `_evaluate_result` 的优先级：**failure 先判**（failure > success > needs_more）

⚠⚠⚠ **本文件与 `agents/tests/test_react.py` 的分工（别把重复当增量）**
那个文件是**主覆盖**（已存在）⇒ **本文件与其重叠为主**。
⚗ 真正**新增**的是**解析层的三条边界**：
① **四种 action 形态**（JSON 花括号 / kv 风格 / 无参数 / 中文「行动:」「动作:」）
   —— ⚠ 其中**中文形态只认半角冒号**（实现只 `replace("行动:", ...)`，
   ⛔ 而它自己的 docstring 写的是**全角**「行动：」⇒ **文档承诺的形态不工作**，
   ✅ 本文件用 `test_fullwidth_chinese_colon_is_not_normalized` **钉住当前真实行为**）；
② **JSON 坏了要退回 kv 解析**（不是抛异常、也不是返回 None）；
③ **工具名必须是标识符**（`Action: 123bad` 抽不出动作）。
⚗ **其余断言与主覆盖重叠，是有意保留的** ——
规格文件要能独立读懂「D-028 到底测了什么」。
"""
from __future__ import annotations

import pytest

# ⚠ **直接导入**：import 失败要**响**（收集期报错），⛔ 不能静默 skip
# ⇒ 否则「模块改名 / 依赖缺失」会让整个文件**绿着但一条没跑**
# （本仓 `agents/tests/`、`tests/d5_per_spec/` 都是直接导入 —— 照它）
from agents.react import (
    ActionResult,
    ReActLoop,
    ReActStep,
    ReActTrace,
)

_HAS_REACT = True  # 保留标记：各用例里的 `_skip()` 分支读起来统一


class TestActionResult:
    """ActionResult 枚举。"""

    def test_values(self):
        """枚举值（接口的一部分）。"""
        if not _HAS_REACT:
            pytest.skip("agents.react not available")
        assert ActionResult.SUCCESS.value == "success"
        assert ActionResult.FAILURE.value == "failure"
        assert ActionResult.NEED_MORE.value == "needs_more"


class TestReActStep:
    """ReActStep 数据结构。"""

    def test_defaults(self):
        """默认：action None、input 空、result=NEED_MORE。"""
        if not _HAS_REACT:
            pytest.skip("agents.react not available")
        s = ReActStep(step_id=1, thought="想")
        assert s.step_id == 1
        assert s.action is None
        assert s.action_input == {}
        assert s.observation is None
        assert s.result == ActionResult.NEED_MORE
        assert s.elapsed_ms == 0.0

    def test_to_dict_result_is_string(self):
        """to_dict() 把 result 转成字符串。"""
        if not _HAS_REACT:
            pytest.skip("agents.react not available")
        s = ReActStep(step_id=1, thought="x", result=ActionResult.SUCCESS)
        d = s.to_dict()
        assert d["result"] == "success"
        assert isinstance(d["result"], str)


class TestReActTrace:
    """ReActTrace 数据结构。"""

    def test_defaults(self):
        """默认：steps 空、final_answer 空、finished_reason='max_iterations'。"""
        if not _HAS_REACT:
            pytest.skip("agents.react not available")
        t = ReActTrace(task="任务")
        assert t.task == "任务"
        assert t.steps == []
        assert t.final_answer == ""
        assert t.finished_reason == "max_iterations"
        assert t.tools_used == []

    def test_to_dict_shape(self):
        """to_dict() 的键齐全。"""
        if not _HAS_REACT:
            pytest.skip("agents.react not available")
        d = ReActTrace(task="t").to_dict()
        for key in ("task", "steps", "final_answer", "finished_reason",
                    "total_elapsed_ms", "tools_used"):
            assert key in d, f"to_dict() should have '{key}'"


class TestReActLoopInit:
    """构造与参数校验。"""

    def test_default_max_iterations(self):
        """默认 max_iterations=8。"""
        if not _HAS_REACT:
            pytest.skip("agents.react not available")
        assert ReActLoop().max_iterations == 8

    def test_max_iterations_zero_raises(self):
        """max_iterations < 1 ⇒ ValueError。"""
        if not _HAS_REACT:
            pytest.skip("agents.react not available")
        with pytest.raises(ValueError):
            ReActLoop(max_iterations=0)

    def test_custom_keywords_override(self):
        """自定义关键词覆盖默认。"""
        if not _HAS_REACT:
            pytest.skip("agents.react not available")
        loop = ReActLoop(success_keywords=("OK",), failure_keywords=("BAD",),
                         stop_keywords=("HALT",))
        assert loop.success_keywords == ("OK",)
        assert loop.failure_keywords == ("BAD",)
        assert loop.stop_keywords == ("HALT",)

    def test_register_tool_is_chainable(self):
        """register_tool() 返回 self（支持链式）。"""
        if not _HAS_REACT:
            pytest.skip("agents.react not available")
        loop = ReActLoop()
        assert loop.register_tool("noop", lambda: "ok") is loop
        assert "noop" in loop.tools


class TestExtractAction:
    """_extract_action 的四种形态。"""

    @pytest.fixture
    def loop(self):
        if not _HAS_REACT:
            pytest.skip("agents.react not available")
        return ReActLoop()

    def test_no_action_returns_none(self, loop):
        """没有 Action ⇒ None。"""
        assert loop._extract_action("我只是想了想") is None

    def test_plain_action_no_args(self, loop):
        """`Action: tool_name` ⇒ 空 input。"""
        got = loop._extract_action("Action: search")
        assert got == {"name": "search", "input": {}}

    def test_json_style_action(self, loop):
        """`Action: tool {"k": "v"}` ⇒ JSON 解析。"""
        got = loop._extract_action('Action: search {"query": "DPR", "limit": 5}')
        assert got is not None
        assert got["name"] == "search"
        assert got["input"]["query"] == "DPR"
        assert got["input"]["limit"] == 5

    def test_kv_style_action(self, loop):
        """`Action: tool k=v` ⇒ kv 解析。"""
        got = loop._extract_action("Action: search query=DPR")
        assert got is not None
        assert got["name"] == "search"
        assert got["input"]["query"] == "DPR"

    def test_chinese_colon_is_normalized(self, loop):
        """中文「行动:」「动作:」（**半角冒号**）被归一化成 Action:。"""
        for text in ("行动:search query=x", "动作:search query=x"):
            got = loop._extract_action(text)
            assert got is not None, f"expected an action for {text!r}"
            assert got["name"] == "search"

    def test_fullwidth_chinese_colon_is_not_normalized(self, loop):
        """⚠⚠ **全角冒号（：）不被归一化** ⇒ 抽不出动作。

        ⚠⚠ **这是生产代码的 docstring 与实现不符**：
        `agents/react.py::_extract_action` 的 docstring 写的是
            「中文 "行动：search {...}" / "动作：..."」（**全角**）
        而实现只做 `thought.replace("行动:", ...)` / `replace("动作:", ...)`
        （**半角**）⇒ **文档承诺的形态其实不工作**。

        ⚗ 本条**钉住当前真实行为**（不是「钉住 bug」）：
        将来若把全角也纳入归一化，**这条会红** ⇒ 那正是要改的时候，
        同时也提醒改的人**顺手把 docstring 对齐**。
        """
        for text in ("行动：search query=x", "动作：search query=x"):
            assert loop._extract_action(text) is None, (
                "full-width colon is currently NOT normalized; "
                "if this now passes, the docstring should be updated too"
            )

    def test_broken_json_falls_back_to_kv(self, loop):
        """JSON 坏了 ⇒ 退回 kv 解析（不是抛异常）。"""
        got = loop._extract_action('Action: search {"broken": ')
        assert got is not None
        assert got["name"] == "search"

    def test_action_name_must_be_identifier(self, loop):
        """工具名不是标识符 ⇒ 不抽（正则要求字母/下划线开头）。"""
        assert loop._extract_action("Action: 123bad") is None


class TestParseKvArgs:
    """_parse_kv_args 的值类型推断。"""

    def test_int_value(self):
        """裸数字 ⇒ int。"""
        got = ReActLoop._parse_kv_args("n=42")
        assert got["n"] == 42
        assert isinstance(got["n"], int)

    def test_float_value(self):
        """带小数 ⇒ float。"""
        got = ReActLoop._parse_kv_args("x=3.14")
        assert got["x"] == 3.14
        assert isinstance(got["x"], float)

    def test_bool_true(self):
        """true/false ⇒ bool。"""
        assert ReActLoop._parse_kv_args("flag=true")["flag"] is True
        assert ReActLoop._parse_kv_args("flag=false")["flag"] is False

    def test_double_quoted_string(self):
        """双引号串去引号（可含空格）。"""
        got = ReActLoop._parse_kv_args('q="hello world"')
        assert got["q"] == "hello world"

    def test_single_quoted_string(self):
        """单引号串去引号。"""
        got = ReActLoop._parse_kv_args("q='hi there'")
        assert got["q"] == "hi there"

    def test_plain_string_value(self):
        """非数字非布尔的裸值 ⇒ 原样字符串。"""
        got = ReActLoop._parse_kv_args("mode=fast")
        assert got["mode"] == "fast"

    def test_multiple_pairs_comma_separated(self):
        """逗号分隔的多对。"""
        got = ReActLoop._parse_kv_args("a=1, b=2")
        assert got == {"a": 1, "b": 2}

    def test_multiple_pairs_space_separated(self):
        """空格分隔的多对（值不含空格时）。"""
        got = ReActLoop._parse_kv_args("a=1 b=2")
        assert got == {"a": 1, "b": 2}

    def test_empty_body(self):
        """空串 ⇒ 空 dict。"""
        assert ReActLoop._parse_kv_args("") == {}


class TestStringify:
    """_stringify 的结果字符串化。"""

    def test_string_passthrough(self):
        """str 原样返回。"""
        assert ReActLoop._stringify("hello") == "hello"

    def test_dict_becomes_json(self):
        """dict ⇒ JSON（ensure_ascii=False ⇒ 中文不转义）。"""
        out = ReActLoop._stringify({"k": "中文"})
        assert "中文" in out
        assert out.startswith("{")

    def test_list_becomes_json(self):
        """list ⇒ JSON。"""
        out = ReActLoop._stringify([1, 2, 3])
        assert out.startswith("[")

    def test_other_type_becomes_str(self):
        """其它类型 ⇒ str()。"""
        assert ReActLoop._stringify(42) == "42"


class TestTruncate:
    """_truncate 的截断。"""

    def test_short_text_unchanged(self):
        """不超过 limit ⇒ 原样。"""
        assert ReActLoop._truncate("abc", 10) == "abc"

    def test_long_text_truncated_with_note(self):
        """超长 ⇒ 截断 + 注明丢了多少字符。"""
        out = ReActLoop._truncate("x" * 20, 5)
        assert out.startswith("xxxxx")
        assert "截断 15 字符" in out

    def test_exact_limit_unchanged(self):
        """正好等于 limit ⇒ 不截断。"""
        assert ReActLoop._truncate("x" * 10, 10) == "x" * 10


class TestEvaluateResult:
    """_evaluate_result 的判定优先级。"""

    @pytest.fixture
    def loop(self):
        if not _HAS_REACT:
            pytest.skip("agents.react not available")
        return ReActLoop()

    def test_success_keyword(self, loop):
        """含成功词 ⇒ SUCCESS。"""
        assert loop._evaluate_result("已找到结果") == ActionResult.SUCCESS

    def test_failure_keyword(self, loop):
        """含失败词 ⇒ FAILURE。"""
        assert loop._evaluate_result("执行失败") == ActionResult.FAILURE

    def test_neither_is_needs_more(self, loop):
        """都不含 ⇒ NEED_MORE。"""
        assert loop._evaluate_result("随便一段观察") == ActionResult.NEED_MORE

    def test_failure_wins_over_success(self, loop):
        """同时含成功词与失败词 ⇒ **失败优先**。"""
        # "完成" 是成功词 / stop 词，"错误" 是失败词
        got = loop._evaluate_result("完成但有错误")
        assert got == ActionResult.FAILURE, "failure must be checked before success"


class TestShouldStop:
    """_should_stop 的停止判据。"""

    @pytest.fixture
    def loop(self):
        if not _HAS_REACT:
            pytest.skip("agents.react not available")
        return ReActLoop()

    def test_stop_keyword(self, loop):
        """含停止词 ⇒ True。"""
        assert loop._should_stop("任务完成") is True
        assert loop._should_stop("done") is True

    def test_no_stop_keyword(self, loop):
        """不含 ⇒ False。"""
        assert loop._should_stop("还在继续") is False


class TestComposeFinalAnswer:
    """_compose_final_answer 的取值优先级。"""

    @pytest.fixture
    def loop(self):
        if not _HAS_REACT:
            pytest.skip("agents.react not available")
        return ReActLoop()

    def test_empty_trace_returns_empty(self, loop):
        """空 trace ⇒ 空答案。"""
        assert loop._compose_final_answer(ReActTrace(task="t")) == ""

    def test_prefers_last_success_observation(self, loop):
        """优先用最后一个 SUCCESS 的 observation。"""
        trace = ReActTrace(task="t", steps=[
            ReActStep(step_id=1, thought="a", observation="中间结果",
                      result=ActionResult.SUCCESS),
            ReActStep(step_id=2, thought="b", observation="最终结果",
                      result=ActionResult.SUCCESS),
        ])
        assert loop._compose_final_answer(trace) == "最终结果"

    def test_falls_back_to_last_thought(self, loop):
        """没有 SUCCESS ⇒ 用最后一步的 thought。"""
        trace = ReActTrace(task="t", steps=[
            ReActStep(step_id=1, thought="想了一下", result=ActionResult.NEED_MORE),
        ])
        out = loop._compose_final_answer(trace)
        assert "想了一下" in out
        assert "1" in out
