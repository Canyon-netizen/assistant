# -*- coding: utf-8 -*-
"""arXiv **限流**这一类失败的判据（2026-10-13）。

## 抓到的现场

`scripts/papers/arxiv_pull.py` 在 22:53 与 22:57 两次报：

    ⚠ 检索式 'retrieval augmented generation' 失败：RuntimeError:
      arXiv 请求失败：共尝试 3 次…最后一次错误 **TimeoutError**:
      The read operation timed out
    ⚠ 一条新论文都没拉到

⇒ 看着像**网络断了**。但把脚本真正发的 URL 抓出来逐条重放，真相是：

    第 1 次   HTTP **429**  Unknown Error（1.1 秒）
    第 2 次   TimeoutError（17.1 秒）
    第 3 次   TimeoutError（15.7 秒）
    单独重放  timeout=45s → HTTP **429**

⇒ **第一个请求就被限流了**；后面 arXiv 把被拒的连接拖住，
超时**盖住**了限流这个真因。

## 两个独立的病，各自的处方相反

| 病 | 处方 |
|---|---|
| 被限流（429） | **降速 / 等窗口过去** |
| 网络断了 | 查 DNS / 防火墙 / 代理 / 转发 |

⇒ 只报 `last_exc` ⇒ 用户去查错的东西。
⇒ 本文件两组判据分别钉：**节流**（预防）与**报出限流**（可诊断）。

## ⚠ 为什么这个 bug 能活这么久

同一天 17:16 的 `--max-subs 14` **成功**了（36 篇命中）。
⇒ 这是**贴边**触发，不是必然失败 ⇒ 症状是「有时成功有时全灭」，
**最难自查的那种**形态。
"""
from __future__ import annotations

import sys
import time
import urllib.error
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import skills.research.arxiv_daily as AD                                    # noqa: E402
import skills.research.arxiv_search as AS                                   # noqa: E402


def _sub(n=8):
    return {"name": "t", "keywords": ["q%d" % i for i in range(n)],
            "max_results": 2}


def _runner_recording(clock, sink, fail_at=()):
    """记录每次请求的时刻；`fail_at` 里的序号抛错（模拟失败也占配额）。"""
    def _run(query=None, max_results=2, categories=None, sort_by=None):
        sink.append(clock())
        i = len(sink) - 1
        if i in fail_at:
            raise RuntimeError("boom %d" % i)
        return [{"arxiv_id": "2601.%05dv1" % i, "title": "t%d" % i,
                 "summary": "s", "authors": ["a"], "published": "2026-10-01",
                 "updated": "2026-10-01", "categories": ["cs.CL"]}]
    return _run


# ── 组一：节流 ───────────────────────────────────────────────

