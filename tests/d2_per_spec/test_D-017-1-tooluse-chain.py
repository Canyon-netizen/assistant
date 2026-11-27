"""D-017-1-tooluse-chain 测试用例。

测试目标：skills/executor.py 的 ChainExecutor（多 skill 链式执行 = 「工具链」）

⚠⚠ **为什么它算「ToolUse · Chain」**：
本仓**有** tool-use 子系统（台账旧版写「没有」是错的）：
    · `skills/executor.py` —— **链**：按顺序调多个 skill，前一步输出注入下一步参数
    · `skills/router.py`   —— **选**：用 LLM/规则挑一个 skill 再调
「chain」正是 tool-use 的经典形态（把一次调用拆成有数据流的多步）。

⚠⚠⚠ **本文件与 `skills/tests/test_executor.py` 的分工（别把重复当增量）**
那个文件是**主覆盖**（25 条，已存在）。
本文件是 **D-017 的规格可追溯入口**，其中**真正新增**的是这几条
（主覆盖**完全没碰** `{{prev.attr}}` 这一支）：

| 本文件的断言 | 主覆盖里有没有 |
|---|---|
| `test_prev_attr_reads_dict_field` | ❌ **没有** —— `{{prev.attr}}` 这条正则分支主覆盖一条都没测 |
| `test_prev_attr_on_non_dict_is_empty` | ❌ 没有 |
| `test_prev_attr_missing_key_is_empty` | ❌ 没有 |
| `test_nested_brace_is_not_a_placeholder` | ❌ 没有（主覆盖只测了单花括号 `{x}`）|
| `test_router_argument_is_never_consulted` | ❌ 没有 —— `ChainExecutor(reg, router=...)` 的 router 是**预留但从不使用** |
| `test_from_dicts_without_skill_raises` | ❌ 没有 |
| `test_result_containing_error_key_is_not_an_error_step` | ❌ 没有 —— `"error" in s` 判的是**顶层键** |
| `test_on_step_is_called_for_the_failing_step` | ❌ 没有 —— 主覆盖只测了成功路径的回调 |

⚗ **其余断言与主覆盖重叠，是有意保留的** ——
规格文件要能独立读懂「D-017 到底测了什么」。
"""
from __future__ import annotations

import pytest

# ⚠ **直接导入**：import 失败要**响**（收集期报错），⛔ 不能静默 skip
# ⇒ 否则「模块改名 / 依赖缺失」会让整个文件**绿着但一条没跑**
# （本仓 `agents/tests/`、`tests/d5_per_spec/` 都是直接导入 —— 照它）
from skills.executor import (
    ChainExecutor,
    ChainResult,
    ChainStep,
    _expand_template,
)

_HAS_EXEC = True  # 保留标记：各用例里的 `_skip()` 分支读起来统一


class _FakeRegistry:
    """最小 registry：dict[skill] → callable（或直接一个值）。"""

    def __init__(self, skills=None):
        self.skills = skills or {}
        self.calls = []

    def call(self, skill, **params):
        self.calls.append({"skill": skill, "params": params})
        if skill not in self.skills:
            raise KeyError("unknown skill: %s" % skill)
        handler = self.skills[skill]
        if isinstance(handler, Exception):
            raise handler
        if callable(handler):
            return handler(**params)
        return handler


def _skip():
    pytest.skip("skills.executor not available")


