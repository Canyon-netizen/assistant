"""按提供方优先级接力，保留检查点与可审计的模型边界。"""
from __future__ import annotations

import json
import logging
import math
import re
import threading
import time
from collections import deque
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any
from urllib.error import URLError
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from core.budget_governor import (
    BudgetGovernor, BudgetPolicy, Role, StorageCorruptError, evaluate_step_controls,
    normalize_provider_chain,
)
from core.file_io import atomic_json_write

logger = logging.getLogger(__name__)

_QUOTA = re.compile(
    r"insufficient.quota|quota.?exceeded|credit.?exhausted|usage.?limit|usageLimitExceeded|"
    r"hit your usage limit|balance.*insufficient|token.?plan.*上限|用量上限|\(2056\)|购买积分|"
    r"额度不足|额度.*用尽|配额.*用尽", re.IGNORECASE,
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


ROLLING_WINDOW_SECONDS: dict[str, int] = {
    "minimax_code": 5 * 3600,
    "claude_code": 5 * 3600,
    "antigravity_cli": 5 * 3600,
}

_NUMBER = r"[+-]?\d+(?:\.\d+)?"
_DURATION_UNIT = r"days?|d|hours?|hrs?|h|minutes?|mins?|ms|[uµμ]s|ns|m|seconds?|secs?|s|天|小时|分钟|分|秒"
_DURATION_PART = re.compile(rf"({_NUMBER})\s*({_DURATION_UNIT})(?![a-z])", re.I)
_DURATION = rf"(?:\d+(?:\.\d+)?\s*(?:{_DURATION_UNIT})(?![a-z])\s*)+"
_RELATIVE = re.compile(
    rf"\b(?:in|after)\s+(?P<en>{_DURATION})|(?<![\d.+-])(?P<zh>{_DURATION})后|约\s*(?P<approx>{_DURATION})",
    re.I,
)
_DURATION_SCALE = {
    "d": 86400, "天": 86400, "h": 3600, "小": 3600, "m": 60, "分": 60,
    "ms": 1e-3, "us": 1e-6, "µs": 1e-6, "μs": 1e-6, "ns": 1e-9,
}
_ABSOLUTE_FIELDS = ("resets_at", "reset_at", "next_reset_at", "end_time")
_RELATIVE_FIELDS = ("remains_time", "retry_after", "retry_after_seconds", "reset_after_seconds", "wait_seconds")
_RESET_HEADERS = (
    "retry-after", "anthropic-ratelimit-unified-5h-reset", "x-ratelimit-reset",
    "x-ratelimit-reset-requests", "x-ratelimit-reset-tokens", "x-quota-reset",
)
_DATE_TIME = r"\d{4}[-/]\d{2}[-/]\d{2}[Tt ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:[Zz]|[+-]\d{2}:?\d{2})?"
_CLOCK_TEXT = r"\d{1,2}(?:(?::\d{2}(?::\d{2})?|点(?:\s*\d{1,2}\s*分?)?)(?:\s*(?:AM|PM)\b)?|\s*(?:AM|PM)\b)"
_ZONE_TEXT = (
    r"(?:UTC(?:[+-]\d{1,2}(?::?\d{2})?)?|GMT|CST|PST|PDT|EST|EDT|"
    r"[A-Za-z_]+(?:/[A-Za-z_+-]+)+)\b"
)
_ZONE_SUFFIX = rf"(?:\s*(?:\((?P<zone_paren>{_ZONE_TEXT})\)|(?P<zone>{_ZONE_TEXT})))?"
_MONTHS = (
    "January February March April May June July August September October November December"
).split()
_MONTH_NUMBER = {name.lower()[:3]: index for index, name in enumerate(_MONTHS, 1)}
_MONTH_TEXT = "|".join(rf"{month}(?:\b)|{month[:3]}(?:\b)" for month in _MONTHS)
_DATED_RESET = re.compile(
    rf"(?<!\d)(?:(?P<iso>{_DATE_TIME})|"
    rf"\b(?P<month>{_MONTH_TEXT})\s+(?P<day>\d{{1,2}})(?:,?\s+(?P<year>\d{{4}}))?"
    rf"\s+(?:at\s+)?(?P<clock>{_CLOCK_TEXT})){_ZONE_SUFFIX}",
    re.I,
)
# 中文时刻经常紧跟「于」，不能用 Unicode 字符边界阻断它。
_CLOCK_RESET = re.compile(rf"(?<![a-z0-9_:])(?P<clock>{_CLOCK_TEXT}){_ZONE_SUFFIX}(?![\d:])", re.I)
_RESET_ANCHOR = re.compile(r"\b(?:resets?|try again|available|retry)\b|恢复|重置|解封|重试|将于|请于", re.I)
_SENTENCE_BREAK = re.compile(r"[。！？；;!?\n]|\.(?=\s)")
_FIELD_VALUE = re.compile(
    rf"""(?<![\w-])["']?(?P<key>{'|'.join(_ABSOLUTE_FIELDS + _RELATIVE_FIELDS)})["']?\s*[:=]\s*
    (?:"(?P<double>[^"]+)"|'(?P<single>[^']+)'|(?P<bare>{_DATE_TIME}|{_NUMBER}(?:\s*(?:ms|s|秒))?)(?![\w.:-]))""",
    re.I | re.X,
)


def _duration_seconds(value: str) -> float | None:
    seconds = 0.0
    end = 0
    for match in _DURATION_PART.finditer(value):
        if value[end:match.start()].strip():
            return None
        unit = match[2].lower()
        scale = _DURATION_SCALE.get(unit, _DURATION_SCALE.get(unit[0], 1))
        seconds += float(match[1]) * scale
        end = match.end()
    return seconds if end and not value[end:].strip() else None


def _iso_datetime(value: str, tz=timezone.utc) -> datetime:
    value = value.replace("/", "-")
    parsed = datetime.fromisoformat(value[:-1] + "Z" if value.endswith("z") else value)
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=tz)


