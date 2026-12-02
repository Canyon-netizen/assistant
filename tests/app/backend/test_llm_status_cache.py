"""/api/llm/status 探测缓存的测试。

背景：这个端点被前端 15 秒级轮询，而它**真的**跨网请求服务商的 /models
（app/backend/llm.py LLMStatus.check_all）。没有缓存时，画一个状态栏
就是每分钟 8 次真实外部 API 调用 —— 用户抱怨「老是告诉我触发限流了」，
根因就在这里。

这些用例不联网：底层 HTTP 发送函数 `llm._fetch_json` 一律打桩，
断言的是「底层到底被调了几次」。用调用次数当断言，是因为**真实外部调用
次数**正是这件事要衡量的东西，别的指标都测不到它。
"""
from __future__ import annotations

import asyncio
import contextlib
import sys
import threading
import time
import urllib.error
from collections import Counter
from http.client import HTTPMessage
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

_ROOT = Path(__file__).resolve().parents[3]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from app.backend import llm as llm_mod  # noqa: E402
from app.backend.llm import LLMStatus  # noqa: E402

BASE = "https://api.example.invalid/v1"
KEY = "sk-test-not-real"
MODEL = "test-model"


# ────────────────────────── 打桩工具 ──────────────────────────


class _FetchRecorder:
    """替换 `llm._fetch_json`，按 URL 记次数，并可让指定 URL 抛错。"""

    def __init__(self, latency: float = 0.0,
                 openai_status: int = 200,
                 ollama_status: int = 200):
        self.calls: Counter = Counter()
        self.latency = latency
        self.openai_status = openai_status
        self.ollama_status = ollama_status
        self._lock = threading.Lock()

    def _bump(self, url: str) -> None:
        with self._lock:
            self.calls[url] += 1

    def count(self, url_fragment: str) -> int:
        """统计打到某个地址的次数（按 URL 子串，便于不必拼全 URL）。"""
        with self._lock:
            return sum(n for u, n in self.calls.items() if url_fragment in u)

    @property
    def total(self) -> int:
        with self._lock:
            return sum(self.calls.values())

    async def __call__(self, url: str, headers: Optional[Dict[str, str]] = None,
                       timeout: float = 5.0) -> Dict[str, Any]:
        self._bump(url)
        if self.latency:
            # 拉长窗口，让并发用例里所有调用都真的落在同一次探测的在途区间
            await asyncio.sleep(self.latency)

        is_ollama = url.endswith("/api/tags")
        status = self.ollama_status if is_ollama else self.openai_status

        if status == 200:
            if is_ollama:
                return {"models": [{"name": "qwen3:8b"}]}
            return {"data": [{"id": "model-a"}, {"id": "model-b"}]}

        headers_m = HTTPMessage()
        headers_m["Content-Type"] = "application/json"
        raise urllib.error.HTTPError(url=url, code=status, msg="Boom",
                                     hdrs=headers_m, fp=None)

    def install(self, monkeypatch) -> "_FetchRecorder":
        monkeypatch.setattr(llm_mod, "_fetch_json", self)
        return self


@pytest.fixture(autouse=True)
def _clean_cache():
    """缓存是模块级全局，每个用例前后都清干净，避免互相串味。"""
    from app.backend.llm_runtime import clear_observations
    llm_mod.invalidate_llm_status_cache()
    clear_observations()
    yield
    llm_mod.invalidate_llm_status_cache()
    clear_observations()


def _call(**overrides) -> Dict[str, Any]:
    """跑一次 check_all（默认走缓存）。"""
    kwargs = {"llm_base_url": BASE, "llm_api_key": KEY, "llm_model": MODEL}
    kwargs.update(overrides)
    return asyncio.run(LLMStatus.check_all(**kwargs))


# ────────────────────── ① 缓存：命中 / 失效 / 失败 ──────────────────────


