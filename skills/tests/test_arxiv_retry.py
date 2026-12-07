r"""arxiv_search 网络韧性测试 —— 超时余量 + 指数退避重试。

背景（2026-09-30）：真实 M3 后端跑工作流时 arxiv_search 步骤报
``URLError: timed out``。同一时刻 curl 连打 arXiv API 5 次全部 200，
定位为偶发抖动，不是断网 —— 原实现既没有余量（8s vs 实测 6.5s 冷启动），
也没有任何重试。

这组用例锁住四件事：
1. 单次尝试失败后会重试，且能在重试中成功
2. 重试耗尽后的错误信息能读出「试了几次、每次隔多久」
3. 退避 sleep 真的被调用、间隔符合 arXiv 的 rate limit（≥3s），且有总预算
4. 正常路径与既有契约不回归
"""
from __future__ import annotations

import socket
import urllib.error
from unittest.mock import patch

import pytest

from skills.research import arxiv_search as mod
from skills.research.arxiv_search import (
    DEFAULT_RETRIES,
    DEFAULT_TIMEOUT,
    RETRY_BASE_DELAY,
    RETRY_BUDGET_FACTOR,
    RETRYABLE_HTTP_CODES,
    _dispatch,
    _fetch_with_retry,
    _is_retryable,
    run,
)

OK_XML = (
    b'<?xml version="1.0" encoding="UTF-8"?>\n'
    b'<feed xmlns="http://www.w3.org/2005/Atom">'
    b"<entry><id>http://arxiv.org/abs/1706.03762v5</id>"
    b"<title>Attention Is All You Need</title>"
    b"<summary>A transformer.</summary>"
    b"<published>2017-06-12T00:00:00Z</published>"
    b"<author><name>Ashish Vaswani</name></author>"
    b"</entry></feed>"
)

URL = "https://export.arxiv.org/api/query?search_query=test"


def _url_error(msg: str = "timed out") -> urllib.error.URLError:
    """urlopen 超时在真实环境里就是这个形状：URLError 包着 socket.timeout。"""
    return urllib.error.URLError(socket.timeout(msg))


def _http_error(code: int, headers=None) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(URL, code, "boom", hdrs=headers, fp=None)


# ─── 常量与默认参数 ────────────────────────────────────────────────────────


class TestDefaults:
    def test_timeout_has_headroom_over_observed_cold_start(self):
        """实测冷启动 6.5s / 4.4s，超时必须留出明显余量（旧的 8s 只剩 1.5s）。"""
        assert DEFAULT_TIMEOUT >= 15

    def test_base_backoff_respects_arxiv_rate_limit(self):
        """arXiv 官方限流是 1 request per 3 seconds，基线退避不能短于它。"""
        assert RETRY_BASE_DELAY >= 3.0

    def test_retries_default_is_reasonable(self):
        assert DEFAULT_RETRIES == 2

    def test_run_and_metadata_expose_retries(self):
        import inspect

        assert "retries" in inspect.signature(run).parameters
        assert inspect.signature(run).parameters["retries"].default == DEFAULT_RETRIES
        spec = mod.METADATA["inputs"]["retries"]
        assert spec["default"] == DEFAULT_RETRIES
        assert "timeout" in mod._RUN_KEYS and "retries" in mod._RUN_KEYS

    def test_retryable_codes_cover_rate_limit_and_gateway(self):
        assert set(RETRYABLE_HTTP_CODES) == {429, 502, 503, 504}


# ─── ① 超时后重试成功 ──────────────────────────────────────────────────────


