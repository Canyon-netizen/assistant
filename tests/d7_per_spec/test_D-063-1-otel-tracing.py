"""D-063-1-otel-tracing 测试用例。

测试目标：app/backend/monitoring/monitoring.py 中的 Tracer / Span / TracingContext

⚠⚠ **本规格有两层实现，测的是哪一层要说清**：

1. **本地 tracer**（`app/backend/monitoring/monitoring.py`）——
   docstring 自称「OpenTelemetry 风格的本地 tracer（**无外部依赖**）」，
   提供 `start_span()` / `export()` / `Span.attributes` / `Span.finish()`。
   ⇒ **本文件的主体测它**（无外部依赖，永远能跑）。
2. **真 OpenTelemetry SDK**（`opentelemetry-sdk`）——
   本仓**未接入**，但 `telemetry/` 将来若换真 OTel，这里给出契约期望。

⚠ **不要把「本地 tracer 存在」读成「OTel 已接入」**：
本地实现**不是** OpenTelemetry，它只是「API 形状像 OTel」。
⇒ 真接 OTel 时，本文件第二部分（`TestOpenTelemetrySdkContract`）才会开始产生信息。
"""
from __future__ import annotations

import pytest

# 本地 tracer（生产实现，始终可用）
from app.backend.monitoring.monitoring import (  # noqa: F401
    Span,
    TracingContext,
    Tracer,
)

# 真 OTel SDK（可选，未安装则契约测试跳过）
try:
    from opentelemetry import trace
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor
    from opentelemetry.sdk.resources import Resource
    _HAS_OPENTELEMETRY = True
except ImportError:
    _HAS_OPENTELEMETRY = False
    trace = None  # type: ignore


class TestLocalTracer:
    """本地 Tracer（OpenTelemetry 风格、无外部依赖）—— 本规格的主体。"""

    @pytest.fixture
    def tracer(self):
        return Tracer()

    def test_start_span_returns_context_and_finish(self, tracer):
        """start_span() 返回 (context, finish)，且 finish 能结束该 span。"""
        ctx, finish = tracer.start_span("op.chat", skill="arxiv_search")

        assert isinstance(ctx, TracingContext)
        assert ctx.trace_id, "trace_id should be non-empty"
        assert callable(finish), "finish should be callable"

        # finish 之前 span 未结束
        assert len(tracer.spans) == 1
        assert tracer.spans[0].end_time is None, "Span should not be finished yet"

        finish()
        assert tracer.spans[0].end_time is not None, "finish() should set end_time"
        assert tracer.spans[0].status == "ok"

    def test_span_attributes_recorded(self, tracer):
        """start_span() 的 kwargs 记进 Span.attributes。"""
        _ctx, finish = tracer.start_span(
            "op.search",
            query="retrieval",
            endpoint="/api/search",
            latency_ms=12.5,
        )
        finish()

        span = tracer.spans[0]
        assert span.attributes["query"] == "retrieval"
        assert span.attributes["endpoint"] == "/api/search"
        assert span.attributes["latency_ms"] == 12.5

    def test_span_ids_unique(self, tracer):
        """每个 span 的 span_id 唯一。"""
        tracer.start_span("a")
        tracer.start_span("b")

        ids = [s.span_id for s in tracer.spans]
        assert len(set(ids)) == len(ids), f"span_ids should be unique, got {ids}"

    def test_nested_spans_share_trace_id(self, tracer):
        """嵌套 span 共享 trace_id，parent_id 指向父 span。"""
        parent_ctx, finish_parent = tracer.start_span("parent")
        child_ctx, finish_child = tracer.start_span("child", context=parent_ctx)
        finish_child()
        finish_parent()

        assert child_ctx.trace_id == parent_ctx.trace_id, "child should share trace_id"
        assert tracer.spans[1].parent_id == tracer.spans[0].span_id, (
            "child span's parent_id should point at parent span"
        )

    def test_root_span_has_no_parent(self, tracer):
        """根 span 的 parent_id 为 None。"""
        tracer.start_span("root")
        assert tracer.spans[0].parent_id is None

    def test_finish_with_error_status(self, tracer):
        """finish(status='error') 把状态记成 error。"""
        _ctx, finish = tracer.start_span("op.fail")
        finish("error")

        assert tracer.spans[0].status == "error"
        assert tracer.spans[0].end_time is not None

    def test_duration_ms(self, tracer):
        """duration_ms 在 finish 后为正数，未 finish 时为 0。"""
        _ctx, finish = tracer.start_span("op.timing")
        assert tracer.spans[0].duration_ms == 0.0, "unfinished span duration should be 0"

        finish()
        assert tracer.spans[0].duration_ms >= 0.0

    def test_export_returns_serializable_dicts(self, tracer):
        """export() 返回可 JSON 序列化的 dict 列表。"""
        import json

        _ctx, finish = tracer.start_span("op.export", k="v")
        finish()

        exported = tracer.export()
        assert len(exported) == 1
        assert exported[0]["name"] == "op.export"
        assert exported[0]["attributes"]["k"] == "v"

        # 能被 JSON 序列化（说明没有不可序列化的对象混进去）
        json.dumps(exported)

    def test_export_empty_when_no_spans(self, tracer):
        """没有 span 时 export() 返回空列表。"""
        assert tracer.export() == []

    def test_span_to_dict_shape(self, tracer):
        """Span.to_dict() 的字段齐全。"""
        _ctx, finish = tracer.start_span("op.shape")
        finish()

        d = tracer.spans[0].to_dict()
        for key in (
            "trace_id",
            "span_id",
            "name",
            "parent_id",
            "start_time",
            "end_time",
            "duration_ms",
            "attributes",
            "status",
        ):
            assert key in d, f"to_dict() should have '{key}'"


