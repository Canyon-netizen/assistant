# -*- coding: utf-8 -*-
"""**机制层**判据：降级时 `embed_one` 到底把多长的文本发给了后端。

## 为什么要有这一层（2026-10-12）

上面 `test_backfill_probe_scope.py` 那些判据都在**测文案里的数字**，
而那个数字该取什么，取决于一个**机制问题**：

    后端拒了 8000 档、降级到 2000 成功时，
    那些 2000~8000 字符的块，其向量是用**多少字符**算出来的？

⚠⚠ `84be6ce2`（引入 `_rejected_rung` 的那笔）断言「用 8000 算」，
理由是「被拒的是 8000 档，而 `clip(t,L)` 只对 `len(t)>L` 生效」。
⚠⚠ **但它默认了 L = 被拒档**。实测代码不是这么跑的：

    core/embed_limits.py::embed_one
        for limit in (8000, 2000, 800, 500):
            body = clip(text, limit)     ← 每一档在**循环第一行**重新 clip
            发出去；被拒且判为 too_large ⇒ 落到下一档
    ⇒ 成功那一档（`clipped_at`）**就是实际送进后端的字符上限**

⇒ 而 `clip()` 是 `text[:limit]`（**保留开头，砍结尾**）。

⚠⚠ 所以「受影响」= **`LENGTH(text) > clipped_at`**。
    用「被拒档」会**少报 63 倍**（`len>2000`=3290 被说成 53）；
    而当 `clipped_at` 就是阶梯最外档（**不降级**）时，
    `84be6ce2` 那个算法返回 `None` ⇒ 报告「**没有任何块会因它被截断**」
    ⇒ 而真库 `len>8000` 有 **53** 个、**全都已带向量**（全是半截向量）。

## 这一层为什么必须独立存在

它**不看任何文案**，只桩 `_post` 数**真实发出去的字符数**
⇒ 期望值来自实测，不来自我的推理 ⇒ 上层那些断言的数值才有依据。

⚠⚠ 判据读的是「被测函数真实产生的副作用」（发出的字节），
**不是**它对自己行为的描述 —— 这是「判据读的是来源还是对象」那条的正面用法。
"""
from __future__ import annotations

import os
import sys
import urllib.error

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

from core import embed_limits                                    # noqa: E402
from core.embed_limits import TRUNCATION_LADDER, embed_one      # noqa: E402

TOO_LONG = "the input is too large for this context"      # is_too_large 认得


def _too_large(url):
    """造一个 `classify_error` 判为 `too_large` 的 HTTPError。"""
    import io as _io
    return urllib.error.HTTPError(url, 400, "Bad Request", {},
                                  _io.BytesIO(TOO_LONG.encode()))


def _sent_lengths(monkeypatch, text, reject_upto):
    """跑一次 `embed_one`，返回**每次实际发出去的字符长度**。

    ⚠ `reject_upto` = 长度 > 它的档都被后端拒收（模拟「这后端吃不下」）。
    """
    sent = []

    def fake_post(url, payload, timeout):
        body = payload.get("prompt") if "prompt" in payload else payload["input"][0]
        sent.append(len(body))
        if len(body) > reject_upto:
            raise _too_large(url)
        return {"embedding": [0.0] * 4}

    monkeypatch.setattr(embed_limits, "_post", fake_post)
    monkeypatch.setattr(embed_limits, "clear_backend_failures", lambda base: None)
    monkeypatch.setattr(embed_limits, "recent_backend_failure", lambda base: None)
    vec, clipped_at, err = embed_one("http://x/api/embeddings", "m", text, 10)
    return sent, clipped_at, err


