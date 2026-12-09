"""Tests for calendar_parse skill."""
import pytest
from skills.office.calendar_parse import (
    CalendarParseInput,
    CalendarParseOutput,
    _unfold,
    _prop,
    _parse_dt,
    _unescape,
    parse_ics,
    build_ics,
    run,
)


class TestUnfold:
    def test_unfold_simple(self):
        text = "BEGIN:VCALENDAR\r\n VERSION:2.0"
        result = _unfold(text)
        assert "VERSION:2.0" in result
        assert "\r\n " not in result

    def test_unfold_multiline(self):
        text = "DESCRIPTION:This is a very long description\r\n that continues here"
        result = _unfold(text)
        assert "continues here" in result


class TestProp:
    def test_prop_simple(self):
        line = "SUMMARY:Test Event"
        result = _prop(line)
        assert result is not None
        assert result[0] == "SUMMARY"
        assert result[2] == "Test Event"

    def test_prop_with_params(self):
        line = "DTSTART;TZID=America/New_York:20240920T100000"
        result = _prop(line)
        assert result is not None
        assert result[0] == "DTSTART"
        assert "TZID" in result[1]


class TestUnescape:
    def test_unescape_newlines(self):
        text = "Line1\\nLine2"
        result = _unescape(text)
        assert "\n" in result

    def test_unescape_special_chars(self):
        text = "test\\,value\\;more"
        result = _unescape(text)
        assert "," in result
        assert ";" in result


class TestParseIcs:
    def test_parse_simple_ics(self):
        ics = """BEGIN:VCALENDAR
VERSION:2.0
X-WR-CALNAME:Test Calendar
BEGIN:VEVENT
UID:test-123
SUMMARY:Meeting
DTSTART:20240920T100000Z
DTEND:20240920T110000Z
LOCATION:Office
END:VEVENT
END:VCALENDAR"""
        result = parse_ics(ics)
        assert result["event_count"] == 1
        assert result["calendar_name"] == "Test Calendar"
        event = result["events"][0]
        assert event["summary"] == "Meeting"
        assert event["location"] == "Office"

    def test_parse_multiple_events(self):
        ics = """BEGIN:VCALENDAR
VERSION:2.0
BEGIN:VEVENT
UID:1
SUMMARY:Event 1
DTSTART:20240920T100000Z
END:VEVENT
BEGIN:VEVENT
UID:2
SUMMARY:Event 2
DTSTART:20240921T100000Z
END:VEVENT
END:VCALENDAR"""
        result = parse_ics(ics)
        assert result["event_count"] == 2


class TestBuildIcs:
    def test_build_simple(self):
        events = [
            {
                "summary": "Meeting",
                "dtstart": "2024-09-20T10:00:00",
                "dtend": "2024-09-20T11:00:00",
                "location": "Office"
            }
        ]
        result = build_ics(events, "My Calendar")
        assert "BEGIN:VCALENDAR" in result
        assert "Meeting" in result
        assert "My Calendar" in result

    def test_build_roundtrip(self):
        events = [{"summary": "Test", "dtstart": "2024-09-20T10:00:00Z", "dtend": "2024-09-20T11:00:00Z"}]
        ics = build_ics(events)
        parsed = parse_ics(ics)
        assert parsed["event_count"] == 1


class TestCalendarParseRun:
    def test_run_parse_ics(self):
        ics = "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:1\r\nSUMMARY:Test\r\nEND:VEVENT\r\nEND:VCALENDAR"
        inp = CalendarParseInput(action="parse_ics", content=ics)
        out = run(inp)
        assert out.result is not None
        assert out.result["event_count"] == 1

    def test_run_build_ics(self):
        events = [{"summary": "Test", "dtstart": "2024-09-20T10:00:00", "dtend": "2024-09-20T11:00:00"}]
        inp = CalendarParseInput(action="build_ics", events=events)
        out = run(inp)
        assert out.result is not None
        assert "ics" in out.result

    def test_run_unknown_action(self):
        inp = CalendarParseInput(action="bad")
        out = run(inp)
        assert out.result is None
