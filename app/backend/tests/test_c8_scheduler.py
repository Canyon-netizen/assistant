"""app.backend.tests.test_c8_scheduler — C8 调度器测试。"""
from __future__ import annotations

import asyncio
import time
from contextlib import suppress
from unittest.mock import AsyncMock, MagicMock

import pytest


# ────────────────────────── 测试夹具 ──────────────────────────


@pytest.fixture(autouse=True)
def reset_singletons():
    """每个测试前重置单例。"""
    from app.backend import proactive_scheduler

    proactive_scheduler.reset_c8_singletons()
    yield
    proactive_scheduler.reset_c8_singletons()


@pytest.fixture
def isolated_scheduler(monkeypatch):
    """Run the scheduler loop with no external jobs or real notification transport."""
    from agents.proactive import IdleDetector
    from app.backend import proactive_scheduler

    hub = MagicMock(broadcast=AsyncMock())
    monkeypatch.setattr(proactive_scheduler, "_bridge_hub", hub)
    monkeypatch.setattr(proactive_scheduler, "_idle_detector", IdleDetector(float("inf")))
    monkeypatch.setattr(proactive_scheduler, "_SCHEDULER_ENABLED", True)
    for name in ("_maybe_run_daily_papers", "_maybe_run_daily_blogs",
                 "_maybe_run_scheduled_tasks", "_maybe_tick_quota_harvester"):
        monkeypatch.setattr(proactive_scheduler, name, AsyncMock())
    return proactive_scheduler, hub


@pytest.fixture
def idle_clock(monkeypatch):
    from agents import proactive

    clock = MagicMock()
    clock.time.return_value = 100.0
    monkeypatch.setattr(proactive, "time", clock)
    return clock.time


def _run_until_called(scheduler, callback):
    async def run():
        called = asyncio.Event()
        callback.side_effect = lambda *args: called.set()
        task = asyncio.create_task(scheduler.run_c8_scheduler())
        try:
            await asyncio.wait_for(called.wait(), timeout=5)
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    asyncio.run(run())


# ────────────────────────── IdleDetector 测试 ──────────────────────────


class TestIdleDetectorTrigger:
    """测试 IdleDetector 超时触发。"""

    def test_idle_detector_triggers_after_threshold(self, idle_clock):
        """验证 IdleDetector 在超时后返回 True。"""
        from agents.proactive import IdleDetector

        detector = IdleDetector(threshold_seconds=10)
        # 初始不闲置
        assert detector.is_idle() is False

        # 等待超过阈值
        idle_clock.return_value += 11
        assert detector.is_idle() is True
        assert detector.idle_duration() == 11

    def test_idle_detector_ping_resets(self, idle_clock):
        """验证 ping() 重置闲置状态。"""
        from agents.proactive import IdleDetector

        detector = IdleDetector(threshold_seconds=10)
        idle_clock.return_value += 11
        assert detector.is_idle() is True

        detector.ping()
        assert detector.is_idle() is False

    def test_scheduler_detects_idle(self, isolated_scheduler, idle_clock, monkeypatch):
        """验证调度器检测到闲置并广播消息。"""
        from agents.proactive import IdleDetector

        scheduler, hub = isolated_scheduler
        monkeypatch.setattr(scheduler, "_idle_detector", IdleDetector(threshold_seconds=10))
        idle_clock.return_value += 11

        _run_until_called(scheduler, hub.broadcast)

        hub.broadcast.assert_awaited_once()
        assert hub.broadcast.await_args.args[0].content["type"] == "idle_alert"


# ────────────────────────── TaskReminder 测试 ──────────────────────────