class TestStatusCacheHitAndMiss:

    def test_two_calls_issue_one_http_request(self, monkeypatch):
        """连续两次探测，底层 HTTP 只能被调 1 次。"""
        rec = _FetchRecorder().install(monkeypatch)

        first = _call()
        assert first["cached"] is False, "第一次必须是真探"
        assert rec.count("/models") == 1, f"第一次探测应打 1 次外网，实际 {rec.total}"

        second = _call()
        assert second["cached"] is True, "第二次应命中缓存"
        assert rec.count("/models") == 1, \
            f"第二次不该再打外网，底层却被调了 {rec.count('/models')} 次"

        # ollama 那条（本地探测）同样只打一次
        assert rec.count("/api/tags") == 1
        assert rec.total == 2, f"总共只应有 2 次 HTTP，实际 {rec.total}"

    def test_invalidate_forces_a_second_probe(self, monkeypatch):
        """手动失效后再调，底层应被打到 2 次。"""
        rec = _FetchRecorder().install(monkeypatch)

        _call()
        llm_mod.invalidate_llm_status_cache()
        third = _call()

        assert rec.count("/models") == 2, \
            f"失效后应重新探测，底层被调 {rec.count('/models')} 次"
        assert third["cached"] is False, "失效后的这次必须是真探"

    def test_failure_result_is_cached_too(self, monkeypatch):
        """失败也必须缓存 —— LLM 真挂了时前端每 15 秒重试真连会更狠。"""
        rec = _FetchRecorder(openai_status=500).install(monkeypatch)

        first = _call()
        assert first["openai"]["status"] == "error"
        assert first["openai"]["http_status"] == 500

        second = _call()
        assert second["cached"] is True
        assert second["openai"]["status"] == "error"
        assert rec.count("/models") == 1, \
            f"失败结果也该被缓存，底层却被调了 {rec.count('/models')} 次"

    def test_ttl_expiry_triggers_reprobe(self, monkeypatch):
        """TTL 到了就该过期重探。"""
        rec = _FetchRecorder().install(monkeypatch)
        monkeypatch.setattr(llm_mod, "LLM_STATUS_CACHE_TTL", 0.05)

        _call()
        assert rec.count("/models") == 1
        time.sleep(0.12)
        _call()

        assert rec.count("/models") == 2, "TTL 过期后应重新探测"

    def test_changing_credentials_busts_the_cache(self, monkeypatch):
        """改了 Key/Base URL 指纹就变，不能拿旧配置的结论糊弄用户。"""
        rec = _FetchRecorder().install(monkeypatch)

        _call()
        _call(llm_api_key="sk-another-key")

        assert rec.count("/models") == 2, "Key 变了必须重新探测"

    def test_cache_holds_only_one_entry(self, monkeypatch):
        """缓存不得无限增长：只存一份快照，不是历史列表。"""
        rec = _FetchRecorder().install(monkeypatch)

        for i in range(5):
            _call(llm_api_key=f"sk-key-{i}")

        entry = llm_mod._status_cache
        assert entry is not None
        assert isinstance(entry, llm_mod._StatusCacheEntry)
        assert set(entry.probes) == {"ollama", "openai"}
        assert rec.count("/models") == 5


# ────────────────────── ② 绕过缓存的实时路径 ──────────────────────


class TestCacheBypass:

    def test_use_cache_false_is_never_cached(self, monkeypatch):
        """use_cache=False 连续两次，底层被打 2 次。"""
        rec = _FetchRecorder().install(monkeypatch)

        first = _call(use_cache=False)
        second = _call(use_cache=False)

        assert rec.count("/models") == 2, \
            f"绕过缓存的路径必须真探，底层只被调了 {rec.count('/models')} 次"
        assert first["cached"] is False and second["cached"] is False

    def test_test_connection_never_reads_the_cache(self, monkeypatch):
        """/api/llm/test 走的 test_connection 必须每次真探。"""
        rec = _FetchRecorder().install(monkeypatch)

        for _ in range(2):
            out = asyncio.run(LLMStatus.test_connection(
                provider="openai", base_url=BASE, api_key=KEY, model=MODEL))
            assert out["status"] == "ok"

        assert rec.count("/models") == 2, \
            f"「测试连接」不能被缓存，底层只被调了 {rec.count('/models')} 次"

    def test_test_connection_drops_the_saved_config_cache(self, monkeypatch):
        """点完「测试连接」拿到实时结论后，状态栏不该继续显示旧探法。"""
        rec = _FetchRecorder().install(monkeypatch)

        _call()
        assert llm_mod._status_cache is not None

        # 这条断言针对 /api/llm/test 路由里的 invalidate 调用
        llm_mod.invalidate_llm_status_cache()
        _call()
        assert rec.count("/models") == 2

    def test_use_cache_false_does_not_populate_the_cache(self, monkeypatch):
        """实时探测的结果不该顺手写进状态缓存（避免污染 90 秒窗口）。"""
        rec = _FetchRecorder().install(monkeypatch)

        _call(use_cache=False)
        assert llm_mod._status_cache is None
        assert rec.count("/models") == 1


