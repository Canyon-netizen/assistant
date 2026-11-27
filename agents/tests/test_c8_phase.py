"""Tests for agents.proactive — C8 主动能力 10 个模块。"""
from __future__ import annotations

import time
import pytest

from agents.proactive import (
    DailyReportBuilder,
    DataAlert,
    HabitLearner,
    IdleDetector,
    MeetingBrief,
    MeetingBriefBuilder,
    PaperAlert,
    SmartRecap,
    SmartSuggester,
    Task,
    TaskReminder,
    WeeklyReportBuilder,
)


# ────────── C-071 Daily Report ──────────


class TestDailyReport:
    def test_build_basic(self):
        b = DailyReportBuilder()
        b.add_event("search", "用户查了 DPR")
        b.add_event("chat", "对话 5 轮")
        report = b.build(date="2026-09-21")
        assert "search: 用户查了 DPR" in report.items
        assert "search=1" in report.summary

    def test_clear(self):
        b = DailyReportBuilder()
        b.add_event("x", "y")
        b.clear()
        assert b.build(date="x").items == []


# ────────── C-072 Weekly Report ──────────


class TestWeeklyReport:
    def test_build(self):
        b = WeeklyReportBuilder()
        b.add_day("2026-09-21", ["search:DPR", "chat:hi"])
        b.add_day("2026-09-22", ["search:BM25"])
        report = b.build(week_start="2026-09-21")
        assert report["days"] == 2
        assert report["total_items"] == 3


# ────────── C-073 Paper Alert ──────────


class TestPaperAlert:
    def test_keyword_match(self):
        a = PaperAlert()
        a.subscribe("user1", keywords=["transformer"])
        matches = a.check_paper("user1", {"title": "Transformer is great", "authors": []})
        assert "keyword:transformer" in matches

    def test_author_match(self):
        a = PaperAlert()
        a.subscribe("user1", keywords=[], authors=["Alice"])
        matches = a.check_paper("user1", {"title": "Paper", "authors": ["Alice"]})
        assert "author:Alice" in matches

    def test_no_match(self):
        a = PaperAlert()
        a.subscribe("user1", keywords=["transformer"])
        matches = a.check_paper("user1", {"title": "Other topic", "authors": []})
        assert matches == []


# ────────── C-074 Task Reminder ──────────


class TestTaskReminder:
    def test_get_due(self):
        r = TaskReminder()
        t1 = Task(name="t1", due_at=time.time() - 100)
        t2 = Task(name="t2", due_at=time.time() + 100)
        r.add(t1)
        r.add(t2)
        due = r.get_due()
        assert t1 in due
        assert t2 not in due

    def test_mark_done(self):
        r = TaskReminder()
        t = Task(name="t1", due_at=time.time() - 100)
        r.add(t)
        r.mark_done(t)
        assert r.get_due() == []

    def test_mark_reminded(self):
        r = TaskReminder()
        t = Task(name="t1", due_at=time.time() - 100)
        r.add(t)
        r.mark_reminded(t)
        # 不再 due
        assert r.get_due() == []


# ────────── C-075 Data Alert ──────────


class TestDataAlert:
    def test_above_threshold(self):
        a = DataAlert()
        triggered = []
        a.add_rule("cpu", ">", 80.0, lambda: triggered.append("call"))
        result = a.evaluate({"cpu": 95.0})
        assert "cpu>80.0" in result
        assert "call" in triggered

    def test_below_threshold_not_triggered(self):
        a = DataAlert()
        triggered = []
        a.add_rule("cpu", ">", 80.0, lambda: triggered.append("call"))
        a.evaluate({"cpu": 50.0})
        assert triggered == []

    def test_missing_metric_skipped(self):
        a = DataAlert()
        a.add_rule("cpu", ">", 80.0, lambda: None)
        result = a.evaluate({})
        assert result == []

    def test_callback_exception_caught(self):
        a = DataAlert()

        def bad_callback():
            raise RuntimeError("boom")

        a.add_rule("x", ">", 0, bad_callback)
        a.evaluate({"x": 1.0})  # 不应抛异常


