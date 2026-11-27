#!/usr/bin/env python3
# workflows/tests/test_render_signal.py
#
# 被测对象：workflows/engine.py 的 _render_signal / _result_error_signals
#
# 为什么钉：2026-10-01 修 citation_network 时发现的既有问题 ——
# 错误信号的值**经常是列表**，而原来直接 str(val)，出来的是 Python repr：
#
#     benchmark_runner  {"errors": ["配置校验失败: ..."]}  → "['配置校验失败: ...']"
#     paper_review      {"errors": ["JSON 解析失败: ..."]} → "['JSON 解析失败: ...']"
#     citation_network  {"errors": [{"stage":..., "message":...}]} → "[{'stage': ...}]"
#
# 这些字符串会原样进 StepRun.warning，再原样进模型上下文和前端卡片。
# 引号、方括号、Python 字面量语法，对读的人是噪声。
#
# 运行：python3 -m pytest workflows/tests/test_render_signal.py -q
"""错误信号必须渲染成人读得懂的文字。"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from workflows.engine import _classify_result, _render_signal  # noqa: E402
from workflows.engine import _result_error_signals  # noqa: E402


def test_字符串列表_不能出现引号和方括号():
    out = _render_signal(["配置校验失败: bad", "第二个原因"])
    assert "[" not in out and "]" not in out
    assert "'" not in out
    assert "配置校验失败: bad" in out
    assert "第二个原因" in out


def test_结构化明细_取类型和消息而不是整个_dict():
    out = _render_signal([{"stage": "get_references", "paper_id": "1706.03762",
                           "type": "RuntimeError", "message": "S2 rate-limited (429)"}])
    assert "S2 rate-limited (429)" in out
    assert "RuntimeError" in out
    # 整块 dict 的 repr 不该出现
    assert "{'stage'" not in out
    assert "paper_id" not in out


def test_结构化明细_只有_message_时也能渲染():
    assert "出错了" in _render_signal([{"message": "出错了"}])


def test_结构化明细_既无message也无error_时降级为键值对():
    out = _render_signal([{"kind": "scanned", "pages": 3}])
    assert "kind=scanned" in out


def test_条目过多_要截断并说明还有几条():
    out = _render_signal(["a", "b", "c", "d", "e", "f"])
    assert "另有 3 条" in out
    assert "f" not in out          # 第 4 条之后的不再逐条列出


def test_非列表值_行为不变():
    """这是绝大多数情况，别把普通字符串搞坏。"""
    assert _render_signal("就是普通错误") == "就是普通错误"
    assert _render_signal(42) == "42"


def test_空列表_不崩():
    # _is_blank 已经会挡掉空列表，这里是纯函数的兜底行为
    assert _render_signal([]) == "[]"


def test_端到端_列表型错误信号现在是人话():
    """真的打一次 _classify_result，确认 partial 的 message 不含 Python 字面量。"""
    result = {"graph": {"nodes": [{"id": "a"}]},
              "errors": [{"stage": "get_references", "type": "RuntimeError",
                          "message": "S2 rate-limited (429)"}]}
    state, message = _classify_result(result)
    assert state == "partial"
    assert "[{" not in message
    assert "S2 rate-limited (429)" in message


def test_signals_逐条收集_不吞掉任何一个():
    result = {"error": "第一处", "errors": ["第二处"], "warning": "第三处"}
    signals = _result_error_signals(result)
    joined = " ".join(signals)
    for frag in ("第一处", "第二处", "第三处"):
        assert frag in joined


# ── 接线测试 ──
#
# 上面 8 条打的是 _render_signal 本身，**它有没有被真正用上它们全绿**。
# 实测：把 _result_error_signals 里的 _render_signal(val) 改回 str(val)，
# 上面只有最后一条会红 —— 8 条绿灯是假的。
# 所以下面这几条只打公开路径 _result_error_signals / _classify_result，
# 它们才是「实现被回退时必须变红」的那几道闸。

def test_接线_字符串列表型信号_不得出现引号():
    signals = _result_error_signals({"errors": ["配置校验失败: bad"]})
    assert len(signals) == 1
    assert "[" not in signals[0] and "'" not in signals[0]


def test_接线_结构化信号_不得出现_dict_repr():
    signals = _result_error_signals(
        {"errors": [{"stage": "get_references", "message": "S2 rate-limited (429)"}]})
    assert "[{" not in signals[0]
    assert "S2 rate-limited (429)" in signals[0]


def test_接线_多信号混合时每条都是人话():
    signals = _result_error_signals({
        "error": "普通字符串错误",
        "errors": [{"type": "ValueError", "message": "结构化错误"}],
        "warning": ["警告一", "警告二"],
    })
    joined = "\u3001".join(signals)
    assert "普通字符串错误" in joined
    assert "结构化错误" in joined
    assert "警告一" in joined
    assert "[" not in joined and "'" not in joined


def test_接线_回退到_str_时本文件必须变红():
    """自证：把实现改回 str(val)，这条会红（它直接断言公开路径的输出形状）。"""
    signals = _result_error_signals({"errors": [{"type": "E", "message": "M"}]})
    # 无论实现怎么写，公开路径的输出都必须是「一条可读文本」而不是 Python 字面量
    assert signals and isinstance(signals[0], str)
    assert signals[0].strip() == "E: M"
