"""Tests for calendar_event skill."""
import pytest
import json
import tempfile
from datetime import datetime
from pathlib import Path
from skills.office.calendar_event import (
    CalendarEventInput,
    CalendarEventOutput,
    parse_when,
    find_conflicts,
    run,
)


class TestParseWhen:
    def test_parse_iso(self):
        result = parse_when("2024-09-20T10:00")
        assert result is not None
        assert result.year == 2024
        assert result.month == 9
        assert result.day == 20

    def test_parse_tomorrow(self):
        result = parse_when("tomorrow 10:00")
        assert result is not None
        assert result.hour == 10

    def test_parse_tomorrow_pm(self):
        result = parse_when("tomorrow 3pm")
        assert result is not None
        assert result.hour == 15

    def test_parse_chinese_weekday(self):
        result = parse_when("下周三 10:00")
        assert result is not None
        assert result.hour == 10

    def test_parse_invalid(self):
        result = parse_when("not a valid time")
        assert result is None


class TestFindConflicts:
    def test_no_conflict(self):
        events = [
            {"id": "1", "start": "2024-09-20T10:00", "end": "2024-09-20T11:00"},
            {"id": "2", "start": "2024-09-20T14:00", "end": "2024-09-20T15:00"},
        ]
        start = datetime.fromisoformat("2024-09-20T12:00")
        end = datetime.fromisoformat("2024-09-20T13:00")
        result = find_conflicts(events, start, end)
        assert len(result) == 0

    def test_conflict_exists(self):
        events = [
            {"id": "1", "start": "2024-09-20T10:00", "end": "2024-09-20T11:00"},
        ]
        start = datetime.fromisoformat("2024-09-20T10:30")
        end = datetime.fromisoformat("2024-09-20T12:00")
        result = find_conflicts(events, start, end)
        assert len(result) == 1
        assert result[0]["event_id"] == "1"

    def test_ignore_own_id(self):
        events = [
            {"id": "1", "start": "2024-09-20T10:00", "end": "2024-09-20T11:00"},
        ]
        start = datetime.fromisoformat("2024-09-20T10:30")
        end = datetime.fromisoformat("2024-09-20T12:00")
        result = find_conflicts(events, start, end, ignore_id="1")
        assert len(result) == 0


class TestCalendarEventRun:
    @pytest.fixture(autouse=True)
    def _isolate_store(self, tmp_path, monkeypatch):
        """把日历存储重定向到临时目录。

        skills/office/calendar_event.py:17 把路径算成了**模块级常量**：
            STORE_PATH = Path(os.environ.get("CALENDAR_STORE")
                              or Path.home()/".research-assistant"/"calendar.json")
        所以 import 之后再 monkeypatch.setenv 是没用的（求值早就发生了），
        必须直接 patch 模块常量本身。

        原测试建了 tmp_path 下的 store 变量、注释也写着 "Use temp store"，
        却从没接上 —— run() 一直写真实家目录。后果：测试之间共享/污染用户数据；
        受限环境（沙箱、CI、只读 $HOME）下直接 PermissionError。
        """
        import skills.office.calendar_event as ce
        monkeypatch.setattr(ce, "STORE_PATH", tmp_path / "test_calendar.json")

    def test_run_add(self):
        inp = CalendarEventInput(
            action="add",
            title="Test Event",
            start="2024-09-20T10:00",
            end="2024-09-20T11:00",
        )
        out = run(inp)
        assert out.result is not None

    def test_run_conflicts(self):
        inp = CalendarEventInput(
            action="conflicts",
            start="2024-09-20T10:00",
            end="2024-09-20T11:00",
        )
        out = run(inp)
        assert out.result is not None
        assert "conflicts" in out.result

    def test_run_list(self):
        inp = CalendarEventInput(action="list")
        out = run(inp)
        assert out.result is not None
        assert "events" in out.result

    def test_run_unknown_action(self):
        inp = CalendarEventInput(action="bad")
        out = run(inp)
        assert out.result is None

    def test_run_add_no_start(self):
        inp = CalendarEventInput(action="add", title="Test")
        out = run(inp)
        assert out.result is None
        assert "error" in out.metadata


class TestNaturalLanguageParsing:
    def test_chinese_date(self):
        result = parse_when("明天 15:00")
        assert result is not None
        assert result.hour == 15

    def test_english_relative(self):
        result = parse_when("today 9am")
        assert result is not None
        assert result.hour == 9