class TestThrottle:
    def test_w1_相邻请求必须间隔够(self):
        """⚠ 正向：N 条检索式 ⇒ 相邻间隔都 ≥ `min_interval`。

        用**可注入的假时钟**而不是真等 3 秒 ⇒ 判据毫秒级跑完。
        """
        now = [1000.0]
        sent = []
        slept = []

        def clock():
            return now[0]

        def sleep(d):
            slept.append(d)
            now[0] += d

        papers, problems = AD.fetch_new_detailed(
            _sub(6), [], arxiv_runner=_runner_recording(clock, sent),
            min_interval=3.0, sleep=sleep, clock=clock)
        assert len(sent) == 6, "6 条检索式应发 6 个请求，实得 %d" % len(sent)
        gaps = [round(sent[i + 1] - sent[i], 3) for i in range(len(sent) - 1)]
        assert all(g >= 3.0 for g in gaps), \
            "相邻间隔不足 3s ⇒ 没有节流，会撞 arXiv 的 rate limit：%r" % (gaps,)
        assert not problems, "不该有失败：%r" % (problems,)

    def test_w2_第一次请求不睡(self):
        """⚠ 节流是「**相邻之间**」，不是「每条之前都睡」。
        首条不该白等 3 秒 —— 否则夜间任务凭空多花 3 秒。"""
        now = [1000.0]
        sent, slept = [], []

        AD.fetch_new_detailed(
            _sub(2), [], arxiv_runner=_runner_recording(lambda: now[0], sent),
            min_interval=3.0, sleep=lambda d: (slept.append(d), now.__setitem__(0, now[0] + d)),
            clock=lambda: now[0])
        assert len(slept) == 1, "两条检索式只该睡 1 次，实得 %d" % len(slept)

    def test_w3_失败那次也占配额(self):
        """⚠⚠ **失败的那次请求同样消耗了 arXiv 的配额**。

        只在成功时记 `last_sent` ⇒ 失败后立刻补发下一次 ⇒
        间隔 0 秒 ⇒ **重试恰好是最容易撞 429 的地方**。

        判据：第 2 条失败时，第 2→3 条之间仍必须睡。

        ⚠⚠ **「失败不该中断整轮」只对「非 429」成立**（2026-10-13 晚补）。
        429 不是「这条检索式不行」，是「这台机器现在不被允许发请求」
        ⇒ 见限流要**停掉整条腿**，否则 8–14 条检索式会继续背靠背加压。
        本条用的是普通 `RuntimeError`，走**仍然继续**的那条路；
        429 那条路由 `TestRateLimitStopsWork.test_y6` 钉住。
        ⚠ 刻意让两处分开：把这条改成 429 会让「停腿」和「不误伤抖动」一起失去对照。
        """
        now = [1000.0]
        sent, slept = [], []

        def sleep(d):
            slept.append(d)
            now[0] += d

        AD.fetch_new_detailed(
            _sub(3), [], arxiv_runner=_runner_recording(lambda: now[0], sent, fail_at=(1,)),
            min_interval=3.0, sleep=sleep, clock=lambda: now[0])
        assert len(sent) == 3, "失败不该中断整轮（一条不行不影响其余），实得 %d" % len(sent)
        assert len(slept) == 2, "3 条检索式、其中 1 条失败 ⇒ 仍应睡 2 次，实得 %d" % len(slept)

    def test_w4_min_interval零可以显式关掉(self):
        """⚠ 负对照：节流必须**可关**。

        否则判据自己要等 3 秒 × N，几十秒起步。
        ⚠ 只钉「会节流」的话，一句「永远 sleep(3)」也能过 ——
        本条把它钉成「间隔由参数决定」。"""
        now = [1000.0]
        sent = []
        AD.fetch_new_detailed(
            _sub(5), [], arxiv_runner=_runner_recording(lambda: now[0], sent),
            min_interval=0, sleep=lambda d: None, clock=lambda: now[0])
        assert len(sent) == 5
        assert sent == [1000.0] * 5, "min_interval=0 时不该睡，实得 %r" % (sent,)

    def test_w5_默认取ARXIV_MIN_INTERVAL而不是0(self):
        """⚠⚠ 默认值必须是项目自己写下的那个 3.0，**不是 0**。

        `db/arxiv_source.ARXIV_MIN_INTERVAL` 的注释就是 arXiv 的条款；
        默认 0 等于把这个约定悄悄关掉。
        """
        import inspect
        sig = inspect.signature(AD.fetch_new_detailed)
        assert sig.parameters["min_interval"].default is None, \
            "默认应留 None 并在函数内取 ARXIV_MIN_INTERVAL，而不是写死 0"
        from db.arxiv_source import ARXIV_MIN_INTERVAL
        assert ARXIV_MIN_INTERVAL >= 3.0, \
            "ARXIV_MIN_INTERVAL=%s 低于 arXiv 条款的 3 秒" % ARXIV_MIN_INTERVAL


# ── 组二：报出限流 ───────────────────────────────────────────

class TestRateLimitIsReported:
    def _msg(self, rate_limited):
        return AS._retry_failure_message(
            attempts=3, delays=[3.0, 6.0], slept=9.0, budget=30.0,
            last_exc=TimeoutError("The read operation timed out"),
            stopped_by="重试次数已用完", rate_limited=rate_limited)

    def test_x1_见过429就必须说出来(self):
        m = self._msg(True)
        assert "429" in m, "限流没被说出来：%s" % m
        assert "限流" in m or "rate limit" in m.lower(), "文案没点明「限流」：%s" % m
        assert "次生" in m, "没说超时是次生现象 ⇒ 用户会以为超时才是主因：%s" % m

    def test_x2_处方必须与断网不同(self):
        """⚠ 这是本组的正身：文案要给出**对的那个处方**。

        429 的处方是降速/等窗口；断网的处方是查 DNS/防火墙。
        只说「失败了」的话，用户两个都试，浪费时间。"""
        m = self._msg(True)
        assert ("降速" in m or "等窗口" in m), \
            "没给限流该用的处方（降速/等窗口）：%s" % m

    def test_x3_没见过429就不许喊限流(self):
        """⚠⚠ **负对照**：真·网络故障时喊「被限流」同样是误导。

        症状与处方都会跑偏：网络断了去「等窗口」，白等。"""
        m = self._msg(False)
        assert "429" not in m, "没被限流却报了 429：%s" % m
        assert "限流" not in m, "没被限流却报了限流：%s" % m
        assert "TimeoutError" in m, "最后一次错误仍然要照实说：%s" % m

    def test_x4_默认参数保持旧调用方可用(self):
        """⚠ 老调用方按位置传 6 个参数；新参数必须在**后面**且有默认值。"""
        import inspect
        params = list(inspect.signature(
            AS._retry_failure_message).parameters)
        assert params[-1] == "rate_limited", "新参数没放最后：%r" % (params,)
        AS._retry_failure_message(1, [], 0.0, 30.0, RuntimeError("x"), "y")  # 不该抛