# ────────── C-076 Meeting Brief ──────────


class TestMeetingBrief:
    def test_build(self):
        b = MeetingBriefBuilder()
        brief = b.build(title="周会", agenda=["进展", "下一步"], docs=["doc1.pdf"])
        assert brief.title == "周会"
        assert len(brief.agenda) == 2
        assert "议题 1" in brief.key_points[0]
        assert "doc1.pdf" in brief.related_docs


# ────────── C-077 Smart Suggest ──────────


class TestSmartSuggester:
    def test_suggest_for_arxiv(self):
        s = SmartSuggester()
        assert "arxiv_search" in s.suggest("arxiv 论文")

    def test_suggest_for_github(self):
        s = SmartSuggester()
        assert "github_search" in s.suggest("github code")

    def test_suggest_no_match(self):
        s = SmartSuggester()
        assert s.suggest("random text") == []

    def test_no_duplicates(self):
        s = SmartSuggester()
        result = s.suggest("arxiv github")
        assert len(result) == len(set(result))


# ────────── C-078 Idle Detection ──────────


class TestIdleDetector:
    def test_constructor_validates(self):
        with pytest.raises(ValueError):
            IdleDetector(threshold_seconds=0)

    def test_initial_not_idle(self):
        d = IdleDetector(threshold_seconds=0.05)
        assert d.is_idle() is False

    def test_idle_after_threshold(self):
        d = IdleDetector(threshold_seconds=0.05)
        time.sleep(0.06)
        assert d.is_idle() is True

    def test_ping_resets(self):
        d = IdleDetector(threshold_seconds=0.05)
        time.sleep(0.04)
        d.ping()
        assert d.is_idle() is False

    def test_idle_duration(self):
        d = IdleDetector(threshold_seconds=10.0)
        time.sleep(0.01)
        assert d.idle_duration() >= 0.01


# ────────── C-079 Habit Learning ──────────


class TestHabitLearner:
    def test_record_and_query(self):
        h = HabitLearner()
        for _ in range(5):
            h.record("arxiv_search")
        h.record("github_search")
        assert h.frequent_actions()[0] == ("arxiv_search", 5)

    def test_peak_hours(self):
        h = HabitLearner()
        # 在测试中 time.localtime() 用真实时钟,不容易 mock
        h.record("x")
        h.record("y")
        peaks = h.peak_hours()
        assert len(peaks) <= 3

    def test_empty(self):
        h = HabitLearner()
        assert h.frequent_actions() == []


# ────────── C-080 Smart Recap ──────────


class TestSmartRecap:
    def test_basic_recap(self):
        r = SmartRecap()
        result = r.recap(
            completed=["step1", "step2"],
            in_progress=["step3"],
            suggested_next=["step4"],
        )
        assert len(result["completed"]) == 2
        assert "已完成 2 项" in result["summary"]

    def test_recap_with_no_in_progress(self):
        r = SmartRecap()
        result = r.recap(completed=["x"])
        assert result["in_progress"] == []


class TestIntegrationSmoke:
    def test_full_proactive_pipeline(self):
        """C-073 + C-074 + C-077 + C-080 联合。"""
        # 1. 论文提醒
        pa = PaperAlert()
        pa.subscribe("alice", keywords=["transformer"], authors=[])

        # 2. 任务提醒
        tr = TaskReminder()
        t = Task(name="读论文", due_at=time.time() - 10)
        tr.add(t)

        # 3. 智能建议
        s = SmartSuggester()
        suggestions = s.suggest("arxiv transformer")

        # 4. 回顾
        recap = SmartRecap()
        result = recap.recap(completed=["订阅"], suggested_next=suggestions)

        assert "arxiv_search" in result["suggested_next"]
        assert t in tr.get_due()