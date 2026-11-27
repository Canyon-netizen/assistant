"""D-061~D-070 监控模块综合测试。"""

from __future__ import annotations

import json

import pytest


# ---------------------------------------------------------------------------
# D-061 Prometheus Exporter
# ---------------------------------------------------------------------------


class TestD061Prometheus:
    def test_counter_increments(self):
        from app.backend.monitoring import PrometheusExporter

        exp = PrometheusExporter(namespace="asst")
        exp.counter_inc("requests_total")
        exp.counter_inc("requests_total", value=2.5)
        out = exp.render()
        assert "asst_requests_total 3.5" in out
        assert "# TYPE asst_requests_total counter" in out

    def test_gauge_set(self):
        from app.backend.monitoring import PrometheusExporter

        exp = PrometheusExporter()
        exp.gauge_set("memory_bytes", 1024.0)
        assert "memory_bytes 1024.0" in exp.render()

    def test_labels_rendered(self):
        from app.backend.monitoring import PrometheusExporter

        exp = PrometheusExporter(namespace="asst")
        exp.counter_inc("requests_total", endpoint="/chat", method="POST")
        out = exp.render()
        assert 'endpoint="/chat"' in out
        assert 'method="POST"' in out


# ---------------------------------------------------------------------------
# D-062 Grafana Dashboard
# ---------------------------------------------------------------------------


class TestD062Grafana:
    def test_default_dashboard_has_panels(self):
        from app.backend.monitoring import build_default_dashboard

        dash = build_default_dashboard()
        assert len(dash.panels) >= 4
        assert any(p["title"] == "Request Rate" for p in dash.panels)

    def test_to_json_serializable(self):
        from app.backend.monitoring import build_default_dashboard

        dash = build_default_dashboard()
        s = dash.to_json()
        # 必须可被 json 解析回 dict
        data = json.loads(s)
        assert data["title"] == "Assistant Overview"
        assert "panels" in data


# ---------------------------------------------------------------------------
# D-063 OpenTelemetry Tracing
# ---------------------------------------------------------------------------


class TestD063Tracing:
    def test_basic_span_lifecycle(self):
        from app.backend.monitoring import Tracer

        tracer = Tracer()
        ctx, finish = tracer.start_span("root")
        assert ctx.trace_id
        assert ctx.parent_span_id

        child_ctx, child_finish = tracer.start_span("child", context=ctx)
        assert child_ctx.trace_id == ctx.trace_id  # 同一 trace
        assert child_ctx.parent_span_id != ctx.parent_span_id

        child_finish("ok")
        finish("ok")

        spans = tracer.export()
        assert len(spans) == 2
        assert spans[0]["duration_ms"] >= 0

    def test_nested_spans_share_trace(self):
        from app.backend.monitoring import Tracer

        tracer = Tracer()
        root_ctx, root_finish = tracer.start_span("op")
        for i in range(5):
            child_ctx, child_finish = tracer.start_span(f"sub-{i}", context=root_ctx)
            child_finish()
        root_finish()
        spans = tracer.export()
        assert len(spans) == 6
        assert all(s["trace_id"] == root_ctx.trace_id for s in spans)


# ---------------------------------------------------------------------------
# D-064 Error Aggregation
# ---------------------------------------------------------------------------


class TestD064ErrorAgg:
    def test_same_message_aggregates(self):
        from app.backend.monitoring import ErrorAggregator

        agg = ErrorAggregator()
        for _ in range(10):
            agg.record("ValueError", "user id 123 not found")
        top = agg.top(1)
        assert top[0].count == 10
        assert top[0].type == "ValueError"

    def test_numbers_normalized(self):
        from app.backend.monitoring import ErrorAggregator

        agg = ErrorAggregator()
        agg.record("ValueError", "user id 123 not found")
        agg.record("ValueError", "user id 456 not found")
        # 数字被归一化，两个应聚合为同一个 fingerprint
        assert agg.total() == 2
        assert len(agg.top(10)) == 1

    def test_contexts_capped(self):
        from app.backend.monitoring import ErrorAggregator

        agg = ErrorAggregator(max_contexts_per_fingerprint=2)
        for i in range(5):
            agg.record("Error", "same", context={"i": i})
        rec = agg.top(1)[0]
        assert len(rec.contexts) == 2


# ---------------------------------------------------------------------------
# D-065 Slow Request Detection
# ---------------------------------------------------------------------------


class TestD065SlowRequest:
    def test_detect_slow_request(self):
        from app.backend.monitoring import SlowRequestDetector

        detector = SlowRequestDetector(threshold_ms=100.0)
        assert detector.observe("/chat", 50.0) is False
        assert detector.observe("/chat", 250.0) is True
        assert len(detector.recent_slow()) == 1

    def test_p95_calculation(self):
        from app.backend.monitoring import SlowRequestDetector

        detector = SlowRequestDetector()
        for v in [10.0, 20.0, 30.0, 40.0, 1000.0]:
            detector.observe("/x", v)
        assert detector.p95() >= 1000.0


# ---------------------------------------------------------------------------
# D-066 Realtime Alerting
# ---------------------------------------------------------------------------