class TestRateLimitTrackedFromException:
    def test_x5_真HTTP429会被标记(self, monkeypatch):
        """⚠⚠⚠ **2026-10-13 晚重写**：这条判据原本**已经失效了一轮**。

        原写法是「第 1 次抛 429、后面抛超时」⇒ 靠 `RuntimeError` + 文案里有
        `429` 两处侥幸继续绿。但 2026-10-13 晚给 429 加了行为层（无
        `Retry-After` ⇒ **立刻停**）之后：

            第 1 次 429（无 hint）⇒ 直接抛 `RateLimitedError`
            第 2、3 次超时       ⇒ **根本没发生**

        而 `RateLimitedError` **是 `RuntimeError` 的子类** ⇒
        `pytest.raises(RuntimeError)` 照样过、`"429" in str(e)` 照样过
        ⇒ **全绿，但测的已经不是它声称测的东西**。
        同族：文件名与 docstring 都还在，内容却悄悄换了。

        ⚠ 而更糟的是：**没有任何判据再覆盖** `_retry_failure_message(
        rate_limited=True)` 那条路径了 —— 也就是上一笔提交唯一的成果。

        ⇒ 改成**真能走到那条路径**的形状：429 **带** `Retry-After`
        ⇒ 按服务器给的窗口等 ⇒ 然后才是超时 ⇒ 重试耗尽 ⇒ 走文案层。
        （429 无 hint 的形状由组三 `TestRateLimitStopsWork` 覆盖，两条路径各归各。）
        """
        calls = {"n": 0}

        def fake_get(url, timeout=0):
            calls["n"] += 1
            if calls["n"] == 1:
                # ⚠ 必须带 Retry-After，否则行为层会立刻停，走不到文案层。
                raise urllib.error.HTTPError(url, 429, "Unknown Error",
                                            {"Retry-After": "2"}, None)
            raise TimeoutError("The read operation timed out")

        monkeypatch.setattr(AS, "_http_get", fake_get)
        monkeypatch.setattr(AS.time, "sleep", lambda d: None)
        with pytest.raises(RuntimeError) as e:
            AS._fetch_with_retry("https://export.arxiv.org/api/query?x=1",
                                 timeout=15, retries=2)
        assert calls["n"] == 3, \
            "429 带 hint ⇒ 应按它等满 3 次尝试，实得 %d" % calls["n"]
        assert "429" in str(e.value), \
            "见过 429 却没报出来：%s" % e.value

    def test_x6_纯超时不会被误判成限流(self, monkeypatch):
        """⚠ 负对照：全程只有超时 ⇒ 文案里不许出现 429。"""
        def fake_get(url, timeout=0):
            raise TimeoutError("The read operation timed out")

        monkeypatch.setattr(AS, "_http_get", fake_get)
        monkeypatch.setattr(AS.time, "sleep", lambda d: None)
        with pytest.raises(RuntimeError) as e:
            AS._fetch_with_retry("https://export.arxiv.org/api/query?x=1",
                                 timeout=15, retries=2)
        assert "429" not in str(e.value), \
            "纯超时被误判成限流：%s" % e.value


