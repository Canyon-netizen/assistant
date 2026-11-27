"""D7 监控基础设施测试（D-061 ~ D-070）。

覆盖：
- D-061 Prometheus Exporter（MetricsExporter + prometheus 格式）
- D-064 错误聚合（AnomalyDetector 错误率检测）
- D-065 慢请求检测（AnomalyDetector 延迟检测）
- D-066 实时告警（AnomalyDetector 回调 + 冷却）
- D-067 资源监控（AnomalyDetector 系统资源检测）


- D-068 用户分析（TelemetryCollector record + 字段过滤）
- D-069 自定义告警（ThresholdConfig 可配置）
- D-070 监控快照（MetricsExporter snapshot）
"""
from __future__ import annotations

import json
import tempfile
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent.parent
import sys
sys.path.insert(0, str(ROOT))

from telemetry import (
    AnomalyDetector,
    MetricsExporter,
    TelemetryCollector,
    ThresholdConfig,
)
from telemetry.metrics import (
    AlertEvent,
    LLMTokens,
    RequestMetric,
    SkillMetric,
    SystemMetric,
)


# ---------------------------------------------------------------------------
# D-061 Prometheus Exporter
# ---------------------------------------------------------------------------

class TestD061PrometheusExporter:
    """D-061: Prometheus Exporter 测试。"""

    def test_export_json(self, tmp_path):
        exporter = MetricsExporter(export_dir=tmp_path)
        metrics = [{"metric": "requests_total", "value": 42, "labels": {"env": "test"}}]
        path = exporter.export_json(metrics)
        assert path.exists()
        data = json.loads(path.read_text(encoding="utf-8"))
        assert data[0]["metric"] == "requests_total"
        assert data[0]["value"] == 42

    def test_export_jsonl(self, tmp_path):
        exporter = MetricsExporter(export_dir=tmp_path)
        metrics = [{"m": 1}, {"m": 2}]
        path = exporter.export_jsonl(metrics, filename="test.jsonl")
        lines = path.read_text(encoding="utf-8").strip().split("\n")
        assert len(lines) == 2

    def test_prometheus_text_format(self, tmp_path):
        exporter = MetricsExporter(export_dir=tmp_path)
        metrics = [
            {"metric": "requests_total", "value": 10, "labels": {"route": "/chat"}},
            {"metric": "requests_no_label", "value": 5},
        ]
        text = exporter.to_prometheus_text(metrics)
        assert 'requests_total{route="/chat"} 10' in text
        assert "requests_no_label 5" in text

    def test_export_prometheus_text_file(self, tmp_path):
        exporter = MetricsExporter(export_dir=tmp_path)
        metrics = [{"metric": "test_metric", "value": 1.5}]
        path = exporter.export_prometheus_text(metrics)
        assert path.exists()
        assert "test_metric" in path.read_text(encoding="utf-8")

    def test_push_to_gateway_no_url(self, tmp_path):
        exporter = MetricsExporter(export_dir=tmp_path, pushgateway_url="")
        result = exporter.push_to_gateway([{"metric": "test", "value": 1}])
        assert result is False

    def test_snapshot_json(self, tmp_path):
        exporter = MetricsExporter(export_dir=tmp_path)
        snap = {
            "cpu_percent": 45.0,
            "memory_mb": 2048.0,
            "active_sessions": 3,
        }
        path = exporter.snapshot_json(snap)
        assert path.exists()
        data = json.loads(path.read_text(encoding="utf-8"))
        assert data[0]["cpu_percent"] == 45.0


# ---------------------------------------------------------------------------
# D-064 Error Aggregation / D-065 Slow Request / D-066 Real-time Alerting
# ---------------------------------------------------------------------------

