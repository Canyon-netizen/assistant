# -*- coding: utf-8 -*-
"""`skills/research/arxiv_search.py` 的**字段前缀**判据。

## 为什么要有这个文件（2026-10-07 真库试跑实测）

arXiv 的 `search_query` 要的是 `字段:值`。**裸词发过去不报错**，
只会返回一堆只沾一个词的论文。同一句 `language model reasoning`：

    裸词      → A New Model for the Income Distribution
                Impact of Correlated Test-Mass Noise on Stochastic …
                The neutrino magnetic moment and supernovae …     ← 3/5 无关
    all:"…"   → Enhancing Diffusion Language Models with …
                Hybrid Latent Attention for Looped Language Models  ← 5/5 相关

而 `scripts/papers/arxiv_pull.py` 会照实报「✅ 完成 · 新增 3」并把那 3 篇入库
—— **每晚一批无关论文，配一个绿灯**。

真实库实测：2929 条 arXiv 行**全都**没有 `pulled_via=arxiv_api`，
即这个坑**还没炸**，只因夜间任务从未成功跑过（launchd 装不上）。
⇒ 修它的窗口就是装 launchd 之前。

## 判据强度说明

这些用例把 `_fetch_with_retry` 打桩，验的是**发出去的检索式**，
不验 arXiv 的真实排序质量（那要联网且不可复现）。
真实相关性由 2026-10-07 的实测记录在上方，两者是互补的，不是互相替代。
"""
from __future__ import annotations

import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import skills.research.arxiv_search as m   # noqa: E402

ATOM = "http://www.w3.org/2005/Atom"


def _feed(n: int) -> bytes:
    entries = "".join(
        '<entry><id>http://arxiv.org/abs/2601.%05d</id><title>t%d</title>'
        '<summary>s</summary>'
        '<author><name>a</name></author>'
        '<published>2026-01-01T00:00:00Z</published>'
        '<updated>2026-01-01T00:00:00Z</updated>'
        '<link href="http://arxiv.org/abs/2601.%05d"/>'
        '</entry>' % (i, i, i)
        for i in range(n))
    return ('<?xml version="1.0"?><feed xmlns="%s">%s</feed>'
            % (ATOM, entries)).encode()


class _Net:
    """记录每次发出的 `search_query`，并按脚本逐次返回。"""

    def __init__(self, *results: int):
        self.results = list(results)
        self.queries: list[str] = []
        self._orig = m._fetch_with_retry

    def __enter__(self):
        def _fake(url, timeout=None, retries=None):
            self.queries.append(
                parse_qs(urlparse(url).query).get("search_query", [""])[0])
            return _feed(self.results.pop(0))
        m._fetch_with_retry = _fake
        return self

    def __exit__(self, *exc):
        m._fetch_with_retry = self._orig


# ─────────────────── 补前缀 ───────────────────

def test_A1_裸关键词必须补字段前缀():
    with _Net(3) as net:
        out = m.run(query="language model reasoning", max_results=3, retries=0)
    assert isinstance(out, list), out
    assert net.queries == ['all:"language model reasoning"'], net.queries
    # ⚠ 关键：绝不能把裸词发出去 —— 那正是无关论文的来源
    assert not net.queries[0].startswith("language"), net.queries


def test_A2_用户写了arXiv语法就原样发():
    """三种都不许被包起来 —— 包了就改坏了用户的本意。"""
    for q in ('au:vaswani', 'au:vaswani AND ti:attention',
              'all:"attention is all you need"', '(a) OR (b)'):
        with _Net(1) as net:
            m.run(query=q, max_results=1, retries=0)
        assert net.queries == [q], "%r 被改成了 %r" % (q, net.queries[0])


def test_A3_首尾空白先规整再补前缀():
    with _Net(1) as net:
        m.run(query="  transformer  ", max_results=1, retries=0)
    # ⚠ 单词查询走 `all:x` 而不是 `all:"x"`：两者对单词等价，
    #   先短语再退回等于白打一次往返（判据 A3b 钉住这一点）。
    assert net.queries == ["all:transformer"], net.queries


def test_A3b_单词查询不得多打一次请求():
    with _Net(0) as net:
        m.run(query="transformer", max_results=1, retries=0)
    assert len(net.queries) == 1, "单词查询多打了 %d 次：%r" % (
        len(net.queries), net.queries)
    assert net.queries[0] == "all:transformer", net.queries