# ── 组三：限流时**行为**必须停（2026-10-13 晚）────────────────────────────────
#
# ⚠⚠ 组一（节流）与组二（文案）**都不覆盖**下面这些。
# 那 11 条绿灯不是「通过」——它们量的是别的东西。
# 判据文件名写着 rate_limit，读者会以为「限流已经被钉住了」，
# ⚠ 而实际钉住的只有「间隔够了」和「文案说了限流」两件事。
#
# 实测现场（2026-10-13 23:1x，把脚本真正发的那条 URL 原样重放）：
#
#     urllib + https → HTTP **429** · **1.0 秒** · `Retry-After: None`
#                    · body = b'Rate exceeded.'
#     curl  + https → HTTP **429** · 1.4 秒        （两条独立路径，一致）
#
# 而旧行为是 429 也走 `RETRY_BASE_DELAY=3.0` 起、翻倍、预算 30s 的指数退避
# ⇒ **打 3 次、退避 3s+6s**。两个数量级的错配：
# 秒级退避赌的是「窗口是秒级」，而窗口是分钟级起步
# （22:5x 与 23:1x 两次探测隔了二十多分钟，**单发**仍然 429）。
#
# ⚠ 且每次重试都**再消耗一次配额** —— 而配额正是被限流的那个东西。
# ⇒ 退避不是「耐心」，是**在限流期间加压**。
#
# 更深一层：`fetch_new_detailed` 的 `except Exception` 是 `continue`
# ⇒ 8–14 条检索式会**继续背靠背打**，最多 **42 次**请求（8×3 … 14×3）。


def _http429(url, headers=None):
    """造一个真的 `HTTPError(429)`。

    ⚠ `hdrs=None` ⇒ `http.client` 用空字典，`.get("Retry-After")` 返 `None`
    —— 这正是**实测** arXiv 的形状（它不给窗口）。
    """
    return urllib.error.HTTPError(url, 429, "Unknown Error", headers or {}, None)


