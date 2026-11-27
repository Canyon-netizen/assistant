"""D-020-1-tooluse-error-handling 测试用例。

测试目标：`skills/executor.py` 的 `ChainExecutor.execute_chain` **错误分支**

⚠ **测的是真实现**（`skills/executor.py`，C-032）：
- 任一步抛异常 ⇒ 该步**记 `"error"` 并停链**（`break`）
- 错误文案格式固定为 `f"{type(e).__name__}: {e}"` ⇒ **带异常类名**
- 失败的那一步**仍然留在 `result.steps` 里**（⇒ 前面成功的步骤也留着）

⚠⚠⚴ **本文件与既有覆盖的分工（别把重复当增量）**

⚗ **主覆盖** `skills/tests/test_executor.py`：
- `test_error_stops_chain` ⇒ 断言「`has_error`」「错误文案里有原消息」「后面的步没执行」
- `test_unknown_skill_raises_via_registry` ⇒ 断言「`has_error`」「错误文案里有 `unknown skill`」

⚗ **同批的 D-017 per-spec 文件**（`test_D-017-1-tooluse-chain.py`）测的是**顺利路径**
（链式执行 + 占位符展开 + `{{prev.attr}}` 那一支）。

⚗ **本文件补的是「错误之后发生了什么」那一整段**——
主覆盖**只断了两句**，没断**载荷的形状**：

| 缺口 | 为什么重要 |
|---|---|
| ⚠⚠⚴ **失败的步**仍**留在 `result.steps` 里** | 消费者若以为「`steps` 只装成功的步」⇒ 会以为链是空的 |
| ⚠⚠⚴ **失败步**没有 `"result"` 键（只有 `"error"`）| ⇒ **步字典是异构的** ⇒ `step["result"]` 会 KeyError ⇒ 必须用 `.get()` |
| ⚠⚠⚴ **失败后 `final_result` 是 `None`** | ⚠ **不是**「最后一个成功的结果」⇒ 取部分结果的人会拿到 None |
| ⚠⚠ **失败步**也会触发 `on_step` 回调 | 进度条会以为那一步「跑完了」|
| ⚠⚠ 错误文案**精确**是 `"类名: 消息"` | 解析文案的下游依赖这个格式 |
| ⚠⚠ `error_step` / `error_step_index` 取的是**第一条**错误 | 多步都错时取哪条没被钉住 |
| ⚠⚠ `BaseException` **不被捕获**（只 catch `Exception`）| ⇒ `KeyboardInterrupt` / `SystemExit` 会穿透 ⇒ 链不会停 |
| ⚠ `to_dict()["step_count"]` 数的是**已尝试**的步数 | 不是计划步数 |
| ⚠ 失败步的**参数仍然记着** | ⇒ 排查时能看到它拿什么参数去炸的 |
| ⚠ 返回**假值**（None / 0 / ""）**不算错误** | 只有抛异常才算 |

⚠ **纯内存、无 IO、无网络、无外部依赖** ⇒ 任何环境都能跑。
"""
from __future__ import annotations

import pytest

# ⚠ **直接导入**：import 失败要**响**（收集期报错），⛔ 不能静默 skip
# ⇒ 否则「模块改名 / 依赖缺失」会让整个文件**绿着但一条没跑**
# （本仓 `agents/tests/`、`tests/d5_per_spec/` 都是直接导入 —— 照它）
from skills.executor import ChainExecutor, ChainStep

_HAS_EXECUTOR = True  # 保留标记：各用例里的 skip 分支读起来统一


class _FakeRegistry:
    """假注册表：`behavior` 里放「返回值」或「要抛的异常实例」。"""

    def __init__(self, behavior=None):
        self.behavior = behavior or {}
        self.calls = []

    def call(self, skill, **params):
        self.calls.append((skill, params))
        item = self.behavior.get(skill)
        if isinstance(item, BaseException):
            raise item
        if callable(item):
            return item(**params)
        return "ok:" + skill


def _executor(behavior=None):
    if not _HAS_EXECUTOR:
        pytest.skip("skills.executor not available")
    return ChainExecutor(_FakeRegistry(behavior))


def _chain(*skills):
    return [ChainStep(skill=s) for s in skills]


