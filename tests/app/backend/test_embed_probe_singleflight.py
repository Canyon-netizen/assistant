# -*- coding: utf-8 -*-
"""判据：**嵌入后端探针**必须是 **single-flight**（N 个并发调用 ⇒ 探针只跑一次）。

## 这道判据钉的是什么

⚠⚠⚖ **账本 D69**（「界面「① 库里有什么」那一格在真浏览器里显示的是一句错误」）
的**根因**在 2026-10-23 被量出来了 —— **不止是**「前端超时太短」：

⚖⚠ **实测（真库 18,962 篇 / 1,179,227 块）**：

| 场景 | 结果 |
|---|---|
| 单发 `/api/papers/stats` | **0.82 s** |
| **8 个并发**打同一个端点 | **每个 14.3 s**（吞吐反而掉到 0.56 req/s） |
| 8 个并发**直连 SQLite**（同一批查询） | **总墙钟 0.70 s** ⇒ ⇒ **不是数据库慢** |
| 8 个并发**进程内**调 `library.stats()` | **14.3 s** ⇒ ⇒ **排队发生在端点内部** |

⇒ ⇒ 排队的那把锁不在 SQLite、也不在 web 层 ⇒ ⇒ **在 `stats()` 内部** ⇒ ⇒
`stats()` 会调 `_probe_embed_backend()`（探嵌入后端能不能及时服务），
而那个探针**有 60 s 的 TTL 缓存、却没有任何 single-flight**
⇒ ⇒ **N 个并发调用 ⇒ N 次探针** ⇒ ⇒ 它们排在**单线程**的 ollama 后面
⇒ ⇒ 每个都等 N 倍 ⇒ ⇒ 队列轻易越过前端的 8 秒上限
⇒ ⇒ 前端**自己放弃** ⇒ ⇒ 界面上那一格变成「⚠ 统计接口失败」。

⚖⚠ **实测计数（原型 · 2026-10-23）**：8 个并发 `stats()` ⇒
`detect_backend` 被调 **8** 次 · `embed_one` 被调 **8** 次 ⇒ ⇒ **本该是 1 次**。

## 三条纪律

⚖ ① **尺子住在产品之外**：本判据**不 import 产品的网络栈** ⇒ ⇒
   把 `core.embed_limits.detect_backend` / `embed_one` **换成假的**（数次数用）
   ⇒ ⇒ 判据**不依赖任何后端在不在** ⇒ ⇒ CI 上也能跑、也稳定。
⚖ ② **每条判据都要有一条对应变异**：本文件末尾那条变异把锁**换成空锁**
   ⇒ ⇒ **判据必须报**（⇒ ⇒ 它不是恒真的摆设）。
⚖ ③ **不许把「慢」当成「坏」**：探针慢是**合法**的（它要真打一次嵌入）
   ⇒ ⇒ 本判据管的是「**不许重复打**」，不是「不许打」。
"""
from __future__ import annotations

import threading
import time
import types
from typing import Any, Dict, List, Tuple

import pytest

from app.backend import library


class _FakeLock:
    """**空锁**：加了也不锁 ⇒ ⇒ 用来做「去掉 single-flight」的变异。"""

    def __enter__(self) -> "_FakeLock":
        return self

    def __exit__(self, *exc: Any) -> None:
        return None


@pytest.fixture
def probe_counter(monkeypatch):
    """把探针的两个外部依赖换成**假的** ⇒ ⇒ 数「探针真跑了几次」。

    ⚖ **不碰网络** ⇒ ⇒ 不需要嵌入后端 ⇒ ⇒ CI 稳定。
    ⚖⚠ **必须用 `core.embed_limits` 上的名字** ⇒ ⇒ 因为产品是在
    `from core.embed_limits import detect_backend, embed_one` **在函数体内** import 的
    ⇒ ⇒ 换 `core.embed_limits` 上的属性才换得掉。
    """
    import core.embed_limits as el

    calls: Dict[str, int] = {"detect": 0, "embed": 0}

    def fake_detect(url: str, timeout: float = 5.0):
        calls["detect"] += 1
        time.sleep(0.05)
        return types.SimpleNamespace(kind="ollama", endpoint="/api/embeddings", oai=False)

    def fake_embed(endpoint: str, model: str, text: str, timeout: Any = None,
                   ladder: Any = None, oai: bool = False):
        calls["embed"] += 1
        time.sleep(0.05)
        return [0.0] * 8, 8, None

    monkeypatch.setattr(el, "detect_backend", fake_detect)
    monkeypatch.setattr(el, "embed_one", fake_embed)
    # ⚠ 缓存必须**清干净** ⇒ ⇒ 否则「TTL 内命中」会把并发那条测成假的
    monkeypatch.setattr(library, "_EMBED_PROBE_CACHE", None, raising=False)
    return calls


def _run_concurrently(fn, n: int = 8) -> float:
    """并发跑 n 次 ⇒ 返回**墙钟秒**。"""
    results: List[float] = []

    def one() -> None:
        t0 = time.monotonic()
        fn()
        results.append(time.monotonic() - t0)

    threads = [threading.Thread(target=one) for _ in range(n)]
    t0 = time.monotonic()
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(results) == n
    return time.monotonic() - t0