class TestRetrySucceeds:
    def test_recovers_after_first_timeout(self):
        """第一次 URLError(timed out)，第二次成功 —— 这正是线上抖动的形状。"""
        with patch.object(mod, "_http_get", side_effect=[_url_error(), OK_XML]) as get, \
                patch.object(mod.time, "sleep") as sleep:
            raw = _fetch_with_retry(URL, timeout=DEFAULT_TIMEOUT, retries=DEFAULT_RETRIES)
        assert raw == OK_XML
        assert get.call_count == 2
        assert sleep.call_count == 1

    def test_run_recovers_after_timeout(self):
        """端到端：run() 经重试后照常返回 list（不是 error dict）。"""
        with patch.object(mod, "_http_get", side_effect=[_url_error(), OK_XML]), \
                patch.object(mod.time, "sleep"):
            result = run(query="transformer")
        assert isinstance(result, list)
        assert result[0]["title"] == "Attention Is All You Need"

    def test_succeeds_on_first_try_without_sleeping(self):
        with patch.object(mod, "_http_get", return_value=OK_XML) as get, \
                patch.object(mod.time, "sleep") as sleep:
            assert _fetch_with_retry(URL) == OK_XML
        assert get.call_count == 1
        sleep.assert_not_called()

    @pytest.mark.parametrize("exc_factory,label", [
        (lambda: _url_error(), "URLError(timeout)"),
        (lambda: socket.timeout("timed out"), "socket.timeout"),
        (lambda: TimeoutError("timed out"), "TimeoutError"),
        (lambda: _http_error(502), "HTTP 502"),
        (lambda: _http_error(503), "HTTP 503"),
        (lambda: _http_error(504), "HTTP 504"),
        # ⚠⚠ 429 被**移出**本表（2026-10-13 晚）。它不再走通用指数退避：
        #   没有 `Retry-After` ⇒ 秒级退避是纯浪费（实测窗口是分钟级起步）
        #   ⇒ 立刻停。见下面那条**单独**的用例。
    ])
    def test_each_retryable_failure_class_recovers(self, exc_factory, label):
        with patch.object(mod, "_http_get", side_effect=[exc_factory(), OK_XML]), \
                patch.object(mod.time, "sleep"):
            assert _fetch_with_retry(URL) == OK_XML

    def test_429带窗口时才走退避恢复(self):
        """⚠ 429 的**新契约**（2026-10-13 晚）：能不能恢复取决于服务器有没有给窗口。

        ⚠⚠ 这条是本文件唯一一处**把 429 从「和其他码一样」里拆出来**的地方。
        原来它和 502/503/504 一起被参数化断言「重试后能恢复」，
        而那个假设正是被实测推翻的那一个：
        无 `Retry-After` 时秒级退避（3s/6s）赌的是「窗口是秒级」，
        实测窗口是分钟级起步 ⇒ 赌错方向就是**在限流期间继续加压**。
        """
        with patch.object(mod, "_http_get",
                          side_effect=[_http_error(429, {"Retry-After": "2"}), OK_XML]) as get, \
                patch.object(mod.time, "sleep") as sleep:
            assert _fetch_with_retry(URL) == OK_XML
        assert get.call_count == 2
        assert sleep.call_count == 1, "给了窗口就该按它退避一次"

    def test_429无窗口时立刻停不再加压(self):
        """⚠ 反向：服务器**没给**窗口 ⇒ 不许重试（这条是省配额的关键一刀）。"""
        with patch.object(mod, "_http_get",
                          side_effect=_http_error(429)) as get, \
                patch.object(mod.time, "sleep") as sleep:
            with pytest.raises(mod.RateLimitedError):
                _fetch_with_retry(URL)
        assert get.call_count == 1, \
            "无窗口时只该发 1 次（实得 %d）" % get.call_count
        sleep.assert_not_called()


# ─── ② 重试耗尽后的错误信息 ────────────────────────────────────────────────


class TestRetryExhausted:
    def test_error_reports_attempt_count_and_intervals(self):
        with patch.object(mod, "_http_get", side_effect=_url_error()) as get, \
                patch.object(mod.time, "sleep"):
            with pytest.raises(RuntimeError) as exc_info:
                _fetch_with_retry(URL, timeout=DEFAULT_TIMEOUT, retries=2)
        msg = str(exc_info.value)
        # 试了 3 次（1 次初始 + 2 次重试）
        assert "共尝试 3 次" in msg
        # 每次间隔都写出来，且是 arXiv 限流窗口之上的 3s / 6s
        assert "3s/6s" in msg
        # 最后一次错误原样带出来，上层才能判断是抖动还是真断网
        assert "timed out" in msg
        assert get.call_count == 3

    def test_error_via_dispatch_is_readable(self):
        """_dispatch 只会包一层 "执行失败：{type}: {msg}"，重试信息必须在 msg 里。"""
        with patch.object(mod, "_http_get", side_effect=_url_error()), \
                patch.object(mod.time, "sleep"):
            out = _dispatch(query="transformer", retries=1)
        assert "error" in out, out
        assert "共尝试 2 次" in out["error"]
        assert "3s" in out["error"]

    def test_zero_retries_fails_on_first_attempt(self):
        with patch.object(mod, "_http_get", side_effect=_url_error()) as get, \
                patch.object(mod.time, "sleep") as sleep:
            with pytest.raises(RuntimeError) as exc_info:
                _fetch_with_retry(URL, retries=0)
        assert get.call_count == 1
        sleep.assert_not_called()
        assert "共尝试 1 次" in str(exc_info.value)

    def test_budget_stops_retrying_and_says_so(self):
        """timeout=1 → 预算 2s，装不下 3s 基线退避，必须立刻停并说明原因。"""
        with patch.object(mod, "_http_get", side_effect=_url_error()) as get, \
                patch.object(mod.time, "sleep") as sleep:
            with pytest.raises(RuntimeError) as exc_info:
                _fetch_with_retry(URL, timeout=1, retries=5)
        assert get.call_count == 1
        sleep.assert_not_called()
        assert "退避预算" in str(exc_info.value)


