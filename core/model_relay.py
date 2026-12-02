"""按提供方优先级接力，保留检查点与可审计的模型边界。"""
from __future__ import annotations

import json
import re
import threading
import time
from collections import deque
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any
from urllib.error import URLError

from core.budget_governor import (
    BudgetGovernor, BudgetPolicy, Role, StorageCorruptError, evaluate_step_controls,
    normalize_provider_chain,
)

_QUOTA = re.compile(
    r"insufficient.quota|quota.?exceeded|credit.?exhausted|usage.?limit|"
    r"balance.*insufficient|token.?plan.*上限|用量上限|\(2056\)|购买积分|额度不足|配额.*用尽", re.IGNORECASE,
)
_RATE = re.compile(r"rate.?limit|too many requests|限流", re.IGNORECASE)
_CONTEXT = re.compile(r"context.?length|maximum context|too many tokens|上下文超长", re.IGNORECASE)
_CODE = re.compile(
    r"\b(?:assertionerror|syntaxerror|typeerror|valueerror|keyerror|validation(?:.?error| failed)|"
    r"pytest|traceback|schema validation|assertion failed|tests? (?:failed|failure|error)|"
    r"code error|compilation failed)\b|测试失败|校验失败|语法错误",
    re.IGNORECASE,
)
_CODE_EXCEPTIONS = (AssertionError, ValueError, TypeError, KeyError, NameError, AttributeError, SyntaxError)
_TRANSIENT = re.compile(
    r"timed?\s*out|timeout|connection (?:error|reset|refused|aborted|closed)|"
    r"temporary failure|暂时不可用|连接失败|超时", re.IGNORECASE,
)
_HTTP_STATUS = re.compile(
    r"(?:^\s*(?:error\s*:?\s*)?|\b(?:HTTP(?:\s+error)?|status(?:_code)?)\s*[:=]?\s*)([1-5]\d{2})\b",
    re.IGNORECASE,
)


def classify_relay_error(
    error_text: str, status_code: int | None = None, exc: Exception | None = None,
) -> dict[str, Any]:
    """分类提供方故障。只对已识别、适合接力的错误开放接力。"""
    fault = {
        "error_kind": "unknown_error", "trip_circuit": False, "cooldown_s": 0,
        "retry_same": False, "failover": False, "compress_and_retry": False,
    }
    if isinstance(exc, _CODE_EXCEPTIONS) or _CODE.search(error_text):
        return dict(fault, error_kind="deterministic_error")
    if status_code is None and exc is not None:
        status = getattr(exc, "status_code", None) or getattr(exc, "code", None)
        if type(status) is not int:
            status = getattr(getattr(exc, "response", None), "status_code", None)
        if type(status) is int:
            status_code = status
    if status_code is None and (status_match := _HTTP_STATUS.search(error_text)):
        status_code = int(status_match[1])
    if status_code == 402:
        return dict(fault, error_kind="quota_exhausted", trip_circuit=True, cooldown_s=3600, failover=True)
    if _QUOTA.search(error_text):
        return dict(fault, error_kind="quota_exhausted", trip_circuit=True, cooldown_s=3600, failover=True)
    if status_code in (429, 529) or _RATE.search(error_text):
        return dict(fault, error_kind="rate_limited", cooldown_s=120, retry_same=True, failover=True)
    if _CONTEXT.search(error_text):
        return dict(fault, error_kind="context_overflow", compress_and_retry=True, failover=True)
    if status_code in (400, 422):
        return dict(fault, error_kind="deterministic_error")
    if (status_code in (408, 500, 502, 503, 504) or _TRANSIENT.search(error_text)
            or isinstance(exc, (TimeoutError, ConnectionError, URLError))):
        return dict(fault, error_kind="transient", retry_same=True, failover=True)
    return fault


_PACKET_LABELS = {
    "frozen_redlines": "冻结约束",
    "exact_next_action": "下一步",
    "source_provider": "来源",
    "target_provider": "接手方",
    "reason": "接力原因",
    "goal": "目标",
    "completed_facts": "已确认事实",
    "open_queue": "待办",
    "failed_attempts": "已失败尝试",
}


def _packet_markdown(data: dict[str, Any]) -> str:
    lines = ["# 模型接力"]
    for key, label in _PACKET_LABELS.items():
        value = data.get(key)
        if isinstance(value, list) and value:
            lines.append(f"\n**{label}**")
            lines.extend(f"- {item}" for item in value)
        elif value:
            lines.append(f"\n**{label}**\n{value}")
    if data["truncated"]:
        lines.append("\n部分上下文已省略。")
    return "\n".join(lines)


