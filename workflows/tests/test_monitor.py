"""Tests for workflows.monitor — Execution monitor (C-070-1)."""
from __future__ import annotations

import time
import pytest

from workflows.monitor import ExecutionMetric, WorkflowMonitor


class TestExecutionMetric:
    def test_elapsed_ms_property(self):
        m = ExecutionMetric(workflow_name="w", step_id="s", started_at=time.time() - 1.0)
        # elapsed 约 1000ms(允许一点延迟)
        assert 900 <= m.elapsed_ms <= 2000

    def test_to_dict(self):
        m = ExecutionMetric(workflow_name="w", step_id="s", started_at=1.0, finished_at=2.0, status="ok")
        d = m.to_dict()
        assert d["workflow_name"] == "w"
        assert d["status"] == "ok"


class TestWorkflowMonitor:
    def test_step_started_creates_metric(self):
        m = WorkflowMonitor()
        m.step_started("wf", "step1")
        assert len(m.get_running_steps()) == 1

    def test_step_completed_moves_to_history(self):
        m = WorkflowMonitor()
        m.step_started("wf", "step1")
        m.step_completed("wf", "step1", result="ok")
        assert len(m.get_running_steps()) == 0
        assert len(m.get_history()) == 1

    def test_step_failed_records_error(self):
        m = WorkflowMonitor()
        m.step_failed("wf", "step1", error="boom")
        history = m.get_history()
        assert history[0]["status"] == "failed"
        assert history[0]["error"] == "boom"

    def test_workflow_completed_updates_stats(self):
        m = WorkflowMonitor()
        m.workflow_completed("wf1", success=True)
        m.workflow_completed("wf2", success=False)
        stats = m.get_stats()
        assert stats["total_runs"] == 2
        assert stats["success_runs"] == 1
        assert stats["failed_runs"] == 1
        assert stats["success_rate"] == 0.5

    def test_get_running_steps_filtered_by_workflow(self):
        m = WorkflowMonitor()
        m.step_started("wf1", "s1")
        m.step_started("wf2", "s2")
        assert len(m.get_running_steps("wf1")) == 1

    def test_get_history_with_limit(self):
        m = WorkflowMonitor()
        for i in range(5):
            m.step_started("wf", f"s{i}")
            m.step_completed("wf", f"s{i}")
        history = m.get_history(limit=3)
        assert len(history) == 3

    def test_get_history_filtered_by_workflow(self):
        m = WorkflowMonitor()
        m.step_started("wf1", "s1")
        m.step_completed("wf1", "s1")
        m.step_started("wf2", "s2")
        m.step_completed("wf2", "s2")
        assert len(m.get_history("wf1")) == 1

    def test_get_step_stats(self):
        m = WorkflowMonitor()
        m.step_started("wf", "step1")
        m.step_completed("wf", "step1")
        m.step_started("wf", "step1")
        m.step_completed("wf", "step1")
        stats = m.get_step_stats("step1")
        assert stats["count"] == 2
        assert stats["avg_elapsed_ms"] >= 0

    def test_get_step_stats_unknown(self):
        m = WorkflowMonitor()
        stats = m.get_step_stats("nonexistent")
        assert stats["count"] == 0

    def test_is_healthy_with_no_runs(self):
        m = WorkflowMonitor()
        assert m.is_healthy() is True

    def test_is_healthy_below_threshold(self):
        m = WorkflowMonitor()
        for _ in range(5):
            m.workflow_completed("wf", success=False)
        # 成功率 0 < threshold 0.5 → 不健康
        assert m.is_healthy(threshold=0.5) is False

    def test_is_healthy_above_threshold(self):
        m = WorkflowMonitor()
        for _ in range(9):
            m.workflow_completed("wf", success=True)
        m.workflow_completed("wf", success=False)
        # 9/10 = 0.9 > 0.5
        assert m.is_healthy(threshold=0.5) is True

    def test_clear(self):
        m = WorkflowMonitor()
        m.step_started("wf", "s1")
        m.workflow_completed("wf", True)
        m.clear()
        assert m.get_running_steps() == []
        assert m.get_history() == []
        assert m.get_stats()["total_runs"] == 0


class TestIntegrationSmoke:
    def test_full_workflow_monitoring(self):
        """完整工作流监控:多步骤 + 成功/失败。"""
        m = WorkflowMonitor()
        # 3 个步骤:2 成功 + 1 失败
        for step in ["search", "summarize", "translate"]:
            m.step_started("daily_digest", step)
            time.sleep(0.001)
            if step == "translate":
                m.step_failed("daily_digest", step, error="API 挂了")
            else:
                m.step_completed("daily_digest", step, result=f"{step}-ok")
        m.workflow_completed("daily_digest", success=False)

        stats = m.get_stats()
        assert stats["total_runs"] == 1
        assert stats["failed_runs"] == 1
        history = m.get_history()
        assert len(history) == 3
        # step1 stats
        step_stats = m.get_step_stats("search")
        assert step_stats["count"] == 1