class TestTaskReminderDue:
    """测试 TaskReminder 到期触发。"""

    def test_get_due_returns_due_tasks(self):
        """验证 get_due() 返回到期任务。"""
        from agents.proactive import Task, TaskReminder

        reminder = TaskReminder()
        now = time.time()

        # 添加一个已到期的任务
        task1 = Task(name="task1", due_at=now - 10, done=False, reminded=False)
        # 添加一个未到期的任务
        task2 = Task(name="task2", due_at=now + 100, done=False, reminded=False)
        # 添加一个已完成的到期任务
        task3 = Task(name="task3", due_at=now - 10, done=True, reminded=False)

        reminder.add(task1)
        reminder.add(task2)
        reminder.add(task3)

        due = reminder.get_due()
        assert len(due) == 1
        assert due[0].name == "task1"

    def test_mark_reminded_prevents_duplicate(self):
        """验证 mark_reminded() 防止重复提醒。"""
        from agents.proactive import Task, TaskReminder

        reminder = TaskReminder()
        now = time.time()
        task = Task(name="task1", due_at=now - 10, done=False, reminded=False)
        reminder.add(task)

        due1 = reminder.get_due()
        assert len(due1) == 1

        reminder.mark_reminded(task)

        due2 = reminder.get_due()
        assert len(due2) == 0  # 已提醒的不再返回

    def test_scheduler_triggers_due_tasks(self, isolated_scheduler, monkeypatch):
        """验证调度器检测到期任务并广播。"""
        from agents.proactive import Task, TaskReminder

        reminder = TaskReminder()
        now = time.time()
        task = Task(name="到期任务", due_at=now - 1, done=False, reminded=False)
        reminder.add(task)

        scheduler, hub = isolated_scheduler
        monkeypatch.setattr(scheduler, "_task_reminder", reminder)

        _run_until_called(scheduler, hub.broadcast)

        hub.broadcast.assert_awaited_once()
        message = hub.broadcast.await_args.args[0].content
        assert message["type"] == "task_reminder" and message["task_name"] == task.name
        assert task.reminded


# ────────────────────────── PaperAlert 测试 ──────────────────────────


class TestPaperAlertMatch:
    """测试 PaperAlert 论文匹配。"""

    def test_check_paper_matches_keyword(self):
        """验证关键词匹配。"""
        from agents.proactive import PaperAlert

        alert = PaperAlert()
        alert.subscribe("alice", keywords=["transformer", "attention"])

        paper = {
            "title": "Attention Is All You Need",
            "authors": ["Vaswani", "Shazeer"],
        }

        matches = alert.check_paper("alice", paper)
        assert "keyword:transformer" in matches or "keyword:attention" in matches

    def test_check_paper_matches_author(self):
        """验证作者匹配。"""
        from agents.proactive import PaperAlert

        alert = PaperAlert()
        alert.subscribe("bob", keywords=[], authors=["Vaswani"])

        paper = {
            "title": "Attention Is All You Need",
            "authors": ["Vaswani", "Shazeer"],
        }

        matches = alert.check_paper("bob", paper)
        assert any("author:Vaswani" in m for m in matches)

    def test_check_paper_no_match(self):
        """验证无匹配时返回空列表。"""
        from agents.proactive import PaperAlert

        alert = PaperAlert()
        alert.subscribe("carol", keywords=["transformer"], authors=[])

        paper = {
            "title": "BERT Pre-training",
            "authors": ["Devlin"],
        }

        matches = alert.check_paper("carol", paper)
        assert len(matches) == 0

    def test_scheduler_triggers_paper_alert(self, isolated_scheduler, monkeypatch):
        """验证调度器检测论文匹配并广播。"""
        from agents.proactive import PaperAlert

        alert = PaperAlert()
        alert.subscribe("alice", keywords=["transformer"])

        paper = {"title": "Transformer Tutorial", "authors": []}

        scheduler, hub = isolated_scheduler
        monkeypatch.setattr(scheduler, "_paper_alert", alert)
        monkeypatch.setattr(scheduler, "_simulated_papers", [paper])

        _run_until_called(scheduler, hub.broadcast)

        hub.broadcast.assert_awaited_once()
        message = hub.broadcast.await_args.args[0].content
        assert message["type"] == "paper_alert" and message["paper"] == paper


# ────────────────────────── Scheduler 生命周期测试 ──────────────────────────


class TestSchedulerLifecycle:
    """测试调度器生命周期。"""

    def test_scheduler_starts_and_stops(self, isolated_scheduler):
        """验证调度器启动和停止不崩溃。"""
        scheduler, hub = isolated_scheduler
        _run_until_called(scheduler, scheduler._maybe_tick_quota_harvester)

        scheduler._maybe_tick_quota_harvester.assert_awaited_once()
        hub.broadcast.assert_not_awaited()

    def test_scheduler_disabled_by_env(self):
        """验证 C8_SCHEDULER_ENABLED=0 禁用调度器。"""
        import os

        original = os.environ.get("C8_SCHEDULER_ENABLED")
        os.environ["C8_SCHEDULER_ENABLED"] = "0"

        try:
            # 重新导入以获取新值
            from app.backend import proactive_scheduler
            import importlib
            importlib.reload(proactive_scheduler)

            assert proactive_scheduler._SCHEDULER_ENABLED is False
        finally:
            if original is not None:
                os.environ["C8_SCHEDULER_ENABLED"] = original
            else:
                os.environ.pop("C8_SCHEDULER_ENABLED", None)
            importlib.reload(proactive_scheduler)
