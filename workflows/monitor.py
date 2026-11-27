"""workflows.monitor — 执行监控 (C-070-1)。"""
from __future__ import annotations

import time
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class ExecutionMetric:
    workflow_name: str
    step_id: str
    started_at: float
    finished_at: float = 0.0
    status: str = "running"
    result: Any = None
    error: str = ""

    @property
    def elapsed_ms(self) -> float:
        end = self.finished_at or time.time()
        return (end - self.started_at) * 1000

    def to_dict(self) -> Dict[str, Any]:
        return {
            "workflow_name": self.workflow_name,
            "step_id": self.step_id,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "status": self.status,
            "elapsed_ms": self.elapsed_ms,
            "error": self.error,
        }


class WorkflowMonitor:
    """工作流执行监控(实时记录 + 历史查询 + 健康度评估)。"""

    def __init__(self) -> None:
        self._current: Dict[str, ExecutionMetric] = {}
        self._history: List[ExecutionMetric] = []
        self._stats = {
            "total_runs": 0,
            "success_runs": 0,
            "failed_runs": 0,
        }

    def step_started(self, workflow_name: str, step_id: str) -> None:
        key = f"{workflow_name}::{step_id}"
        metric = ExecutionMetric(
            workflow_name=workflow_name, step_id=step_id,
            started_at=time.time(),
        )
        self._current[key] = metric

    def step_completed(self, workflow_name: str, step_id: str, result: Any = None) -> None:
        key = f"{workflow_name}::{step_id}"
        metric = self._current.get(key)
        if metric is None:
            metric = ExecutionMetric(
                workflow_name=workflow_name, step_id=step_id,
                started_at=time.time(),
            )
            self._current[key] = metric
        metric.finished_at = time.time()
        metric.status = "ok"
        metric.result = result
        self._history.append(metric)

    def step_failed(self, workflow_name: str, step_id: str, error: str) -> None:
        key = f"{workflow_name}::{step_id}"
        metric = self._current.get(key)
        if metric is None:
            metric = ExecutionMetric(
                workflow_name=workflow_name, step_id=step_id,
                started_at=time.time(),
            )
            self._current[key] = metric
        metric.finished_at = time.time()
        metric.status = "failed"
        metric.error = error
        self._history.append(metric)

    def workflow_completed(self, workflow_name: str, success: bool) -> None:
        self._stats["total_runs"] += 1
        if success:
            self._stats["success_runs"] += 1
        else:
            self._stats["failed_runs"] += 1

    def get_running_steps(self, workflow_name: Optional[str] = None) -> List[Dict[str, Any]]:
        result = []
        for metric in self._current.values():
            if metric.finished_at > 0:
                continue
            if workflow_name and metric.workflow_name != workflow_name:
                continue
            result.append(metric.to_dict())
        return result

    def get_history(self, workflow_name: Optional[str] = None, limit: Optional[int] = None) -> List[Dict[str, Any]]:
        items = [
            m.to_dict() for m in self._history
            if workflow_name is None or m.workflow_name == workflow_name
        ]
        if limit is not None:
            items = items[-limit:]
        return items

    def get_stats(self) -> Dict[str, Any]:
        avg_elapsed = 0.0
        completed = [m for m in self._history if m.finished_at > 0]
        if completed:
            avg_elapsed = sum(m.elapsed_ms for m in completed) / len(completed)
        success_rate = (
            self._stats["success_runs"] / self._stats["total_runs"]
            if self._stats["total_runs"] > 0 else 0.0
        )
        return {
            **self._stats,
            "avg_step_elapsed_ms": avg_elapsed,
            "success_rate": success_rate,
            "total_steps_recorded": len(self._history),
        }

    def get_step_stats(self, step_id: str) -> Dict[str, Any]:
        relevant = [m for m in self._history if m.step_id == step_id]
        if not relevant:
            return {"count": 0}
        elapsed = [m.elapsed_ms for m in relevant if m.finished_at > 0]
        failures = sum(1 for m in relevant if m.status == "failed")
        return {
            "count": len(relevant),
            "failures": failures,
            "avg_elapsed_ms": sum(elapsed) / len(elapsed) if elapsed else 0,
            "max_elapsed_ms": max(elapsed) if elapsed else 0,
            "min_elapsed_ms": min(elapsed) if elapsed else 0,
        }

    def is_healthy(self, threshold: float = 0.5) -> bool:
        """成功率 >= threshold 视为健康。"""
        if self._stats["total_runs"] == 0:
            return True
        return self.get_stats()["success_rate"] >= threshold

    def clear(self) -> None:
        self._current.clear()
        self._history.clear()
        self._stats = {"total_runs": 0, "success_runs": 0, "failed_runs": 0}