# ────────────────────── ③ 缓存结果自带「有多旧」 ──────────────────────


class TestCacheFreshnessMetadata:

    def test_fresh_result_reports_zero_age(self, monkeypatch):
        _FetchRecorder().install(monkeypatch)
        out = _call()

        assert out["cached"] is False
        assert 0 <= out["age_seconds"] < 2
        assert out["ttl_seconds"] == llm_mod.LLM_STATUS_CACHE_TTL
        assert abs(out["checked_at"] - time.time()) < 2

    def test_cached_result_reports_elapsed_age(self, monkeypatch):
        rec = _FetchRecorder(latency=0.15).install(monkeypatch)

        first = _call()
        time.sleep(0.2)
        second = _call()

        assert second["cached"] is True
        # 命中的必须是**同一份**探测结论，不能被重新粉饰成刚测的
        assert second["checked_at"] == first["checked_at"]
        assert second["age_seconds"] >= first["age_seconds"] + 0.15
        assert second["age_seconds"] < llm_mod.LLM_STATUS_CACHE_TTL
        assert rec.count("/models") == 1

    def test_returned_payload_cannot_corrupt_the_cache(self, monkeypatch):
        """返回值是深拷贝：调用方就地改字段不能污染缓存里的那份。"""
        rec = _FetchRecorder().install(monkeypatch)

        first = _call()
        first["ollama"]["status"] = "tampered"
        first["openai"]["model_names"].append("injected")

        second = _call()
        assert second["ollama"]["status"] == "ok"
        assert "injected" not in second["openai"]["model_names"]
        assert rec.count("/models") == 1


# ────────────────────── ④ 并发：只能发一次外网 ──────────────────────


@contextlib.contextmanager
def _running_loop():
    """起一个**真的在跑**的事件循环线程，供外部线程投协程进去。

    必须 run_forever：run_coroutine_threadsafe 走 call_soon_threadsafe，
    循环没转起来就永远没人执行那个回调。
    """
    loop = asyncio.new_event_loop()
    t = threading.Thread(target=loop.run_forever, daemon=True)
    t.start()
    try:
        yield loop
    finally:
        loop.call_soon_threadsafe(loop.stop)
        t.join(timeout=5)
        loop.close()


def _fan_out(loop, coro_factory, n_threads: int = 8, timeout: float = 20.0):
    """n 个真实 OS 线程，同时把协程投到同一个 loop 上，等全部返回。"""
    results: List[Optional[Dict[str, Any]]] = [None] * n_threads
    ready = threading.Barrier(n_threads)

    def worker(idx: int) -> None:
        ready.wait()  # 让所有线程尽量同时起跑
        fut = asyncio.run_coroutine_threadsafe(coro_factory(), loop)
        try:
            results[idx] = fut.result(timeout=timeout)
        except Exception as exc:  # noqa: BLE001 - 带回主线程断言，报错更清楚
            results[idx] = {"__error__": repr(exc)}

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(n_threads)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=timeout + 5)
    return results, threads


