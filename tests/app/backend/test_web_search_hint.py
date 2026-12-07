"""搜索失败时给用户的指引，必须与**实际配置**一致。

## 背景

2026-10-06 实测。默认配置（`web_search_provider='arxiv'`）下问一句
「你能做什么内容呢?」，8.0 秒、0 条结果，界面上写的是
「没有搜到结果（网络不通，或所有搜索源都不可用）」。

两处都在描述一个**并不存在**的场景：

1. `resolve_order('arxiv')` 实测只有 `['arxiv']` —— **一个源**。
   「所有搜索源都不可用」暗示有个多源列表在挨个失败。
2. 设置面板写着「中文 query 或非学术问题会自动落到下一个源」——
   默认配置下**根本没有下一个源**。用户照这句话做判断会被误导。

而 `hint`（同一文件里另一条失败路径是带 hint 的）原本只有一种形态：
把四个源的配法全列一遍 —— 对「只配了一个源」的用户是废话，
真正缺的是「你只配了一个源」这个事实。

⇒ 判据钉三件事：单源时必须说清没得换；多源时数得对；
  「没搜到」这条失败路径必须带 hint。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.backend import chat as chat_mod  # noqa: E402
from app.backend.chat import _web_search_actionable_hint  # noqa: E402


@pytest.fixture()
def no_keys(monkeypatch):
    """一个 Key 都没配 —— 就是这台机器的现状。"""
    monkeypatch.setattr(chat_mod, "_web_search_config", lambda: {})


# ── 单源：必须说清「没有备选源」 ─────────────────────────────────────

def test_单源时必须说清没有备选(no_keys):
    hint = _web_search_actionable_hint("arxiv")
    assert "没有备选源" in hint, (
        f"单源配置下必须说清没有备选源，实际={hint}")
    assert "arxiv" in hint, "要点名是哪个源，否则用户不知道要去动哪里"


def test_单源时不得声称顺延过(no_keys):
    """这句话最容易骗到人：用户会以为「没命中就换源了」，于是反复重试。"""
    hint = _web_search_actionable_hint("arxiv")
    assert "已依次尝试" not in hint, (
        f"单源下说「已依次尝试」是假的，实际={hint}")


def test_默认配置就是单源(no_keys):
    """这条锁的是「出厂默认」本身：provider 默认 arxiv ⇒ 只有一个源。

    哪天有人把默认值改成 auto，这��判红提醒你回来改文案
    （因为文案里「只配了一个源」的说法要跟着换）。
    """
    from app.backend.config import AppConfig
    default_provider = AppConfig().llm.web_search_provider
    assert default_provider == "arxiv"
    assert "没有备选源" in _web_search_actionable_hint(default_provider)


# ── 多源：数要对，且不能把已退役的 Bing 算进去 ───────────────────────

def test_auto_模式要数对且不含_bing(no_keys):
    """⚠⚠ 2026-10-06 修：这条原来写死 `assert "5 个源" in hint`。

    而 `60d72e0`（联网搜索…失败指引**按实际源数生成**）已经把文案改成
    从 `resolve_order()` 现算 —— 判据却没跟上，于是后来每加一个源
    这条就红一次。它是 main 上**既存**的一条红，不是新回归。

    ⇒ 改成**从真函数推导**：期望的源数 = `resolve_order("auto")` 里
      剔掉 bing 的个数。这么写之后，加源不用再回来改判据 ——
      而「加源要记得改判据」这条约定，靠人记已经漏过至少三次。

    ⚠ 仍然要单独钉住 bing 不许被算进去（那是它的原意，别在修漂移时丢掉）。
    """
    from skills.network.web_search import resolve_order   # chat.py:2573 用的同一个
    expected = [s for s in resolve_order("auto") if s != "bing"]

    hint = _web_search_actionable_hint("auto")
    assert "bing" not in hint.lower(), (
        f"Bing 已于 2025-08-11 退役、设置面板里是 disabled，"
        f"不该出现在「已尝试」里，实际={hint}")
    assert f"{len(expected)} 个源" in hint, (
        f"剔掉 bing 后应是 {len(expected)} 个源（由 resolve_order 推导），实际={hint}")


def test_auto_模式要点名顺序(no_keys):
    hint = _web_search_actionable_hint("auto")
    assert "已依次尝试" in hint and "arxiv" in hint


# ── 「没搜到」这条失败路径：必须带 hint，措辞必须对得上配置 ────────────

def test_没搜到结果的路径必须带_hint(monkeypatch, no_keys):
    """原来这条分支的 hint 是空的 —— 同一个文件里另一条失败路径有。

    两条失败路径待遇不一致 ⇒ 走这条的用户只看到「没搜到」，
    既不知道源是什么，也不知道下一步做什么。
    """
    from skills.network.web_search import WebSearchOutput

    class _Out:
        results = [{"title": "无 url 的噪声", "error": "arxiv: empty"}]
        provider_used = "arxiv"
        total_ms = 123

    monkeypatch.setattr(chat_mod, "resolve_web_search", lambda f: True)
    out = _web_search_actionable_hint("arxiv")
    assert out, "sanity：指引函数本身应能产出内容"

    # 直接驱动 search_web 的「有 error 但没结果」分支
    import skills.network.web_search as ws
    monkeypatch.setattr(ws, "run", lambda i: _Out())
    r = chat_mod.search_web("任意 query")
    assert r["status"] == "error"
    assert r["hint"], "「搜索源出错」分支缺 hint"
    assert "没有备选源" in r["hint"]


def test_没搜到的措辞不得提所有源(monkeypatch, no_keys):
    """「所有搜索源都不可用」在单源配置下是假的，且不给下一步。"""
    import skills.network.web_search as ws

    class _Out:
        results = []          # 空 → 走「没搜到结果」那条分支
        provider_used = "arxiv"
        total_ms = 7

    monkeypatch.setattr(ws, "run", lambda i: _Out())
    r = chat_mod.search_web("任意 query")
    assert r["status"] == "error"
    assert "所有搜索源" not in r["error"], (
        f"单源下不得说「所有搜索源都不可用」，实际={r['error']!r}")
    assert "arxiv" in r["error"], "错误信息要点名是哪个源"
    assert r["hint"], "这条分支也必须带 hint"


# ── 配了 Key 之后，指引不该再派已做完的活 ───────────────────────────

def test_配了_key_之后不再提示该源(monkeypatch):
    monkeypatch.setattr(chat_mod, "_web_search_config",
                        lambda: {"BOCHA_API_KEY": "x"})
    hint = _web_search_actionable_hint("arxiv")
    assert "博查" not in hint, (
        f"bocha 已配置，不该再让用户去配它，实际={hint}")


# ── 变异自证 ────────────────────────────────────────────────────────

def test_变异_bing_回到列表会判红(monkeypatch, no_keys):
    """把 bing 过滤去掉，提示里就会重新出现「共 6 个源」。

    这是本文件最容易悄悄回归的一处：Bing 已退役这件事只写在
    skills/network/web_search.py 的注释里，DEFAULT_ORDER 里那个 "bing"
    看起来仍然像活的。没有任何其它判据会红。
    """
    import skills.network.web_search as ws
    real = ws.DEFAULT_ORDER
    monkeypatch.setattr(ws, "DEFAULT_ORDER",
                        real[:5] + ["bing"] + real[5:])   # 顺序变一下，确保真的被重新读到
    hint = _web_search_actionable_hint("auto")
    assert "6 个源" not in hint, (
        f"把 Bing 放回列表后仍应被剔掉，实际={hint}")
    assert "bing" not in hint.lower()