class TestOpenTelemetrySdkContract:
    """真 OpenTelemetry SDK 的契约测试——本仓尚未接入，故默认跳过。

    ⚠ 这部分**不是**「本地 tracer 的验收」，而是「将来换真 OTel 时的接口期望」。
    ⚠ 全部跳过时**不能**据此说「追踪功能已验证」——已验证的是本地 tracer。
    """

    def test_otel_module_exists(self):
        """期望 telemetry/ 提供 OTel 接入点。"""
        if not _HAS_OPENTELEMETRY:
            pytest.skip(
                "OpenTelemetry not installed. Expected interfaces: "
                "get_tracer() -> Tracer, "
                "SpanProcessor, "
                "BatchSpanProcessor, "
                "ConsoleSpanExporter | OTLPExporter"
            )

    def test_tracer_provider_initialization(self):
        """期望能初始化 TracerProvider 并设置全局 provider。"""
        if not _HAS_OPENTELEMETRY:
            pytest.skip(
                "OpenTelemetry not installed. Expected: "
                "provider = TracerProvider(resource=Resource.create({'service.name': 'assistant'})); "
                "trace.set_tracer_provider(provider)"
            )

        resource = Resource.create({"service.name": "assistant", "service.version": "1.0.0"})
        provider = TracerProvider(resource=resource)
        assert isinstance(provider, TracerProvider)

        trace.set_tracer_provider(provider)
        assert trace.get_tracer_provider() is not None

    def test_tracer_creates_spans(self):
        """期望 Tracer 可以创建 span。"""
        if not _HAS_OPENTELEMETRY:
            pytest.skip(
                "OpenTelemetry not installed. Expected: "
                "tracer = trace.get_tracer(__name__); "
                "with tracer.start_as_current_span('operation') as span: "
                "span.set_attribute('key', 'value')"
            )

        resource = Resource.create({"service.name": "assistant-test"})
        provider = TracerProvider(resource=resource)
        trace.set_tracer_provider(provider)

        tracer = trace.get_tracer(__name__)
        with tracer.start_as_current_span("test_operation") as span:
            span.set_attribute("test.key", "test_value")
            span.set_attribute("skill.name", "arxiv_search")
            span.add_event("test_event")

            assert span is not None
            assert span.name == "test_operation"

    def test_span_attributes_and_events(self):
        """期望 span 可以设置属性和事件。"""
        if not _HAS_OPENTELEMETRY:
            pytest.skip(
                "OpenTelemetry not installed. Expected span API: "
                "span.set_attribute(str, Any); "
                "span.add_event(str, attributes={}); "
                "span.set_status(StatusCode.OK)"
            )

        resource = Resource.create({"service.name": "assistant-test"})
        provider = TracerProvider(resource=resource)
        trace.set_tracer_provider(provider)

        tracer = trace.get_tracer(__name__)
        with tracer.start_as_current_span("attributes_test") as span:
            span.set_attribute("http.method", "GET")
            span.set_attribute("http.url", "/api/chat")
            span.set_attribute("http.status_code", 200)
            span.set_attribute("llm.model", "qwen3:27b")
            span.set_attribute("skill.name", "pdf_parser")
            span.set_attribute("latency.ms", 150.0)

            span.add_event("skill_invoked", {"skill": "arxiv_search"})
            span.add_event("response_generated", {"tokens": 150})

            span.set_status("OK")

    def test_batch_span_processor_export(self):
        """期望 BatchSpanProcessor 可以导出 span。"""
        if not _HAS_OPENTELEMETRY:
            pytest.skip(
                "OpenTelemetry not installed. Expected: "
                "from opentelemetry.sdk.trace.export import BatchSpanProcessor, ConsoleSpanExporter; "
                "processor = BatchSpanProcessor(ConsoleSpanExporter()); "
                "provider.add_span_processor(processor)"
            )

        from opentelemetry.sdk.trace.export import BatchSpanProcessor
        from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
            InMemorySpanExporter,
        )

        resource = Resource.create({"service.name": "assistant-test"})
        provider = TracerProvider(resource=resource)

        exporter = InMemorySpanExporter()
        processor = BatchSpanProcessor(exporter)
        provider.add_span_processor(processor)

        tracer = provider.get_tracer(__name__)
        with tracer.start_as_current_span("export_test") as span:
            span.set_attribute("test", "value")

        assert provider.force_flush() is True
        exported = exporter.get_finished_spans()
        assert any(
            s.name == "export_test" and s.attributes.get("test") == "value"
            for s in exported
        )

        provider.shutdown()

    def test_otel_integration_with_telemetry_module(self):
        """期望 telemetry/ 提供 OTel 接入点。"""
        expected_exports = [
            "get_tracer",           # 获取 Tracer 实例
            "init_otel_provider",  # 初始化 provider
            "add_span_processor",  # 添加 span 导出器
            "instrument_fastapi",  # FastAPI 中间件 instrumentation
            "instrument_ollama",   # Ollama client instrumentation
        ]

        if not _HAS_OPENTELEMETRY:
            pytest.skip(
                f"OpenTelemetry not installed. Expected exports from telemetry: {expected_exports}"
            )

        try:
            from telemetry import otel
            for exp in expected_exports:
                assert hasattr(otel, exp), f"telemetry.otel should have {exp}"
        except ImportError:
            pytest.skip(
                "telemetry.otel module not implemented yet. "
                f"Expected: {expected_exports}"
            )
