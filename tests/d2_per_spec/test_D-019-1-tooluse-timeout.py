"""D-019-1-tooluse-timeout 测试用例。

测试目标：`agents/timeout.py` 的 `TimeoutManager`（工具级超时 + 4 种超时策略）

⚠ **测的是真实现**（`agents/timeout.py`，按 C-019-1 规格实现）：
- `run_with_timeout(coro, timeout_seconds=None, task_id=None, config=None, *args, **kwargs)`
- 四种策略：`CANCEL` / `FALLBACK` / `RETRY` / `EXTEND`
- 超时**一律抛 `TimeoutError_`**（`asyncio.TimeoutError` 的子类）——
  ⚠⚠ **包括** FALLBACK 与 EXTEND 这两种「看起来该给调用方一个返回值」的策略

⚠⚠⚴ **本文件与 `agents/tests/test_timeout.py` 的分工（别把重复当增量）**

主覆盖 **28 条**，**已经测到**：构造校验 / 正常路径 / kwargs 透传 / sync 可调用 /
四策略都会抛 / `on_timeout`（含 async 与「异常不外溢」）/ 状态查询。

⚗ **本文件补的是主覆盖「没断言」的那几件事**——
而它们恰好落在「**规格/docstring 承诺了、实现却没做**」的地方：

| 缺口 | 主覆盖现状 | 本文件钉住 |
|---|---|---|
| **FALLBACK 的返回值被丢弃** | `test_fallback_strategy_invoked` 只断言「handler 被调用了」 | handler **确实跑了**，但它的返回值**永远到不了调用方**（调用方拿到的仍是异常）|
| **RETRY 根本没重试** | `test_retry_strategy` 只断言「抛了」 | 协程**只被调用一次**（docstring 说「重试一次」）|
| **⚠ EXTEND 那一支从未被执行过** | `test_extend_strategy` 用的是 **0.01s 的快协程**（超时阈值 0.05s）⇒ **根本没超时** ⇒ `_handle_timeout` 的 EXTEND 分支**一次都没进过** | 慢协程 + EXTEND ⇒ **仍然抛超时**，且任务**早已被 `wait_for` 取消** ⇒ 「延长」是**空操作** |
| **`timeout_seconds` 实参**覆盖** `config.timeout_seconds`** | 未覆盖 | 实参**赢**（与 docstring 写的「config 优先于 timeout_seconds」**相反**）|
| **调用方传进去的 `TimeoutConfig` 被就地改写** | 未覆盖 | `run_with_timeout` 改的是**那个对象本身**，不是它的副本 |
| **`str(TimeoutError_())` 是空串** | 未覆盖 | `super().__str__()` 那条兜底**不可达**（`parts` 恒含至少一个元素）|
| **`get_event_count()`** | 未覆盖 | 事件计数 |
| **自动生成的 `task_id`** | 未覆盖 | 8 位十六进制 |
| **`timeout_seconds=0` 是「立即超时」** | 未覆盖 | `0` 不是 None ⇒ **盖掉**了默认超时；且协程**根本没启动** |

⚠ **纯内存、无 IO、无网络、无外部依赖** ⇒ 任何环境都能跑。
"""
from __future__ import annotations

import asyncio
import functools

import pytest

# ⚠ **直接导入**：import 失败要**响**（收集期报错），⛔ 不能静默 skip
# ⇒ 否则「模块改名 / 依赖缺失」会让整个文件**绿着但一条没跑**
# （本仓 `agents/tests/`、`tests/d5_per_spec/` 都是直接导入 —— 照它）
from agents.timeout import (
    TimeoutConfig,
    TimeoutError_,
    TimeoutEvent,
    TimeoutManager,
    TimeoutStrategy,
)

_HAS_TIMEOUT = True  # 保留标记：各用例里的 skip 分支读起来统一


def _run(coro):
    """跑一个协程。

    ⚠ 本仓**没有 pytest-asyncio**（`pytest.ini` 里没有 `asyncio_mode`、
    依赖里也没有 pytest-asyncio）⇒ 异步用例一律 `asyncio.run(...)`，
    与 `tests/core/test_async_stream.py` 同一写法。
    """
    return asyncio.run(coro)


def _cfg(**kw):
    """造一份超时配置（默认 0.05s —— 够短，测试不会真的等 1 秒）。"""
    kw.setdefault("timeout_seconds", 0.05)
    return TimeoutConfig(**kw)