def build_handoff_packet(
    *,
    goal: str,
    frozen_redlines: Sequence[str] | None = None,
    completed_facts: Sequence[str] | None = None,
    failed_attempts: Sequence[str] | None = None,
    open_queue: Sequence[str] | None = None,
    exact_next_action: str = "",
    source_provider: str = "",
    target_provider: str = "",
    reason: str = "",
    max_chars: int = 4000,
) -> dict[str, Any]:
    """限制整个序列化包的字符数，同时保留同内容的 JSON 字段与 Markdown。"""
    if type(max_chars) is not int or max_chars < 2:
        raise ValueError("max_chars 至少为 2，须能容纳 JSON 对象")
    fields = {
        "frozen_redlines": list(frozen_redlines or ()),
        "exact_next_action": exact_next_action,
        "source_provider": source_provider,
        "target_provider": target_provider,
        "reason": reason,
        "goal": goal,
        "completed_facts": list(completed_facts or ()),
        "open_queue": list(open_queue or ()),
        "failed_attempts": list(failed_attempts or ()),
    }

    def rendered(data: dict[str, Any]) -> dict[str, Any]:
        return dict(data, markdown=_packet_markdown(data))

    def fits(data: dict[str, Any]) -> bool:
        # 默认 ASCII 转义比 UTF-8 JSON 字符计数更保守，换序列化器仍有余量。
        return len(json.dumps(rendered(data))) <= max_chars

    complete = rendered(dict(fields, truncated=False))
    if len(json.dumps(complete)) <= max_chars:
        return complete
    data: dict[str, Any] = {"truncated": True}
    if not fits(data):
        return data if len(json.dumps(data)) <= max_chars else {}
    for key, value in fields.items():
        if not value:
            continue
        accepted: list[str] = []
        for item in value if isinstance(value, list) else [value]:
            def with_item(part: str) -> dict[str, Any]:
                return dict(data, **{key: [*accepted, part] if isinstance(value, list) else part})

            candidate = with_item(item)
            if fits(candidate):
                data = candidate
                accepted.append(item)
                continue
            # 冻结约束逐条保留，半条约束可能改变原义。其他长内容保留可读前缀。
            if key != "frozen_redlines" and fits(with_item("…")):
                low, high = 0, len(item)
                while low + 1 < high:
                    middle = (low + high) // 2
                    if fits(with_item(item[:middle] + "…")):
                        low = middle
                    else:
                        high = middle
                data = with_item(item[:low] + "…")
            break
    return rendered(data)


@dataclass(frozen=True)
class _Circuit:
    reason: str
    failures: int
    last_failure_monotonic: float
    expires_monotonic: float | None
    tripped_until_wall: datetime | None
    external: bool = False


def _parse_reset_iso(value: str) -> datetime | None:
    if not isinstance(value, str):
        return None
    raw = value.strip()
    if not raw or not any(sep in raw for sep in ("T", "t", " ")):
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00") if raw.endswith("Z") else raw)
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except (ValueError, OverflowError, OSError):
        return None


