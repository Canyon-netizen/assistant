"""telemetry — 本地遥测（默认关，数据不出门）。

子模块：
- collector: 遥测事件采集（默认关 + 白名单）
- consent: 用户同意管理（opt-in/opt-out）
- feedback: 用户反馈收集（评分 + 文本 + 可选 trace）
- metrics: 指标定义
- anomaly_detector: 异常检测
- exporter: Prometheus 导出
"""
from telemetry.anomaly_detector import (
    AnomalyDetector,
    ThresholdConfig,
)
from telemetry.collector import (
    ALLOWED_FIELDS,
    TEL,
    TelemetryCollector,
)
from telemetry.consent import (
    get_consent_info,
    is_consent_given,
    set_consent,
    withdraw_consent,
)
from telemetry.exporter import MetricsExporter
from telemetry.feedback import (
    FEEDBACK,
    ALLOWED_RATINGS,
    FeedbackCollector,
)
from telemetry.metrics import (
    AlertEvent,
    LLMTokens,
    RequestMetric,
    SkillMetric,
    SystemMetric,
)

__all__ = [
    # collector
    "TEL",
    "TelemetryCollector",
    "ALLOWED_FIELDS",
    # consent
    "is_consent_given",
    "set_consent",
    "get_consent_info",
    "withdraw_consent",
    # feedback
    "FEEDBACK",
    "FeedbackCollector",
    "ALLOWED_RATINGS",
    # metrics
    "RequestMetric",
    "SystemMetric",
    "SkillMetric",
    "LLMTokens",
    "AlertEvent",
    # exporter
    "MetricsExporter",
    # anomaly
    "AnomalyDetector",
    "ThresholdConfig",
]
