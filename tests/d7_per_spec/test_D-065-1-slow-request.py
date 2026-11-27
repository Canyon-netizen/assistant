"""D-065-1-slow-request 测试用例。

测试目标：app/backend/monitoring/monitoring.py 中的 SlowRequestDetector
使用滑动窗口检测慢请求（延迟超过阈值）。

依赖：psutil（可选，未安装时部分测试跳过）
"""
from __future__ import annotations

import pytest
import time


class TestSlowRequestDetector:
    """SlowRequestDetector 测试套件。"""

    @pytest.fixture
    def detector(self):
        """创建 SlowRequestDetector 实例，使用较短的阈值便于测试。"""
        from app.backend.monitoring.monitoring import SlowRequestDetector
        # 使用 500ms 作为阈值，便于测试
        return SlowRequestDetector(threshold_ms=500.0, window_size=10)

    def test_slow_request_detected_above_threshold(self, detector):
        """验证延迟超过阈值的请求被检测为慢请求。"""
        # 500ms 以下，不是慢请求
        result = detector.observe("/api/chat", 100.0)
        assert result is False, "100ms should not be marked as slow"

        # 正好在阈值，不是慢请求
        result = detector.observe("/api/chat", 500.0)
        assert result is False, "Exactly at threshold should not be slow"

        # 超过阈值，是慢请求
        result = detector.observe("/api/chat", 600.0)
        assert result is True, "600ms should be marked as slow"

        # 验证慢请求被记录
        recent = detector.recent_slow(limit=5)
        assert len(recent) == 1
        assert recent[0].endpoint == "/api/chat"
        assert recent[0].duration_ms == 600.0

    def test_fast_request_not_marked_slow(self, detector):
        """验证快速请求不会被标记为慢请求。"""
        # 连续发送多个快速请求
        for i in range(5):
            result = detector.observe("/api/search", float(100 + i * 10))
            assert result is False, f"Request {i} should not be slow"

        # 验证没有慢请求记录
        recent = detector.recent_slow(limit=10)
        assert len(recent) == 0, "Fast requests should not be recorded as slow"

    def test_slow_request_aggregated_in_stats(self, detector):
        """验证慢请求统计信息正确聚合。"""
        # 添加多个请求（包括慢的和快的）
        detector.observe("/api/chat", 100.0)   # 快
        detector.observe("/api/chat", 200.0)   # 快
        detector.observe("/api/search", 600.0)  # 慢
        detector.observe("/api/chat", 300.0)   # 快
        detector.observe("/api/search", 800.0)  # 慢
        detector.observe("/api/chat", 150.0)   # 快

        # 验证 p95 计算正确
        # _recent 队列有 6 个元素: [100, 200, 600, 300, 800, 150]
        # 排序后: [100, 150, 200, 300, 600, 800]
        # p95 = index int(6 * 0.95) = 5 -> sorted_vals[5] = 800
        p95 = detector.p95()
        assert p95 == 800.0, f"Expected p95=800, got {p95}"

        # 验证慢请求数量
        recent = detector.recent_slow(limit=10)
        assert len(recent) == 2, f"Expected 2 slow requests, got {len(recent)}"

    def test_window_size_limit(self):
        """验证滑动窗口大小限制。"""
        from app.backend.monitoring.monitoring import SlowRequestDetector

        # 创建小窗口
        detector = SlowRequestDetector(threshold_ms=100.0, window_size=5)

        # 发送超过窗口大小的请求
        for i in range(10):
            detector.observe(f"/api/endpoint{i}", float(200 + i))

        # _recent deque maxlen=5，只保留最近 5 个值
        # 最后 5 个值: 205, 206, 207, 208, 209
        # 排序后: [205, 206, 207, 208, 209]
        # p95 = index int(5 * 0.95) = 4 -> 209
        p95 = detector.p95()
        assert p95 == 209.0, f"Window should limit to 5 requests, expected p95=209, got {p95}"

    def test_recent_slow_limit(self, detector):
        """验证 recent_slow 方法正确限制返回数量。"""
        # 发送多个慢请求
        for i in range(25):
            detector.observe("/api/endpoint", float(600 + i))

        recent = detector.recent_slow(limit=10)
        # 默认 window_size=10，应该只能记录 10 个
        assert len(recent) <= 10, "recent_slow should respect limit"

        # 再次请求更大 limit
        recent = detector.recent_slow(limit=20)
        assert len(recent) <= 20, "recent_slow should respect larger limit"

    def test_observer_returns_boolean(self, detector):
        """验证 observe 方法返回布尔值。"""
        # 快速请求返回 False
        result = detector.observe("/api/fast", 50.0)
        assert isinstance(result, bool)
        assert result is False

        # 慢速请求返回 True
        result = detector.observe("/api/slow", 1000.0)
        assert isinstance(result, bool)
        assert result is True

    def test_metadata_passed_to_slow_request(self, detector):
        """验证元数据正确传递到慢请求记录。"""
        # 发送带元数据的慢请求
        detector.observe(
            "/api/chat",
            800.0,
            method="POST",
            user_id="user123",
            session_id="sess456"
        )

        recent = detector.recent_slow(limit=1)
        assert len(recent) == 1
        meta = recent[0].metadata
        assert meta.get("method") == "POST"
        assert meta.get("user_id") == "user123"
        assert meta.get("session_id") == "sess456"
