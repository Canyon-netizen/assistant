"""app.backend.tests.test_c8_scheduler — C8 调度器测试。"""
from __future__ import annotations

import asyncio
import time
from typing import List
from unittest.mock import AsyncMock, MagicMock, patch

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
def mock_bridge_hub():
    """模拟 BridgeHub。"""
    from agents.bridge.channels import BridgeMessage, MessageType

    hub = MagicMock()
    hub.broadcast = AsyncMock(return_value={"mock": True})
    return hub


# ────────────────────────── IdleDetector 测试 ──────────────────────────


class TestIdleDetectorTrigger:
    """测试 IdleDetector 超时触发。"""

    def test_idle_detector_triggers_after_threshold(self):
        """验证 IdleDetector 在超时后返回 True。"""
        from agents.proactive import IdleDetector

        detector = IdleDetector(threshold_seconds=0.1)
        # 初始不闲置
        assert detector.is_idle() is False

        # 等待超过阈值
        time.sleep(0.15)
        assert detector.is_idle() is True
        assert detector.idle_duration() >= 0.1

    def test_idle_detector_ping_resets(self):
        """验证 ping() 重置闲置状态。"""
        from agents.proactive import IdleDetector

        detector = IdleDetector(threshold_seconds=0.1)
        time.sleep(0.15)
        assert detector.is_idle() is True

        detector.ping()
        assert detector.is_idle() is False

    def test_scheduler_detects_idle(self, mock_bridge_hub):
        """验证调度器检测到闲置并广播消息。"""
        from agents.proactive import IdleDetector

        # 创建短阈值的 detector
        detector = IdleDetector(threshold_seconds=0.05)

        # 模拟 hub
        with patch("app.backend.proactive_scheduler._get_bridge_hub", return_value=mock_bridge_hub), \
             patch("app.backend.proactive_scheduler._get_idle_detector", return_value=detector), \
             patch("app.backend.proactive_scheduler._get_task_reminder", return_value=MagicMock()), \
             patch("app.backend.proactive_scheduler._get_paper_alert", return_value=MagicMock()), \
             patch("app.backend.proactive_scheduler._maybe_run_daily_papers", new_callable=AsyncMock), \
             patch("app.backend.proactive_scheduler._CHECK_INTERVAL", 0.01):

            from app.backend.proactive_scheduler import run_c8_scheduler

            # 等待触发
            async def run_test():
                # 先让 detector 进入闲置状态
                await asyncio.sleep(0.1)
                # 运行一次调度循环
                task = asyncio.create_task(run_c8_scheduler())
                await asyncio.sleep(0.1)
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass

            asyncio.run(run_test())

            # 验证 broadcast 被调用
            assert mock_bridge_hub.broadcast.called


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

    def test_scheduler_triggers_due_tasks(self, mock_bridge_hub):
        """验证调度器检测到期任务并广播。"""
        from agents.proactive import Task, TaskReminder

        reminder = TaskReminder()
        now = time.time()
        task = Task(name="到期任务", due_at=now - 1, done=False, reminded=False)
        reminder.add(task)

        # 空的 idle detector
        idle_mock = MagicMock()
        idle_mock.is_idle.return_value = False

        # 空的 paper alert
        paper_mock = MagicMock()

        with patch("app.backend.proactive_scheduler._get_bridge_hub", return_value=mock_bridge_hub), \
             patch("app.backend.proactive_scheduler._get_idle_detector", return_value=idle_mock), \
             patch("app.backend.proactive_scheduler._get_task_reminder", return_value=reminder), \
             patch("app.backend.proactive_scheduler._get_paper_alert", return_value=paper_mock), \
             patch("app.backend.proactive_scheduler._maybe_run_daily_papers", new_callable=AsyncMock), \
             patch("app.backend.proactive_scheduler._CHECK_INTERVAL", 0.01):

            from app.backend.proactive_scheduler import run_c8_scheduler

            async def run_test():
                task = asyncio.create_task(run_c8_scheduler())
                await asyncio.sleep(0.1)
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass

            asyncio.run(run_test())

            # 验证 broadcast 被调用
            assert mock_bridge_hub.broadcast.called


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

    def test_scheduler_triggers_paper_alert(self, mock_bridge_hub):
        """验证调度器检测论文匹配并广播。"""
        from agents.proactive import PaperAlert

        alert = PaperAlert()
        alert.subscribe("alice", keywords=["transformer"])

        paper = {"title": "Transformer Tutorial", "authors": []}

        # 空的 idle detector
        idle_mock = MagicMock()
        idle_mock.is_idle.return_value = False

        # 空的 task reminder
        task_mock = MagicMock()
        task_mock.get_due.return_value = []

        # 直接设置模块级变量
        import app.backend.proactive_scheduler as c8_mod
        c8_mod._simulated_papers = [paper]

        with patch("app.backend.proactive_scheduler._get_bridge_hub", return_value=mock_bridge_hub), \
             patch("app.backend.proactive_scheduler._get_idle_detector", return_value=idle_mock), \
             patch("app.backend.proactive_scheduler._get_task_reminder", return_value=task_mock), \
             patch("app.backend.proactive_scheduler._get_paper_alert", return_value=alert), \
             patch("app.backend.proactive_scheduler._maybe_run_daily_papers", new_callable=AsyncMock), \
             patch("app.backend.proactive_scheduler._CHECK_INTERVAL", 0.01):

            from app.backend.proactive_scheduler import run_c8_scheduler

            async def run_test():
                task = asyncio.create_task(run_c8_scheduler())
                await asyncio.sleep(0.1)
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass

            asyncio.run(run_test())

            # 验证 broadcast 被调用
            assert mock_bridge_hub.broadcast.called


# ────────────────────────── Scheduler 生命周期测试 ──────────────────────────


class TestSchedulerLifecycle:
    """测试调度器生命周期。"""

    def test_scheduler_starts_and_stops(self):
        """验证调度器启动和停止不崩溃。"""
        import os

        # 临时禁用 scheduler
        original = os.environ.get("C8_SCHEDULER_ENABLED")
        os.environ["C8_SCHEDULER_ENABLED"] = "1"

        try:
            from app.backend.proactive_scheduler import run_c8_scheduler, _CHECK_INTERVAL

            async def run_test():
                task = asyncio.create_task(run_c8_scheduler())
                await asyncio.sleep(0.05)
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass

            # 不应抛出异常（隔离每日扫描，避免在单测中触碰真实 SQLite/后台线程）
            with patch("app.backend.proactive_scheduler._maybe_run_daily_papers", new_callable=AsyncMock):
                asyncio.run(run_test())
        finally:
            if original is not None:
                os.environ["C8_SCHEDULER_ENABLED"] = original
            else:
                os.environ.pop("C8_SCHEDULER_ENABLED", None)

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