class TestD066Alerting:
    def test_fire_and_subscribe(self):
        from app.backend.monitoring import Alert, AlertManager

        received = []
        mgr = AlertManager()
        mgr.subscribe(lambda a: received.append(a.name))
        mgr.fire(Alert(name="high_cpu", severity="warning", message="cpu > 90%"))
        assert "high_cpu" in received
        assert len(mgr.active()) == 1

    def test_resolve(self):
        from app.backend.monitoring import Alert, AlertManager

        mgr = AlertManager()
        mgr.fire(Alert(name="x", severity="info", message="m"))
        assert mgr.resolve("x") == 1
        assert mgr.active() == []

    def test_callback_failure_does_not_break(self):
        from app.backend.monitoring import Alert, AlertManager

        mgr = AlertManager()

        def bad_cb(a):
            raise RuntimeError("oops")

        mgr.subscribe(bad_cb)
        mgr.subscribe(lambda a: None)
        # 不应抛
        mgr.fire(Alert(name="z", severity="critical", message="m"))
        assert len(mgr.active()) == 1


# ---------------------------------------------------------------------------
# D-067 Resource Monitoring
# ---------------------------------------------------------------------------


class TestD067Resource:
    def test_sample_returns_dataclass(self):
        from app.backend.monitoring import ResourceMonitor, ResourceSample

        monitor = ResourceMonitor()
        s = monitor.sample()
        assert isinstance(s, ResourceSample)
        assert s.timestamp > 0
        assert s.memory_mb >= 0

    def test_recent_returns_samples(self):
        from app.backend.monitoring import ResourceMonitor

        monitor = ResourceMonitor()
        for _ in range(3):
            monitor.sample()
        assert len(monitor.recent()) == 3

    def test_sample_limit(self):
        from app.backend.monitoring import ResourceMonitor

        monitor = ResourceMonitor()
        for _ in range(1500):
            monitor.sample()
        assert len(monitor._samples) <= 1000


# ---------------------------------------------------------------------------
# D-068 User Analytics
# ---------------------------------------------------------------------------


class TestD068Analytics:
    def test_track_and_history(self):
        from app.backend.monitoring import UserAnalytics

        ua = UserAnalytics()
        ua.track("u1", "click", target="btn")
        ua.track("u1", "view", page="/home")
        assert len(ua.user_history("u1")) == 2

    def test_top_events(self):
        from app.backend.monitoring import UserAnalytics

        ua = UserAnalytics()
        for _ in range(5):
            ua.track("u1", "click")
        for _ in range(3):
            ua.track("u2", "view")
        assert ua.top_events(2) == [("click", 5), ("view", 3)]

    def test_unique_users(self):
        from app.backend.monitoring import UserAnalytics

        ua = UserAnalytics()
        ua.track("u1", "x")
        ua.track("u2", "x")
        ua.track("u1", "y")
        assert ua.unique_users() == 2
        assert ua.total_events() == 3


# ---------------------------------------------------------------------------
# D-069 Custom Alert Rules
# ---------------------------------------------------------------------------


class TestD069Rules:
    def test_gt_rule_triggers(self):
        from app.backend.monitoring import AlertRule, RuleEngine

        engine = RuleEngine()
        engine.add(AlertRule(name="cpu_high", metric="cpu", op="gt", threshold=80.0))
        triggered = engine.evaluate({"cpu": 95.0})
        assert triggered[0].name == "cpu_high"

    def test_lt_rule(self):
        from app.backend.monitoring import AlertRule, RuleEngine

        engine = RuleEngine()
        engine.add(AlertRule(name="mem_low", metric="mem", op="lt", threshold=10.0))
        triggered = engine.evaluate({"mem": 5.0})
        assert len(triggered) == 1

    def test_disabled_rule_ignored(self):
        from app.backend.monitoring import AlertRule, RuleEngine

        engine = RuleEngine()
        engine.add(AlertRule(name="x", metric="cpu", op="gt", threshold=80.0, enabled=False))
        assert engine.evaluate({"cpu": 95.0}) == []

    def test_missing_metric_no_trigger(self):
        from app.backend.monitoring import AlertRule, RuleEngine

        engine = RuleEngine()
        engine.add(AlertRule(name="x", metric="cpu", op="gt", threshold=80.0))
        assert engine.evaluate({"other": 100.0}) == []


# ---------------------------------------------------------------------------
# D-070 Dashboard Web UI
# ---------------------------------------------------------------------------


class TestD070Dashboard:
    def test_add_section_and_render(self):
        from app.backend.monitoring import DashboardRenderer

        r = DashboardRenderer()
        r.add_section("Memory", "stat", {"value": 1024})
        data = r.to_dict()
        assert "Memory" in str(data)

    def test_html_fragment(self):
        from app.backend.monitoring import DashboardRenderer

        r = DashboardRenderer()
        r.add_section("CPU", "graph", {"series": [1, 2, 3]})
        html = r.to_html_fragment()
        assert "<h1>Assistant Dashboard</h1>" in html
        assert "CPU" in html
        assert "<pre>" in html