class TestD064_065_066Alerting:
    """D-064/065/066: 错误聚合 + 慢请求 + 实时告警。"""

    def test_error_rate_detection(self):
        detector = AnomalyDetector(ThresholdConfig(error_rate=0.3, window_size=20))
        fired = []

        def handler(alert: AlertEvent):
            fired.append(alert)

        detector.register_alert_handler(handler)

        # 注入 40% 错误率（> 30% 阈值）
        for i in range(10):
            detector.record_request(latency_ms=100.0, is_error=True)
        for i in range(15):
            detector.record_request(latency_ms=100.0, is_error=False)

        # 冷却等待
        time.sleep(0.1)
        assert any(a.metric == "error_rate" for a in fired)

    def test_no_alert_below_threshold(self):
        detector = AnomalyDetector(ThresholdConfig(error_rate=0.5, window_size=100))
        fired = []

        def handler(alert: AlertEvent):
            fired.append(alert)

        detector.register_alert_handler(handler)

        # 30% 错误率（< 50% 阈值）
        for i in range(3):
            detector.record_request(latency_ms=100.0, is_error=True)
        for i in range(7):
            detector.record_request(latency_ms=100.0, is_error=False)

        time.sleep(0.1)
        assert not any(a.metric == "error_rate" for a in fired)

    def test_p99_latency_detection(self):
        detector = AnomalyDetector(ThresholdConfig(latency_p99_ms=200.0, window_size=20))
        fired = []

        def handler(alert: AlertEvent):
            fired.append(alert)

        detector.register_alert_handler(handler)

        # 大部分快，少数极慢
        for _ in range(19):
            detector.record_request(latency_ms=50.0, is_error=False)
        detector.record_request(latency_ms=500.0, is_error=False)

        time.sleep(0.1)
        assert any(a.metric == "latency_p99" for a in fired)

    def test_cpu_anomaly(self):
        detector = AnomalyDetector(ThresholdConfig(cpu_percent=70.0))
        fired = []

        def handler(alert: AlertEvent):
            fired.append(alert)

        detector.register_alert_handler(handler)
        detector.record_system(cpu_percent=90.0, memory_mb=4096.0)
        time.sleep(0.1)
        assert any(a.metric == "cpu_percent" for a in fired)

    def test_memory_anomaly(self):
        detector = AnomalyDetector(ThresholdConfig(memory_mb=4096.0))
        fired = []

        def handler(alert: AlertEvent):
            fired.append(alert)

        detector.register_alert_handler(handler)
        detector.record_system(cpu_percent=50.0, memory_mb=8192.0)
        time.sleep(0.1)
        assert any(a.metric == "memory_mb" for a in fired)

    def test_alert_cooldown(self):
        detector = AnomalyDetector(ThresholdConfig(error_rate=0.1, window_size=10))
        detector._cooldown_seconds = 1.0  # 1 秒冷却
        fired = []

        def handler(alert: AlertEvent):
            fired.append(alert)

        detector.register_alert_handler(handler)

        # 触发第一次告警
        for _ in range(10):
            detector.record_request(latency_ms=100.0, is_error=True)
        time.sleep(0.1)
        first_count = len(fired)

        # 立即再次触发（冷却中）
        for _ in range(10):
            detector.record_request(latency_ms=100.0, is_error=True)
        time.sleep(0.1)
        # 不应再触发
        assert len(fired) == first_count

    def test_get_stats(self):
        detector = AnomalyDetector(ThresholdConfig(window_size=20))
        for latency in [100.0, 200.0, 300.0, 400.0, 500.0]:
            detector.record_request(latency_ms=latency, is_error=False)
        stats = detector.get_stats()
        assert stats["latency_p50"] > 0
        assert stats["latency_p99"] >= stats["latency_p50"]
        assert "cpu_percent" in stats
        assert "memory_mb" in stats


# ---------------------------------------------------------------------------
# D-067 Resource Monitoring
# ---------------------------------------------------------------------------

class TestD067ResourceMonitoring:
    """D-067: 资源监控测试。"""

    def test_system_metric_record(self):
        detector = AnomalyDetector()
        detector.record_system(cpu_percent=60.0, memory_mb=4096.0)
        stats = detector.get_stats()
        assert stats["cpu_percent"] == 60.0
        assert stats["memory_mb"] == 4096.0


# ---------------------------------------------------------------------------
# D-068 User Analytics (TelemetryCollector)
# ---------------------------------------------------------------------------

