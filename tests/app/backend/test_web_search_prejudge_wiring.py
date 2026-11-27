"""预判闸门的**接线**判据：纯函数对了，事件里未必带得上。

## 为什么要单独钉接线

`judge_web_search_need` 的单元判据在
`tests/app/backend/test_web_search_prejudge.py`。但那只证明「函数算得对」，
不证明「聊天那条路真的调了它」—— 而这次要治的病恰恰是**触发层**
（`if web_search and slash is None and not workflow_ran` 三个条件全是
过程性的，没有一个在问这句话值不值得查）。

接线断掉时症状和「闸门不存在」一模一样：照样联网、照样 8 秒。
所以这里从 `stream_chat_response` 出发，抓真实 SSE 事件。

## 抓什么

1. 元问题 + 开关开着 ⇒ **一次 search_web 都不许发生**（不是「发生了但没显示」）
2. `web_search_skipped` 的 reasons 里必须带着**预判那条理由**
3. 跳过时的 hint 不得再说「可以开启联网」——用户可能本来就开着，
   而真正情况是这句话不用查。指错方向的提示比没有提示更坏。
4. 反向对照：研究提问**照常联网**。没有这条，前三条可以靠「永远跳过」骗过去。
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.backend import chat as chat_mod  # noqa: E402


def _events(gen):
    """把 SSE 字节流解成事件字典列表。"""
    out = []
    for raw in gen:
        text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)
        for line in text.splitlines():
            line = line.strip()
            if not line.startswith("data:"):
                continue
            try:
                out.append(json.loads(line[5:].strip()))
            except ValueError:
                pass
    return out


@pytest.fixture()
def wired(monkeypatch):
    """把联网与 LLM 换成可控桩，记录「有没有真的去搜」。"""
    calls: list[str] = []

    def fake_search(query, *a, **kw):
        calls.append(query)
        return {"status": "ok", "query": query, "provider": "arxiv",
                "total_ms": 1, "error": "", "hint": "",
                "results": [{"title": "桩结果", "url": "http://x/1",
                             "snippet": "桩", "source": "arXiv"}]}

    monkeypatch.setattr(chat_mod, "search_web", fake_search)
    monkeypatch.setattr(chat_mod, "generate_reply_full",
                        lambda *a, **kw: ("桩回答", "", ""))
    # rstat 是**带 state 的 dict**（不是状态字符串）—— 缺 state 时
    # local_search_status 事件会被整个丢掉（chat.py 里 `_local_search_status`
    # 的 docstring 写了这条），桩给错形状会让本文件测不到它要测的东西。
    monkeypatch.setattr(chat_mod, "retrieve_sources_detailed",
                        lambda *a, **kw: ([], {"state": chat_mod.RETR_SKIPPED,
                                               "reason": "桩"}))
    monkeypatch.setattr(chat_mod, "build_context_text", lambda *a, **kw: "")
    monkeypatch.setattr(chat_mod, "build_skill_catalog_prompt", lambda *a, **kw: "")
    monkeypatch.setattr(chat_mod, "_config_reasoning_mode", lambda: "default")
    return calls


def _run(message, web_search=True):
    gen = chat_mod.stream_chat_response(
        session_id="", message=message, web_search=web_search)
    return _events(asyncio.run(_collect(gen)))


async def _collect(gen):
    return [chunk async for chunk in gen]


# ── 该跳过 ──────────────────────────────────────────────────────────

def test_元问题不许真的联网(wired):
    """这是整件事的核心断言：不是「搜了但没显示」，是**一次都不搜**。"""
    ev = _run("你能做什么内容呢?", web_search=True)
    assert wired == [], f"预判失效：仍然真的去联网搜了 {wired}"
    assert not [e for e in ev if e.get("type") == "web_search_started"], (
        "发了 web_search_started，说明已经进到阻塞步骤里")
    assert not [e for e in ev if e.get("type") == "web_search"], (
        "发出了 web_search 事件，说明搜了并拿到了结果")


def test_跳过理由必须带着预判那条(wired):
    ev = _run("你能做什么内容呢?", web_search=True)
    skipped = [e for e in ev if e.get("type") == "web_search_skipped"]
    assert len(skipped) == 1, f"应当恰好发一条 web_search_skipped，实得 {len(skipped)}"
    reasons = skipped[0].get("reasons") or []
    assert reasons, "reasons 为空 ⇒ 界面上只剩一句「没联网」，像故障"
    assert any("无需检索" in r for r in reasons), (
        f"reasons 里没有预判的理由，实际={reasons} —— "
        "用户会以为是自己关了开关")


def test_跳过时的提示不得指向开关(wired):
    """开关本来就开着时说「可以开启联网」，指的是用户没做错的那件事以外的事。"""
    ev = _run("你能做什么内容呢?", web_search=True)
    hint = [e for e in ev if e.get("type") == "web_search_skipped"][0].get("hint", "")
    assert "开启联网" not in hint, (
        f"hint={hint!r} —— 预判跳过却提示去开开关，"
        "而用户本来开着，指错方向")


# ── 反向对照：没有这条，上面三条可以靠「永远跳过」骗过去 ──────────────

@pytest.mark.parametrize("q", [
    "最近 arXiv 上关于 test-time scaling 的新论文有哪些",
    "你能帮我分析一下这篇论文的实验设计吗",
    "你能做什么，顺便帮我把上次那个实验重新跑一遍",
])
def test_研究提问照常联网(wired, q):
    ev = _run(q, web_search=True)
    assert wired == [q], f"「{q}」是研究提问却没联网，模型会只能凭参数知识编"
    assert [e for e in ev if e.get("type") == "web_search"], "应发出 web_search 事件"


# ── 开关关闭时，理由和提示都得指向开关 ────────────────────────────────

def test_开关关闭时理由仍指向开关(wired):
    ev = _run("你能做什么内容呢?", web_search=False)
    skipped = [e for e in ev if e.get("type") == "web_search_skipped"][0]
    reasons = skipped.get("reasons") or []
    assert "开关未开启" in reasons, f"reasons={reasons}"
    # 开关已经关了就不必再补一条「而且这句也不用搜」——那是噪音
    assert not [r for r in reasons if "无需检索" in r], (
        f"开关已关，reasons 里不该再叠一条预判理由：{reasons}")
    assert "开启联网" in (skipped.get("hint") or ""), (
        "开关关闭时 hint 应当提示可以开启联网")
    assert wired == []