# ─── ③ 退避 sleep 的行为（打桩，不真睡） ────────────────────────────────────


class TestBackoffScheduling:
    def test_backoff_is_exponential_and_capped(self):
        with patch.object(mod, "_http_get", side_effect=_url_error()) as get, \
                patch.object(mod.time, "sleep") as sleep:
            with pytest.raises(RuntimeError):
                _fetch_with_retry(URL, timeout=60, retries=5)
        # 预算 120s 够放 3+6+12+12+12，5 次重试全部执行
        assert get.call_count == 6
        assert [c.args[0] for c in sleep.call_args_list] == [3.0, 6.0, 12.0, 12.0, 12.0]

    def test_cumulative_sleep_stays_within_budget(self):
        with patch.object(mod, "_http_get", side_effect=_url_error()), \
                patch.object(mod.time, "sleep") as sleep:
            with pytest.raises(RuntimeError):
                _fetch_with_retry(URL, timeout=15, retries=20)
        total = sum(c.args[0] for c in sleep.call_args_list)
        assert total <= 15 * RETRY_BUDGET_FACTOR
        assert sleep.call_count >= 1  # 确实重试过，不是直接放弃

    def test_sleep_not_called_when_budget_already_spent(self):
        """第二次退避装不进剩余预算时直接停，不做"睡一半"的无效短退避。"""
        with patch.object(mod, "_http_get", side_effect=_url_error()) as get, \
                patch.object(mod.time, "sleep") as sleep:
            with pytest.raises(RuntimeError):
                _fetch_with_retry(URL, timeout=2, retries=20)  # 预算 4s，只够 3s 一次
        assert [c.args[0] for c in sleep.call_args_list] == [3.0]
        assert get.call_count == 2


# ─── ④ 不可重试的异常：原样抛，不重试不吞 ──────────────────────────────────


class TestNonRetryable:
    def test_http_400_not_retried(self):
        with patch.object(mod, "_http_get", side_effect=_http_error(400)) as get, \
                patch.object(mod.time, "sleep") as sleep:
            with pytest.raises(urllib.error.HTTPError) as exc_info:
                _fetch_with_retry(URL, retries=3)
        assert exc_info.value.code == 400
        assert get.call_count == 1
        sleep.assert_not_called()

    def test_plain_exception_reraised_unchanged(self):
        """既有契约：非网络异常原样冒泡（test_graceful_network_error 依赖这点）。"""
        with patch.object(mod, "_http_get", side_effect=ValueError("bad year")) as get:
            with pytest.raises(ValueError, match="不能大于 year_end"):
                run(query="test", year_start=2024, year_end=2023)
        assert get.call_count == 0  # 参数校验在发请求之前

    def test_non_network_exception_bubbles_without_retry(self):
        with patch.object(mod, "_http_get", side_effect=ValueError("boom")) as get, \
                patch.object(mod.time, "sleep") as sleep:
            with pytest.raises(ValueError, match="boom"):
                _fetch_with_retry(URL, retries=3)
        assert get.call_count == 1
        sleep.assert_not_called()

    def test_is_retryable_matrix(self):
        assert _is_retryable(_url_error()) is True
        assert _is_retryable(socket.timeout("x")) is True
        assert _is_retryable(TimeoutError("x")) is True
        for code in RETRYABLE_HTTP_CODES:
            assert _is_retryable(_http_error(code)) is True
        assert _is_retryable(_http_error(400)) is False
        assert _is_retryable(_http_error(404)) is False
        assert _is_retryable(ValueError("x")) is False


# ─── ④ 既有正常路径不回归 ──────────────────────────────────────────────────


class TestNoRegression:
    def test_basic_search_still_works(self):
        with patch.object(mod, "_http_get", return_value=OK_XML), \
                patch.object(mod.time, "sleep") as sleep:
            result = run(query="transformer", max_results=1)
        assert isinstance(result, list) and len(result) == 1
        assert result[0]["arxiv_id"] == "1706.03762v5"
        sleep.assert_not_called()

    def test_run_raises_generic_network_error_as_before(self):
        """旧用例钉死的契约：普通 Exception 直接冒泡给上层。"""
        with patch.object(mod, "_http_get", side_effect=Exception("network error")):
            with pytest.raises(Exception, match="network error"):
                run(query="test")

    def test_malformed_xml_still_degrades_to_error_dict(self):
        with patch.object(mod, "_http_get", return_value=b"<html><<< not xml"):
            result = run(query="test")
        assert isinstance(result, dict) and "error" in result
        assert result["papers"] == []