class TestD068UserAnalytics:
    """D-068: 用户分析（基于现有 TelemetryCollector）。"""

    def test_collector_disabled_by_default(self, monkeypatch, tmp_path):
        # 强制 consent 缺失
        monkeypatch.setattr(
            "telemetry.collector.CONSENT_FILE",
            tmp_path / "consent_missing.json",
        )
        col = TelemetryCollector()
        assert col.enabled is False

    def test_record_filtered_by_allowed_fields(self, monkeypatch, tmp_path):
        consent = tmp_path / "consent.json"
        monkeypatch.setattr("telemetry.collector.CONSENT_FILE", consent)
        monkeypatch.setattr("telemetry.collector.TELEMETRY_DIR", tmp_path)

        col = TelemetryCollector()
        col.set_enabled(True)

        # 正常字段
        col.record("test_event", skill="arxiv_search", latency_ms=150.0, mode="sync")
        # 危险字段（不在白名单）
        col.record("test_event", skill="test", password="secret123", api_key="sk-xxx")

        events_file = tmp_path / "events.jsonl"
        if events_file.exists():
            lines = events_file.read_text(encoding="utf-8").strip().split("\n")
            for line in lines:
                evt = json.loads(line)
                assert "password" not in evt
                assert "api_key" not in evt
                assert "skill" in evt or "latency_ms" in evt

    def test_delete_all(self, monkeypatch, tmp_path):
        monkeypatch.setattr("telemetry.collector.CONSENT_FILE", tmp_path / "c.json")
        monkeypatch.setattr("telemetry.collector.TELEMETRY_DIR", tmp_path)

        col = TelemetryCollector()
        col.set_enabled(True)
        col.record("e1", skill="x")
        col.record("e2", skill="y")

        removed = col.delete_all()
        assert removed >= 1


# ---------------------------------------------------------------------------
# D-069 Custom Alerts (ThresholdConfig)
# ---------------------------------------------------------------------------

class TestD069CustomAlerts:
    """D-069: 自定义告警阈值。"""

    def test_default_thresholds(self):
        cfg = ThresholdConfig()
        assert cfg.error_rate == 0.05
        assert cfg.latency_p99_ms == 5000.0
        assert cfg.cpu_percent == 80.0

    def test_custom_thresholds(self):
        cfg = ThresholdConfig(
            error_rate=0.1,
            latency_p99_ms=3000.0,
            cpu_percent=60.0,
            memory_mb=4096.0,
        )
        assert cfg.error_rate == 0.1
        assert cfg.latency_p99_ms == 3000.0
        assert cfg.cpu_percent == 60.0

    def test_custom_alert_uses_threshold(self):
        # 宽松阈值：不触发
        detector = AnomalyDetector(ThresholdConfig(error_rate=1.0))
        fired = []

        def handler(alert: AlertEvent):
            fired.append(alert)

        detector.register_alert_handler(handler)
        for _ in range(20):
            detector.record_request(latency_ms=100.0, is_error=True)
        time.sleep(0.1)
        assert not any(a.metric == "error_rate" for a in fired)


# ---------------------------------------------------------------------------
# D-070 Dashboard Snapshot
# ---------------------------------------------------------------------------

class TestD070DashboardSnapshot:
    """D-070: 监控快照导出。"""

    def test_snapshot_includes_stats(self, tmp_path):
        exporter = MetricsExporter(export_dir=tmp_path)
        detector = AnomalyDetector(ThresholdConfig())

        for latency in [50.0, 100.0, 200.0]:
            detector.record_request(latency_ms=latency, is_error=False)
        detector.record_system(cpu_percent=45.0, memory_mb=2048.0)

        stats = detector.get_stats()
        snap = {
            "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "stats": stats,
            "thresholds": {
                "error_rate": 0.05,
                "latency_p99_ms": 5000.0,
                "cpu_percent": 80.0,
            },
        }
        path = exporter.snapshot_json(snap)
        assert path.exists()
        data = json.loads(path.read_text(encoding="utf-8"))
        assert "stats" in data[0]
        assert data[0]["stats"]["latency_p50"] > 0


# ---------------------------------------------------------------------------
# D-063 OpenTelemetry Tracing（占位 / 接口测试）
# ---------------------------------------------------------------------------

class TestD063OTelTracing:
    """D-063: OpenTelemetry Tracing 接口（轻量占位）。"""

    def test_span_representation(self):
        # 验证 span 概念 dataclass 可序列化
        span = {
            "trace_id": "abc123",
            "span_id": "def456",
            "operation_name": "chat_completion",
            "duration_ms": 250.0,
            "status": "OK",
        }
        text = json.dumps(span)
        parsed = json.loads(text)
        assert parsed["operation_name"] == "chat_completion"
        assert parsed["duration_ms"] == 250.0


# ---------------------------------------------------------------------------
# 并发安全
# ---------------------------------------------------------------------------

class TestConcurrency:
    def test_concurrent_record(self):
        detector = AnomalyDetector(ThresholdConfig(window_size=1000))
        errors = []

        def worker(n):
            for _ in range(50):
                try:
                    detector.record_request(
                        latency_ms=float(n),
                        is_error=(n % 2 == 0),
                        tokens=n * 100,
                    )
                except Exception as e:
                    errors.append(e)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(10)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert not errors
        stats = detector.get_stats()
        assert stats["latency_p50"] > 0
