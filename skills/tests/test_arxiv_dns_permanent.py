r"""arxiv_search：域名解析不通不许被当成「网络抖动」重试。

这个文件守的是什么
------------------

`skills/research/arxiv_search.py` 的 `_is_retryable` 原来只判两件事：
`HTTPError` 看状态码、其余 `URLError` 一律可重试。于是**域名解析失败**
也被算进「等一会就会好」那一类。

实测（`.cache/probe/probe_dns_not_retryable.py`，真连了一个不存在的域名，
以及原样复刻根 conftest 的 socket 闸门）：

    _http_get 调用次数   1  →  3
    sleep 明细           []  →  [3.0, 6.0]      累计 **9 秒**
    报错停止原因         「重试次数已用完」

9 秒是白等的：**一个请求都没有发出去**，等 3 秒再等 6 秒，解析结果完全一样。
而「重试次数已用完」指向的原因不是真正的那一个 —— 读的人会以为
「arXiv 试了 3 次都不行」，于是去查 arXiv、换代理、加重试次数，
而真正坏掉的是**本机的 DNS**。

这个 skill 是塞进对话链路里**同步等**的（文件头原话：「绝不让同步等对话
链路的调用方被拖成分钟级」），所以这 9 秒是用户直接看见的等待。

# 修法：按 errno 分，不按异常类型分

`socket.gaierror` 同时装着两类失败，这是判据的全部难点：

    EAI_AGAIN   DNS 服务器临时不可用 ⇒ 等一下真的会变好，**该重试**
    EAI_NONAME  域名不存在           ⇒ 等多久都不会变好
    EAI_NODATA  域名在但没有 A 记录   ⇒ 同上
    errno=None  闸门形状（本仓 conftest 就抛这个）⇒ 仍是不重试

⚠ 实测本机 EAI_* 是**正数**（macOS：AGAIN=2 / NODATA=7 / NONAME=8）。
  写死 `-3` 会在本机永远匹配不上 ⇒ 一律用符号常量，
  `TestTemporaryDnsFailureIsStillRetried` 就是钉这一条。

# 三条不能省的语义

① **不重试 ≠ 裸抛**。原样 re-raise `URLError` 只会让上层看到
   「arxiv_search 执行失败：URLError: <urlopen error …>」——
   既没说哪个域名、也没说为什么重试没用、更没说怎么查。
   所以这一类是**可读 RuntimeError**（带 `__cause__` 保住原异常）。
② **别的网络抖动一个字都不许动**。连接被拒 / 连接重置 / 超时 / TLS 握手失败
   都可能自己好 ⇒ `TestNoCollateral` 逐位钉住。
③ **两条既有停止原因的文案不许改**。它们各自对应自己的场景，
   改了就等于让「预算耗尽」和「次数用完」互相串台。

跑法（必须分进程，本项目有已知的 mock 泄漏）：
    python3 -m pytest skills/tests/test_arxiv_dns_permanent.py -q
"""
from __future__ import annotations

import socket
import ssl
import urllib.error
from unittest.mock import patch

import pytest

from skills.research import arxiv_search as mod
from skills.research.arxiv_search import (
    RETRYABLE_DNS_ERRNOS,
    _dispatch,
    _dns_errno,
    _fetch_with_retry,
    _is_permanent_dns_failure,
    _is_retryable,
    run,
)

URL = "https://export.arxiv.org/api/query?search_query=test"


# ─── 构造各种失败形态（形状必须与真实链路一致，不能简化）─────────────


def _dns_error(errno: int, msg: str) -> urllib.error.URLError:
    """urllib 把 gaierror **包进** URLError.reason —— 真实链路就是这个形状。

    这不是随手写的：探针真连过 `no-such-host.invalid`，
    `urlopen` 抛的是 `URLError(reason=gaierror(8, 'nodename nor servname...'))`。
    """
    return urllib.error.URLError(socket.gaierror(errno, msg))


def _gate_error() -> urllib.error.URLError:
    """根 conftest 的断网闸门抛的形状：`gaierror(msg)`，**errno 为 None**。

    单独留一条是因为它是 `_NOT_DNS` 哨兵要解的那个陷阱：
    errno 为 None 的 gaierror 是「DNS 失败但 errno 未知」，
    不是「不是 DNS 失败」。两者的区分见 _dns_errno 的 docstring。
    """
    return urllib.error.URLError(socket.gaierror("测试里禁止解析外网域名：'export.arxiv.org'"))


def _no_name() -> urllib.error.URLError:
    return _dns_error(socket.EAI_NONAME, "nodename nor servname provided, or not known")