class TestExpandTemplate:
    """_expand_template 的占位符展开。"""

    def test_no_placeholder(self):
        """没有占位符 ⇒ 原样。"""
        if not _HAS_EXEC:
            _skip()
        assert _expand_template("hello", None, {}) == "hello"

    def test_non_string_passthrough(self):
        """⚠ 非字符串模板**原样返回**（不展开、不报错）。"""
        if not _HAS_EXEC:
            _skip()
        assert _expand_template(42, "x", {}) == 42
        assert _expand_template(None, "x", {}) is None

    def test_prev_placeholder(self):
        """`{{prev}}` ⇒ 上一步结果字符串化。"""
        if not _HAS_EXEC:
            _skip()
        assert _expand_template("v={{prev}}", "RESULT", {}) == "v=RESULT"

    def test_prev_none_becomes_empty(self):
        """`{{prev}}` 且上一步是 None ⇒ 空串。"""
        if not _HAS_EXEC:
            _skip()
        assert _expand_template("v={{prev}}", None, {}) == "v="

    def test_prev_attr_reads_dict_field(self):
        """✅ **新增**：`{{prev.attr}}` 从 dict 结果里取字段。"""
        if not _HAS_EXEC:
            _skip()
        out = _expand_template("id={{prev.id}}", {"id": "2401.00001"}, {})
        assert out == "id=2401.00001"

    def test_prev_attr_on_non_dict_is_empty(self):
        """✅ **新增**：`{{prev.attr}}` 而 prev **不是 dict** ⇒ 空串（不抛异常）。"""
        if not _HAS_EXEC:
            _skip()
        assert _expand_template("id={{prev.id}}", "not-a-dict", {}) == "id="

    def test_prev_attr_missing_key_is_empty(self):
        """✅ **新增**：dict 里没这个字段 ⇒ 空串。"""
        if not _HAS_EXEC:
            _skip()
        assert _expand_template("id={{prev.ghost}}", {"id": "x"}, {}) == "id="

    def test_ctx_placeholder(self):
        """`{{ctx.key}}` ⇒ 取 context。"""
        if not _HAS_EXEC:
            _skip()
        assert _expand_template("u={{ctx.user}}", None, {"user": "alice"}) == "u=alice"

    def test_ctx_missing_key_is_empty(self):
        """缺 key ⇒ 空串（不抛）。"""
        if not _HAS_EXEC:
            _skip()
        assert _expand_template("{{ctx.ghost}}", None, {}) == ""

    def test_ctx_dotted_key(self):
        """`{{ctx.user.name}}` 认带点的 key。"""
        if not _HAS_EXEC:
            _skip()
        assert _expand_template("{{ctx.user.name}}", None, {"user.name": "a"}) == "a"

    def test_nested_brace_is_not_a_placeholder(self):
        """✅ **新增**：`{x}` 这种单花括号**不是**占位符。"""
        if not _HAS_EXEC:
            _skip()
        assert _expand_template("{x} keep", "p", {}) == "{x} keep"

    def test_double_brace_literal_is_untouched(self):
        """⚠ `{{` 不是 `{{prev}}` 那种形态 ⇒ 不动。"""
        if not _HAS_EXEC:
            _skip()
        assert _expand_template("{{literal}}", "p", {}) == "{{literal}}"


class TestChainStepAndResult:
    """ChainStep / ChainResult。"""

    def test_step_to_dict(self):
        """to_dict 给出 skill + params_template。"""
        if not _HAS_EXEC:
            _skip()
        assert ChainStep(skill="a", params_template={"k": "v"}).to_dict() == {
            "skill": "a", "params_template": {"k": "v"},
        }

    def test_empty_result(self):
        """空结果 ⇒ final_result None、无错误。"""
        if not _HAS_EXEC:
            _skip()
        r = ChainResult()
        assert r.final_result is None
        assert r.has_error is False
        assert r.error_step is None

    def test_final_result_is_last_step(self):
        """final_result 取**最后一步**的 result。"""
        if not _HAS_EXEC:
            _skip()
        r = ChainResult()
        r.steps.append({"result": "first"})
        r.steps.append({"result": "second"})
        assert r.final_result == "second"

    def test_result_containing_error_key_is_not_an_error_step(self):
        """✅ **新增**：判定是 `"error" in s`（**顶层键**）⇒
        **result 内部**有个 "error" 键**不算**出错。"""
        if not _HAS_EXEC:
            _skip()
        r = ChainResult()
        r.steps.append({"skill": "a", "params": {}, "result": {"error": "inner"}})
        assert r.has_error is False
        assert r.error_step is None

    def test_to_dict_error_step_index_is_none_when_clean(self):
        """没有错误 ⇒ error_step_index 为 None。"""
        if not _HAS_EXEC:
            _skip()
        d = ChainResult().to_dict()
        assert d["step_count"] == 0
        assert d["has_error"] is False
        assert d["error_step_index"] is None