async def _slow(calls=None, delay=1.0):
    """一个会睡过头的协程。

    ⚠ 计数器在**进入时**加一（不是结束时）⇒ 数的是「被调用了几次」，
    这正是「RETRY 有没有真的重试」要量的那个量。
    """
    if calls is not None:
        calls["n"] += 1
    await asyncio.sleep(delay)
    return "never"


class TestNormalPath:
    """正常路径：按时返回。"""

    def test_sync_callable_returns_its_value(self):
        """同步可调用对象的返回值原样回来。"""
        m = TimeoutManager()
        assert _run(m.run_with_timeout(lambda: 42)) == 42

    def test_async_callable_returns_its_value(self):
        """异步可调用对象的返回值原样回来。"""

        async def f():
            return "ok"

        m = TimeoutManager()
        assert _run(m.run_with_timeout(f)) == "ok"

    def test_kwargs_reach_the_callable(self):
        """⚠ `**kwargs` 会**透传**给被调对象（`timeout_seconds` 等具名参数不会被）。"""

        def f(**kw):
            return kw

        m = TimeoutManager()
        got = _run(m.run_with_timeout(f, timeout_seconds=5.0, x=1, y="z"))
        assert got == {"x": 1, "y": "z"}

    def test_positional_arguments_land_on_the_manager_not_the_callable(self):
        """⚠⚠ **位置参数落到了 manager 自己的参数上，不会传给被调对象**。

        签名是 `run_with_timeout(coro, timeout_seconds=None, task_id=None,
        config=None, *args, **kwargs)` ⇒ `*args` 在四个具名参数**之后**
        ⇒ `run_with_timeout(f, 0.5)` 里的 `0.5` 是 **`timeout_seconds`**，
        不是 `f` 的第一个位置参数。
        ⚠ 要给被调对象传位置参数，得用 `functools.partial` 或全用关键字。
        """

        def f(*a, **k):
            return (a, k)

        m = TimeoutManager()
        got = _run(m.run_with_timeout(f, 0.5))
        assert got == ((), {}), "positional args must not reach the callable"

    def test_active_tasks_are_cleaned_up_after_success(self):
        """成功之后不留活跃任务。"""
        m = TimeoutManager()
        _run(m.run_with_timeout(lambda: 1))
        assert m.get_active_tasks() == []

    def test_no_event_is_recorded_on_success(self):
        """成功不记超时事件。"""
        m = TimeoutManager()
        _run(m.run_with_timeout(lambda: 1))
        assert m.get_event_count() == 0


class TestTimeoutSemantics:
    """超时本身的语义。"""

    def test_timeout_raises_timeout_error(self):
        """超时抛 `TimeoutError_`。"""
        m = TimeoutManager(default_timeout=0.05)
        with pytest.raises(TimeoutError_):
            _run(m.run_with_timeout(_slow))

    def test_timeout_error_is_an_asyncio_timeout_error(self):
        """⚠ `TimeoutError_` 是 `asyncio.TimeoutError` 的子类 ⇒ 老代码的
        `except asyncio.TimeoutError` 照样接得住。"""
        assert issubclass(TimeoutError_, asyncio.TimeoutError)

    def test_timeout_error_carries_task_id(self):
        """异常里带 task_id。"""
        m = TimeoutManager(default_timeout=0.05)
        with pytest.raises(TimeoutError_) as ei:
            _run(m.run_with_timeout(_slow, task_id="t-42"))
        assert ei.value.task_id == "t-42"

    def test_timeout_error_carries_timeout_seconds(self):
        """异常里带超时秒数。"""
        m = TimeoutManager(default_timeout=0.05)
        with pytest.raises(TimeoutError_) as ei:
            _run(m.run_with_timeout(_slow))
        assert ei.value.timeout_seconds == pytest.approx(0.05)

    def test_timeout_error_str_includes_task_id_and_timeout(self):
        """`str()` 把 task_id 与超时拼进去（便于日志里定位）。"""
        m = TimeoutManager(default_timeout=0.05)
        with pytest.raises(TimeoutError_) as ei:
            _run(m.run_with_timeout(_slow, task_id="abc"))
        text = str(ei.value)
        assert "abc" in text
        assert "0.05" in text

    def test_empty_timeout_error_str_is_empty_string(self):
        """⚠⚠ `str(TimeoutError_())` 是**空串**。

        ⚗ 原因：`__str__` 里 `parts = [self._full_message]` **恒含一个元素**
        ⇒ `if parts` 恒真 ⇒ `super().__str__()` 那条兜底**不可达**。
        ✅ 本条把当前真实行为钉住（将来若改成「消息为空时才回落到
        `super().__str__()`」，这条会红 ⇒ 那正是要改的时候）。
        """
        assert str(TimeoutError_()) == ""

    def test_event_is_recorded_on_timeout(self):
        """超时记一条事件。"""
        m = TimeoutManager(default_timeout=0.05)
        with pytest.raises(TimeoutError_):
            _run(m.run_with_timeout(_slow))
        assert m.get_event_count() == 1

    def test_event_task_id_matches(self):
        """事件里的 task_id 与传入的一致。"""
        m = TimeoutManager(default_timeout=0.05)
        with pytest.raises(TimeoutError_):
            _run(m.run_with_timeout(_slow, task_id="t-7"))
        assert m.get_timeout_events()[0]["task_id"] == "t-7"

    def test_event_strategy_is_the_string_value(self):
        """⚠ 事件里的 `strategy` 是**枚举的字符串值**（`to_dict` 里 `.value`）
        ⇒ 不是枚举对象。"""
        m = TimeoutManager(default_timeout=0.05)
        with pytest.raises(TimeoutError_):
            _run(m.run_with_timeout(_slow))
        ev = m.get_timeout_events()[0]
        assert ev["strategy"] == "cancel"
        assert isinstance(ev["strategy"], str)

    def test_auto_generated_task_id_is_hex(self):
        """⚠ 不给 task_id 时**自动生成 8 位十六进制**。"""
        m = TimeoutManager(default_timeout=0.05)
        with pytest.raises(TimeoutError_):
            _run(m.run_with_timeout(_slow))
        tid = m.get_timeout_events()[0]["task_id"]
        assert len(tid) == 8
        int(tid, 16)  # 是十六进制

    def test_active_tasks_are_cleaned_up_after_timeout(self):
        """超时之后也不留活跃任务。"""
        m = TimeoutManager(default_timeout=0.05)
        with pytest.raises(TimeoutError_):
            _run(m.run_with_timeout(_slow))
        assert m.get_active_tasks() == []