def _http_error(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(URL, code, "boom", hdrs=None, fp=None)


def _fetch(exc, **kw):
    """跑一次 `_fetch_with_retry`，返回 (异常, _http_get mock, 睡过几秒, 睡了几次)。

    睡过几秒用「sum(sleep 的入参)」而不是墙钟时间：打桩之后墙钟恒为 0，
    而 `time.sleep` 是这条链路上**唯一**的延迟来源，所以累加 sleep 入参
    就是真实用户会等到的秒数。

    ⚠ 这里刻意**不**把 sleep 的 mock 返回给用例：`patch.object(x, "sleep", new)`
    带上 `new` 时 `as` 绑到的是**替换函数本身**而不是 Mock，
    读它的 `call_count` 会 AttributeError（判据自己先炸，数字还会被误读成
    「产品有 bug」）。次数一律从 `slept` 列表长度读。
    """
    slept: list[float] = []
    with patch.object(mod, "_http_get", side_effect=exc) as get, \
            patch.object(mod.time, "sleep", lambda d: slept.append(d)):
        with pytest.raises(Exception) as exc_info:
            _fetch_with_retry(URL, **kw)
    return exc_info.value, get, sum(slept), len(slept)


# ═══════════════ ① 域名解析不通：不重试 ═══════════════


class TestDnsFailureIsNotRetried:
    def test_只试一次就停(self):
        """原来试 3 次。3 次里没有一个请求发得出去。"""
        _, get, _, _ = _fetch(_no_name(), timeout=15, retries=2)
        assert get.call_count == 1, "域名解析不通时不该重试：第 2、3 次的结果完全一样"

    def test_那9秒不许再睡(self):
        """用户直接看见的等待。原来是 3.0 + 6.0 = 9 秒。"""
        _, _, total, n = _fetch(_no_name(), timeout=15, retries=2)
        assert n == 0, "DNS 失败时一次退避都不该发生"
        assert total == 0, "累计退避必须是 0 秒（原来 9 秒）"

    def test_retries调大也不改变(self):
        """把 retries 调到 20 也一样：这不是「重试次数不够」，是「重试没用」。"""
        _, get, total, n = _fetch(_no_name(), timeout=15, retries=20)
        assert get.call_count == 1 and n == 0 and total == 0

    def test_报错不许说成重试次数已用完(self):
        """本文件的核心断言：报错指向的原因必须是真正的那一个。"""
        err, _, _, _ = _fetch(_no_name(), timeout=15, retries=2)
        msg = str(err)
        assert "重试次数已用完" not in msg, (
            "「重试次数已用完」指向的是 arXiv 拒了它，而真相是本机解析不了域名。"
            "原文：%s" % msg
        )
        assert "退避预算" not in msg, "没有发生过退避，不该提退避预算"

    def test_报错要点名是哪个域名(self):
        """不点名域名，用户不知道该怀疑 arxiv.org 还是自己机器的 DNS。"""
        err, _, _, _ = _fetch(_no_name(), timeout=15, retries=2)
        assert "export.arxiv.org" in str(err), str(err)

    def test_报错要说清一个请求都没发出去(self):
        """不说这句就会被读成「arXiv 收到了但拒绝了我」——那是完全不同的一类故障。"""
        err, _, _, _ = _fetch(_no_name(), timeout=15, retries=2)
        msg = str(err)
        assert "没有发出去" in msg or "都没发出去" in msg, msg
        assert "不是 arXiv 侧的问题" in msg, (
            "必须把责任指对地方，否则用户会去查 arXiv 而不是自己的网络：%s" % msg
        )

    def test_报错要给出路(self):
        """只把边界告诉用户、不给处置办法，等于没告诉。

        ⚠ 这里刻意**不**死抠「DNS」「代理」这两个具体词（第一版就是这么写的，
        然后变异 M8 证明了它和 M7 抓的是同一处，改措辞还会假红）。
        改成「说了该查什么」+「给了排查动作」两类同义集合：
        M7 删掉整句出路、M8 只删掉可执行那半边，两条都仍然判红，
        而将来把「请检查 DNS 或代理设置」改写成「确认一下网络与域名服务器」不会假红。
        """
        err, _, _, _ = _fetch(_no_name(), timeout=15, retries=2)
        msg = str(err)
        targets = ("DNS", "域名", "网络", "代理", "解析")
        actions = ("检查", "确认", "排查", "查看", "试")
        assert any(w in msg for w in targets), (
            "必须点名该查什么（网络 / DNS / 代理），原文：%s" % msg
        )
        assert any(a in msg for a in actions), (
            "必须给出排查动作，光说「失败」不是出路，原文：%s" % msg
        )

    def test_原异常要挂在cause上(self):
        """可读文案是重写过的，但原异常不能丢 —— 排查要靠它。"""
        err, _, _, _ = _fetch(_no_name(), timeout=15, retries=2)
        assert isinstance(err, RuntimeError)
        assert isinstance(err.__cause__, urllib.error.URLError)
        assert isinstance(err.__cause__.reason, socket.gaierror)

    def test_裸的gaierror也认(self):
        """有些路径直接抛 gaierror，不经 urllib 包装。两种都得认。

        ⚠ 这一条是分析变异点时发现漏掉形态后补的：原先只测了带 errno 的裸
        gaierror（errno=8），没测 **errno=None 的裸 gaierror**。
        而 `_dns_errno` 里有两条独立的取值路径（`exc` 本身 / `exc.reason`），
        两条都可能把 errno=None 错当成「不是 DNS 失败」⇒ 漏掉它就等于
        有一条修复点可以单独缺失而不被发现。
        """
        for label, raw in [
            ("带 errno", socket.gaierror(socket.EAI_NONAME, "nope")),
            ("errno 为 None", socket.gaierror("测试里禁止解析外网域名：'x'")),
        ]:
            assert _is_permanent_dns_failure(raw) is True, label
            _, get, _, n = _fetch(raw, timeout=15, retries=2)
            assert get.call_count == 1 and n == 0, label

    def test_errno为None的闸门形态也算DNS失败(self):
        """`_NOT_DNS` 哨兵要解的陷阱：errno=None 的 gaierror 是 DNS 失败，不是「非 DNS」。

        若把哨兵写成 `None`，这一类会被判成「不是 DNS 失败」⇒ 落回 9 秒退避。
        """
        assert _dns_errno(_gate_error()) is None, "errno 确实是 None（形态对）"
        assert _is_permanent_dns_failure(_gate_error()) is True
        _, get, _, n = _fetch(_gate_error(), timeout=15, retries=2)
        assert get.call_count == 1 and n == 0

    def test_经dispatch仍是可读的error而不是裸URLError(self):
        """用户真正看到的那条路：`_dispatch` 兜底后 error 里必须还带着上面三件事。"""
        with patch.object(mod, "_http_get", side_effect=_no_name()), \
                patch.object(mod.time, "sleep"):
            out = _dispatch(query="transformer")
        assert "error" in out, out
        assert "export.arxiv.org" in out["error"]
        assert "重试次数已用完" not in out["error"]
        assert "DNS" in out["error"]

    def test_经run抛出的是同一个可读错误(self):
        """run() 是直接冒泡的（既有契约），所以文案必须在异常里而不是只在上层。"""
        with patch.object(mod, "_http_get", side_effect=_no_name()), \
                patch.object(mod.time, "sleep"):
            with pytest.raises(RuntimeError) as exc_info:
                run(query="transformer")
        assert "export.arxiv.org" in str(exc_info.value)


# ═══════════════ ② 负控：临时性 DNS 失败仍然重试 ═══════════════


class TestTemporaryDnsFailureIsStillRetried:
    def test_EAI_AGAIN仍在可重试清单里(self):
        """DNS 服务器临时不可用 = 等一下真的会变好。把它一并禁掉是过度收紧。"""
        assert RETRYABLE_DNS_ERRNOS == (socket.EAI_AGAIN,), (
            "可重试的 DNS errno 必须恰好是 EAI_AGAIN（符号常量，本机是 %d 不是 -3）"
            % socket.EAI_AGAIN
        )
        assert _is_retryable(_dns_error(socket.EAI_AGAIN, "Temporary failure")) is True
        assert _is_permanent_dns_failure(_dns_error(socket.EAI_AGAIN, "Temporary failure")) is False

    def test_EAI_AGAIN重试时能恢复(self):
        """不能只验分类，还要验它真的走完了重试并成功。"""
        with patch.object(mod, "_http_get", side_effect=[
            _dns_error(socket.EAI_AGAIN, "Temporary failure"), b"<feed/>"]) as get, \
                patch.object(mod.time, "sleep") as sleep:
            assert _fetch_with_retry(URL) == b"<feed/>"
        assert get.call_count == 2
        assert sleep.call_count == 1

    def test_临时性DNS失败耗尽后仍走既有文案(self):
        """它属于「重试了但没用完」⇒ 停止原因必须仍是既有那一句，不能换成 DNS 那套。"""
        err, get, total, _ = _fetch(
            _dns_error(socket.EAI_AGAIN, "Temporary failure"), timeout=15, retries=2)
        assert get.call_count == 3
        assert total == 9.0
        msg = str(err)
        assert "重试次数已用完" in msg
        assert "域名解析不通" not in msg, (
            "EAI_AGAIN 不是「域名不存在」，说成解析不通是把两种故障混成一种：%s" % msg
        )


# ═══════════════ ③ 负控：别的网络抖动一个字都不许动 ═══════════════


class TestNoCollateral:
    @pytest.mark.parametrize("label,exc_factory", [
        ("连接被拒", lambda: urllib.error.URLError(ConnectionRefusedError(111, "refused"))),
        ("连接重置", lambda: urllib.error.URLError(ConnectionResetError(104, "reset"))),
        ("超时", lambda: urllib.error.URLError(socket.timeout("timed out"))),
        ("TLS握手失败", lambda: urllib.error.URLError(ssl.SSLError("EOF occurred"))),
    ])
    def test_这些仍然可重试(self, label, exc_factory):
        """它们可能自己好，禁掉重试是把 2026-09-30 那个真问题改坏。"""
        exc = exc_factory()
        assert _is_retryable(exc) is True, label
        assert _is_permanent_dns_failure(exc) is False, label

    @pytest.mark.parametrize("label,exc_factory", [
        ("DNS域名不存在", _no_name),
        ("DNS无A记录", lambda: _dns_error(socket.EAI_NODATA, "No address associated")),
    ])
    def test_这两种算永久(self, label, exc_factory):
        assert _is_permanent_dns_failure(exc_factory()) is True, label
        assert _is_retryable(exc_factory()) is False, label

    def test_不是gaierror的URLError不算DNS失败(self):
        """`_dns_errno` 只认 gaierror。普通 URLError 必须落到 _NOT_DNS 那一支。

        少了这一条，一个「凡是 URLError 都算 DNS 失败」的实现也能过上面所有用例
        —— 它同样会不重试，只是把连接被拒/超时也一起误杀了。
        """
        exc = urllib.error.URLError(socket.timeout("timed out"))
        assert _dns_errno(exc) is mod._NOT_DNS

    def test_退避序列与既有行为逐位不变(self):
        """2026-09-30 定下的退避节奏没有被这次改动动过。"""
        _, get, total, _ = _fetch(
            urllib.error.URLError(socket.timeout("timed out")), timeout=60, retries=5)
        assert get.call_count == 6
        assert total == 45.0, "3+6+12+12+12"

    def test_HTTP400仍裸抛不改类型(self):
        """既有契约：4xx 原样冒泡（调用方按 code 分支）。DNS 那套不许扩散到它身上。"""
        err, get, _, n = _fetch(_http_error(400), retries=3)
        assert isinstance(err, urllib.error.HTTPError), type(err)
        assert get.call_count == 1 and n == 0

    def test_两条既有停止原因文案各归各位(self):
        """「次数用完」与「预算耗尽」是两种不同的停法，改了就互相串台。"""
        err_a, _, _, _ = _fetch(
            urllib.error.URLError(socket.timeout("timed out")), timeout=15, retries=2)
        assert "重试次数已用完" in str(err_a) and "退避预算" not in str(err_a)

        err_b, get_b, _, nb = _fetch(
            urllib.error.URLError(socket.timeout("timed out")), timeout=1, retries=5)
        assert get_b.call_count == 1 and nb == 0
        assert "退避预算" in str(err_b) and "重试次数已用完" not in str(err_b)


# ═══════════════ ④ 判据自己不许有洞 ═══════════════


class TestTheGuardItself:
    def test_被测函数是生产实现不是副本(self):
        """这条文件守的是 `skills/research/arxiv_search.py` 里的那几个函数。

        如果哪天有人把判据改成 import 一个测试目录里的副本，
        测的就是「副本和自己一致」，生产代码坏了照样全绿。
        """
        assert _is_retryable.__module__ == "skills.research.arxiv_search"
        assert _is_permanent_dns_failure.__module__ == "skills.research.arxiv_search"
        assert _dns_errno.__module__ == "skills.research.arxiv_search"
        assert _fetch_with_retry.__module__ == "skills.research.arxiv_search"

    def test_两个跳过分支各有各的判据(self):
        """`RETRYABLE_DNS_ERRNOS` 里的每一项都要真的让 `_is_retryable` 变 True。

        只断言常量本身的话，往里塞一个不存在的 errno 也能过。
        """
        for errno in RETRYABLE_DNS_ERRNOS:
            assert _is_retryable(_dns_error(errno, "temporary")) is True, errno