class TestExecuteChain:
    """execute_chain 的执行语义。"""

    def test_single_step_calls_registry(self):
        """单步 ⇒ 调一次 registry.call。"""
        if not _HAS_EXEC:
            _skip()
        reg = _FakeRegistry({"a": lambda **k: "ra"})
        out = ChainExecutor(reg).execute_chain(
            [ChainStep(skill="a", params_template={"q": "x"})])
        assert out.final_result == "ra"
        assert reg.calls == [{"skill": "a", "params": {"q": "x"}}]

    def test_prev_is_injected_into_next_step(self):
        """⚠ 上一步的**输出**注入下一步参数（`{{prev}}`）。"""
        if not _HAS_EXEC:
            _skip()
        reg = _FakeRegistry({
            "fetch": lambda **k: "paper_" + k["q"],
            "parse": lambda **k: "parsed_" + k["q"],
        })
        out = ChainExecutor(reg).execute_chain([
            ChainStep(skill="fetch", params_template={"q": "t"}),
            ChainStep(skill="parse", params_template={"q": "{{prev}}"}),
        ])
        assert out.final_result == "parsed_paper_t"
        assert reg.calls[1]["params"]["q"] == "paper_t"

    def test_prev_attr_is_injected_into_next_step(self):
        """✅ **新增**：链里也能用 `{{prev.attr}}` 取字段。"""
        if not _HAS_EXEC:
            _skip()
        reg = _FakeRegistry({
            "fetch": lambda **k: {"id": "2401.00001", "title": k["q"]},
            "parse": lambda paper_id: "parsed_" + paper_id,
        })
        out = ChainExecutor(reg).execute_chain([
            ChainStep(skill="fetch", params_template={"q": "t"}),
            ChainStep(skill="parse", params_template={"paper_id": "{{prev.id}}"}),
        ])
        assert out.final_result == "parsed_2401.00001"

    def test_error_stops_the_chain(self):
        """⚠ 任一步出错 ⇒ **后面的步不再执行**。"""
        if not _HAS_EXEC:
            _skip()
        reg = _FakeRegistry({
            "a": lambda **k: "ok",
            "b": ValueError("bad"),
            "c": lambda **k: "never",
        })
        out = ChainExecutor(reg).execute_chain([
            ChainStep(skill="a"), ChainStep(skill="b"), ChainStep(skill="c"),
        ])
        assert out.has_error is True
        assert "bad" in out.error_step["error"]
        assert "c" not in [c["skill"] for c in reg.calls]

    def test_error_message_has_exception_type(self):
        """⚠ 错误信息带**异常类型**（`TypeError: ...`）。"""
        if not _HAS_EXEC:
            _skip()
        reg = _FakeRegistry({"b": TypeError("boom")})
        out = ChainExecutor(reg).execute_chain([ChainStep(skill="b")])
        assert out.error_step["error"].startswith("TypeError:")

    def test_on_step_is_called_for_the_failing_step(self):
        """✅ **新增**：**失败那一步也会触发 on_step**（且带 error 键）。"""
        if not _HAS_EXEC:
            _skip()
        reg = _FakeRegistry({"b": ValueError("bad")})
        seen = []
        ChainExecutor(reg).execute_chain(
            [ChainStep(skill="b")],
            on_step=lambda i, s: seen.append((i, "error" in s)),
        )
        assert seen == [(0, True)]

    def test_non_string_param_is_passed_through(self):
        """✅ **新增**：参数值是**非字符串** ⇒ 不展开、原样传下去。"""
        if not _HAS_EXEC:
            _skip()
        reg = _FakeRegistry({"a": lambda **k: "ok"})
        ChainExecutor(reg).execute_chain(
            [ChainStep(skill="a", params_template={"n": 5})])
        assert reg.calls[0]["params"] == {"n": 5}

    def test_router_argument_is_never_consulted(self):
        """✅ **新增**：`ChainExecutor(reg, router=...)` 的 router **从不使用**。

        ⚠ 它的 docstring 写「预留：可串联路由 → 执行」⇒ 目前**纯装饰**。
        ⚗ 钉住「不会用 router」⇒ 将来真接上路由时这条会红。
        """

        class _ExplodingRouter:
            def call(self, *a, **k):  # pragma: no cover - 不该被调到
                raise AssertionError("router must not be consulted")

        if not _HAS_EXEC:
            _skip()
        reg = _FakeRegistry({"a": lambda **k: "ra"})
        out = ChainExecutor(reg, router=_ExplodingRouter()).execute_chain(
            [ChainStep(skill="a")])
        assert out.final_result == "ra"

    def test_empty_chain(self):
        """空链 ⇒ 无步骤、无结果。"""
        if not _HAS_EXEC:
            _skip()
        out = ChainExecutor(_FakeRegistry()).execute_chain([])
        assert out.steps == []
        assert out.final_result is None


class TestFromDicts:
    """from_dicts 的 dict → ChainStep 转换。"""

    def test_basic(self):
        """标准用法。"""
        if not _HAS_EXEC:
            _skip()
        reg = _FakeRegistry({"a": lambda **k: "ra"})
        out = ChainExecutor(reg).from_dicts(
            [{"skill": "a", "params": {"q": "x"}}])
        assert out.final_result == "ra"

    def test_missing_params_is_empty(self):
        """没有 params ⇒ 空模板（不报错）。"""
        if not _HAS_EXEC:
            _skip()
        reg = _FakeRegistry({"a": lambda **k: "ok"})
        assert ChainExecutor(reg).from_dicts([{"skill": "a"}]).final_result == "ok"

    def test_from_dicts_without_skill_raises(self):
        """✅ **新增**：缺 "skill" ⇒ **KeyError**（不静默跳过）。"""
        if not _HAS_EXEC:
            _skip()
        reg = _FakeRegistry({"a": lambda **k: "ok"})
        with pytest.raises(KeyError):
            ChainExecutor(reg).from_dicts([{"params": {"q": "x"}}])
