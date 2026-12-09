"""后端公共时间与时间戳解析微工具单一真源（仅依赖 Python 标准库）。"""
from __future__ import annotations

from datetime import datetime, timezone
import math
from typing import Any


def utc_now() -> datetime:
    """返回带 UTC 时区的当前 datetime。"""
    return datetime.now(timezone.utc)


def utc_now_iso(timespec: str | None = None) -> str:
    """返回当前 UTC 时间的 ISO-8601 字符串。"""
    dt = datetime.now(timezone.utc)
    return dt.isoformat() if timespec is None else dt.isoformat(timespec=timespec)


def utc_now_iso_seconds() -> str:
    """返回精确到秒的当前 UTC ISO-8601 字符串。"""
    return utc_now_iso("seconds")


def utc_now_iso_microseconds() -> str:
    """返回精确到微秒的当前 UTC ISO-8601 字符串。"""
    return utc_now_iso("microseconds")


def local_now_iso(timespec: str | None = None, *, aware: bool = False) -> str:
    """返回当前本地时间的 ISO-8601 字符串。"""
    dt = datetime.now().astimezone() if aware else datetime.now()
    return dt.isoformat() if timespec is None else dt.isoformat(timespec=timespec)


def local_now_iso_seconds() -> str:
    """返回精确到秒的本地 naive ISO-8601 字符串。"""
    return local_now_iso("seconds")


def local_aware_now_iso() -> str:
    """返回带本地时区偏移的 ISO-8601 字符串。"""
    return local_now_iso(aware=True)


def parse_utc_datetime(value: Any, *, assume_utc: bool = False) -> datetime | None:
    """将 epoch 秒或 ISO-8601 字符串解析为 UTC datetime；无效输入返回 None。"""
    try:
        if type(value) in (int, float) and math.isfinite(value):
            return datetime.fromtimestamp(value, timezone.utc)
        if isinstance(value, str):
            dt = datetime.fromisoformat(value)
            if dt.tzinfo is not None:
                return dt.astimezone(timezone.utc)
            if assume_utc:
                return dt.replace(tzinfo=timezone.utc)
    except (ValueError, OSError, OverflowError):
        pass
    return None


def parse_timestamp(value: Any, *, default: float | None = None) -> float | None:
    """将 ISO-8601 字符串或有限数值解析为 epoch 秒；无效输入返回 default。"""
    if value is None:
        return default
    try:
        if isinstance(value, str):
            if not value:
                return default
            value = datetime.fromisoformat(value).timestamp()
        if type(value) in (float, int) and math.isfinite(value):
            return float(value)
    except (ValueError, OverflowError, OSError):
        pass
    return default


def epoch_ms_to_utc_iso(now_ms: int | float) -> str:
    """将 epoch 毫秒转换为带毫秒精度的 UTC ISO-8601 字符串。"""
    return datetime.fromtimestamp(now_ms / 1000, timezone.utc).isoformat(timespec="milliseconds")
