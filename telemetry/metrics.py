"""关键指标定义（telemetry/metrics）。

纯 Python dataclass，无外部依赖。
优雅降级：缺少可选字段时不抛异常。
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Optional


@dataclass
class RequestMetric:
    """单个请求的指标。"""
    name: str                    # e.g. "chat", "search", "skill_arxiv_search"
    latency_ms: float            # 耗时（毫秒）
    status_code: int             # HTTP 状态码
    error_type: Optional[str] = None   # "timeout" | "validation" | "llm_error" | ...
    skill: Optional[str] = None  # 调用的 skill 名称
    model: Optional[str] = None  # LLM 模型名
    tokens_in: int = 0           # 输入 token 数
    tokens_out: int = 0          # 输出 token 数
    session_id: Optional[str] = None
    ts: str = field(default_factory=lambda: time.strftime("%Y-%m-%dT%H:%M:%S"))


@dataclass
class SystemMetric:
    """系统资源指标。"""
    cpu_percent: float = 0.0
    memory_mb: float = 0.0
    disk_mb: float = 0.0
    thread_count: int = 0
    ts: str = field(default_factory=lambda: time.strftime("%Y-%m-%dT%H:%M:%S"))


@dataclass
class SkillMetric:
    """Skill 使用统计。"""
    skill_name: str
    call_count: int = 0
    success_count: int = 0
    failure_count: int = 0
    total_latency_ms: float = 0.0

    @property
    def success_rate(self) -> float:
        total = self.success_count + self.failure_count
        return (self.success_count / total) if total > 0 else 0.0

    @property
    def avg_latency_ms(self) -> float:
        return (self.total_latency_ms / self.call_count) if self.call_count > 0 else 0.0


@dataclass
class LLMTokens:
    """LLM Token 消耗。"""
    model: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    ts: str = field(default_factory=lambda: time.strftime("%Y-%m-%dT%H:%M:%S"))


@dataclass
class AlertEvent:
    """告警事件。"""
    metric: str           # e.g. "error_rate", "latency_p99"
    value: float
    threshold: float
    level: str            # "warning" | "critical"
    message: str
    ts: str = field(default_factory=lambda: time.strftime("%Y-%m-%dT%H:%M:%S"))