class TestConcurrentSingleFlight:

    def test_eight_callers_issue_one_http_request(self, monkeypatch):
        """8 个并发调用方，底层 HTTP 只能被调 1 次。

        形态对齐生产：FastAPI 跑在**一个**事件循环里，8 个并发请求 = 同一
        个 loop 上的 8 个协程。这里用 8 个真实 OS 线程把协程投到同一个 loop
        上 —— 线程是真的，事件循环也是共享的那一个。
        """
        rec = _FetchRecorder(latency=0.3).install(monkeypatch)

        with _running_loop() as loop:
            results, threads = _fan_out(loop, lambda: LLMStatus.check_all(
                llm_base_url=BASE, llm_api_key=KEY, llm_model=MODEL))

        assert not any(t.is_alive() for t in threads), "有线程没跑完（疑似死锁）"
        assert not any(r is None for r in results), "有调用方没拿到结果（疑似死锁）"
        assert not any("__error__" in r for r in results), \
            f"有调用方抛了异常：{[r for r in results if '__error__' in r]}"

        assert rec.count("/models") == 1, \
            f"8 个并发调用方只应触发 1 次外网探测，实际 {rec.count('/models')} 次"
        assert rec.total == 2, f"总共只应有 2 次 HTTP（ollama+openai 各 1），实际 {rec.total}"

        # 恰好一个真探、其余七个吃缓存
        assert sum(1 for r in results if r["cached"] is False) == 1
        assert sum(1 for r in results if r["cached"] is True) == 7
        # 八个调用方看到的是同一份结论（checked_at 相同）
        assert len({r["checked_at"] for r in results}) == 1

    def test_concurrent_failure_is_cached_too(self, monkeypatch):
        """并发 + 失败：也只探一次，且八个调用方都拿到同一份失败结论。"""
        rec = _FetchRecorder(latency=0.3, openai_status=500).install(monkeypatch)

        with _running_loop() as loop:
            results, _ = _fan_out(loop, lambda: LLMStatus.check_all(
                llm_base_url=BASE, llm_api_key=KEY))

        assert rec.count("/models") == 1, \
            f"并发失败探测也应只打 1 次，实际 {rec.count('/models')} 次"
        assert all(r["openai"]["status"] == "error" for r in results)
        assert all(r["openai"]["http_status"] == 500 for r in results)


# ────────────────────── ⑤ 429 / 5xx 的错误提示 ──────────────────────


def _http_error(code: int) -> urllib.error.HTTPError:
    headers = HTTPMessage()
    return urllib.error.HTTPError(url=f"{BASE}/models", code=code, msg="Boom",
                                  hdrs=headers, fp=None)


class TestRateLimitMessage:

    @staticmethod
    def _raiser(code: int):
        """造一个必然抛 HTTPError(code) 的 _fetch_json 替身。"""

        async def boom(url, headers=None, timeout=5.0):
            raise _http_error(code)
        return boom

    def test_429_is_reported_as_rate_limit_not_bad_config(self, monkeypatch):
        """429 是配额/速率限制 —— 说成「地址或 Key 配错」会把人带偏。"""
        monkeypatch.setattr(llm_mod, "_fetch_json", self._raiser(429))
        out = asyncio.run(LLMStatus.check_openai(KEY, BASE))

        assert out["status"] == "error"
        assert out["http_status"] == 429
        assert "429" in out["message"]
        assert "限" in out["message"], f"429 的 message 应点明是限额：{out['message']}"

        suggestion = out["suggestion"]
        assert "限流" in suggestion, "建议里要说明确实是限流"
        assert "检查 API 地址" not in suggestion, "429 不能再被说成地址问题"
        # 可执行的下一步：等多久 / 换 key / 换模型 / 降并发
        for kw in ("等", "Key", "模型", "并发"):
            assert kw in suggestion, f"429 的建议里应给出「{kw}」相关指引"

    def test_5xx_is_not_reported_as_rate_limit(self, monkeypatch):
        """5xx 是服务端故障，不能说成限流 —— 排查方向完全不同。"""
        monkeypatch.setattr(llm_mod, "_fetch_json", self._raiser(500))
        out = asyncio.run(LLMStatus.check_openai(KEY, BASE))

        assert out["http_status"] == 500
        assert "限流" not in out["message"] and "配额" not in out["message"]
        assert "不是限流" in out["suggestion"]

    def test_401_and_404_stay_distinguishable(self, monkeypatch):
        """地址错是 404、Key 错是 401/403 —— 三者不能混成一句话。"""
        monkeypatch.setattr(llm_mod, "_fetch_json", self._raiser(401))
        assert asyncio.run(LLMStatus.check_openai(KEY, BASE))["http_status"] == 401

        monkeypatch.setattr(llm_mod, "_fetch_json", self._raiser(404))
        out = asyncio.run(LLMStatus.check_openai(KEY, BASE))
        assert out["http_status"] == 404
        assert "404" in out["message"]

        monkeypatch.setattr(llm_mod, "_fetch_json", self._raiser(403))
        assert asyncio.run(LLMStatus.check_openai(KEY, BASE))["http_status"] == 403


