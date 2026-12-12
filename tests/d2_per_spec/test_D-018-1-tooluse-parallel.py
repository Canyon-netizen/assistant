"""D-018-1-tooluse-parallel 测试用例。

测试目标：`agents/bridge/channels.py` 的 `MultiBridgeHub.broadcast`（并行扇出）

⚠ **测的是真实现**（`agents/bridge/channels.py`，C-058「多桥并发」）：
- `broadcast(msg)` 把**一条消息并发送到 N 个 transport**
- 返回值是 `{transport.source: bool}` —— **按 source 归并**，不是按 target
- 一个 transport 都没有时 ⇒ 返回 `{}`

⚠⚠⚴ **为什么它就是 D-018「Parallel Tools」在本仓的落点**

⚗ 规格文件里的样例代码写的是 `from app.agent import Agent` ——
⚠ **那个模块在本仓不存在**（本仓是 `app/backend/…`）。
⇒ 所以这里做的是**能力映射**（与 D-017 → `skills/executor.py::ChainExecutor`、
D-025 → `agents/scorer.py` 同一套路）：
**「把一个负载并发扇出到 N 个目的地」**这件事，本仓有**一处真实现**，
而且是**生产在用**的：

| 生产调用方 | 位置 |
|---|---|
| 每日论文调度推送通知 | `app/backend/proactive_scheduler.py:108,122` |
| 工作流「bridge 步骤」的 hub | `app/backend/workflows_api.py:251-252` |
| 工作流引擎执行 bridge 步骤 | `workflows/engine.py:48,446,1455` |

⚖⚠⚠ **它不是「顺手找的」—— 生产侧给它写下了契约**，
见 `workflows/engine.py:446`：

> `MultiBridgeHub.broadcast()` 的契约恰恰是「**永不抛异常**」

⚗ 引擎还要靠返回值区分**三态**（`{}` = 没配平台 / 全 False = 全挂了 / 部分 False），
⇒ 那个契约一旦破，bridge 步骤的 status 就会**重演 2026-10-01 那个假绿灯**
（注释里写着「实测 5 步全 ok，而 notify 一步都没发出去」）。
⇒ **这个契约值得被钉住**。

⚠⚠⚴ **本文件与既有覆盖的分工（别把重复当增量）**

⚗ `agents/tests/` 里**没有** `test_c6_phase.py` ⇒ `MultiBridgeHub` **零测试覆盖**
⇒ 本文件是**真·新增覆盖**。

⚗ 本仓另有**两个**同形状的并行扇出（`skills/router_extensions.py::MultiLLMRouter.route`
的并发投票、`agents/designer/voting.py` 的并发投票）——
⚠ 它们扇出的是 **LLM 投票**，不是「工具调用」⇒ 本文件不覆盖它们。

⚠ **纯内存、无 IO、无网络、无外部依赖** ⇒ 任何环境都能跑。
"""
from __future__ import annotations

import asyncio

import pytest

# ⚠ **直接导入**：import 失败要**响**（收集期报错），⛔ 不能静默 skip
# ⇒ 否则「模块改名 / 依赖缺失」会让整个文件**绿着但一条没跑**
# （本仓 `agents/tests/`、`tests/d5_per_spec/` 都是直接导入 —— 照它）
from agents.bridge.channels import (
    BridgeMessage,
    BridgeTransport,
    MessageType,
    MultiBridgeHub,
)

_HAS_HUB = True  # 保留标记：各用例里的 skip 分支读起来统一


def _run(coro):
    """跑一个协程。

    ⚠ 本仓**没有 pytest-asyncio**（`pytest.ini` 里没有 `asyncio_mode`、
    依赖里也没有 pytest-asyncio）⇒ 异步用例一律 `asyncio.run(...)`，
    与 `tests/core/test_async_stream.py` 同一写法。
    """
    return asyncio.run(coro)


def _msg(msg_id="m1", target="room"):
    """造一条要广播的消息。"""
    if not _HAS_HUB:
        pytest.skip("agents.bridge.channels not available")
    return BridgeMessage(
        id=msg_id,
        source="test",
        target=target,
        type=MessageType.TEXT,
        content="hello",
    )