class TestStrategyRealBehavior:
    """⚠⚠ 四种策略的**真实行为**——这一段是本文件的主要价值。"""

    def test_fallback_result_never_reaches_the_caller(self):
        """⚠⚠⚠ **FALLBACK 的返回值被丢弃**。

        ⚗ 实现里 `_handle_timeout` 调了 `config.fallback_handler(task_id)`，
        **但它的返回值没有回传给 `run_with_timeout`** ⇒
        `run_with_timeout` 仍然抛 `TimeoutError_`。
        ⚠ 与类 docstring 的示例相矛盾（示例写 `result = await
        manager.run_with_timeout(my_coro, config=config)` 暗示会拿到降级结果）。
        ✅ 本条钉住当前行为：handler **确实跑了**，但结果**到不了调用方**。
        """
        seen = {}

        def fallback(task_id):
            seen["task_id"] = task_id
            return "degraded-value"

        m = TimeoutManager()
        cfg = _cfg(strategy=TimeoutStrategy.FALLBACK, fallback_handler=fallback)
        with pytest.raises(TimeoutError_):
            _run(m.run_with_timeout(_slow, config=cfg))
        assert seen["task_id"], "the fallback handler must have been called"
        # ⇒ 调用方拿到的是异常，不是 "degraded-value"

    def test_fallback_strategy_is_reported_as_handled(self):
        """FALLBACK（有 handler）算「已处理」。"""
        m = TimeoutManager()
        cfg = _cfg(strategy=TimeoutStrategy.FALLBACK, fallback_handler=lambda tid: None)
        with pytest.raises(TimeoutError_):
            _run(m.run_with_timeout(_slow, config=cfg))
        assert m.get_timeout_events()[0]["handled"] is True

    def test_retry_does_not_actually_retry(self):
        """⚠⚠⚠ **RETRY 根本没重试**。

        ⚗ 实现里 RETRY 分支只做了 `task.cancel()` + `await task`（吞掉异常）
        ⇒ **协程一次都不会被重新调用**。
        ⚠ 与 `TimeoutStrategy` 的文档「RETRY(重试一次)」**矛盾**。
        ✅ 本条钉住当前行为：协程**只被调用一次**。
        """
        calls = {"n": 0}
        m = TimeoutManager()
        cfg = _cfg(strategy=TimeoutStrategy.RETRY)
        with pytest.raises(TimeoutError_):
            _run(m.run_with_timeout(functools.partial(_slow, calls=calls), config=cfg))
        assert calls["n"] == 1, "RETRY currently does not re-invoke the coroutine"

    def test_extend_does_not_extend_a_slow_task(self):
        """⚠⚠⚠ **EXTEND 是空操作**。

        ⚗ `asyncio.wait_for` 超时时**已经把任务取消了** ⇒
        `_handle_timeout` 的 EXTEND 分支虽然「不取消 task、允许它继续」，
        但**那个 task 早就死了** ⇒ 延长没有任何效果。
        ⚠ 主覆盖 `test_extend_strategy` 用的是 **0.01s 的快协程**（阈值 0.05s）
        ⇒ **压根没超时** ⇒ 这一支从未被执行过。
        ✅ 本条用**慢协程**把它真正走一遍。
        """
        m = TimeoutManager()
        cfg = _cfg(strategy=TimeoutStrategy.EXTEND, allow_extension=True, max_extensions=2)
        with pytest.raises(TimeoutError_):
            _run(m.run_with_timeout(_slow, config=cfg))
        assert m.get_event_count() == 1

    def test_extend_mutates_the_caller_config(self):
        """⚠⚠ **EXTEND 会就地改写调用方传进来的 `TimeoutConfig`**。

        ⚗ 实现里 `config.max_extensions -= 1` 与 `config.timeout_seconds *= 2`
        都是**原地改**（`cfg = config or ...` ⇒ `cfg` **就是**那个对象）。
        ⚠ 后果：同一个 config 对象**第二次再用**时，额度已经被上一次扣掉了。
        """
        m = TimeoutManager()
        cfg = _cfg(strategy=TimeoutStrategy.EXTEND, allow_extension=True, max_extensions=2)
        with pytest.raises(TimeoutError_):
            _run(m.run_with_timeout(_slow, config=cfg))
        assert cfg.timeout_seconds == pytest.approx(0.10)
        assert cfg.max_extensions == 1

    def test_extend_without_quota_is_reported_as_unhandled(self):
        """⚠ EXTEND 且没有延长额度 ⇒ `handled` 为 **False**。"""
        m = TimeoutManager()
        cfg = _cfg(strategy=TimeoutStrategy.EXTEND, allow_extension=True, max_extensions=0)
        with pytest.raises(TimeoutError_):
            _run(m.run_with_timeout(_slow, config=cfg))
        assert m.get_timeout_events()[0]["handled"] is False

    def test_on_timeout_fires_for_every_strategy(self):
        """⚠ `on_timeout` 对**四种策略**都触发（它在策略分支之前调）。"""
        for strategy in TimeoutStrategy:
            seen = []
            m = TimeoutManager()
            cfg = _cfg(
                strategy=strategy,
                on_timeout=lambda tid, secs: seen.append((tid, secs)),
                fallback_handler=lambda tid: None,
                allow_extension=True,
                max_extensions=1,
            )
            with pytest.raises(TimeoutError_):
                _run(m.run_with_timeout(_slow, config=cfg))
            assert len(seen) == 1, "on_timeout must fire for %s" % strategy

    def test_on_timeout_exception_is_swallowed(self):
        """⚠ `on_timeout` 自己抛异常**不会**盖掉超时异常。"""
        def boom(tid, secs):
            raise RuntimeError("callback failed")

        m = TimeoutManager()
        cfg = _cfg(on_timeout=boom)
        with pytest.raises(TimeoutError_):
            _run(m.run_with_timeout(_slow, config=cfg))
        assert m.get_event_count() == 1


