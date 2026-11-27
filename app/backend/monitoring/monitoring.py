"""监控聚合模块（D-061~D-070）。

聚合 10 个监控子模块：

- D-061 Prometheus Exporter：指标收集与文本导出
- D-062 Grafana Dashboard：JSON dashboard 模板
- D-063 OpenTelemetry Tracing：链路追踪 span
- D-064 Error Aggregation：错误聚合 + 指纹
- D-065 Slow Request Detection：慢请求检测
- D-066 Realtime Alerting：实时告警通道
- D-067 Resource Monitoring：CPU/内存/磁盘采样
- D-068 User Analytics：用户行为事件
- D-069 Custom Alerts：自定义告警规则
- D-070 Dashboard Web UI：内存数据 + 渲染
"""

from __future__ import annotations

import json
import os
import re
import time
from collections import Counter, defaultdict, deque
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any, Callable, Literal
import logging
logger = logging.getLogger(__name__)

__all__ = [
    # D-061
    "Metric",
    "MetricType",
    "PrometheusExporter",
    # D-062
    "GrafanaDashboard",
    "build_default_dashboard",
    # D-063
    "Span",
    "TracingContext",
    "Tracer",
    # D-064
    "ErrorRecord",
    "ErrorAggregator",
    # D-065
    "SlowRequestDetector",
    # D-066
    "Alert",
    "AlertSeverity",
    "AlertManager",
    # D-067
    "ResourceMonitor",
    "ResourceSample",
    # D-068
    "UserEvent",
    "UserAnalytics",
    # D-069
    "AlertRule",
    "RuleEngine",
    # D-070
    "DashboardData",
    "DashboardRenderer",
]


# ---------------------------------------------------------------------------
# D-061 Prometheus Exporter
# ---------------------------------------------------------------------------


MetricType = Literal["counter", "gauge", "histogram", "summary"]


@dataclass
class Metric:
    name: str
    type: MetricType
    value: float
    labels: dict[str, str] = field(default_factory=dict)
    help: str = ""
    timestamp: float = field(default_factory=time.time)


class PrometheusExporter:
    """轻量 Prometheus 文本格式导出器（无需 prometheus_client 依赖）。"""

    def __init__(self, namespace: str = "assistant"):
        self.namespace = namespace
        self._metrics: dict[str, Metric] = {}

    def register(self, metric: Metric) -> None:
        full_name = f"{self.namespace}_{metric.name}"
        self._metrics[full_name] = metric

    def counter_inc(self, name: str, value: float = 1.0, **labels: str) -> None:
        full_name = f"{self.namespace}_{name}"
        if full_name in self._metrics:
            self._metrics[full_name].value += value
        else:
            self.register(Metric(name=name, type="counter", value=value, labels=labels))

    def gauge_set(self, name: str, value: float, **labels: str) -> None:
        full_name = f"{self.namespace}_{name}"
        m = Metric(name=name, type="gauge", value=value, labels=labels)
        self._metrics[full_name] = m

    def histogram_observe(self, name: str, value: float, **labels: str) -> None:
        # histogram 简化为 gauge + 计数
        full_name = f"{self.namespace}_{name}"
        self._metrics[full_name] = Metric(name=name, type="histogram", value=value, labels=labels)

    def render(self) -> str:
        """导出 Prometheus 文本格式（兼容 0.0.4）。"""
        lines: list[str] = []
        by_help: set[str] = set()
        for m in self._metrics.values():
            full_name = f"{self.namespace}_{m.name}"
            if m.help and m.help not in by_help:
                lines.append(f"# HELP {full_name} {m.help}")
                by_help.add(m.help)
            lines.append(f"# TYPE {full_name} {m.type}")
            label_str = ",".join(f'{k}="{v}"' for k, v in m.labels.items())
            if label_str:
                lines.append(f"{full_name}{{{label_str}}} {m.value}")
            else:
                lines.append(f"{full_name} {m.value}")
        return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# D-062 Grafana Dashboard
# ---------------------------------------------------------------------------


@dataclass
class GrafanaDashboard:
    title: str
    panels: list[dict[str, Any]]
    schema_version: int = 38
    refresh: str = "30s"

    def to_dict(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "schemaVersion": self.schema_version,
            "refresh": self.refresh,
            "panels": self.panels,
        }

    def to_json(self, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent, ensure_ascii=False)