class _Recorder(BridgeTransport):
    """一个记录收到什么的 transport。"""

    def __init__(self, source, result=True, raises=None):
        super().__init__()
        self.source = source
        self._result = result
        self._raises = raises
        self.received = []

    async def send(self, msg):
        self.received.append(msg)
        if self._raises is not None:
            raise self._raises
        return self._result


class TestEmptyHub:
    """一个 transport 都没有时。"""

    def test_no_transports_returns_empty_dict(self):
        """⚠⚠ **没有 transport ⇒ 返回 `{}`**（不是 `None`，也不是抛异常）。

        ⚗ 实现第一行就是 `if not self.transports: return {}`。
        ⚖ **这条是生产契约的一部分**：`workflows/engine.py` 靠 `{}`
        区分「用户没配任何平台」与「平台全挂了」。
        """
        hub = MultiBridgeHub()
        assert _run(hub.broadcast(_msg())) == {}

    def test_empty_transport_list_also_returns_empty_dict(self):
        """⚠ 传空列表与不传一样。"""
        hub = MultiBridgeHub(transports=[])
        assert _run(hub.broadcast(_msg())) == {}

    def test_no_transport_is_ever_called(self):
        """⚠ 空 hub 时**没有任何 transport 被调用**（也就不用发请求）。"""
        t = _Recorder("a")
        hub = MultiBridgeHub([t])
        hub.transports.clear()          # 制造「空 hub」
        assert _run(hub.broadcast(_msg())) == {}
        assert t.received == []


class TestBroadcastResults:
    """返回值的三态与归并规则。"""

    def test_single_transport_success(self):
        """⚠ 单个 transport 成功 ⇒ `{"<source>": True}`。"""
        t = _Recorder("feishu")
        hub = MultiBridgeHub([t])
        assert _run(hub.broadcast(_msg())) == {"feishu": True}

    def test_all_transports_succeed(self):
        """⚠ 多个 transport 全部成功 ⇒ 全部 True。"""
        hub = MultiBridgeHub([_Recorder("feishu"), _Recorder("slack")])
        res = _run(hub.broadcast(_msg()))
        assert res == {"feishu": True, "slack": True}

    def test_one_failing_transport_becomes_false(self):
        """⚠⚠ **失败的 transport 变成 `False`，不影响别人。**

        ⚗ `gather(..., return_exceptions=True)` 把异常摊平成结果。
        """
        hub = MultiBridgeHub([
            _Recorder("ok"),
            _Recorder("bad", raises=RuntimeError("boom")),
        ])
        res = _run(hub.broadcast(_msg()))
        assert res == {"ok": True, "bad": False}

    def test_broadcast_never_raises_for_async_transports(self):
        """⚠⚠⚠ **契约：broadcast 永不抛异常**（`workflows/engine.py:446` 明确依赖它）。

        ⚗ 全部 transport 都失败时，调用方**照样拿到一个字典**。
        """
        hub = MultiBridgeHub([
            _Recorder("a", raises=RuntimeError("x")),
            _Recorder("b", raises=ValueError("y")),
        ])
        res = _run(hub.broadcast(_msg()))
        assert res == {"a": False, "b": False}

    def test_result_is_keyed_by_source_not_by_target(self):
        """⚠⚠ 返回值的键是 **`transport.source`**，不是消息的 `target`。

        ⚗ 同一个 target 扇出到多个平台 ⇒ 键仍是各自的 source。
        """
        hub = MultiBridgeHub([_Recorder("feishu"), _Recorder("slack")])
        res = _run(hub.broadcast(_msg(target="同一个群")))
        assert set(res) == {"feishu", "slack"}

    def test_duplicate_sources_collapse_into_one_key(self):
        """⚠⚠⚠ **同 source 的两个 transport 会塌成一个键** —— 一处真缺陷。

        ⚗ 实现是 `{t.source: ... for t, r in zip(self.transports, results)}`
        ⇒ 键重复时**后者覆盖前者** ⇒ ⚠ **结果里少了一个平台**。
        ⚖ 后果：两个都配了飞书的用户，**只会看到一个飞书条目**，
        而其中一个的成败**被静默吞掉**。
        ✅ 本条钉住当前真实行为。
        """
        hub = MultiBridgeHub([
            _Recorder("feishu", result=True),
            _Recorder("feishu", result=False),
        ])
        res = _run(hub.broadcast(_msg()))
        assert list(res) == ["feishu"], "duplicate sources collapse into a single key"
        assert res["feishu"] is False, "the later transport overwrites the earlier one"

    def test_truthy_non_bool_result_becomes_true(self):
        """⚠ 非 bool 的返回值按**真值**归一。"""
        t = _Recorder("weird")
        t._result = {"anything": 1}      # 真的 dict
        hub = MultiBridgeHub([t])
        assert _run(hub.broadcast(_msg())) == {"weird": True}

    def test_false_result_stays_false(self):
        """⚠ 显式 False ⇒ False。"""
        hub = MultiBridgeHub([_Recorder("a", result=False)])
        assert _run(hub.broadcast(_msg())) == {"a": False}


