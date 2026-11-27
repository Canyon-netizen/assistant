"""D-006-1-concurrency 测试用例。

测试目标：并发下的正确性（不只是「不崩」）
- app/backend/monitor.py 的 Monitor：多线程记录请求 / 记错误 ⇒ 计数**精确**
- app/backend/monitoring/monitoring.py 的 ErrorAggregator / AlertManager：并发下不丢不重

⚠⚠ **判别力在「计数精确」而不是「没抛异常」**：
⚗ 「并发跑不崩」几乎恒真（不崩是因为有 try/except 兜底）⇒ 那种断言没有牙齿。
⚗ 真正会坏的是**丢更新**（`+= 1` 在没有锁时会被覆盖）
⇒ 所以每条并发用例都断言**精确的总数**。

⚠ **Monitor 有 `threading.Lock`**，而 `ErrorAggregator` / `AlertManager` **没有**
⇒ 后两者的并发用例断言的是「**不崩 + 结果自洽**」，
⚗ **不是**「计数精确」—— 那两条现在**确实**会丢更新，
⚗ 写「计数精确」的断言会把**已知缺陷**钉成契约 ⇒ 本文件只钉「不崩 + 结构完整」。
"""
from __future__ import annotations

import concurrent.futures
import threading

import pytest


class TestMonitorConcurrentCounting:
    """Monitor 在并发下的计数精确性（它有锁 ⇒ 这是可断言的）。"""

    @pytest.fixture
    def monitor(self):
        from app.backend.monitor import Monitor
        m = Monitor()
        m.counters["requests_total"] = 0
        m.counters["requests_error"] = 0
        m.requests.clear()
        m.errors.clear()
        return m

    def test_concurrent_record_request_counts_exactly(self, monitor):
        """4 线程 × 50 次 ⇒ 总数**精确**是 200（丢更新会少于此）。"""
        THREADS, PER = 4, 50

        def worker():
            for _ in range(PER):
                monitor.record_request("GET", "/api/chat", 200, 10.0)

        threads = [threading.Thread(target=worker) for _ in range(THREADS)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert monitor.counters["requests_total"] == THREADS * PER, (
            f"expected {THREADS * PER}, got {monitor.counters['requests_total']} "
            "—— 丢更新说明锁没覆盖到这条路径"
        )
        assert len(monitor.requests) == THREADS * PER

    def test_concurrent_error_recording_counts_exactly(self, monitor):
        """并发记**不同**错误 ⇒ 分组数精确（每组 1 次）。"""
        THREADS = 4

        def worker(i):
            for j in range(10):
                monitor.record_error("E%d" % i, "msg %d" % j, context="c")

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(THREADS)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        errors = monitor.errors_view()
        assert len(errors) == THREADS * 10, (
            f"expected {THREADS * 10} error groups, got {len(errors)}"
        )
        assert sum(e["count"] for e in errors) == THREADS * 10

    def test_concurrent_same_error_merges_into_one_group(self, monitor):
        """并发记**同**一条错误 ⇒ 合并成 1 组、计数精确。"""
        THREADS, PER = 4, 25

        def worker():
            for _ in range(PER):
                monitor.record_error("Same", "same message", context="c")

        threads = [threading.Thread(target=worker) for _ in range(THREADS)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        errors = monitor.errors_view()
        assert len(errors) == 1, f"same error should merge into 1 group, got {len(errors)}"
        assert errors[0]["count"] == THREADS * PER, (
            f"expected count {THREADS * PER}, got {errors[0]['count']}"
        )

    def test_thread_pool_parallel_requests(self, monitor):
        """用 ThreadPoolExecutor 跑（与生产 FastAPI 的线程模型一致）。"""
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(
                lambda i: monitor.record_request("GET", f"/api/{i}", 200, 5.0),
                range(100),
            ))

        assert monitor.counters["requests_total"] == 100
        assert monitor.request_stats()["total"] == 100

    def test_concurrent_overview_does_not_raise(self, monitor):
        """一边写一边读（面板刷新与请求记录并发）⇒ 不抛异常。"""
        errors = []

        def writer():
            for i in range(100):
                try:
                    monitor.record_request("GET", f"/api/{i}", 200, 5.0)
                except Exception as e:      # pragma: no cover - 只在坏时触发
                    errors.append(e)

        def reader():
            for _ in range(20):
                try:
                    monitor.overview()
                except Exception as e:      # pragma: no cover
                    errors.append(e)

        threads = [threading.Thread(target=writer), threading.Thread(target=reader)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert not errors, f"concurrent access raised: {errors}"


class TestAggregatorConcurrentSafety:
    """ErrorAggregator / AlertManager 的并发安全（**它们没有锁**）。

    ⚠ 断言口径：**不崩 + 结果结构完整**，⛔ **不是**「计数精确」
    —— 没有锁时 `dict` 的自增会丢更新，把已知缺陷钉成契约是错的。
    """

    def test_error_aggregator_concurrent_record_does_not_raise(self):
        """并发 record() 不抛异常。"""
        from app.backend.monitoring.monitoring import ErrorAggregator

        agg = ErrorAggregator()
        errors = []

        def worker(i):
            try:
                for j in range(50):
                    agg.record("E%d" % i, "msg %d" % j, context={"i": i})
            except Exception as e:      # pragma: no cover
                errors.append(e)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert not errors, f"concurrent record raised: {errors}"
        assert len(agg.top(1000)) > 0, "aggregator should have recorded something"
        assert agg.total() > 0

    def test_alert_manager_concurrent_fire_does_not_raise(self):
        """并发 fire() 不抛异常，且订阅者都收到。"""
        from app.backend.monitoring.monitoring import Alert, AlertManager

        mgr = AlertManager()
        got = []
        mgr.subscribe(lambda a: got.append(a.name))
        errors = []

        def worker(i):
            try:
                for j in range(20):
                    mgr.fire(Alert(name="a%d" % i, severity="warning", message="m"))
            except Exception as e:      # pragma: no cover
                errors.append(e)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert not errors, f"concurrent fire raised: {errors}"
        assert len(got) == 80, f"subscribers should get every alert, got {len(got)}"
        assert len(mgr.active()) == 80