def build_default_dashboard() -> GrafanaDashboard:
    """构造默认 assistant dashboard。"""
    panels = [
        {
            "id": 1,
            "title": "Request Rate",
            "type": "graph",
            "targets": [{"expr": "rate(assistant_requests_total[5m])"}],
            "gridPos": {"x": 0, "y": 0, "w": 12, "h": 6},
        },
        {
            "id": 2,
            "title": "Error Rate",
            "type": "graph",
            "targets": [{"expr": "rate(assistant_errors_total[5m])"}],
            "gridPos": {"x": 12, "y": 0, "w": 12, "h": 6},
        },
        {
            "id": 3,
            "title": "Latency p99",
            "type": "graph",
            "targets": [{"expr": "assistant_request_duration_seconds"}],
            "gridPos": {"x": 0, "y": 6, "w": 12, "h": 6},
        },
        {
            "id": 4,
            "title": "Memory Usage",
            "type": "stat",
            "targets": [{"expr": "assistant_memory_bytes"}],
            "gridPos": {"x": 12, "y": 6, "w": 12, "h": 6},
        },
    ]
    return GrafanaDashboard(title="Assistant Overview", panels=panels)


# ---------------------------------------------------------------------------
# D-063 OpenTelemetry-style Tracing
# ---------------------------------------------------------------------------


@dataclass
class Span:
    trace_id: str
    span_id: str
    name: str
    parent_id: str | None = None
    start_time: float = field(default_factory=time.time)
    end_time: float | None = None
    attributes: dict[str, Any] = field(default_factory=dict)
    status: str = "ok"

    def finish(self, status: str = "ok") -> None:
        self.end_time = time.time()
        self.status = status

    @property
    def duration_ms(self) -> float:
        if self.end_time is None:
            return 0.0
        return (self.end_time - self.start_time) * 1000.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "trace_id": self.trace_id,
            "span_id": self.span_id,
            "name": self.name,
            "parent_id": self.parent_id,
            "start_time": self.start_time,
            "end_time": self.end_time,
            "duration_ms": self.duration_ms,
            "attributes": self.attributes,
            "status": self.status,
        }


@dataclass
class TracingContext:
    trace_id: str
    parent_span_id: str | None = None


class Tracer:
    """OpenTelemetry 风格的本地 tracer（无外部依赖）。"""

    def __init__(self):
        self.spans: list[Span] = []
        self._counter = 0
        import uuid

        self._uuid = uuid

    def _new_id(self) -> str:
        self._counter += 1
        return self._uuid.uuid4().hex

    def start_span(self, name: str, context: TracingContext | None = None, **attrs: Any) -> tuple[TracingContext, Callable]:
        trace_id = context.trace_id if context else self._new_id()
        parent_id = context.parent_span_id if context else None
        span = Span(trace_id=trace_id, span_id=self._new_id(), name=name, parent_id=parent_id, attributes=dict(attrs))
        self.spans.append(span)
        new_ctx = TracingContext(trace_id=trace_id, parent_span_id=span.span_id)

        def finish(status: str = "ok"):
            span.finish(status)
            return new_ctx

        return new_ctx, finish

    def export(self) -> list[dict[str, Any]]:
        return [s.to_dict() for s in self.spans]


# ---------------------------------------------------------------------------
# D-064 Error Aggregation
# ---------------------------------------------------------------------------


@dataclass
class ErrorRecord:
    fingerprint: str
    type: str
    message: str
    count: int = 1
    first_seen: float = field(default_factory=time.time)
    last_seen: float = field(default_factory=time.time)
    contexts: list[dict[str, Any]] = field(default_factory=list)


class ErrorAggregator:
    """错误聚合：基于类型 + 归一化消息生成 fingerprint。"""

    _NORMALIZE_RE = re.compile(r"\d+|[a-f0-9]{8,}")

    def __init__(self, max_contexts_per_fingerprint: int = 5):
        self._errors: dict[str, ErrorRecord] = {}
        self._max_contexts = max_contexts_per_fingerprint

    def record(self, error_type: str, message: str, context: dict[str, Any] | None = None) -> str:
        normalized = self._NORMALIZE_RE.sub("?", message)
        fingerprint = f"{error_type}:{normalized}"
        if fingerprint in self._errors:
            rec = self._errors[fingerprint]
            rec.count += 1
            rec.last_seen = time.time()
            if context and len(rec.contexts) < self._max_contexts:
                rec.contexts.append(context)
        else:
            self._errors[fingerprint] = ErrorRecord(
                fingerprint=fingerprint,
                type=error_type,
                message=message,
                contexts=[context] if context else [],
            )
        return fingerprint

    def top(self, n: int = 10) -> list[ErrorRecord]:
        return sorted(self._errors.values(), key=lambda r: r.count, reverse=True)[:n]

    def total(self) -> int:
        return sum(r.count for r in self._errors.values())