class TestPrecedence:
    """⚠ 参数与配置的优先级。"""

    def test_timeout_seconds_argument_overrides_config(self):
        """⚠⚠ **`timeout_seconds` 实参覆盖 `config.timeout_seconds`**。

        ⚠ 与 `run_with_timeout` docstring 写的
        「config: 完整配置(**优先于** timeout_seconds)」**相反**
        ⇒ 实现的顺序是「先取 config，再被实参盖掉」。
        ✅ 本条钉住当前真实行为。
        """
        m = TimeoutManager()
        cfg = _cfg(timeout_seconds=10.0)
        with pytest.raises(TimeoutError_) as ei:
            _run(m.run_with_timeout(_slow, timeout_seconds=0.05, config=cfg))
        assert ei.value.timeout_seconds == pytest.approx(0.05)

    def test_caller_config_is_mutated_by_the_argument(self):
        """⚠⚠ 实参会**就地改写**调用方传进来的 `TimeoutConfig`（不是改副本）。"""
        m = TimeoutManager()
        cfg = _cfg(timeout_seconds=10.0)
        with pytest.raises(TimeoutError_):
            _run(m.run_with_timeout(_slow, timeout_seconds=0.05, config=cfg))
        assert cfg.timeout_seconds == pytest.approx(0.05)

    def test_config_timeout_is_used_when_no_argument(self):
        """不给实参时用 config 里的超时。"""
        m = TimeoutManager()
        cfg = _cfg(timeout_seconds=0.05)
        with pytest.raises(TimeoutError_) as ei:
            _run(m.run_with_timeout(_slow, config=cfg))
        assert ei.value.timeout_seconds == pytest.approx(0.05)

    def test_config_strategy_wins_over_default_strategy(self):
        """⚠ config 里的 strategy **赢过** manager 的 default_strategy。"""
        m = TimeoutManager(default_strategy=TimeoutStrategy.RETRY)
        cfg = _cfg(strategy=TimeoutStrategy.CANCEL)
        with pytest.raises(TimeoutError_):
            _run(m.run_with_timeout(_slow, config=cfg))
        assert m.get_timeout_events()[0]["strategy"] == "cancel"

    def test_zero_timeout_seconds_means_immediate_timeout(self):
        """⚠⚠ **`timeout_seconds=0` 是「立即超时」，不是「落回默认值」**。

        ⚗ 实现有两步：
        ① `cfg = config or TimeoutConfig(timeout_seconds=timeout_seconds or self.default_timeout)`
        —— 这里 `0 or default` ⇒ 先落回**默认**；
        ② 紧接着 `if timeout_seconds is not None: cfg.timeout_seconds = timeout_seconds`
        —— ⚠ 但 `0` **不是 None** ⇒ 又被**盖回 0**。
        ⇒ 净效果 = **0 秒超时**。
        ⚠ 而 `asyncio.wait_for(task, timeout=0)` 的语义是
        「任务还没开始就取消」⇒ ⚠ **协程体一次都没跑过**。
        ✅ 本条钉住这个真实行为。
        """
        calls = {"n": 0}
        m = TimeoutManager(default_timeout=5.0)
        with pytest.raises(TimeoutError_) as ei:
            _run(m.run_with_timeout(
                functools.partial(_slow, calls=calls, delay=0.0), timeout_seconds=0))
        assert ei.value.timeout_seconds == 0.0
        assert calls["n"] == 0, "a zero timeout cancels before the coroutine ever starts"