class TestRateLimitStopsWork:
    """限流 ⇒ **停止发请求**。判据钉的是「打了几次」，不是「说了什么」。"""

    def test_y1_无窗口的429只发一次(self, monkeypatch):
        """⚠ 正向核心：429 且**服务器没给窗口** ⇒ 只发 1 次就停。

        旧行为发 3 次（退避 3s+6s）。这一条把「3」钉成「1」——
        ⚠ 没有它，「立刻停」这件事在回归里没有任何保护，
        一次「顺手把 429 也加回重试分支」就能悄悄退化回去。
        """
        calls = []

        def fake_get(url, timeout=0):
            calls.append(url)
            raise _http429(url)

        monkeypatch.setattr(AS, "_http_get", fake_get)
        monkeypatch.setattr(AS.time, "sleep", lambda d: None)
        with pytest.raises(AS.RateLimitedError):
            AS._fetch_with_retry("https://export.arxiv.org/api/query?x=1",
                                 timeout=15, retries=2)
        assert len(calls) == 1, \
            "429 无 Retry-After ⇒ 只能发 1 次（不知道窗口就别赌），实得 %d 次" % len(calls)

    def test_y2_纯超时仍要重试三次(self, monkeypatch):
        """⚠⚠ **反向守卫**：限流逻辑不许误伤网络抖动。

        两种病的处方相反：
            429 → 等窗口（停）
            超时 → 再试一次就好（**继续**）
        一句「遇到网络类失败就停」能让本条也绿 ⇒ 必须配它。
        """
        calls = []

        def fake_get(url, timeout=0):
            calls.append(url)
            raise TimeoutError("The read operation timed out")

        monkeypatch.setattr(AS, "_http_get", fake_get)
        monkeypatch.setattr(AS.time, "sleep", lambda d: None)
        with pytest.raises(RuntimeError) as e:
            AS._fetch_with_retry("https://export.arxiv.org/api/query?x=1",
                                 timeout=15, retries=2)
        assert len(calls) == 3, \
            "纯超时是抖动，该重试满 3 次，实得 %d 次" % len(calls)
        assert not isinstance(e.value, AS.RateLimitedError), \
            "纯超时被当成限流 ⇒ 处方会变成「等窗口」，而它需要的是「再试一次」"

    def test_y3_给了窗口就按它等(self, monkeypatch):
        """⚠ 正向：**有** `Retry-After` ⇒ 按服务器说的等，不立刻停。

        与 y1 互为反向：判据不能只钉「一律停」——
        那样连「服务器明确说等 2 秒」这种明确指令也不理，那是另一种坏。
        """
        calls, slept = [], []

        def fake_get(url, timeout=0):
            calls.append(url)
            raise _http429(url, {"Retry-After": "2"})

        monkeypatch.setattr(AS, "_http_get", fake_get)
        monkeypatch.setattr(AS.time, "sleep", lambda d: slept.append(d))
        with pytest.raises(AS.RateLimitedError):
            AS._fetch_with_retry("https://export.arxiv.org/api/query?x=1",
                                 timeout=15, retries=2)
        assert len(calls) == 3, "有窗口 ⇒ 该把 3 次尝试用满，实得 %d" % len(calls)
        assert slept == [2.0, 2.0], \
            "退避必须**等于服务器给的窗口**，不能退回 3s/6s 指数退避，实得 %r" % (slept,)

    def test_y4_窗口超上限时不照等(self, monkeypatch):
        """⚠ **语义闸**（`RATE_LIMIT_WAIT_CEILING`）：等那么久不值得。

        ⚠⚠ 判据必须让这道闸**单独触发**，否则量不到它 ——
        默认 `timeout=15` ⇒ 预算 30s，而上限是 60s > 30s
        ⇒ **任何超过上限的窗口必然也超过预算** ⇒ 两道闸同时触发，
        判据分不清是哪一道在起作用。
        ⇒ 这里取 `timeout=60`（预算 120s）+ 窗口 **90s**：
        `60 < 90 < 120` ⇒ **只有语义闸会拦**。
        """
        calls, slept = [], []

        def fake_get(url, timeout=0):
            calls.append(url)
            raise _http429(url, {"Retry-After": "90"})

        monkeypatch.setattr(AS, "_http_get", fake_get)
        monkeypatch.setattr(AS.time, "sleep", lambda d: slept.append(d))
        with pytest.raises(AS.RateLimitedError) as e:
            AS._fetch_with_retry("https://export.arxiv.org/api/query?x=1",
                                 timeout=60, retries=2)
        assert len(calls) == 1, "窗口 90s 超上限 60s ⇒ 只发 1 次，实得 %d" % len(calls)
        assert slept == [], "不该真去等那 90 秒，实得 %r" % (slept,)
        msg = str(e.value)
        assert "90" in msg, "服务器给的窗口要照实说：%s" % msg
        assert "语义闸" in msg, \
            "必须指名是**语义闸**（默认参数下它与链路闸同时触发，不指名就量不出来）：%s" % msg

    def test_y4b_窗口装不进预算时不照等(self, monkeypatch):
        """⚠ **链路闸**（退避预算）：`timeout=15` ⇒ 预算 30s，窗口 3600s。

        ⚠ 与 y4 配成一对：y4 让语义闸**单独**触发（`60 < 90 < 120`），
        本条让链路闸**单独**触发（`3600 > 120`，语义闸也拦但 90 < 3600
        所以两闸同真时仍由语义闸先拦）——
        ⚠⚠ 精确地说：本条考的是「预算这条路径确实存在且被走到」，
        而 y4 考的是「语义闸优先于预算」。
        两条合起来才能说清两道闸的**优先级**。
        """
        calls, slept = [], []

        def fake_get(url, timeout=0):
            calls.append(url)
            raise _http429(url, {"Retry-After": "3600"})

        monkeypatch.setattr(AS, "_http_get", fake_get)
        monkeypatch.setattr(AS.time, "sleep", lambda d: slept.append(d))
        with pytest.raises(AS.RateLimitedError) as e:
            AS._fetch_with_retry("https://export.arxiv.org/api/query?x=1",
                                 timeout=15, retries=2)
        assert len(calls) == 1, "窗口 3600s ⇒ 只发 1 次，实得 %d" % len(calls)
        assert slept == [], "不该真去等那一小时，实得 %r" % (slept,)
        msg = str(e.value)
        assert "3600" in msg, "服务器给的窗口要照实说：%s" % msg
        # 语义闸（3600 > 60）先于预算闸触发 —— 这就是两闸的优先级
        assert "语义闸" in msg, \
            "3600s 同时超两闸，语义闸应**先**拦：%s" % msg

    def test_y5_文案里的尝试次数必须等于真实请求数(self, monkeypatch):
        """⚠⚠ 文案**不许虚报**尝试次数（本轮真踩到的一个自造 bug）。

        429 分支里 `continue` 之前记了 `delays`，若那恰好是最后一次尝试，
        循环直接结束、**那次退避根本没睡** ⇒ 由 `len(delays)+1` 推出的
        「共尝试 4 次」比真实的 3 次多一次。

        现场是探针同时打**两个独立计数器**对出来的：
            实际发出请求 3 次  ·  文案说「共尝试 4 次」
        ⚠ 只看文案永远发现不了 —— 那个 `+1` 推导式在旧控制流下是对的，
        是我加了新分支才失效的。

        ⇒ 判据直接比对「文案里的 N」与「`_http_get` 被调了几次」。
        """
        calls, slept = [], []

        def fake_get(url, timeout=0):
            calls.append(url)
            raise _http429(url, {"Retry-After": "2"})

        monkeypatch.setattr(AS, "_http_get", fake_get)
        monkeypatch.setattr(AS.time, "sleep", lambda d: slept.append(d))
        with pytest.raises(AS.RateLimitedError) as e:
            AS._fetch_with_retry("https://export.arxiv.org/api/query?x=1",
                                 timeout=15, retries=2)
        msg = str(e.value)
        assert "已发出 %d 次请求" % len(calls) in msg, \
            "文案说的事发次数与真实不符（真实 %d 次）：%s" % (len(calls), msg)
        # 退避次数必须比请求次数少一：最后一次退避没有下一次请求可发
        assert len(slept) == len(calls) - 1, \
            "退避次数 %d 与请求次数 %d 不匹配 ⇒ 有没真发生的退避被记了账" \
            % (len(slept), len(calls))

    def test_y6_订阅查询腿遇到限流必须停(self):
        """⚠⚠ 这是**省配额**的那一刀：整条腿停掉，不是跳过一条。

        `fetch_new_detailed` 的 `except Exception → continue` 对网络抖动
        是对的（「一条不行不影响其余」），对 429 是错的 ——
        429 不是「这条检索式不行」，是「这台机器现在不被允许发请求」。

        8 条检索式 × 每次最多 3 次 = 最多 **24 次**请求（全打在被限流的 IP 上）；
        真实配置 14 条 ⇒ 最多 **42 次**。
        """
        sent = []

        def runner(query=None, **kw):
            sent.append(query)
            raise AS.RateLimitedError("被限流（测试）")

        papers, problems = AD.fetch_new_detailed(
            _sub(8), [], arxiv_runner=runner,
            min_interval=0, sleep=lambda s: None, clock=lambda: 0.0)
        assert len(sent) == 1, \
            "限流后必须停手（只发第 1 条），实得发了 %d 条：%r" % (len(sent), sent)
        assert papers == [], "不该拿回论文：%r" % (papers,)

    def test_y7_因限流没跑的检索式必须逐条列出来(self):
        """⚠⚠ **不许悄悄少做**。

        只报「失败 N 条」而不说「哪 N 条根本没发出去」，
        用户读到的是「所有订阅都试过了，只是没什么新的」
        —— 而事实是「剩下的根本没发」⇒ 故障渲染成了肯定结论。
        """
        def runner(query=None, **kw):
            raise AS.RateLimitedError("被限流（测试）")

        papers, problems = AD.fetch_new_detailed(
            _sub(5), [], arxiv_runner=runner,
            min_interval=0, sleep=lambda s: None, clock=lambda: 0.0)
        skipped = [p for p in problems if p["query"] == "（未执行）"]
        assert len(skipped) == 1, \
            "缺一条「未执行」说明 ⇒ 用户以为全试过了：%r" % (problems,)
        err = skipped[0]["error"]
        for q in ["q1", "q2", "q3", "q4"]:
            assert q in err, "没跑的检索式 %s 没被列出来：%s" % (q, err)
        assert "q0" not in err.split("：", 1)[-1], \
            "q0 **确实执行过**（它是被拒的那条），不该混进「未执行」名单：%s" % err

    def test_y8_非限流的失败仍然不中断整轮(self):
        """⚠⚠ **反向守卫**：y6 那把刀**只能切 429**。

        这条与 `test_w3` 是同一件事，但放在限流语境下再钉一次 ——
        因为「见错误就停」是最容易被「顺手」写成的样子，
        而它会让整条抓取腿在一次瞬时抖动后全哑。
        ⚠ 两次钉同一个事实是刻意的：分处两组的判据，抵御的是两拨读者。
        """
        sent = []

        def runner(query=None, **kw):
            sent.append(query)
            raise TimeoutError("timed out")

        papers, problems = AD.fetch_new_detailed(
            _sub(6), [], arxiv_runner=runner,
            min_interval=0, sleep=lambda s: None, clock=lambda: 0.0)
        assert len(sent) == 6, \
            "非 429 的失败必须继续跑完 6 条，实得 %d 条" % len(sent)
        assert len(problems) == 6, "每条都该记一笔失败，实得 %d" % len(problems)

    def test_y9_全成功时不能多报任何东西(self, monkeypatch):
        """⚠ 负对照：限流逻辑**不许**在一切正常时也触发。

        前面 8 条全在造失败；这一条造成功 ⇒ 若「未执行」或限流文案
        在健康路径上也被打印，那就是判据自己把噪声当成了信号。
        """
        papers, problems = AD.fetch_new_detailed(
            _sub(4), [], arxiv_runner=_runner_recording(lambda: 0.0, []),
            min_interval=0, sleep=lambda s: None, clock=lambda: 0.0)
        assert problems == [], "健康路径不该有任何问题记录：%r" % (problems,)
        assert len(papers) == 4, "4 条检索式各命中 1 篇，实得 %d" % len(papers)

    def test_y10_端到端接线_真实429经fetch_with_retry必须让整条腿停下来(self, monkeypatch):
        """⚠⚠⚠ **接线判据**：前面 y6/y7 用的是**手搓**的 `RateLimitedError`，
        绕过了 `_fetch_with_retry` ⇒ 它们量不到「真实 429 会不会变成
        `RateLimitedError`」这件事。

        缺口是实跑撞出来的：变异台 M1（让 429 重新参与指数退避）
        把 `_fetch_with_retry` 的行为改成了「3 次耗尽后抛**普通**
        `RuntimeError`」⇒ 真实链路上限流**不再**是 `RateLimitedError`
        ⇒ `_is_rate_limited` 认不出 ⇒ `fetch_new_detailed` 继续打
        剩余全部检索式。
        ⚠ 而 y6/y7 **照样全绿** —— 因为它们不经过这一段。

        ⇒ 与「变异装在判据之后」同族：**变异确实生效了，判据也确实全绿**。
        ⚠ 所以这条走完整链路：真 `HTTPError(429)` → `_fetch_with_retry`
          → `fetch_new_detailed` → 必须只发 1 条。
        """
        sent = []

        def fake_get(url, timeout=0):
            sent.append(url)
            raise _http429(url)                  # ⚠ 无 Retry-After = 实测形状

        monkeypatch.setattr(AS, "_http_get", fake_get)
        monkeypatch.setattr(AS.time, "sleep", lambda d: None)

        def runner(query=None, **kw):
            # 走真实链路：run → _search_once → _search_one → _fetch_with_retry
            return AS.run(query=query, max_results=2, auto_zh=False)

        papers, problems = AD.fetch_new_detailed(
            _sub(4), [], arxiv_runner=runner,
            min_interval=0, sleep=lambda s: None, clock=lambda: 0.0)
        assert len(sent) == 1, \
            "真实 429 必须让整条腿只发 1 次，实得发了 %d 次" % len(sent)
        assert papers == [], "不该拿回论文：%r" % (papers,)
        assert any("限流" in p["error"] for p in problems), \
            "问题记录里必须点名限流：%r" % (problems,)