def _absolute_timestamp(value: str, tz=timezone.utc) -> float:
    if re.fullmatch(_NUMBER, value):
        number = float(value)
        return number / 1000 if number >= 1e12 else number
    return _iso_datetime(value, tz).timestamp()


def _reset_timezone(name: str | None, local_tz):
    if name is None:
        return local_tz
    upper = name.upper()
    if offset := re.fullmatch(r"UTC([+-])(\d{1,2})(?::?(\d{2}))?", upper):
        hours, minutes = int(offset[2]), int(offset[3] or 0)
        if minutes >= 60:
            raise ValueError("时区分钟偏移无效")
        return timezone(timedelta(minutes=(hours * 60 + minutes) * (-1 if offset[1] == "-" else 1)))
    offsets = {"UTC": 0, "GMT": 0, "CST": 8, "PST": -8, "PDT": -7, "EST": -5, "EDT": -4}
    if upper in offsets:
        return timezone(timedelta(hours=offsets[upper]))
    try:
        return ZoneInfo(name)
    except ZoneInfoNotFoundError:
        if name == "Asia/Shanghai":
            return timezone(timedelta(hours=8))
        raise


def _reset_datetime(match: re.Match, now: float, tz, *, dated: bool) -> datetime:
    tz = _reset_timezone(match["zone_paren"] or match["zone"], tz)
    if dated and match["iso"]:
        return _iso_datetime(match["iso"], tz)
    today = datetime.fromtimestamp(now, tz)
    clock = re.fullmatch(
        r"(\d{1,2})(?:(?::|点\s*)(\d{1,2})?(?::(\d{2})|\s*分)?)?\s*(AM|PM)?",
        match["clock"], re.I,
    )
    hour, minute, second = int(clock[1]), int(clock[2] or 0), int(clock[3] or 0)
    if clock[4]:
        if not 1 <= hour <= 12:
            raise ValueError("12 小时时刻无效")
        hour = hour % 12 + (12 if clock[4].upper() == "PM" else 0)
    if dated:
        return datetime(
            int(match["year"] or today.year), _MONTH_NUMBER[match["month"].lower()[:3]], int(match["day"]),
            hour, minute, second, tzinfo=tz,
        )
    reset = today.replace(hour=hour, minute=minute, second=second, microsecond=0)
    return reset + timedelta(days=1) if reset.timestamp() <= now else reset