class TestChainStopsAtError:
    """出错即停。"""

    def test_the_failing_step_still_appears_in_steps(self):
        """⚠⚠⚴ **失败的步仍然留在 `result.steps` 里**。

        ⚗ 实现是 `except: step_record["error"] = ...; result.steps.append(step_record); break`
        ⇒ ⚠ **失败步也在里面**（只是多一个 `"error"` 键）。
        """
        ex = _executor({"b": ValueError("bad b")})
        result = ex.execute_chain(_chain("a", "b", "c"))
        assert [s["skill"] for s in result.steps] == ["a", "b"]

    def test_later_steps_are_not_executed(self):
        """⚠ 出错之后**后面的步一次都不跑**。"""
        ex = _executor({"b": ValueError("bad b")})
        ex.execute_chain(_chain("a", "b", "c"))
        called = [s for s, _ in ex.reg.calls]
        assert "c" not in called
        assert called == ["a", "b"]

    def test_earlier_successful_results_are_preserved(self):
        """⚠⚠ **前面成功的步骤结果仍然留着**（⇒ 部分结果没丢）。"""
        ex = _executor({"a": lambda **k: "第一个的结果", "b": ValueError("x")})
        result = ex.execute_chain(_chain("a", "b"))
        assert result.steps[0]["result"] == "第一个的结果"
        assert result.steps[0].get("error") is None

    def test_error_message_carries_the_exception_class_name(self):
        """⚠⚠ 错误文案**精确**是 `"类名: 消息"`。

        ⚗ 实现是 `f"{type(e).__name__}: {e}"` ⇒ 解析文案的下游依赖这个格式。
        """
        ex = _executor({"b": ValueError("bad b")})
        result = ex.execute_chain(_chain("b"))
        assert result.error_step["error"] == "ValueError: bad b"

    def test_keyboard_interrupt_is_not_caught(self):
        """⚠⚠⚴ **`BaseException` 不被捕获** —— 只 catch `Exception`。

        ⚗ 实现是 `except Exception as e` ⇒ `KeyboardInterrupt` / `SystemExit`
        ⇒ **直接穿透**，链**不会停**。
        ⚖ 这通常是对的（Ctrl-C 应当立刻退出），但**必须被钉住** ——
        ⚠ 否则将来有人把它改成 `except BaseException` ⇒ Ctrl-C 会被当成普通错误吞掉。
        """
        ex = _executor({"b": KeyboardInterrupt()})
        with pytest.raises(KeyboardInterrupt):
            ex.execute_chain(_chain("b"))


class TestFailedStepShape:
    """失败步的载荷形状。"""

    def test_the_failed_step_has_no_result_key(self):
        """⚠⚠⚴ **失败步没有 `"result"` 键** ⇒ **步字典是异构的**。

        ⚗ 成功步有 `"result"`、失败步只有 `"error"` ⇒
        ⚠ `step["result"]` 会 **KeyError** ⇒ 必须用 `.get("result")`。
        """
        ex = _executor({"b": ValueError("bad b")})
        result = ex.execute_chain(_chain("a", "b"))
        assert "result" not in result.steps[1]
        assert "error" in result.steps[1]
        assert "result" in result.steps[0]

    def test_the_failed_step_still_records_its_params(self):
        """⚠ 失败步的**参数仍然记着** ⇒ 排查时能看到它拿什么去炸的。"""
        ex = _executor({"b": ValueError("bad b")})
        result = ex.execute_chain([
            ChainStep(skill="b", params_template={"query": "真的问题"}),
        ])
        assert result.steps[0]["params"] == {"query": "真的问题"}

    def test_final_result_is_none_after_a_failure(self):
        """⚠⚠⚴ **失败后 `final_result` 是 `None`** —— **不是**「最后一个成功的结果」。

        ⚗ 实现是 `self.steps[-1].get("result")` ⇒ 最后一步是**失败步**
        ⇒ 它没有 `"result"` 键 ⇒ `None`。
        ⚠ ⇒ 想拿部分结果的人**必须自己扫 `steps`**。
        """
        ex = _executor({"a": lambda **k: "成功的值", "b": ValueError("x")})
        result = ex.execute_chain(_chain("a", "b"))
        assert result.final_result is None
        assert result.steps[0]["result"] == "成功的值"

    def test_to_dict_final_result_is_also_none(self):
        """⚠ `to_dict()` 里的 `final_result` 同样是 `None`（同一个来源）。"""
        ex = _executor({"b": ValueError("x")})
        d = ex.execute_chain(_chain("b")).to_dict()
        assert d["final_result"] is None
        assert d["has_error"] is True

    def test_step_count_counts_attempted_steps_not_planned(self):
        """⚠ `step_count` 数的是**已尝试**的步数 ⇒ 失败的那步也算。"""
        ex = _executor({"b": ValueError("x")})
        d = ex.execute_chain(_chain("a", "b", "c")).to_dict()
        assert d["step_count"] == 2, "the third step never ran"

    def test_error_step_index_points_at_the_first_error(self):
        """⚠ `error_step_index` 取的是**第一条**错误的位置。"""
        ex = _executor({"b": ValueError("first"), "c": ValueError("second")})
        d = ex.execute_chain(_chain("a", "b", "c")).to_dict()
        assert d["error_step_index"] == 1

    def test_error_step_returns_the_first_error(self):
        """⚠ `error_step` 也是**第一条**错误。"""
        ex = _executor({"b": ValueError("first"), "c": ValueError("second")})
        result = ex.execute_chain(_chain("a", "b", "c"))
        assert "first" in result.error_step["error"]
        assert "second" not in result.error_step["error"]


