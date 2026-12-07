"""tok/s 与首字延迟的换算（`compute_perf`）+ router 的 usage 透出。

## 为什么值得钉

这两个数字是**测量值**，而本项目反复治的病正是「把没测到的东西
渲染成测到了」。所以判据的重点不是「算得对」——那部分很简单——
而是**缺数时的行为**：缺一个数就必须显示缺，绝不能拿别的顶上。

最要防的一条：中文里一个字可能是一个 token 也可能是三个，
所以「字符数 ÷ 秒数」算出来的数字**看起来像速度，实际是量纲错误**。
它叫 `char_s`，永远不叫 `tok/s`。

## 另一条：一个真 bug 的回归

2026-10-06 实测：`skills/router.py` 的流式循环在收到带 `finish_reason`
的块时就 `return`，而 OpenAI 兼容协议的 usage 块**排在它后面**。
⇒ usage 永远读不到，`available: false`。
但这个 bug **完全不显形**：对话正常、内容完整，只是 tok/s 算不出来 ——
很容易被读成「端点不给 usage」而去换端点。
判据 `test_usage_块排在_finish_reason_之后也能读到` 就是钉它。

判据：tests/app/backend/test_perf_metrics.py
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.backend.chat import compute_perf  # noqa: E402


def _p(**kw):
    base = dict(t_send=0.0, t_llm_req=2.0, t_first=3.0, t_end=6.0,
                usage={"available": True, "completion_tokens": 300}, chars=150)
    base.update(kw)
    return compute_perf(**base)


# ── 口径 ───────────────────────────────────────────────────────────

def test_两个首字口径各算各的():
    p = _p()
    assert p["ttft_user_ms"] == pytest.approx(3000.0)   # 发消息 → 首字（含检索）
    assert p["ttft_llm_ms"] == pytest.approx(1000.0)    # LLM 请求 → 首字


def test_生成速度不含首字():
    """行业惯例：首字之前是 prefill，不算生成。"""
    p = _p()
    # 300 tok ÷ 3s 生成 = 100 tok/s（若拿总耗时 6s 会算成 50）
    assert p["gen_tok_s"] == pytest.approx(100.0)
    assert p["e2e_tok_s"] == pytest.approx(50.0)


def test_总耗时与生成耗时():
    p = _p()
    assert p["total_ms"] == pytest.approx(6000.0)
    assert p["gen_ms"] == pytest.approx(3000.0)


# ── 缺数就是缺数 ───────────────────────────────────────────────────

def test_usage_缺失时不给_tok_s():
    p = _p(usage={"available": False, "why": "端点没有在流里返回 usage"})
    assert p["gen_tok_s"] is None
    assert p["e2e_tok_s"] is None
    assert p["output_tokens"] is None
    assert p["usage_available"] is False
    assert p["why"] == "端点没有在流里返回 usage"


def test_usage_缺失时仍有字符速率兜底_且量纲不同():
    p = _p(usage={"available": False, "why": "x"}, chars=150)
    # 150 字 ÷ 6s = 25 字/秒。**这不是 tok/s**，字段名就是 char_s。
    assert p["char_s"] == pytest.approx(25.0)
    assert p["gen_tok_s"] is None


def test_首字没测到时返回_None_而不是_0():
    """未知 ≠ 0。返回 0 会被渲染成「瞬间开始」，那是编造。"""
    p = _p(t_first=None)
    assert p["ttft_user_ms"] is None
    assert p["ttft_llm_ms"] is None
    assert p["gen_ms"] is None


def test_llm_request_time_缺失时只废掉_llm_口径():
    p = _p(t_llm_req=None)
    assert p["ttft_llm_ms"] is None
    assert p["ttft_user_ms"] == pytest.approx(3000.0)


def test_usage_里没有_completion_tokens_也不能编():
    p = _p(usage={"available": True, "prompt_tokens": 100})
    assert p["output_tokens"] is None
    assert p["gen_tok_s"] is None
    assert p["why"], "拿不到 token 数时必须给出原因"


def test_completion_tokens_是脏数据时不崩():
    p = _p(usage={"available": True, "completion_tokens": "不是数字"})
    assert p["output_tokens"] is None
    assert p["gen_tok_s"] is None


def test_generation_耗时为_0_时不除零():
    p = _p(t_first=3.0, t_end=3.0)
    assert p["gen_ms"] == pytest.approx(0.0)
    assert p["gen_tok_s"] is None      # 不能是 inf
    assert p["e2e_tok_s"] is not None  # 总耗时仍有 3s，端到端那个照算


def test_没有文本时不给字符速率():
    p = _p(chars=0, usage={"available": False, "why": "x"})
    assert p["char_s"] is None


def test_负的时间差被夹到_0_而不是负速度():
    """时钟回拨 / 桩写错时不得出现负的 tok/s。"""
    p = _p(t_end=1.0)
    assert p["gen_tok_s"] is None or p["gen_tok_s"] >= 0
    assert p["gen_ms"] == 0.0


def test_单块整包返回时不算失真_gen_tok_s_并标记_burst_delivery():
    """复现 36.32s 首字 + 12ms 尾包 160 tok：绝不能算出 3232 tok/s。"""
    p = compute_perf(
        t_send=0.0, t_llm_req=0.02, t_first=36.32, t_end=36.37,
        usage={"available": True, "completion_tokens": 160}, chars=150, text_chunks=1,
    )
    assert p["burst_delivery"] is True
    assert p["gen_tok_s"] is None
    assert p["e2e_tok_s"] == pytest.approx(4.4)
    assert p["why"] == ""


def test_长首字极短尾包即使未传_text_chunks_也拦截失真_gen_tok_s():
    p = compute_perf(
        t_send=0.0, t_llm_req=0.02, t_first=36.32, t_end=36.37,
        usage={"available": True, "completion_tokens": 160}, chars=150,
    )
    assert p["burst_delivery"] is True
    assert p["gen_tok_s"] is None
    assert p["e2e_tok_s"] == pytest.approx(4.4)


# ── router 的 usage 透出（那条真 bug 的回归） ───────────────────────

def _resp_with(lines):
    """造一个逐行吐 SSE 字节的假响应。"""
    class R:
        def __init__(self): self._ls = list(lines)
        def __iter__(self): return iter(self._ls)
        def close(self): pass
    return R()


def _run_client(client, lines):
    import urllib.request
    real = urllib.request.urlopen
    resp = _resp_with(lines)
    urllib.request.urlopen = lambda *a, **k: resp
    try:
        return list(client.iter_chat_full("系统", "用户"))
    finally:
        urllib.request.urlopen = real


def _client():
    from skills.router import LLMClient
    return LLMClient(base_url="https://example.invalid/v1",
                     api_key="k", model="m")


def test_usage_块排在_finish_reason_之后也能读到():
    """这就是 2026-10-06 踩到的那个 bug。

    OpenAI 兼容端点的顺序是：内容块… → 带 finish_reason 的收尾块
    → **usage 块** → [DONE]。而在 finish_reason 处 return 就永远读不到 usage。

    ⚠ 而且这个 bug 不显形：对话正常、内容完整，只是 tok/s 算不出来。
    """
    lines = [
        'data: {"choices":[{"delta":{"content":"扩散"}}]}\n'.encode(),
        'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n'.encode(),
        'data: {"choices":[],"usage":{"completion_tokens":42}}\n'.encode(),
    ]
    evs = _run_client(_client(), lines)
    done = [e for e in evs if e.get("done")]
    assert done, "流应当收尾"
    u = done[-1].get("usage") or {}
    assert u.get("available") is True, (
        f"usage 没透出来（available={u.get('available')!r}）—— "
        f"端点其实给了，是 finish_reason 处提前 return 把它丢了")
    assert u.get("completion_tokens") == 42


def test_没有_usage_块时如实说不可得():
    lines = [
        'data: {"choices":[{"delta":{"content":"扩散"}}]}\n'.encode(),
        'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n'.encode(),
    ]
    evs = _run_client(_client(), lines)
    u = [e for e in evs if e.get("done")][-1].get("usage") or {}
    assert u.get("available") is False
    assert u.get("why"), "不可得时必须给原因，不能只给一个 false"


def test_正文内容不因少收_usage_而丢失():
    """上面那条修法把 return 挪到了循环外，flush 必须还在。"""
    lines = [
        'data: {"choices":[{"delta":{"content":"扩散模型"}}]}\n'.encode(),
        'data: {"choices":[{"delta":{"content":"是生成模型"}}]}\n'.encode(),
        'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n'.encode(),
    ]
    evs = _run_client(_client(), lines)
    assert "".join(e.get("text") or "" for e in evs) == "扩散模型是生成模型"
    assert len([e for e in evs if e.get("done")]) == 1, "只应当收尾一次"


def test_带_DONE_的流也能正常收尾():
    """另一种端点风格：[DONE] 收尾。两条出口都得通。"""
    lines = [
        'data: {"choices":[{"delta":{"content":"好"}}]}\n'.encode(),
        'data: {"choices":[],"usage":{"completion_tokens":7}}\n'.encode(),
        'data: [DONE]\n'.encode(),
    ]
    evs = _run_client(_client(), lines)
    u = [e for e in evs if e.get("done")][-1].get("usage") or {}
    assert u.get("completion_tokens") == 7


def test_发出去的请求里带着_stream_options():
    """不发这一行，端点默认不给 usage —— 整条链路上一个 token 数都没有。"""
    import json as _json
    import urllib.request
    c = _client()
    seen = []
    real = urllib.request.urlopen
    urllib.request.urlopen = lambda req, *a, **k: (
        seen.append(_json.loads(req.data.decode())), _resp_with([]))[1]
    try:
        list(c.iter_chat_full("系统", "用户"))
    finally:
        urllib.request.urlopen = real
    assert seen, "应当发出过一次请求"
    assert seen[0].get("stream_options") == {"include_usage": True}