class TestParallelism:
    """⚠⚠ 「并行」这件事本身——本文件最核心的一档。"""

    def test_transports_run_concurrently_not_sequentially(self):
        """⚠⚠⚠ **两个 transport 真的并发跑**，不是一个跑完再跑下一个。

        ⚗ 判据用**事件顺序**（不用耗时 ⇒ 不受机器负载影响）：
        顺序执行 ⇒ `[start a, end a, start b, end b]`；
        并发 ⇒ `[start a, start b, end a, end b]`。
        ⚠ **两个 "start" 都排在第一个 "end" 之前** ⇒ 才是并发。
        """
        order = []

        class Ordered:
            def __init__(self, name):
                self.source = name

            async def send(self, msg):
                order.append(("start", self.source))
                await asyncio.sleep(0.05)
                order.append(("end", self.source))
                return True

        hub = MultiBridgeHub([Ordered("a"), Ordered("b")])
        res = _run(hub.broadcast(_msg()))
        assert res == {"a": True, "b": True}
        first_end = min(i for i, e in enumerate(order) if e[0] == "end")
        assert all(order[i][0] == "start" for i in range(first_end)), (
            "both transports must start before the first one finishes: %r" % (order,)
        )

    def test_a_transport_that_waits_for_another_can_complete(self):
        """⚠⚠⚠ **要真并发才走得通**的场景：两个 transport 互相等一个 barrier。

        ⚗ `asyncio.Barrier(2)`（Python 3.11+）要求**两个都到了**才放行。
        ⇒ 顺序执行时第一个会**永远卡住** ⇒ 用 `wait_for` 设个 2 秒上限
        ⇒ ⚠ 顺序实现下这条会**超时失败**（而不是挂死整个测试）。
        """
        async def scenario():
            # Python 3.10 兼容的两方同步栅栏（asyncio.Barrier 自 3.11 起提供）
            arrived = 0
            gate = asyncio.Event()

            class Waiting:
                def __init__(self, name):
                    self.source = name

                async def send(self, msg):
                    nonlocal arrived
                    arrived += 1
                    if arrived >= 2:
                        gate.set()
                    await gate.wait()
                    return True

            hub = MultiBridgeHub([Waiting("a"), Waiting("b")])
            return await asyncio.wait_for(hub.broadcast(_msg()), timeout=2.0)

        assert _run(scenario()) == {"a": True, "b": True}

    def test_the_same_message_reaches_every_transport(self):
        """⚠ **同一个消息对象**送到每一个 transport（不是各造一份）。"""
        a, b = _Recorder("a"), _Recorder("b")
        hub = MultiBridgeHub([a, b])
        msg = _msg()
        _run(hub.broadcast(msg))
        assert a.received == [msg]
        assert b.received == [msg]
        assert a.received[0] is b.received[0]