class TestFlags:
    """`has_error` 的判定边界。"""

    def test_has_error_is_true_when_a_step_failed(self):
        """⚠ 有失败步 ⇒ `has_error` 为 True。"""
        ex = _executor({"b": ValueError("x")})
        assert ex.execute_chain(_chain("a", "b")).has_error is True

    def test_has_error_is_false_when_everything_succeeded(self):
        """⚠ 全部成功 ⇒ `has_error` 为 False。"""
        ex = _executor()
        assert ex.execute_chain(_chain("a", "b")).has_error is False

    def test_a_falsy_return_value_is_not_an_error(self):
        """⚠⚠ **返回假值（None / 0 / ""）不算错误** —— 只有**抛异常**才算。

        ⚗ 实现只把**异常**写成 `"error"` ⇒ 成功返回 `None` 的步**没有** `"error"` 键。
        ⚠ 消费方若用 `if not step.get("result")` 判失败 ⇒ **会把成功步误判成失败**。
        """
        ex = _executor({"a": lambda **k: None, "b": lambda **k: 0, "c": lambda **k: ""})
        result = ex.execute_chain(_chain("a", "b", "c"))
        assert result.has_error is False
        assert result.steps[0]["result"] is None
        assert result.steps[1]["result"] == 0
        assert result.steps[2]["result"] == ""


class TestOnStepCallback:
    """`on_step` 在错误路径上的行为。"""

    def test_the_failed_step_also_triggers_on_step(self):
        """⚠⚠ **失败步也会触发 `on_step`** ⇒ 进度回调会以为那一步「跑完了」。

        ⚗ 实现里 `except` 分支自己调了一次 `on_step(idx, step_record)`。
        ⚖ 对消费者：回调收到的记录**可能带 `"error"`**，得自己判。
        """
        ex = _executor({"b": ValueError("bad b")})
        seen = []
        ex.execute_chain(_chain("a", "b"), on_step=lambda i, s: seen.append((i, s)))
        assert [i for i, _ in seen] == [0, 1]
        assert "error" in seen[1][1], "the failed step is reported to the callback too"

    def test_the_callback_receives_the_error_record_not_the_success_one(self):
        """⚠ 回调拿到的是**带 error 的那一份记录**。"""
        ex = _executor({"b": ValueError("bad b")})
        seen = []
        ex.execute_chain(_chain("b"), on_step=lambda i, s: seen.append(s))
        assert seen[0]["error"] == "ValueError: bad b"

    def test_no_callback_means_no_crash(self):
        """⚠ `on_step` 是**可选**的 ⇒ 不给也不该炸（主覆盖没测这条）。"""
        ex = _executor({"b": ValueError("bad b")})
        result = ex.execute_chain(_chain("a", "b"))
        assert result.has_error is True


class TestRegistryLevelErrors:
    """注册表层面的错误（skill 不存在等）。"""

    def test_an_unknown_skill_is_reported_as_an_error_not_raised(self):
        """⚠⚠ **注册表抛的异常也被当成普通错误** ⇒ 不外溢。

        ⚗ `ChainExecutor` 只认识「抛异常」这一种失败信号 ⇒
        ⚠ 注册表说什么（`unknown skill` / 权限拒绝 / 网络超时）都一样处理。
        """
        ex = _executor({"ghost": ValueError("unknown skill: ghost")})
        result = ex.execute_chain(_chain("ghost"))
        assert result.has_error is True
        assert "unknown skill" in result.error_step["error"]

    def test_the_error_is_stored_verbatim(self):
        """⚠ 错误文案是**注册表原话**（外面套上类名）⇒ 不会被改写。"""
        ex = _executor({"x": PermissionError("no permission for x")})
        result = ex.execute_chain(_chain("x"))
        assert result.error_step["error"] == "PermissionError: no permission for x"
