#!/usr/bin/env python3
"""判据：默认端点不可用时的 **loopback 回退**。

## 为什么要有这条（2026-10-07 实测）

本机 `11434`（官方 Ollama.app）没在跑，而手动起的 llama-server 在
`11450`（`/health` 200、`/props` 是 llama-server 的输出）
⇒ `resolve_embed_url()` 一直回落 `11434` ⇒ `_embed_query` 拿不到查询
向量 ⇒ 向量腿整条被跳过 ⇒ `retrieve()` 静默退化成纯 FTS。

⇒ **47867 条向量躺在库里，检索侧一条都用不上。**

配对到 `:11450` 后的实测（同一批查询，`retrieve(top_k=5)`）：

| 查询 | 配对前 top1 | 配对后 top1 |
|---|---|---|
| 如何防止 LLM 产生幻觉 | Token-Guard (KGQA) | **Leveraging Low-Level Symbolic…** |

⚠ 且 RRF 融合里**多出 3 条只有向量腿才能产出的候选**
（0.0264 / 0.0256 / 0.0244，纯 FTS 腿不会给它们）——
这是「机制真生效」的硬证据，不是看标志位转空就下结论。

⇒ 回退的用处：让这件事**不必靠用户手工配**。默认 11434 连不上时
自动试本机已知端点，并如实报出「用的是哪个、为什么不是 11434」。

## ⚠⚠ 这组判据**一条都不许真连网络**

`resolve_embed_url()` 会真的去探 `/health`。而「跑测试那一刻本机
有没有服务」是个**会变的外部状态**：

    服务活着 → 回退选中 11450
    服务死了 → 回退不触发

实测 2026-10-07：20:5x 服务活着时，某条断言 `== 11434` 会**红**；
21:0x 服务被中止的后台任务连带杀死后，它变**绿**。
⇒ 那条判据当时测的不是代码，是**机器状态**。

⇒ 下面每一条都把 `_embed_endpoint_alive` 打桩掉，结论只由代码决定。
  `test_embed_url_resolution.py` 里同样有 4 条是这个毛病，已一并修。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import indexer.search as S                                     # noqa: E402
from indexer.search import (EMBED_URL_ENV, _DEFAULT_EMBED_URL,  # noqa: E402
                            _FALLBACK_EMBED_URLS, embed_url_choice,
                            resolve_embed_url)

DEFAULT_HOSTPORT = "http://localhost:11434"


def _设存活(monkeypatch, 活着的):
    """把探测打桩成「只有 `活着的` 里的端点通」，并清掉缓存。"""
    活 = set(活着的 or ())
    seen = []

    def _alive(url, timeout=1.5):
        seen.append(url.rstrip("/"))
        return url.rstrip("/") in 活

    monkeypatch.setattr(S, "_embed_endpoint_alive", _alive)
    monkeypatch.setattr(S, "_embed_url_resolved_cache", None, raising=False)
    monkeypatch.delenv(EMBED_URL_ENV, raising=False)
    return seen


# ── 正面：回退真的触发

def test_默认端点不通就自动回退(monkeypatch):
    """变异目标：把 `if _embed_endpoint_alive(_DEFAULT_EMBED_URL):` 那个分支
    反过来（默认端点通了才回退）⇒ 这条要红。"""
    _设存活(monkeypatch, ["http://127.0.0.1:11450"])
    assert resolve_embed_url() == "http://127.0.0.1:11450"


def test_多个候选里取第一个活的(monkeypatch):
    """候选是**有顺序**的，不该乱试；也不该回头再探默认端点。"""
    seen = _设存活(monkeypatch, ["http://127.0.0.1:11460"])
    assert resolve_embed_url() == "http://127.0.0.1:11460"
    # ⚠ 第一版把这条写成「默认端点不在 seen 里」—— 而默认端点**必然被探过**
    #   （不回退的前提就是先确认它不通）⇒ 那行断言自相矛盾、恒红。
    #   真正要钉的是**顺序**：默认 → 11450 → 11460 逐个，不跳步。
    assert seen == [DEFAULT_HOSTPORT, "http://127.0.0.1:11450",
                    "http://127.0.0.1:11460"], \
        "探测顺序不对：%r" % (seen,)


def test_默认端点还活着就绝不回退(monkeypatch):
    """绝大多数装法就在 11434 —— 那个环境一个字节都不能变。"""
    seen = _设存活(monkeypatch, [DEFAULT_HOSTPORT, "http://127.0.0.1:11450"])
    assert resolve_embed_url() == DEFAULT_HOSTPORT
    assert "http://127.0.0.1:11450" not in seen, "默认端点可用时还去探候选，白花钱"


def test_全都不通就回落默认(monkeypatch):
    _设存活(monkeypatch, [])
    assert resolve_embed_url() == DEFAULT_HOSTPORT


# ── 负面：回退**绝不能**插手的地方

def test_环境变量优先于回退(monkeypatch):
    """用户配了就是用户的决定 —— 替他改掉就是擅自做主。

    ⚠ 尤其不许「因为本机 11450 活着就忽略用户的远程地址」。
    """
    seen = _设存活(monkeypatch, ["http://127.0.0.1:11450"])
    os.environ[EMBED_URL_ENV] = "http://192.168.1.50:9999"
    try:
        assert resolve_embed_url() == "http://192.168.1.50:9999"
        assert seen == [], "用户已配置时还去探本机端点（%r）" % (seen,)
    finally:
        os.environ.pop(EMBED_URL_ENV, None)


def test_显式参数优先于回退(monkeypatch):
    _设存活(monkeypatch, ["http://127.0.0.1:11450"])
    assert resolve_embed_url("http://10.0.0.9:1234") == "http://10.0.0.9:1234"


def test_关掉回退就回到默认(monkeypatch):
    """`probe_fallback=False` 必须真的关掉 —— 否则调用方无法避开这次探测。"""
    _设存活(monkeypatch, ["http://127.0.0.1:11450"])
    assert resolve_embed_url(probe_fallback=False) == DEFAULT_HOSTPORT


# ── 只探 loopback：不给别人的服务刷请求

@pytest.mark.parametrize("url,期望", [
    ("http://127.0.0.1:11450", True),
    ("http://localhost:11434", True),
    ("http://[::1]:11450", True),           # IPv6 回环同样是 loopback
    ("http://192.168.1.50:9999", False),
    ("http://embed.corp.example.com", False),
    ("not a url", False),
    ("", False),
])
def test_只认loopback(url, 期望):
    assert S._embed_url_is_loopback(url) is 期望, \
        "%s 的 loopback 判定错了" % (url or "<空串>")


def test_候选表里不许出现非loopback(monkeypatch):
    """这条守的是数据本身：回退表是**要挨个去请求**的地址列表。

    放进去一个远程地址 = 每次默认端点不通就去刷别人的机器。
    与 `app/backend/degradation.py:375` `embed_probe_target()`
    那条约束同源。
    """
    远程 = [u for u in _FALLBACK_EMBED_URLS if not S._embed_url_is_loopback(u)]
    assert not 远程, "回退表里混进了非 loopback 地址：%r" % (远程,)


# ── 诊断信息：必须说清「用的是哪个、为什么不是 11434」

def test_回退时要说出理由(monkeypatch):
    _设存活(monkeypatch, ["http://127.0.0.1:11450"])
    url, why = embed_url_choice()
    assert url == "http://127.0.0.1:11450"
    assert "11434" in why, "理由里必须点名默认端点：%r" % why
    assert "11450" in why, "理由里必须说清改用了谁：%r" % why


def test_没回退时理由为空(monkeypatch):
    """否则 `/api/health` 会对着一个「用默认端点」的场景报切换理由。"""
    _设存活(monkeypatch, [DEFAULT_HOSTPORT])
    url, why = embed_url_choice()
    assert url == DEFAULT_HOSTPORT and why == ""


# ── 缓存：**只存成功**

def test_缓存只存成功_失败不得固化(monkeypatch):
    """⚠ 这是本设计里最容易写错的一处。

    若把「探测失败」也缓存住，「后端稍后才起来」这件事就**再也发现不了** ——
    而这恰好是日常最常见的时序（先开 app、后开服务）。
    """
    _设存活(monkeypatch, [])
    assert resolve_embed_url() == DEFAULT_HOSTPORT
    assert S._embed_url_resolved_cache is None, \
        "把失败结果缓存了 ⇒ 服务后来起来也发现不了"

    # 后端这时才起来 —— 必须能被发现
    _设存活(monkeypatch, ["http://127.0.0.1:11450"])
    assert resolve_embed_url() == "http://127.0.0.1:11450"


def test_缓存命中时不再探(monkeypatch):
    """成功结果该缓存：否则每次建检索器都白花 1.5s × 候选数。"""
    seen = _设存活(monkeypatch, ["http://127.0.0.1:11450"])
    assert resolve_embed_url() == "http://127.0.0.1:11450"
    n = len(seen)
    for _ in range(3):
        assert resolve_embed_url() == "http://127.0.0.1:11450"
    assert len(seen) == n, "命中缓存后还在探（%d → %d 次）" % (n, len(seen))


# ── 判据自身：桩必须真的接进生产路径

def test_桩接进了生产路径(monkeypatch):
    """负控 —— 守的是**这组判据的桩**有没有失效。

    上面每一条都靠 `_embed_endpoint_alive` 打桩。若生产代码某天绕开了
    这个函数（自己 `urlopen`、或改用 `detect_backend`），桩会整体失效。

    ⚠⚠ 第一版这里只断言 `seen` 非空 —— 那是**削弱型**检查：
    只要生产代码探过任何东西就绿，而「探的是不是这些端点、按什么顺序」
    它一个字都测不到（本项目的固定盲区：削弱一条判据不是有效变异，
    相应的，削弱一条判据也不是有效检查）。
    ⇒ 现在要求**默认端点在前、候选按表序**逐个都被探到。
    """
    seen = _设存活(monkeypatch, ["http://127.0.0.1:11460"])
    resolve_embed_url()
    assert seen == [DEFAULT_HOSTPORT, "http://127.0.0.1:11450",
                    "http://127.0.0.1:11460"], \
        "探测序列不对 ⇒ 桩没接进生产路径，或回退顺序变了：%r" % (seen,)


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))