def parse_reset_time(
    error_text: str, exc: Exception | None = None, *, now_ts: float | None = None, local_tz=None,
) -> tuple[datetime | None, str]:
    """按响应头、结构化字段、绝对时间和相对时长依次提取额度恢复时刻。"""
    now = float(time.time() if now_ts is None else now_ts)
    tz = local_tz or datetime.now().astimezone().tzinfo or timezone.utc

    def bounded(timestamp: float) -> datetime | None:
        delta = timestamp - now
        if -60 <= delta <= 0:
            timestamp = now + 30
        elif not 1 <= delta <= 31 * 86400:
            return None
        return datetime.fromtimestamp(timestamp, timezone.utc)

    for obj in (exc, getattr(exc, "response", None)):
        headers = getattr(obj, "headers", None)
        if not hasattr(headers, "items"):
            continue
        values = {str(key).lower(): str(value).strip() for key, value in headers.items()}
        for name in _RESET_HEADERS:
            if not (value := values.get(name)):
                continue
            try:
                if name == "retry-after":
                    if re.fullmatch(_NUMBER, value):
                        timestamp = now + float(value)
                    else:
                        date = parsedate_to_datetime(value)
                        timestamp = (date if date.tzinfo else date.replace(tzinfo=timezone.utc)).timestamp()
                elif (duration := _duration_seconds(value)) is not None:
                    timestamp = now + duration
                else:
                    timestamp = _absolute_timestamp(value)
                if reset := bounded(timestamp):
                    return reset, "http_header"
            except (ValueError, TypeError, OverflowError, OSError):
                continue

    for match in _FIELD_VALUE.finditer(error_text):
        key = match["key"].lower()
        value = (match["double"] or match["single"] or match["bare"]).strip()
        try:
            if key in _ABSOLUTE_FIELDS:
                timestamp = _absolute_timestamp(value, tz)
            elif relative := re.fullmatch(rf"({_NUMBER})\s*(ms|s|秒)?", value, re.I):
                seconds = float(relative[1])
                unit = (relative[2] or "").lower()
                if unit == "ms" or (key == "remains_time" and not unit and seconds >= 60_000):
                    seconds /= 1000
                timestamp = now + seconds
            else:
                continue
            if reset := bounded(timestamp):
                return reset, "error_message"
        except (ValueError, OverflowError, OSError):
            continue

    for sentence in _SENTENCE_BREAK.split(error_text):
        dated_matches = list(_DATED_RESET.finditer(sentence))
        for match in dated_matches:
            try:
                if reset := bounded(_reset_datetime(match, now, tz, dated=True).timestamp()):
                    return reset, "error_message"
            except (ValueError, OverflowError, OSError, ZoneInfoNotFoundError):
                continue
        if not _RESET_ANCHOR.search(sentence):
            continue
        for match in _CLOCK_RESET.finditer(sentence):
            if any(date.start() <= match.start() < date.end() for date in dated_matches):
                continue
            try:
                if reset := bounded(_reset_datetime(match, now, tz, dated=False).timestamp()):
                    return reset, "error_message"
            except (ValueError, OverflowError, OSError, ZoneInfoNotFoundError):
                continue

    for match in _RELATIVE.finditer(error_text):
        duration = _duration_seconds(match["en"] or match["zh"] or match["approx"])
        if duration is not None and (reset := bounded(now + duration)):
            return reset, "error_message"
    return None, ""