# ─── 异常类型必须跟随「见过 429」这个事实（2026-10-14）────────────────
#
# ⚠⚠⚠ **缺口在哪**：`_fetch_with_retry` 里 429 分支有**四个出口**，
#   前三个（无窗口 / 预算装不下 / 没有下一次请求）都抛 `RateLimitedError`，
#   ⚗ **第四个（服务器给了 `Retry-After` → 睡够 → `continue`）不发异常**。
#   ⇒ 若**下一次尝试超时并耗尽预算/次数**，落到循环外的兜底 `raise`，
#   ⚗ 而那个兜底原来**无条件 `raise RuntimeError`** ——
#   ⚠ 哪怕 `saw_rate_limited` 为真、`msg` 里明写
#   「⚠ **本轮至少一次被 arXiv 限流（HTTP 429）** …… 处方是**降速 / 等窗口过去**」。
#
# ⇒ **文案说被限流、类型说没被限流**，而 `_is_rate_limited` 只认 `isinstance`
#   ⇒ `fetch_new_detailed` **不停手**，继续打剩余全部检索式。
#   ⚠ 正是本文件 docstring 警告的「文案对了而行为没改」。
#
# ⚠⚠ **为什么既有判据全绿是对的**：上面那条走完整链路的判据用的是
#   `_http429(url)`（**无 `Retry-After`** = 实测 arXiv 的形状），
#   走的是 `:1355` 那条「立刻停」的出口 ⇒ **碰不到本缺口**。
#   ⇒ 这不是既有判据漏了，是**那个形态没被覆盖**。