class TestContractBoundary:
    """⚠ 契约的**边界**在哪里。"""

    def test_a_synchronously_raising_send_breaks_the_never_raises_contract(self):
        """⚠⚠⚴ **契约只在 transport 的 `send` 是 async 时成立**。

        ⚗ 实现是 `tasks = [t.send(msg) for t in self.transports]`
        ⇒ ⚠ **同步抛出的异常在列表推导里就抛出来了**，压根没进 `gather`
        ⇒ ⚠ broadcast **会**把异常抛给调用方。
        ⚖ 真实的 `BridgeTransport` 子类都是 `async def send` ⇒ 契约成立；
        但契约**没有对非 async 的 send 兜底**。
        ✅ 本条钉住这个边界。
        """

        class SyncRaising:
            source = "boom"

            def send(self, msg):        # ⚠ 不是 async def
                raise RuntimeError("raised before returning a coroutine")

        hub = MultiBridgeHub([SyncRaising()])
        with pytest.raises(RuntimeError):
            _run(hub.broadcast(_msg()))

    def test_a_cancelled_transport_does_not_make_broadcast_raise(self):
        """⚠ 被取消的 transport **不会**让 broadcast 抛出去（契约：永不抛）。"""
        from agents.bridge.channels import BridgeMessage as _BM

        class Cancelling:
            source = "c"

            async def send(self, msg):
                raise asyncio.CancelledError()

        hub = MultiBridgeHub([Cancelling()])
        msg = _BM(id="m", source="test", target="t")
        res = _run(hub.broadcast(msg))
        assert set(res) == {"c"}, "a cancelled transport must still be reported, not raised"

    def test_a_cancelled_transport_is_reported_as_success(self):
        """⚠⚠⚴ **被取消的 transport 被报成「成功」** —— 一处真缺陷。

        ⚗ `gather(return_exceptions=True)` 对**被取消**的子任务返回
        `CancelledError` 实例；
        ⚗ 而 `isinstance(r, Exception)` 对 `CancelledError` 是 **False**
        （Python 3.8+ 起它继承 `BaseException`）⇒ 走 `bool(r)` 那一支
        ⇒ ⚠ `bool(CancelledError())` 是 **True**（异常实例默认真值）
        ⇒ ⚠⚠ **取消被当成了「发送成功」**。
        ✅ 本条钉住当前真实行为（将来若改成判 `BaseException`，这条会红）。
        """
        from agents.bridge.channels import BridgeMessage as _BM

        class Cancelling:
            source = "c"

            async def send(self, msg):
                raise asyncio.CancelledError()

        hub = MultiBridgeHub([Cancelling()])
        msg = _BM(id="m", source="test", target="t")
        res = _run(hub.broadcast(msg))
        assert res == {"c": True}, (
            "a cancelled transport is currently reported as success "
            "(CancelledError is a BaseException, so isinstance(r, Exception) is False)"
        )


class TestHubConstruction:
    """hub 自身的构造与增删。"""

    def test_add_transport_appends(self):
        """⚠ `add_transport` 追加到列表末尾。"""
        hub = MultiBridgeHub()
        hub.add_transport(_Recorder("a"))
        hub.add_transport(_Recorder("b"))
        assert [t.source for t in hub.transports] == ["a", "b"]

    def test_constructor_keeps_the_caller_list_object(self):
        """⚠⚠ **构造时传进来的列表就是 hub 自己那个列表**（不是拷贝）。

        ⚗ 实现是 `self.transports = transports or []` ⇒ 非空列表**原样持有**
        ⇒ ⚠ 外部往那个列表里 append，hub 立刻看得见。
        """
        mine = [_Recorder("a")]
        hub = MultiBridgeHub(mine)
        mine.append(_Recorder("b"))
        assert [t.source for t in hub.transports] == ["a", "b"]

    def test_constructor_with_an_empty_list_creates_a_new_list(self):
        """⚠⚠ **但传空列表时反而拿到一个全新的列表** —— 与上一条不对称。

        ⚗ `transports or []` ⇒ **空列表是 falsy** ⇒ 被换成一个新的 `[]`
        ⇒ ⚠ 调用方之后再往自己那个空列表里 append，**hub 看不见**。
        ⚖ 两条合起来 = 「非空时共享、空时隔离」——
        ⚠ **同一个参数的两种语义**，很容易踩。
        """
        mine = []
        hub = MultiBridgeHub(mine)
        mine.append(_Recorder("b"))
        assert hub.transports == [], "an empty list is replaced by a fresh one"