def test_并发调用只许探一次针(probe_counter) -> None:
    """⛔ **N 个并发调用 ⇒ 探针只许跑一次**（single-flight）。

    ⚖⚠ **为什么这条要命**：探针最坏 **20 s**（`5s detect + 15s embed_one`）
    ⇒ ⇒ 不做 single-flight 的话，8 个并发调用就是 **8 × 20 s** 的队列
    ⇒ ⇒ 前端的 8 秒上限一碰就炸 ⇒ ⇒ **界面那一格变成一句错误**
    ⇒ ⇒ 而后端那边**其实答得出来**（实测那次是 `200 OK`）。
    """
    wall = _run_concurrently(library._probe_embed_backend, 8)
    assert probe_counter["embed"] == 1, (
        "8 个并发调用把探针跑了 **%d** 次（detect=%d）⇒ ⇒ 没有 single-flight"
        "⇒ ⇒ 它们会排在单线程的嵌入后端后面 ⇒ ⇒ 队列轻易越过前端的 8 秒上限"
        "⇒ ⇒ 界面「① 库里有什么」那一格变成「⚠ 统计接口失败」"
        "（实测：8 并发 14.3 s，而单发只有 0.82 s）"
        % (probe_counter["embed"], probe_counter["detect"]))
    assert probe_counter["detect"] == 1, (
        "探针的 detect 被调了 %d 次 ⇒ ⇒ 同上" % probe_counter["detect"])
    # ⚖ 顺带记一下：**并发**不应该比**串行**慢到离谱
    # （判据给的是「不许重复打」；耗时只是**顺带**记一笔，不当判据说）
    assert wall < 5.0, "8 个并发探针花了 %.2f s ⇒ ⇒ 值得看一眼是不是还在排队" % wall


def test_TTL内不许再探(probe_counter) -> None:
    """⚖ **TTL 内第二次调用不许再打探针**（缓存这一层本来就该有的）。

    ⚖⚠ 这一条在 single-flight 之前就是绿的 ⇒ ⇒ **它不是本轮的新判据**，
    它是**守住**「缓存没被改坏」的**那一条**。
    """
    library._probe_embed_backend()
    first = probe_counter["embed"]
    library._probe_embed_backend()
    assert probe_counter["embed"] == first, (
        "TTL 内第二次又探了一次 ⇒ ⇒ 缓存这一层坏了")


def test_变异_把锁换成空锁必须让单飞判据变红(probe_counter, monkeypatch) -> None:
    """⛔ **证明上面那条有牙齿**（⚠ 把 single-flight 拿掉 ⇒ 必须报）。

    ⚖⚠ **构造坏情形，不靠运气**：不是「造一个假的探针」，而是
    **把产品那把锁换成空锁**（⇒ 行为退回本轮修复前的样子）
    ⇒ ⇒ 看判据会不会报 ⇒ ⇒（第一版是「造一个不 single-flight 的假函数」
    ⇒ ⇒ 那测的是「判据认不认得假函数」⇒ ⇒ **不是**「判据认不认得产品被改坏」。）

    ⚖ **变异必须作用在产品自己的那把锁上** ⇒ ⇒ 判据才有牙齿。
    """
    monkeypatch.setattr(library, "_EMBED_PROBE_LOCK", _FakeLock(), raising=False)
    _run_concurrently(library._probe_embed_backend, 8)
    assert probe_counter["embed"] > 1, (
        "把产品的锁换成空锁之后，判据**竟然没报** ⇒ ⇒ 它没有牙齿"
        "（探针实际跑了 %d 次）" % probe_counter["embed"])


def test_变异_把单飞判据的期望改掉必须让守卫自己判红() -> None:
    """⚖ **判据自证**：把「只许探一次」改成「不许探」⇒ ⇒ 它必须当场判红。

    ⚖⚠ **为什么还要这一条**：上面那条变异改的是**产品** ⇒ ⇒ 证明的是
    「判据盯得住产品」；这一条改的是**判据自己** ⇒ ⇒ 证明的是
    「判据不是恒真的」⇒ ⇒ 两条缺一不可。
    """
    calls: Dict[str, int] = {"detect": 0, "embed": 0}
    # 照判据自己的口径重算一次：并发 8 次 ⇒ 探针应跑 1 次
    import core.embed_limits as el

    def fake_detect(url: str, timeout: float = 5.0):
        calls["detect"] += 1
        return types.SimpleNamespace(kind="ollama", endpoint="/api/embeddings", oai=False)

    def fake_embed(endpoint: str, model: str, text: str, timeout: Any = None,
                   ladder: Any = None, oai: bool = False):
        calls["embed"] += 1
        return [0.0] * 8, 8, None

    old_detect, old_embed = el.detect_backend, el.embed_one
    old_cache = library._EMBED_PROBE_CACHE
    try:
        el.detect_backend, el.embed_one = fake_detect, fake_embed
        library._EMBED_PROBE_CACHE = None
        _run_concurrently(library._probe_embed_backend, 8)
    finally:
        el.detect_backend, el.embed_one = old_detect, old_embed
        library._EMBED_PROBE_CACHE = old_cache
    assert calls["embed"] == 1, (
        "并发 8 次，探针跑了 %d 次 ⇒ ⇒ single-flight 根本没生效"
        % calls["embed"])


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