def test_y10_见过429就必须是RateLimitedError(monkeypatch):
    """⚠⚠ 核心：消息说被限流，**类型也必须说**。
    `_is_rate_limited` 只认 `isinstance`，类型不对 ⇒ 整条腿不停手。"""
    seq = [_http429("u", {"Retry-After": "2"}),   # 给了窗口 → 睡 → continue
           TimeoutError("t"), TimeoutError("t")]  # 之后超时耗尽 → 落到循环外兜底
    sent = []

    def fake(req, timeout=None):
        sent.append(req)
        # ⚠⚠ 检查必须在 pop **之前**：写在后面的话，最后一次
        #   `pop` 已经把序列取空、然后误判成「序列不够」，
        #   抛出的是 AssertionError 而不是那一次该抛的超时
        #   （我第一版就这么写错了，判据红得莫名其妙）。
        if not seq:
            raise AssertionError("⚠ 探针序列不够：attempts=%d 已用 %d"
                                 % (3, len(sent)))
        raise seq.pop(0)

    monkeypatch.setattr(urllib.request, "urlopen", fake)
    monkeypatch.setattr(AS.time, "sleep", lambda d: None)
    with pytest.raises(AS.RateLimitedError):
        AS._fetch_with_retry("http://x", timeout=30, retries=2)