def classify_relay_error(
    error_text: str, status_code: int | None = None, exc: Exception | None = None, *,
    now_ts: float | None = None,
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
    if status_code == 402 or _QUOTA.search(error_text):
        fault.update(error_kind="quota_exhausted", trip_circuit=True, cooldown_s=3600, failover=True)
    elif status_code in (429, 529) or _RATE.search(error_text):
        fault.update(error_kind="rate_limited", cooldown_s=120, retry_same=True, failover=True)
    if fault["failover"]:
        now = float(time.time() if now_ts is None else now_ts)
        reset, source = parse_reset_time(error_text, exc, now_ts=now)
        if reset is not None:
            cooldown = max(1, math.ceil(reset.timestamp() - now))
            fault.update(reset_at_iso=reset.isoformat(), reset_source=source, cooldown_s=cooldown)
            if fault["error_kind"] == "rate_limited" and cooldown >= 300:
                fault["trip_circuit"] = True
        return fault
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
    reset_source: str = "default_cooldown"


@dataclass(frozen=True)
class _RollingWindow:
    started_wall: datetime
    ends_wall: datetime
    duration_s: int
    source: str = "first_use"

    def view(self, wall_now: float) -> dict[str, Any]:
        return {
            "state": "active",
            "starts_on_first_use": True,
            "window_hours": self.duration_s / 3600,
            "window_started_at_iso": self.started_wall.isoformat(),
            "window_ends_at_iso": self.ends_wall.isoformat(),
            "remaining_s": max(0, math.ceil(self.ends_wall.timestamp() - wall_now)),
            "source": self.source,
        }


def _parse_reset_iso(value: str) -> datetime | None:
    if not isinstance(value, str):
        return None
    raw = value.strip()
    if not raw or not any(sep in raw for sep in ("T", "t", " ")):
        return None
    try:
        return _iso_datetime(raw).astimezone(timezone.utc)
    except (ValueError, OverflowError, OSError):
        return None


class ModelRelayRouter:
    """按提供方记录熔断状态与接力审计，可持久化冷却期。"""

    def __init__(
        self, provider_chain: Iterable[Mapping[str, str]], *, governor: BudgetGovernor | None = None,
        persist_circuits: bool = False, circuits_path: Path | None = None,
    ) -> None:
        self._lock = threading.Lock()
        self._circuits: dict[str, _Circuit] = {}
        self._windows: dict[str, _RollingWindow] = {}
        self._audit: deque[dict[str, Any]] = deque(maxlen=1000)
        self._governor = governor or BudgetGovernor()
        self._circuits_path = None
        self._windows_path = None
        self._persist_lock = threading.Lock()
        self.replace_chain(provider_chain)
        if persist_circuits:
            self._circuits_path = (
                Path(circuits_path) if circuits_path is not None
                else self._governor.relay_path.with_name("relay_circuits.json")
            )
            self._windows_path = self._circuits_path.with_name("relay_windows.json")
            self._load_circuits()
            self._load_windows()

    def _load_circuits(self) -> None:
        try:
            records = json.loads(self._circuits_path.read_text(encoding="utf-8"))
            if not isinstance(records, dict):
                raise ValueError("熔断状态须为 JSON 对象")
        except (OSError, ValueError, RecursionError):
            logger.debug("无法读取熔断状态 %s", self._circuits_path, exc_info=True)
            return

        providers = {entry["provider"] for entry in self._chain}
        wall_now, mono_now = time.time(), time.monotonic()
        for provider, entry in records.items():
            if not isinstance(entry, dict):
                logger.debug("忽略格式无效的熔断记录 %r", provider)
                continue
            until = _parse_reset_iso(entry.get("tripped_until_iso"))
            reason, failures = entry.get("reason"), entry.get("failures")
            external = entry.get("external", False)
            if (not provider.strip() or until is None or not isinstance(reason, str)
                    or type(failures) is not int or failures < 1 or type(external) is not bool):
                logger.debug("忽略格式无效的熔断记录 %r", provider)
                continue
            remaining = until.timestamp() - wall_now
            key = provider.strip().lower()
            # 空初始链可能还未装载策略，先保留冷却记录。
            if remaining > 0 and (not providers or key in providers or external):
                source = entry.get("reset_source")
                if not isinstance(source, str) or not source:
                    source = "external_telemetry" if external else "default_cooldown"
                self._circuits[key] = _Circuit(
                    reason, failures, mono_now, mono_now + remaining, until, external, source,
                )
        if self._circuits.keys() != records.keys():
            self._persist_circuits()

    def _persist_circuits(self) -> None:
        shared = getattr(self, "_shared", None)
        if shared is not None:
            shared._persist_circuits()
            return
        if self._circuits_path is None:
            return
        # 写锁先于状态锁，保证并发写盘按获取快照的顺序提交。
        with self._persist_lock:
            with self._lock:
                snapshot = {
                    provider: {
                        "reason": state.reason,
                        "failures": state.failures,
                        "tripped_until_iso": state.tripped_until_wall.isoformat(),
                        "external": state.external,
                        **({"reset_source": state.reset_source} if state.reset_source != "default_cooldown" else {}),
                    }
                    for provider, state in self._circuits.items()
                    if state.tripped_until_wall is not None
                }
            try:
                atomic_json_write(self._circuits_path, snapshot)
            except Exception:
                logger.debug("无法保存熔断状态 %s", self._circuits_path, exc_info=True)

    def _load_windows(self) -> None:
        try:
            records = json.loads(self._windows_path.read_text(encoding="utf-8"))
            if not isinstance(records, dict):
                raise ValueError("滚动窗口须为 JSON 对象")
        except (OSError, ValueError, RecursionError):
            logger.debug("无法读取滚动窗口 %s", self._windows_path, exc_info=True)
            return

        now = time.time()
        for provider, entry in records.items():
            if provider not in ROLLING_WINDOW_SECONDS or not isinstance(entry, dict):
                continue
            started = _parse_reset_iso(entry.get("window_started_at_iso"))
            ends = _parse_reset_iso(entry.get("window_ends_at_iso"))
            source = entry.get("source", "first_use")
            if (started is not None and ends is not None and started < ends and ends.timestamp() > now
                    and isinstance(source, str) and source):
                self._windows[provider] = _RollingWindow(started, ends, ROLLING_WINDOW_SECONDS[provider], source)
        if self._windows.keys() != records.keys():
            self._persist_windows()

    def _persist_windows(self) -> None:
        shared = getattr(self, "_shared", None)
        if shared is not None:
            shared._persist_windows()
            return
        if self._windows_path is None:
            return
        with self._persist_lock:
            with self._lock:
                snapshot = {
                    provider: {
                        "window_started_at_iso": window.started_wall.isoformat(),
                        "window_ends_at_iso": window.ends_wall.isoformat(),
                        "source": window.source,
                    }
                    for provider, window in self._windows.items()
                }
            try:
                atomic_json_write(self._windows_path, snapshot)
            except Exception:
                logger.debug("无法保存滚动窗口 %s", self._windows_path, exc_info=True)

    def record_provider_use(
        self, provider: str, *, now_fn: Callable[[], float] = time.time,
    ) -> dict[str, Any] | None:
        """仅在真实请求成功后记录首用，活跃窗口保持原起止时间。"""
        duration = ROLLING_WINDOW_SECONDS.get(provider)
        if duration is None:
            return None
        with self._lock:
            now = float(now_fn())
            window = self._windows.get(provider)
            fresh = window is None or window.ends_wall.timestamp() <= now
            if fresh:
                started = datetime.fromtimestamp(now, timezone.utc)
                window = _RollingWindow(started, started + timedelta(seconds=duration), duration)
                self._windows[provider] = window
        if fresh:
            self._persist_windows()
        return window.view(now)

    def sync_provider_window(
        self, provider: str, *, window_started_at_iso: str | None = None,
        window_ends_at_iso: str | None = None, source: str = "telemetry",
        now_fn: Callable[[], float] = time.time,
    ) -> bool:
        """同步零调用成本的窗口信息，单个端点可推算另一端。"""
        duration = ROLLING_WINDOW_SECONDS.get(provider)
        if duration is None:
            return False
        started = _parse_reset_iso(window_started_at_iso)
        ends = _parse_reset_iso(window_ends_at_iso)
        span = timedelta(seconds=duration)
        try:
            if started is None and ends is not None:
                started = ends - span
            elif ends is None and started is not None:
                ends = started + span
        except OverflowError:
            return False
        with self._lock:
            now = float(now_fn())
            previous = self._windows.get(provider)
            active = started is not None and ends is not None and started < ends and ends.timestamp() > now
            if active:
                window = _RollingWindow(started, ends, duration, source)
                changed = previous != window
                self._windows[provider] = window
            else:
                changed = previous is not None and previous.ends_wall.timestamp() <= now
                if changed:
                    del self._windows[provider]
        if changed:
            self._persist_windows()
        return active

    def window_states(self, *, now_fn: Callable[[], float] = time.time) -> dict[str, dict[str, Any]]:
        with self._lock:
            now = float(now_fn())
            expired = False
            states = {}
            for provider, duration in ROLLING_WINDOW_SECONDS.items():
                window = self._windows.get(provider)
                if window is not None and window.ends_wall.timestamp() > now:
                    states[provider] = window.view(now)
                    continue
                if window is not None:
                    del self._windows[provider]
                    expired = True
                states[provider] = {
                    "state": "idle",
                    "starts_on_first_use": True,
                    "window_hours": duration / 3600,
                    "window_started_at_iso": None,
                    "window_ends_at_iso": None,
                    "remaining_s": 0,
                    "source": None,
                }
        if expired:
            self._persist_windows()
        return states

    def replace_chain(self, provider_chain: Iterable[Mapping[str, str]]) -> None:
        chain = normalize_provider_chain(provider_chain)
        providers = {entry["provider"] for entry in chain}
        with self._lock:
            self._chain = chain
            previous = self._circuits
            self._circuits = {
                key: state for key, state in previous.items()
                if key in providers or state.external
            }
            removed = any(state.tripped_until_wall is not None for key, state in previous.items()
                          if key not in self._circuits)
        if removed:
            self._persist_circuits()

    @property
    def provider_chain(self) -> list[dict[str, str]]:
        with self._lock:
            return [dict(candidate) for candidate in self._chain]

    @property
    def audit_log(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(event) for event in self._audit]

    def _expire(self, provider: str, now: float) -> tuple[_Circuit | None, bool]:
        state = self._circuits.get(provider)
        if state and state.expires_monotonic is not None and state.expires_monotonic <= now:
            del self._circuits[provider]
            return None, True
        return state, False

    def _current_circuit(self, provider: str, monotonic_fn: Callable[[], float]) -> _Circuit | None:
        with self._lock:
            state, expired = self._expire(provider, monotonic_fn())
        if expired:
            self._persist_circuits()
        return state

    def is_circuit_open(
        self, provider: str, *, monotonic_fn: Callable[[], float] = time.monotonic,
    ) -> bool:
        """检查指定提供方当前是否处于熔断/外部耗尽冷却期。"""
        if not isinstance(provider, str) or not provider.strip():
            return False
        key = provider.strip().lower()
        state = self._current_circuit(key, monotonic_fn)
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
            previous, _ = self._expire(key, mono_now)
            if (previous and previous.external and previous.reason == reason_text
                    and previous.tripped_until_wall == tripped_until_wall):
                return True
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
                reset_source="external_telemetry",
            )
        self._persist_circuits()
        return True

    def clear_external_exhaustion(self, provider: str) -> bool:
        """清除指定提供方的外部配额耗尽熔断标记（不影响运行时 429/402 熔断）。"""
        if not isinstance(provider, str) or not provider.strip():
            return False
        key = provider.strip().lower()
        with self._lock:
            state = self._circuits.get(key)
            if state is None or not state.external:
                return False
            del self._circuits[key]
        self._persist_circuits()
        return True

    def circuit_states(
        self, *, monotonic_fn: Callable[[], float] = time.monotonic,
    ) -> dict[str, dict[str, Any]]:
        with self._lock:
            now = monotonic_fn()
            count_before_expiry = len(self._circuits)
            for provider in list(self._circuits):
                self._expire(provider, now)
            states = {
                provider: {
                    "tripped_until": state.tripped_until_wall.timestamp() if state.tripped_until_wall else 0.0,
                    "tripped_until_iso": state.tripped_until_wall.isoformat() if state.tripped_until_wall else None,
                    "reason": state.reason,
                    "failures": state.failures,
                    "reset_source": state.reset_source,
                    **({"external": True} if state.external else {}),
                }
                for provider, state in self._circuits.items()
            }
        if len(states) < count_before_expiry:
            self._persist_circuits()
        return states

    def _record_failure(
        self, provider: str, fault: dict[str, Any], monotonic_fn: Callable[[], float], wall_now: float,
    ) -> None:
        with self._lock:
            if not any(candidate["provider"] == provider for candidate in self._chain):
                return
            now = monotonic_fn()
            previous, expired = self._expire(provider, now)
            if previous and previous.expires_monotonic is not None:
                return
            kind, cooldown = fault["error_kind"], fault["cooldown_s"]
            source = "default_cooldown"
            reset = _parse_reset_iso(fault.get("reset_at_iso"))
            window = self._windows.get(provider)
            duration = ROLLING_WINDOW_SECONDS.get(provider)
            window_changed = False
            if reset is not None and reset.timestamp() > wall_now:
                cooldown = reset.timestamp() - wall_now
                source = fault.get("reset_source") or "error_message"
                if duration is not None and cooldown <= duration + 600:
                    calibrated = _RollingWindow(reset - timedelta(seconds=duration), reset, duration, source)
                    window_changed = window != calibrated
                    self._windows[provider] = calibrated
            elif kind == "quota_exhausted" and window is not None and window.ends_wall.timestamp() > wall_now:
                reset = window.ends_wall
                cooldown = reset.timestamp() - wall_now
                source = "rolling_5h_window"
            else:
                reset = datetime.fromtimestamp(wall_now + cooldown, tz=timezone.utc)
            repeated = previous and previous.reason == kind and now - previous.last_failure_monotonic < cooldown
            failures = previous.failures + 1 if repeated else 1
            trip = fault["trip_circuit"] or (kind == "rate_limited" and failures >= 2)
            self._circuits[provider] = _Circuit(
                kind, failures, now, now + cooldown if trip else None,
                reset if trip else None, reset_source=source,
            )
        if trip or expired:
            self._persist_circuits()
        if window_changed:
            self._persist_windows()

    def execute_with_relay(
        self,
        call_fn: Callable[..., Any],
        *,
        role: Role = "orchestrator",
        handoff_context: Mapping[str, Any] | None = None,
        budget_policy: BudgetPolicy | None = None,
        record_successful_use: bool = True,
        now_fn: Callable[[], float] = time.time,
        monotonic_fn: Callable[[], float] = time.monotonic,
    ) -> dict[str, Any]:
        """调用 call_fn(provider, model, packet)，首个候选的 packet 为 None。

        有预算策略时额外传 controls 关键字，由适配器按档位执行请求和工具限制。
        handoff_context["budget_state"] 可给出会话起点额度、累计消费、耗时和停滞轮数。
        提供方错误以异常报告。可重试标记供上层使用，本轮每个候选最多调用一次。
        熔断计时使用 monotonic_fn，now_fn 用于预算时间、审计和界面显示。
        流式适配器在确认完成时自行记录首用，模拟调用也可关闭首用记录。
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
            circuit = self._current_circuit(provider, monotonic_fn)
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
                failed_at = now_fn()
                fault = classify_relay_error(str(exc), exc=exc, now_ts=failed_at)
                if fault["failover"]:
                    self._record_failure(provider, fault, monotonic_fn, failed_at)
                    previous = (provider, model, fault)
                    continue
                return outcome(provider, model, provider=provider, **fault)
            with self._lock:
                # 在途成功不能清除另一个并发调用刚记录的故障。
                if circuit is not None and self._circuits.get(provider) is circuit:
                    del self._circuits[provider]
            if record_successful_use:
                self.record_provider_use(provider, now_fn=now_fn)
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