class TestConstructorAndEvents:
    """构造校验与事件查询。"""

    def test_default_timeout_must_be_positive(self):
        """⚠ `default_timeout <= 0` ⇒ ValueError。"""
        for bad in (0, -1, -0.5):
            with pytest.raises(ValueError):
                TimeoutManager(default_timeout=bad)

    def test_event_count_starts_at_zero(self):
        """初始没有事件。"""
        assert TimeoutManager().get_event_count() == 0

    def test_get_timeout_events_returns_dicts(self):
        """⚠ `get_timeout_events()` 给的是 **dict**（不是 `TimeoutEvent` 对象）。"""
        m = TimeoutManager(default_timeout=0.05)
        with pytest.raises(TimeoutError_):
            _run(m.run_with_timeout(_slow))
        ev = m.get_timeout_events()[0]
        assert isinstance(ev, dict)
        for key in ("task_id", "timeout_type", "elapsed_seconds",
                    "timeout_seconds", "strategy", "handled", "timestamp"):
            assert key in ev, "event dict should have %r" % key

    def test_clear_events_empties_the_list(self):
        """`clear_events()` 清空。"""
        m = TimeoutManager(default_timeout=0.05)
        with pytest.raises(TimeoutError_):
            _run(m.run_with_timeout(_slow))
        assert m.get_event_count() == 1
        m.clear_events()
        assert m.get_event_count() == 0
        assert m.get_timeout_events() == []

    def test_active_tasks_shows_the_running_task(self):
        """⚠ 运行期间 `get_active_tasks()` 能看到那条任务。"""
        m = TimeoutManager(default_timeout=5.0)
        seen = {}

        async def probe():
            seen["tasks"] = list(m.get_active_tasks())
            return "done"

        _run(m.run_with_timeout(probe))
        assert len(seen["tasks"]) == 1
        assert "remaining_seconds" in seen["tasks"][0]
        assert "deadline" in seen["tasks"][0]

    def test_timeout_event_dataclass_is_importable(self):
        """⚠ `TimeoutEvent` 是公开的 dataclass（主覆盖只测了它的默认值/to_dict）。"""
        ev = TimeoutEvent(task_id="t1")
        assert ev.task_id == "t1"
        assert ev.timeout_type == "execution"
        assert ev.handled is False