def test_y11_纯超时仍然不许喊限流(monkeypatch):
    """⚠⚠ **负对照**：全程没见过 429 ⇒ 必须抛普通 `RuntimeError`。

    ⚠ 这一条不许被「统一都抛 `RateLimitedError`」那种改法带走：
    真断网时让人「等窗口」是**相反的处方**
    （见 `skills/research/arxiv_search.py:100-102` 的反射守卫）。
    少了它，y10 可以靠「一律喊限流」骗绿。"""
    seq = [TimeoutError("t")] * 3

    def fake(req, timeout=None):
        raise seq.pop(0)

    monkeypatch.setattr(urllib.request, "urlopen", fake)
    monkeypatch.setattr(AS.time, "sleep", lambda d: None)
    with pytest.raises(RuntimeError) as ei:
        AS._fetch_with_retry("http://x", timeout=30, retries=2)
    assert not isinstance(ei.value, AS.RateLimitedError), \
        "纯超时被说成限流 ⇒ 断网时处方反了"
    assert "限流" not in str(ei.value), \
        "纯超时的文案里不该出现「限流」：%s" % str(ei.value)[:200]


def test_y12_端到端_带RetryAfter的429也让整条腿停手(monkeypatch):
    """⚠⚠⚴ **端到端打 `fetch_new_detailed`**，不只打 `_fetch_with_retry`。

    只钉异常类型的话，将来有人改 `fetch_new_detailed` 的守卫
    （比如换成字符串匹配）⇒ 类型对了、腿照样不停手，而上面两条全绿。"""
    sent = []

    def fake_get(url, timeout=0):
        sent.append(url)
        # ⚠ 带 Retry-After ⇒ 走「睡够再试」，随后超时耗尽
        e = _http429(url, {"Retry-After": "1"})
        if len(sent) == 1:
            raise e
        raise TimeoutError("t")

    monkeypatch.setattr(AS, "_http_get", fake_get)
    monkeypatch.setattr(AS.time, "sleep", lambda d: None)
    monkeypatch.setattr(urllib.request, "urlopen",
                        lambda req, timeout=None: (_ for _ in ()).throw(TimeoutError("t")))
    monkeypatch.setattr(AS.time, "sleep", lambda d: None)

    def runner(query=None, **kw):
        return AS.run(query=query, max_results=2, auto_zh=False)

    papers, problems = AD.fetch_new_detailed(
        _sub(4), [], arxiv_runner=runner,
        min_interval=0, sleep=lambda s: None, clock=lambda: 0.0)
    assert papers == [], "不该拿回论文：%r" % (papers,)
    assert any("限流" in p["error"] for p in problems), \
        "问题记录里必须点名限流：%r" % (problems,)
    # ⚠ 关键：4 条订阅只应发出**第一条**的请求
    assert len(sent) <= 4, "发了 %d 次 ⇒ 腿没停手" % len(sent)