class ModelRelayRouter:
    """按提供方记录进程内熔断状态与接力审计。"""

    def __init__(
        self, provider_chain: Iterable[Mapping[str, str]], *, governor: BudgetGovernor | None = None,
    ) -> None:
        self._lock = threading.Lock()
        self._circuits: dict[str, _Circuit] = {}
        self._audit: deque[dict[str, Any]] = deque(maxlen=1000)
        self._governor = governor or BudgetGovernor()
        self.replace_chain(provider_chain)

    def replace_chain(self, provider_chain: Iterable[Mapping[str, str]]) -> None:
        chain = normalize_provider_chain(provider_chain)
        providers = {entry["provider"] for entry in chain}
        with self._lock:
            self._chain = chain
            self._circuits = {
                key: state for key, state in self._circuits.items()
                if key in providers or state.external
            }

    @property
    def provider_chain(self) -> list[dict[str, str]]:
        with self._lock:
            return [dict(candidate) for candidate in self._chain]

    @property
    def audit_log(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(event) for event in self._audit]

    def _expire(self, provider: str, now: float) -> _Circuit | None:
        state = self._circuits.get(provider)
        if state and state.expires_monotonic is not None and state.expires_monotonic <= now:
            del self._circuits[provider]
            return None
        return state

    def is_circuit_open(
        self, provider: str, *, monotonic_fn: Callable[[], float] = time.monotonic,
    ) -> bool:
        """检查指定提供方当前是否处于熔断/外部耗尽冷却期。"""
        if not isinstance(provider, str) or not provider.strip():
            return False
        key = provider.strip().lower()
        with self._lock:
            state = self._expire(key, monotonic_fn())
            return bool(state and state.expires_monotonic is not None)

    def sync_external_exhaustion(
        self,
        provider: str,
        reset_at_iso: str | None = None,
        reason: str = "",
        *,
        default_cooldown_s: float = 3600.0,
        now_fn: Callable[[], float] = time.time,
        monotonic_fn: Callable[[], float] = time.monotonic,
    ) -> bool:
        """将外部配额池耗尽信号同步为熔断状态。

        若 ``reset_at_iso`` 已过期则清除旧的外部耗尽标记并返回 ``False``；
        否则置为熔断状态直至重置时间（未提供或无法解析时按 ``default_cooldown_s`` 冷却）并返回 ``True``。
        """
        if not isinstance(provider, str) or not provider.strip():
            raise ValueError("provider 不能为空")
        key = provider.strip().lower()
        wall_now = float(now_fn())
        mono_now = float(monotonic_fn())
        fallback_cooldown = max(1.0, float(default_cooldown_s))

        reset_dt = _parse_reset_iso(reset_at_iso) if reset_at_iso else None
        if reset_dt is not None:
            remaining_s = reset_dt.timestamp() - wall_now
            if remaining_s <= 0:
                self.clear_external_exhaustion(key)
                return False
            cooldown = remaining_s
            tripped_until_wall = reset_dt
        else:
            cooldown = fallback_cooldown
            tripped_until_wall = datetime.fromtimestamp(wall_now + cooldown, tz=timezone.utc)

        reason_text = (reason or "").strip() or "external_quota_exhausted"
        with self._lock:
            previous = self._expire(key, mono_now)
            if previous is not None:
                failures = previous.failures if previous.external else previous.failures + 1
            else:
                failures = 1
            self._circuits[key] = _Circuit(
                reason=reason_text,
                failures=failures,
                last_failure_monotonic=mono_now,
                expires_monotonic=mono_now + cooldown,
                tripped_until_wall=tripped_until_wall,
                external=True,
            )
        return True

    def clear_external_exhaustion(self, provider: str) -> bool:
        """清除指定提供方的外部配额耗尽熔断标记（不影响运行时 429/402 熔断）。"""
        if not isinstance(provider, str) or not provider.strip():
            return False
        key = provider.strip().lower()
        with self._lock:
            state = self._circuits.get(key)
            if state is not None and state.external:
                del self._circuits[key]
                return True
            return False

    def circuit_states(
        self, *, monotonic_fn: Callable[[], float] = time.monotonic,
    ) -> dict[str, dict[str, Any]]:
        with self._lock:
            now = monotonic_fn()
            for provider in list(self._circuits):
                self._expire(provider, now)
            return {
                provider: {
                    "tripped_until": state.tripped_until_wall.timestamp() if state.tripped_until_wall else 0.0,
                    "tripped_until_iso": state.tripped_until_wall.isoformat() if state.tripped_until_wall else None,
                    "reason": state.reason,
                    "failures": state.failures,
                    **({"external": True} if state.external else {}),
                }
                for provider, state in self._circuits.items()
            }

    def _record_failure(
        self, provider: str, fault: dict[str, Any], monotonic_fn: Callable[[], float], wall_now: float,
    ) -> None:
        with self._lock:
            if not any(candidate["provider"] == provider for candidate in self._chain):
                return
            now = monotonic_fn()
            previous = self._expire(provider, now)
            if previous and previous.expires_monotonic is not None:
                return
            kind, cooldown = fault["error_kind"], fault["cooldown_s"]
            repeated = previous and previous.reason == kind and now - previous.last_failure_monotonic < cooldown
            failures = previous.failures + 1 if repeated else 1
            trip = fault["trip_circuit"] or (kind == "rate_limited" and failures >= 2)
            self._circuits[provider] = _Circuit(
                kind, failures, now, now + cooldown if trip else None,
                datetime.fromtimestamp(wall_now + cooldown, tz=timezone.utc) if trip else None,
            )

    def execute_with_relay(
        self,
        call_fn: Callable[..., Any],
        *,
        role: Role = "orchestrator",
        handoff_context: Mapping[str, Any] | None = None,
        budget_policy: BudgetPolicy | None = None,
        now_fn: Callable[[], float] = time.time,
        monotonic_fn: Callable[[], float] = time.monotonic,
    ) -> dict[str, Any]:
        """调用 call_fn(provider, model, packet)，首个候选的 packet 为 None。

        有预算策略时额外传 controls 关键字，由适配器按档位执行请求和工具限制。
        handoff_context["budget_state"] 可给出会话起点额度、累计消费、耗时和停滞轮数。
        提供方错误以异常报告。可重试标记供上层使用，本轮每个候选最多调用一次。
        熔断计时使用 monotonic_fn，now_fn 用于预算时间、审计和界面显示。
        """
        if role not in ("orchestrator", "sut"):
            raise ValueError("role 无效")
        sut = role == "sut" or (budget_policy is not None and budget_policy.role == "sut")
        candidates = self.provider_chain
        if sut:
            candidates = candidates[:1]
        context = handoff_context or {}
        events: list[dict[str, Any]] = []
        previous: tuple[str, str, dict[str, Any]] | None = None
        budget = None
        state = dict(context.get("budget_state", {}))
        available = {}
        if budget_policy is not None and candidates:
            now = now_fn()
            # 显式快照可用于无本地配置的会话，已知的实时额度仍限制每个候选方。
            try:
                available = {
                    quota.provider: quota.remaining_tokens for quota in self._governor.load_quota_pool()
                    if not quota.reset_due(now)
                }
            except StorageCorruptError:
                if "provider_remaining_tokens" not in state:
                    raise
            starting_quota = available.get(candidates[0]["provider"]) if budget_policy.mode != "standard" else None
            state.setdefault("provider_remaining_tokens", starting_quota)
            state.setdefault("spent_tokens", 0)

        def outcome(
            active_provider: str | None = None, active_model: str | None = None, **details: Any,
        ) -> dict[str, Any]:
            return {
                "ok": False, "result": None, "active_provider": active_provider, "active_model": active_model,
                "handoff_events": events, "circuit_states": self.circuit_states(monotonic_fn=monotonic_fn),
                **({"budget": budget} if budget is not None else {}), **details,
            }

        for candidate in candidates:
            provider, model = candidate["provider"], candidate["model"]
            now = now_fn()
            with self._lock:
                circuit = self._expire(provider, monotonic_fn())
            if circuit and circuit.expires_monotonic is not None:
                if previous is None:
                    previous = (provider, model, {"error_kind": circuit.reason, "failover": True})
                continue
            if budget_policy is not None:
                provider_available = available.get(provider)
                if provider_available == 0:
                    if previous is None:
                        previous = (provider, model, dict(classify_relay_error("", 402), trip_circuit=False))
                    continue
                budget = evaluate_step_controls(
                    budget_policy, provider_kind=provider, now_ts=now,
                    provider_available_tokens=provider_available, **state,
                )
                if not budget["controls"]["allow_call"]:
                    return outcome(
                        provider, model, error_kind="budget_hard_stop", checkpoint_recommended=True,
                        checkpoint=dict(budget["checkpoint"], provider=provider, model=model),
                    )
            packet = None
            if previous:
                source, source_model, fault = previous
                kind = fault["error_kind"]
                redlines = list(context.get("frozen_redlines") or ())
                packet = build_handoff_packet(
                    goal=context.get("goal", ""),
                    frozen_redlines=redlines,
                    completed_facts=context.get("completed_facts"),
                    failed_attempts=context.get("failed_attempts"),
                    open_queue=context.get("open_queue"),
                    exact_next_action=context.get("exact_next_action", ""),
                    source_provider=source, target_provider=provider, reason=kind,
                )
                if redlines and packet.get("frozen_redlines") != redlines:
                    return outcome(
                        source, source_model, error_kind="handoff_redlines_too_large",
                        checkpoint_recommended=True,
                    )
                event = {"from_provider": source, "to_provider": provider, "reason": kind,
                         "error_kind": kind, "ts": now}
                events.append(event)
                with self._lock:
                    self._audit.append(dict(event))
            try:
                kwargs = {} if budget is None else {"controls": budget["controls"]}
                result = call_fn(provider, model, packet, **kwargs)
            except Exception as exc:
                fault = classify_relay_error(str(exc), exc=exc)
                if fault["failover"]:
                    self._record_failure(provider, fault, monotonic_fn, now_fn())
                    previous = (provider, model, fault)
                    continue
                return outcome(provider, model, provider=provider, **fault)
            with self._lock:
                # 在途成功不能清除另一个并发调用刚记录的故障。
                if circuit is not None and self._circuits.get(provider) is circuit:
                    del self._circuits[provider]
            return outcome(provider, model, ok=True, result=result)
        if previous:
            provider, model, fault = previous
            if sut:
                fault = dict(fault, failover=False)
            return outcome(
                provider, model, provider=provider, paused_for_sut_integrity=sut,
                checkpoint_recommended=True, checkpoint={
                    "provider": provider, "model": model,
                    "exact_next_action": context.get("exact_next_action", ""),
                }, **fault,
            )
        return outcome(error_kind="no_provider")
