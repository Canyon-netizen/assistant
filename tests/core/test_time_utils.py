"""core.time_utils 单元测试：UTC/本地 ISO 时间与时间戳解析。"""
from __future__ import annotations

from datetime import datetime, timezone

from core import time_utils


def test_now_helpers_return_expected_formats():
    utc_dt = time_utils.utc_now()
    assert utc_dt.tzinfo == timezone.utc

    iso_full = time_utils.utc_now_iso()
    iso_sec = time_utils.utc_now_iso_seconds()
    iso_us = time_utils.utc_now_iso_microseconds()
    assert datetime.fromisoformat(iso_full).tzinfo is not None
    assert datetime.fromisoformat(iso_sec).tzinfo is not None
    assert datetime.fromisoformat(iso_us).tzinfo is not None

    local_naive = time_utils.local_now_iso_seconds()
    local_aware = time_utils.local_aware_now_iso()
    assert datetime.fromisoformat(local_naive).tzinfo is None
    assert datetime.fromisoformat(local_aware).tzinfo is not None


def test_parse_utc_datetime_handles_numeric_aware_naive_and_invalid():
    dt_num = time_utils.parse_utc_datetime(1700000000)
    assert dt_num == datetime.fromtimestamp(1700000000, timezone.utc)

    dt_iso = time_utils.parse_utc_datetime("2026-12-07T14:00:00+08:00")
    assert dt_iso == datetime(2026, 12, 7, 6, 0, 0, tzinfo=timezone.utc)

    assert time_utils.parse_utc_datetime("2026-12-07T14:00:00") is None
    assert time_utils.parse_utc_datetime("2026-12-07T14:00:00", assume_utc=True) == datetime(
        2026, 12, 7, 14, 0, 0, tzinfo=timezone.utc
    )
    assert time_utils.parse_utc_datetime(float("nan")) is None
    assert time_utils.parse_utc_datetime("not-a-date") is None


def test_parse_timestamp_and_epoch_ms_to_utc_iso():
    assert time_utils.parse_timestamp("2026-12-07T00:00:00+00:00") == datetime(
        2026, 12, 7, 0, 0, 0, tzinfo=timezone.utc
    ).timestamp()
    assert time_utils.parse_timestamp(123.5) == 123.5
    assert time_utils.parse_timestamp("") is None
    assert time_utils.parse_timestamp("", default=0.0) == 0.0
    assert time_utils.parse_timestamp(None, default=0.0) == 0.0
    assert time_utils.parse_timestamp(float("inf")) is None
    assert time_utils.parse_timestamp("bad", default=-1.0) == -1.0

    assert time_utils.epoch_ms_to_utc_iso(1700000000123) == "2023-11-14T22:13:20.123+00:00"