# ─────────────────────────── 机制：先砍再发 ───────────────────────────────
class TestWhatActuallyGetsSent:
    def test_m1_不降级时发出去的是clipped_at长度(self, monkeypatch):
        """2000 字符的块、端点吃 8000 ⇒ 只发一次，且**原样** 2000 字符。"""
        text = "a" * 2000
        sent, clipped_at, err = _sent_lengths(monkeypatch, text, reject_upto=8000)
        assert err == ""
        assert clipped_at == TRUNCATION_LADDER[0] == 8000
        assert sent == [2000], sent

    def test_m2_超长块在不降级时会被砍到8000(self, monkeypatch):
        text = "a" * 12000
        sent, clipped_at, err = _sent_lengths(monkeypatch, text, reject_upto=8000)
        assert err == ""
        assert sent == [8000], sent
        assert clipped_at == 8000

    def test_m3_关键_降级后发出去的是2000而不是8000(self, monkeypatch):
        """⚠⚠ **这一条是推翻 `84be6ce2` 的依据**。

        端点只吃 2000 ⇒ 12000 字符的块会先被砍到 8000 试（被拒），
        再被砍到 **2000** 试（成功）。
        ⚠⚠ 它的向量因此**只覆盖前 2000 字符** ——
        它和 2000~8000 之间的块**一样是半截的**。
        """
        text = "a" * 12000
        sent, clipped_at, err = _sent_lengths(monkeypatch, text, reject_upto=2000)
        assert err == ""
        assert clipped_at == 2000
        # 第一次被砍到 8000（被拒）· 第二次被砍到 2000（成功）
        assert sent == [8000, 2000], sent

    def test_m4_降级两级后发出去的是800(self, monkeypatch):
        text = "a" * 12000
        sent, clipped_at, err = _sent_lengths(monkeypatch, text, reject_upto=800)
        assert err == ""
        assert clipped_at == 800
        assert sent == [8000, 2000, 800], sent

    def test_m5_每次发出去的长度都等于当档(self, monkeypatch):
        """不变式：第 k 次发出的长度 == TRUNCATION_LADDER[k]（超长文本时）。"""
        text = "a" * 50000
        sent, clipped_at, err = _sent_lengths(monkeypatch, text, reject_upto=500)
        assert clipped_at == 500
        assert sent == list(TRUNCATION_LADDER), sent

    def test_m6_砍掉的是结尾保留开头(self, monkeypatch):
        """`clip` 保留开头 ⇒ 后端拿到的是**前 N 字符**。

        ⚠ 这条决定「半截向量丢的是尾部内容」——排错时要按这个方向找。

        ⚠⚠⚠ 第一版这里**手动**改 `embed_limits._post`，再用
        `embed_limits.__dict__["_post"]` 还原 ——
        ⚠ **那一行是错的**：赋值之后 `__dict__` 里已经是新值了，
        所谓「还原」等于把假实现又写回去 ⇒ **永久污染整个模块**，
        后面所有测试（包括没碰它的）全炸（实测 5 个 ERROR）。
        ⇒ 一律用 `monkeypatch.setattr`，它自己负责还原。
        """
        text = "".join(chr(ord("a") + i % 26) for i in range(12000))
        seen = {}

        def fake_post(url, payload, timeout):
            body = payload["prompt"]
            seen[len(body)] = body
            if len(body) > 2000:
                raise _too_large(url)
            return {"embedding": [0.0] * 4}

        monkeypatch.setattr(embed_limits, "_post", fake_post)
        embed_one("http://x/api/embeddings", "m", text, 10)
        assert seen[2000] == text[:2000]


# ─────────────────────── 受影响的正确口径（由上面实测推出） ────────────────
class TestAffectedBoundaryFollowsSentLength:
    """「受影响」= **发给后端时比原文短的**那些块 = `len > 最终成功档`。"""

    @pytest.mark.parametrize("reject_upto,clipped", [(8000, 8000), (2000, 2000),
                                                     (800, 800)])
    def test_a1_受影响判据就是clipped_at(self, monkeypatch, reject_upto, clipped):
        from core.embed_limits import clip
        text = "a" * (clipped + 1)
        _, got_at, _ = _sent_lengths(monkeypatch, text, reject_upto=reject_upto)
        assert got_at == clipped
        # 这一长度的块**确实**被砍过 ⇒ 它属于受影响集合
        assert len(clip(text, got_at)) < len(text)

    def test_a2_正好等于分界的块不算受影响(self):
        from core.embed_limits import clip
        assert clip("a" * 2000, 2000) == "a" * 2000, "边界是严格大于"