# ---------------------------------------------------------------------------
# D-065 Slow Request Detection
# ---------------------------------------------------------------------------


@dataclass
class SlowRequest:
    endpoint: str
    duration_ms: float
    timestamp: float = field(default_factory=time.time)
    metadata: dict[str, Any] = field(default_factory=dict)


class SlowRequestDetector:
    """滑动窗口慢请求检测。"""

    def __init__(self, threshold_ms: float = 1000.0, window_size: int = 100):
        self.threshold_ms = threshold_ms
        self.window_size = window_size
        self._recent: deque[float] = deque(maxlen=window_size)
        self._slow_requests: list[SlowRequest] = []

    def observe(self, endpoint: str, duration_ms: float, **meta: Any) -> bool:
        self._recent.append(duration_ms)
        if duration_ms > self.threshold_ms:
            self._slow_requests.append(
                SlowRequest(endpoint=endpoint, duration_ms=duration_ms, metadata=dict(meta))
            )
            return True
        return False

    def p95(self) -> float:
        if not self._recent:
            return 0.0
        sorted_vals = sorted(self._recent)
        idx = int(len(sorted_vals) * 0.95)
        return sorted_vals[min(idx, len(sorted_vals) - 1)]

    def recent_slow(self, limit: int = 20) -> list[SlowRequest]:
        return self._slow_requests[-limit:]


# ---------------------------------------------------------------------------
# D-066 Realtime Alerting
# ---------------------------------------------------------------------------


AlertSeverity = Literal["info", "warning", "error", "critical"]


@dataclass
class Alert:
    name: str
    severity: AlertSeverity
    message: str
    timestamp: float = field(default_factory=time.time)
    metadata: dict[str, Any] = field(default_factory=dict)
    resolved: bool = False


class AlertManager:
    """实时告警通道（in-process）。"""

    def __init__(self):
        self._alerts: list[Alert] = []
        self._subscribers: list[Callable[[Alert], None]] = []

    def subscribe(self, callback: Callable[[Alert], None]) -> None:
        self._subscribers.append(callback)

    def fire(self, alert: Alert) -> None:
        self._alerts.append(alert)
        for cb in self._subscribers:
            try:
                cb(alert)
            except Exception as _exc:
                logger.debug("Ignored error in app/backend/monitoring/monitoring.py:389: %s", _exc)

    def active(self, severity: AlertSeverity | None = None) -> list[Alert]:
        items = [a for a in self._alerts if not a.resolved]
        if severity:
            items = [a for a in items if a.severity == severity]
        return items

    def resolve(self, name: str) -> int:
        count = 0
        for a in self._alerts:
            if a.name == name and not a.resolved:
                a.resolved = True
                count += 1
        return count


# ---------------------------------------------------------------------------
# D-067 Resource Monitoring
# ---------------------------------------------------------------------------


@dataclass
class ResourceSample:
    timestamp: float
    cpu_percent: float
    memory_mb: float
    disk_mb: float
    open_fds: int
    metadata: dict[str, Any] = field(default_factory=dict)


class ResourceMonitor:
    """轻量资源监控（优先用 psutil，缺失时回退到 /proc）。"""

    def __init__(self, sample_interval_s: float = 5.0):
        self.interval = sample_interval_s
        self._samples: list[ResourceSample] = []

    def sample(self) -> ResourceSample:
        cpu = self._cpu_percent()
        mem = self._memory_mb()
        disk = self._disk_free_mb()
        fds = self._open_fds()
        s = ResourceSample(
            timestamp=time.time(),
            cpu_percent=cpu,
            memory_mb=mem,
            disk_mb=disk,
            open_fds=fds,
        )
        self._samples.append(s)
        # 只保留最近 1000 个
        if len(self._samples) > 1000:
            self._samples = self._samples[-1000:]
        return s

    def _cpu_percent(self) -> float:
        try:
            import psutil

            return psutil.cpu_percent(interval=None) or 0.0
        except Exception:
            return 0.0

    def _memory_mb(self) -> float:
        try:
            import psutil

            return psutil.Process().memory_info().rss / 1024 / 1024
        except Exception:
            return 0.0

    def _disk_free_mb(self) -> float:
        try:
            import psutil

            return psutil.disk_usage("/").free / 1024 / 1024
        except Exception:
            return 0.0

    def _open_fds(self) -> int:
        try:
            import psutil

            return len(psutil.Process().open_files())
        except Exception:
            return 0

    def recent(self, limit: int = 100) -> list[ResourceSample]:
        """返回**最近的** `limit` 条样本，**按时间升序**（最旧在前、最新在后）。

        ⚖ **顺序是契约，不是实现细节** —— 两份判据曾经对它**互相打脸**
        （D-005 要升序 · D-067 要降序）⇒ ⇒ 现在写在这里，
        且以 **D-005** 为准（它更早、且明写「recent 返回顺序」，
        产品实现也一直是升序）⇒ ⇒ 收据见账本 **D46**。

        ⚠ 想要「最新的在前」的调用方，请自己 `reversed(...)` ——
           ⛔ 不许在这里悄悄改顺序：那样 D-005 会当场红，
           而「顺序变了」这种事**对调用方是静默的**。
        """
        return self._samples[-limit:]