# ─────────────────── 短语 0 条才退回 AND ───────────────────

def test_A4_短语有结果时不得多发一次请求():
    with _Net(3) as net:
        out = m.run(query="language model reasoning", max_results=3, retries=0)
    assert len(out) == 3
    assert len(net.queries) == 1, "多发了 %d 次：%r" % (len(net.queries), net.queries)


def test_A5_长短语0条必须退回词间AND():
    """实测 `all:"representation steering activation"` 真库返回 0 条。"""
    with _Net(0, 4) as net:
        out = m.run(query="representation steering activation",
                    max_results=4, retries=0)
    assert len(out) == 4, out
    assert len(net.queries) == 2, net.queries
    assert net.queries[0] == 'all:"representation steering activation"'
    assert net.queries[1] == ("all:representation AND all:steering "
                              "AND all:activation"), net.queries[1]


def test_A6_解析失败不得触发退回重试():
    """网关/限流返回的错页与检索式无关，重试只是白花一次请求。

    ⚠ 判据必须**数请求次数**：只断言「返回了 error」的话，
      多打的那一次完全看不见 —— 变异台架 N5 实测就是打不红，
      因为它只看结果不看请求数。
    """
    calls = []
    orig = m._fetch_with_retry

    def _fake(url, timeout=None, retries=None):
        calls.append(url)
        return b"<html>rate limited</html>"

    m._fetch_with_retry = _fake
    try:
        out = m.run(query="language model reasoning", max_results=3, retries=0)
    finally:
        m._fetch_with_retry = orig
    assert isinstance(out, dict), out
    assert out.get("error"), out
    assert out["papers"] == [], out
    assert len(calls) == 1, "解析失败仍打了 %d 次请求" % len(calls)


def test_A11_中文查询不得被补前缀也不得退回():
    """arXiv 只索引英文 ⇒ 中文 0 条的原因是**语言**，不是「没写字段:值」。

    补前缀再退一档，等于在真正的解法（`_rewrite_zh_to_en` 那条
    中文→英文改写）前面白烧两次请求。
    """
    with _Net(0, 0, 0) as net:
        out = m.run(query="大模型推理加速", max_results=3, retries=0,
                    auto_zh=False)
    assert net.queries == ["大模型推理加速"], net.queries
    assert out == [] or (isinstance(out, list) and out == []), out


# ─────────────────── 归一化痕迹要透出，但不蹭 query_used ───────────────────

def test_A7_补了前缀要透出且用独立键():
    with _Net(2) as net:
        out = m.run(query="language model reasoning", max_results=2, retries=0)
    for p in out:
        assert p.get("query_normalized") == 'all:"language model reasoning"', p
        # ⚠ 绝不能写进 `query_used`：那个键专指「中文被翻成英文」
        #   （test_arxiv_zh_bridge 的 test_case_010/011 把语义钉死了）。
        #   混用会让「补了个字段前缀」看起来像「翻译过了」。
        assert "query_used" not in p, p


def test_A8_原样发出时不得挂归一化标记():
    with _Net(1) as net:
        out = m.run(query="au:vaswani", max_results=1, retries=0)
    assert "query_normalized" not in out[0], out[0]


# ─────────────────── categories 拼在归一化之后 ───────────────────

def test_A9_分类过滤要包住归一化后的检索式():
    with _Net(1) as net:
        m.run(query="language model reasoning", max_results=1,
              categories=["cs.AI"], retries=0)
    q = net.queries[0]
    # 结构必须是 (归一化式) AND (分类) —— 若把裸词包进去，分类过滤形同虚设
    assert q == '(all:"language model reasoning") AND (cat:cs.AI)', q


# ─────────────────── 既有守卫不许被破坏 ───────────────────

def test_A10_空query依旧一次请求都不发():
    with _Net() as net:
        m.run(query="   ", max_results=3, retries=0)
    assert net.queries == [], net.queries