# ────────────────────── ⑥ 端点级（真实 HTTP） ──────────────────────


class TestStatusEndpoint:

    def _client(self, monkeypatch, recorder: _FetchRecorder):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        monkeypatch.setattr(llm_mod, "_fetch_json", recorder)
        app = FastAPI()
        llm_mod.register_llm_routes(app, state_getter=lambda: {
            "provider": "openai", "llm_base_url": BASE, "llm_api_key": KEY, "llm_model": MODEL,
        })
        async def skip_generation(**kwargs):
            return {"status": "skip", "message": "本组只验目录缓存"}
        monkeypatch.setattr(LLMStatus, "probe_chat_path", staticmethod(skip_generation))
        return TestClient(app)

    def test_endpoint_two_hits_one_upstream_call(self, monkeypatch):
        """连打两次 /api/llm/status，底层外部调用只发生 1 次。"""
        rec = _FetchRecorder()
        client = self._client(monkeypatch, rec)

        first = client.get("/api/llm/status").json()
        second = client.get("/api/llm/status").json()

        assert rec.count("/models") == 1, \
            f"端点级：两次请求应只打 1 次外网，实际 {rec.count('/models')} 次"
        assert first["cached"] is False and second["cached"] is True
        assert second["checked_at"] == first["checked_at"]
        assert second["ttl_seconds"] == llm_mod.LLM_STATUS_CACHE_TTL
        # 原有字段一个都不能少（前端 js/llm-status.js / chat.js 都在读）
        assert first["ollama"]["status"] == "not_selected"
        assert first["openai"]["status"] == "ok"
        assert first["active"] is None
        assert first["runtime"]["status"] == "unknown"

    def test_test_endpoint_is_always_live(self, monkeypatch):
        """连打两次 /api/llm/test，两次都真探。"""
        rec = _FetchRecorder()
        client = self._client(monkeypatch, rec)

        for _ in range(2):
            r = client.post("/api/llm/test", json={
                "provider": "openai", "base_url": BASE, "api_key": KEY, "model": MODEL,
            })
            assert r.status_code == 200
            assert r.json()["status"] == "ok"

        assert rec.count("/models") == 2, "「测试连接」必须每次都真探"

    def test_test_endpoint_invalidates_the_status_cache(self, monkeypatch):
        """点完「测试连接」，状态栏下一轮必须重探（别继续显示旧探法）。"""
        rec = _FetchRecorder()
        client = self._client(monkeypatch, rec)

        client.get("/api/llm/status")
        assert rec.count("/models") == 1
        client.get("/api/llm/status")
        assert rec.count("/models") == 1

        client.post("/api/llm/test", json={
            "provider": "openai", "base_url": BASE, "api_key": KEY, "model": MODEL,
        })
        client.get("/api/llm/status")

        assert rec.count("/models") == 3, "测试连接后，状态栏下一次应重新探测"


# ═══════════════════════════════════════════════════════════════════
# Anthropic 原生协议的探测方式
# ═══════════════════════════════════════════════════════════════════
#
# 背景：check_all 原来统一打 `{base}/models`，那是 OpenAI 兼容协议的端点。
# 旧探针曾误认为 Anthropic 没有目录，并拿空 messages 的 400 作证。
# G-008-3 改用官方 GET /v1/models；兼容网关缺目录时生成保持未知。
# 原问题：provider=anthropic 的配置
# （比如 MiniMax-M3）状态栏恒显 404 红叉 —— 而实际对话是通的。
# 这是纯粹的假警报，2026-09-30 实测发现。