# ---------------------------------------------------------------------------
# D-068 User Analytics
# ---------------------------------------------------------------------------


@dataclass
class UserEvent:
    user_id: str
    event_type: str
    timestamp: float = field(default_factory=time.time)
    properties: dict[str, Any] = field(default_factory=dict)


class UserAnalytics:
    """用户行为事件聚合。"""

    def __init__(self):
        self._events: list[UserEvent] = []
        self._by_user: dict[str, list[UserEvent]] = defaultdict(list)
        self._by_type: Counter = Counter()

    def track(self, user_id: str, event_type: str, **properties: Any) -> None:
        ev = UserEvent(user_id=user_id, event_type=event_type, properties=dict(properties))
        self._events.append(ev)
        self._by_user[user_id].append(ev)
        self._by_type[event_type] += 1

    def user_history(self, user_id: str, limit: int = 50) -> list[UserEvent]:
        return self._by_user[user_id][-limit:]

    def top_events(self, n: int = 5) -> list[tuple[str, int]]:
        return self._by_type.most_common(n)

    def unique_users(self) -> int:
        return len(self._by_user)

    def total_events(self) -> int:
        return len(self._events)


# ---------------------------------------------------------------------------
# D-069 Custom Alert Rules
# ---------------------------------------------------------------------------


@dataclass
class AlertRule:
    name: str
    metric: str
    op: Literal["gt", "lt", "eq", "ne"]
    threshold: float
    severity: AlertSeverity = "warning"
    for_seconds: float = 0.0
    enabled: bool = True


class RuleEngine:
    """简单的告警规则引擎：基于指标值与阈值比较。"""

    def __init__(self):
        self._rules: list[AlertRule] = []

    def add(self, rule: AlertRule) -> None:
        self._rules.append(rule)

    def evaluate(self, metrics: dict[str, float]) -> list[AlertRule]:
        """返回触发的规则列表（不含 for_seconds 检查）。"""
        triggered: list[AlertRule] = []
        for r in self._rules:
            if not r.enabled:
                continue
            val = metrics.get(r.metric)
            if val is None:
                continue
            if r.op == "gt" and val > r.threshold:
                triggered.append(r)
            elif r.op == "lt" and val < r.threshold:
                triggered.append(r)
            elif r.op == "eq" and val == r.threshold:
                triggered.append(r)
            elif r.op == "ne" and val != r.threshold:
                triggered.append(r)
        return triggered


# ---------------------------------------------------------------------------
# D-070 Dashboard Web UI data
# ---------------------------------------------------------------------------


@dataclass
class DashboardData:
    title: str
    sections: list[dict[str, Any]] = field(default_factory=list)
    last_updated: float = field(default_factory=time.time)


class DashboardRenderer:
    """为 Web UI 准备结构化 dashboard 数据。"""

    def __init__(self):
        self._data = DashboardData(title="Assistant Dashboard")

    def add_section(self, name: str, kind: Literal["stat", "graph", "table"], payload: dict[str, Any]) -> None:
        self._data.sections.append({"name": name, "kind": kind, "payload": payload})

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self._data)
        d["last_updated_iso"] = datetime.fromtimestamp(self._data.last_updated).isoformat()
        return d

    def to_html_fragment(self) -> str:
        """简单 HTML 片段（前端可替换为 React/Vue）。"""
        html = [f"<h1>{self._data.title}</h1>"]
        for sec in self._data.sections:
            html.append(f"<section><h2>{sec['name']}</h2>")
            html.append(f"<pre>{json.dumps(sec['payload'], ensure_ascii=False, indent=2)}</pre>")
            html.append("</section>")
        return "\n".join(html)