# ─────────────── 规则表里唯一那条 AND 写法（2026-10-14 逐条改）───────────────
#
# ⚠⚠ **为什么只有一条**：`skills/research/arxiv_search.py:1962` 的
#   `if err or papers: break` 在短语返回 ≥1 条时就停 ⇒ AND 档跑不到。
#   `value_alignment` 恰好卡在这个缺口上：
#
#     短语 all:"value alignment language model"  total=1，那 1 篇 **0/1 相关**
#     AND  all:value AND all:alignment AND …    total=2026，top-20 里 4 条相关
#
# ⇒ 现状每轮拿 **0 篇相关**，改后约 **4 篇**。
# ⛔ **不能全局改**：实测会让 `LLM alignment` 55%→0%（同音异义）、
#   `model interpretability` 20%→10%、`language model reasoning` 55%→35%
#   ⇒ 为修好 1 条而弄坏 8 条现在正确的。
#
# ⚠⚠ 下面两条判据就是为了让「只准改这一条」变成**可执行的约束**，
# 而不是靠人记住 —— 否则下一次「顺手统一一下」就会把 8 条弄坏。
def _and_written_rules():
    """规则表里带 arXiv 语法/字段前缀的规则（= 直接进 AND/单发那一档）。"""
    from db.arxiv_pull import FIELD_RULES
    return {r["label"]: r["query"] for r in FIELD_RULES
            if not m._is_bare_phrase(r["query"])}


def test_A12_规则表里只准有一条用AND写法():
    """⚠⚠ 双边夹逼：多了是「推广了未经实测的改动」，
    少了是「有人把这条改回去了」而没人发现。

    ⚠ 期望写成**集合相等**而不是「至少有一条」——
    「至少」在有人误改第二条时仍然绿，等于没钉。
    """
    got = _and_written_rules()
    assert got == {
        "value_alignment":
            "all:value AND all:alignment AND all:language AND all:model",
    }, ("写死 AND 的规则集合变了 ⇒ 要么有人推广了未经实测的改动"
        "（实测全局改会把 LLM alignment 55%→0%%），"
        "要么有人把 value_alignment 改回裸短语（那样它每轮拿 0 篇相关）：%r" % got)


def test_A13_那条AND写法原样发出且只发一次():
    """⚠⚠ 钉「发出去的串」而不是「发了几次」——
    ⚗ 短语侧**也是**一次请求（它在 total=1 处 break），
    ⇒ 用请求数当判据会**恒绿**。

    真正变的只有两件事：发出去的字符串、以及拿回来的东西。
    """
    q = _and_written_rules()["value_alignment"]
    with _Net(2) as net:
        m.run(query=q, max_results=2, retries=0)
    assert net.queries == [q], (
        "AND 写法必须**原样**发出：不能套 `all:\"…\"`（那就变回短语侧了）、"
        "也不能被 `_as_and_terms` 重组。实发 %r" % (net.queries,))


# ⚠⚠⚴ **生产串含 `categories`** —— 而本条钉的正是
# 「**实测过的那个串 == 生产真正发的那个串**」
#
# ⚠⚠⚴ 我第一版量的是**不带 `categories` 的裸串**（AND total=**2026**），
#   却把它当成**带分类的生产串**（total=**1459**）的依据，
#   写进了 `a1e46b29` 的 commit message 与 CLAUDE.md，
#   还点名了一篇*根本不在带分类结果里*的论文
#   （*Rawlsian Alignment Scaffold for Governance*）。
#   ⇒ **量的东西与被改的东西不是同一个查询。**
#
# ⚠ 本条让这件事**可执行**：生产串一变（改 `categories`、改拼接逻辑…）
#   判据立刻红，而不是让下一个读者继续引用一个已经过期的数。
def test_A15_生产串必须与实测口径逐字节一致():
    from db.arxiv_pull import FIELD_RULES
    rule = [r for r in FIELD_RULES if r["label"] == "value_alignment"][0]
    with _Net(1) as net:
        m.run(query=rule["query"], max_results=1,
              categories=rule["categories"], retries=0)
    # ⚠ 这串来自 `.runtime/probe_v12_replay.py` 的**抓取重放**实测
    #   （用 `_fetch_with_retry` 替身截下 `run()` 真正会发的 URL）
    want = ("(all:value AND all:alignment AND all:language AND all:model)"
            " AND (cat:cs.LG OR cat:cs.CL)")
    assert net.queries == [want], (
        "生产串变了 ⇒ 那个 total=1459 的实测**已不适用于现在的生产串**。"
        "⚗ 重跑 `.runtime/probe_v12_replay.py`（它抓生产串再重放，"
        "不会因手拼而过期）并更新本判据与文档。实发 %r" % (net.queries,))
