"""tests/core/test_quota_schedule.py — 配额与错峰时间窗单一真源单元测试。"""
from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from core.quota.schedule import (
    FULL_DAY_WINDOW,
    MINIMAX_OFF_PEAK_DISCOUNT_WINDOW,
    MINIMAX_OFF_PEAK_WINDOW,
    OFF_PEAK_DEFAULT_WINDOW,
    OFF_PEAK_DISCOUNT_WINDOW,
    OFF_PEAK_START_GUARD_S,
    can_open_new_window,
    format_active_window,
    format_nightly_window,
    in_active_hours,
    in_nightly_ingest_window,
    is_full_day_window,
    is_in_hour_window,
    parse_hour_window,
    read_charter_active_policy,
    read_charter_nightly_policy,
    resolve_active_hours,
    seconds_until_active_hours,
    validate_hour_window,
)


def _local_ts(hour: int, minute: int = 0, second: int = 0) -> float:
    return datetime(2026, 12, 7, hour, minute, second).timestamp()


def test_constants_preserve_off_peak_policy() -> None:
    assert FULL_DAY_WINDOW == "00-23"
    assert OFF_PEAK_DEFAULT_WINDOW == "23-19"
    assert MINIMAX_OFF_PEAK_WINDOW == "23-19"
    assert OFF_PEAK_DISCOUNT_WINDOW == "23-8"
    assert MINIMAX_OFF_PEAK_DISCOUNT_WINDOW == "23-8"
    assert OFF_PEAK_START_GUARD_S == 600


def test_parse_and_validate_hour_window() -> None:
    assert parse_hour_window(" 08-19 ") == (8, 19)
    assert parse_hour_window("23-8") == (23, 8)
    assert validate_hour_window(" 08-19 ") == "8-19"
    for bad in ("", "off", "19-24", "25-26", "abc", 123):
        with pytest.raises(ValueError):
            parse_hour_window(bad)  # type: ignore[arg-type]


def test_is_full_day_window() -> None:
    assert is_full_day_window("00-23") is True
    assert is_full_day_window("off") is True
    assert is_full_day_window("") is True
    assert is_full_day_window("10-9") is True
    assert is_full_day_window("23-19") is False
    assert is_full_day_window("23-8") is False
    assert is_full_day_window("19-23") is False


def test_is_in_hour_window_supports_float_and_datetime() -> None:
    assert is_in_hour_window("23-19", now=_local_ts(15, 30)) is True
    assert is_in_hour_window("23-19", now=_local_ts(20, 0)) is False
    assert is_in_hour_window("23-19", now=_local_ts(23, 0)) is True
    assert is_in_hour_window("23-8", now=datetime(2026, 12, 7, 4, 0)) is True
    assert is_in_hour_window("23-8", now=datetime(2026, 12, 7, 9, 0)) is False
    aware = datetime(2026, 12, 7, 20, 0).astimezone(timezone.utc)
    expected = is_in_hour_window("19-23", now=aware.timestamp())
    assert is_in_hour_window("19-23", now=aware) is expected
    assert is_in_hour_window("invalid-window", now=_local_ts(12, 0)) is True


def test_nightly_vs_active_off_semantics() -> None:
    assert in_nightly_ingest_window(_local_ts(20, 0), "off") is False
    assert in_nightly_ingest_window(_local_ts(20, 0), "19-23") is True
    assert in_nightly_ingest_window(_local_ts(18, 59), "19-23") is False
    assert in_active_hours(_local_ts(14, 0), "off") is True
    assert in_active_hours(_local_ts(14, 0), "23-8") is False


def test_can_open_new_window_and_seconds_until_active() -> None:
    assert can_open_new_window(_local_ts(19, 49), "23-19") is True
    assert can_open_new_window(_local_ts(19, 50), "23-19") is False
    assert can_open_new_window(_local_ts(8, 49), "23-8") is True
    assert can_open_new_window(_local_ts(8, 50), "23-8") is False
    assert seconds_until_active_hours(_local_ts(20, 0), "23-19") == pytest.approx(3 * 3600)
    assert seconds_until_active_hours(_local_ts(8, 55), "23-8", guard_s=600) == pytest.approx(14 * 3600 + 5 * 60)


def test_formatting_and_resolve_active_hours() -> None:
    assert format_nightly_window("19-23", True) == "19:00–23:59"
    assert format_nightly_window("19-23", False) == "已关闭"
    assert format_nightly_window("bad", True) == "19:00–23:59"
    assert format_active_window("23-19", True) == "23:00–20:00"
    assert format_active_window("23-8", True) == "23:00–09:00"
    assert format_active_window("23-19", False) == "全天不限（含高峰 1×）"
    assert resolve_active_hours(False, "23-19") == "00-23"
    assert resolve_active_hours(True, " 23-8 ") == "23-8"
    assert resolve_active_hours(True, "bad") == "23-19"


def test_read_charter_active_and_nightly_policies(tmp_path) -> None:
    assert read_charter_active_policy(tmp_path) == (None, False)
    assert read_charter_nightly_policy(tmp_path) == (None, None)

    state_path = tmp_path / "quota_command_center.json"
    state_path.write_text("{broken", encoding="utf-8")
    assert read_charter_active_policy(tmp_path) == (None, False)
    assert read_charter_nightly_policy(tmp_path) == (None, None)

    state_path.write_text(
        json.dumps({
            "pools": {"minimax_5h": {"mode": "flush"}},
            "charter": {
                "minimax_off_peak_only": True,
                "minimax_active_hours": " 00-23 ",
                "nightly_ingest_enabled": True,
                "nightly_ingest_window": " 20-23 ",
                "nightly_ingest_max_papers": 12,
            },
        }),
        encoding="utf-8",
    )
    assert read_charter_active_policy(tmp_path) == ("00-23", True)
    assert read_charter_nightly_policy(tmp_path) == ("20-23", 12)

    state_path.write_text(
        json.dumps({
            "charter": {
                "minimax_off_peak_only": False,
                "nightly_ingest_enabled": False,
                "nightly_ingest_max_papers": True,
            },
        }),
        encoding="utf-8",
    )
    assert read_charter_active_policy(tmp_path) == ("00-23", False)
    assert read_charter_nightly_policy(tmp_path) == ("off", None)