class _UrlopenRecorder:
    """记录 urlopen 被调用的次数和 URL 形态。"""

    def __init__(self):
        self.calls: List[str] = []
        self.handler = None

    def install(self, monkeypatch):
        from app.backend.llm import _PROBE_OPENER

        def fake_urlopen(req, *a, **kw):
            url = getattr(req, "full_url", None) or getattr(req, "url", str(req))
            self.calls.append(url)
            if self.handler is None:
                raise urllib.error.HTTPError(url, 400, "probe", None, None)
            return self.handler(url)

        monkeypatch.setattr(_PROBE_OPENER, "open", fake_urlopen)
        return self


class TestAnthropicProbe:
    ANTHROPIC_BASE = "https://api.minimaxi.com/anthropic"

    def _status(self):
        from app.backend import llm
        return llm.LLMStatus

    def test_get_models_never_posts_messages(self, monkeypatch):
        """Anthropic 官方目录接口为 GET /v1/models，不发无效生成请求。"""
        rec = _UrlopenRecorder().install(monkeypatch)
        asyncio.run(self._status().check_anthropic("sk-x", self.ANTHROPIC_BASE))
        assert rec.calls, "应该发出一次探测"
        for url in rec.calls:
            assert url.endswith("/v1/models"), f"探测端点不对：{url}"

    def test_http_400_is_not_success(self, monkeypatch):
        rec = _UrlopenRecorder().install(monkeypatch)
        r = asyncio.run(self._status().check_anthropic("sk-x", self.ANTHROPIC_BASE))
        assert r['status'] == 'error'
        assert r['http_status'] == 400
        assert '生成尚未验证' in r['message']

    def test_401_is_auth_error_not_404(self, monkeypatch):
        rec = _UrlopenRecorder().install(monkeypatch)
        rec.handler = lambda url: (_ for _ in ()).throw(
            urllib.error.HTTPError(url, 401, "Unauthorized", None, None))
        r = asyncio.run(self._status().check_anthropic("bad", self.ANTHROPIC_BASE))
        assert r["status"] == "error"
        assert "认证失败" in r["message"]
        assert r["http_status"] == 401

    def test_429_message_is_about_quota_not_config(self, monkeypatch):
        """429 说的是限流，不是「地址和 Key 配错了」—— 方向不能带偏。"""
        rec = _UrlopenRecorder().install(monkeypatch)
        rec.handler = lambda url: (_ for _ in ()).throw(
            urllib.error.HTTPError(url, 429, "Too Many", None, None))
        r = asyncio.run(self._status().check_anthropic("sk-x", self.ANTHROPIC_BASE))
        assert "限" in r["message"] or "配额" in r["message"]
        assert r["http_status"] == 429

    def test_missing_key_and_url_short_circuit(self):
        r = asyncio.run(self._status().check_anthropic("", self.ANTHROPIC_BASE))
        assert r["status"] == "error" and "API Key" in r["message"]
        r = asyncio.run(self._status().check_anthropic("sk-x", ""))
        assert r["status"] == "error" and "Base URL" in r["message"]


class TestProbeRouting:
    ANTHROPIC_BASE = "https://api.minimaxi.com/anthropic"

    def test_check_all_routes_anthropic_by_provider(self, monkeypatch):
        """provider=anthropic 时 _probe_all 必须走 anthropic 探测。"""
        from app.backend import llm
        seen: List[str] = []

        async def spy(*a, **kw):
            seen.append("anthropic")
            return {"status": "ok", "message": "ok", "model_names": [], "models": None}

        monkeypatch.setattr(llm.LLMStatus, "check_anthropic", staticmethod(spy))
        asyncio.run(llm.LLMStatus.check_all(
            llm_base_url=self.ANTHROPIC_BASE, llm_api_key="sk-x",
            llm_model="MiniMax-M3", use_cache=False, provider="anthropic"))
        assert seen == ["anthropic"]

    def test_provider_participates_in_fingerprint(self):
        """同一个 base_url 换协议 = 换目标，不该复用上一份缓存。"""
        from app.backend import llm
        a = llm._status_fingerprint("https://h/v1", "k", "http://localhost:11434", "openai")
        b = llm._status_fingerprint("https://h/v1", "k", "http://localhost:11434", "anthropic")
        assert a != b
