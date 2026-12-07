"""对话执行步骤记录器：为统一调用链折叠树提供结构化 SSE 与落盘数据。"""
from __future__ import annotations

import time
from typing import Any, Dict, List, Optional


class ExecutionTraceRecorder:
    """记录单轮对话管线中的关键步骤（本地检索、联网检索、技能、工作流）。"""

    def __init__(self) -> None:
        self._steps: Dict[str, Dict[str, Any]] = {}
        self._order: List[str] = []
        self._started_at: Dict[str, float] = {}

    def start(self, step_id: str, kind: str, label: str, detail: str = "") -> Dict[str, Any]:
        self._started_at[step_id] = time.monotonic()
        if step_id not in self._steps:
            self._order.append(step_id)
        step = {
            "id": step_id,
            "kind": kind,
            "label": label,
            "detail": str(detail or "")[:180],
            "status": "running",
            "summary": "",
            "duration_ms": None,
            "hint": "",
        }
        self._steps[step_id] = step
        return {"type": "execution_step", **step}

    def finish(
        self,
        step_id: str,
        *,
        kind: Optional[str] = None,
        label: Optional[str] = None,
        status: str = "ok",
        summary: str = "",
        detail: Optional[str] = None,
        duration_ms: Optional[int] = None,
        hint: str = "",
    ) -> Dict[str, Any]:
        existing = self._steps.get(step_id)
        if existing is None:
            self._order.append(step_id)
            existing = {
                "id": step_id,
                "kind": kind or "step",
                "label": label or step_id,
                "detail": "",
                "status": status,
                "summary": "",
                "duration_ms": None,
                "hint": "",
            }
            self._steps[step_id] = existing

        if kind is not None:
            existing["kind"] = kind
        if label is not None:
            existing["label"] = label
        if detail is not None:
            existing["detail"] = str(detail)[:180]
        existing["status"] = status
        existing["summary"] = str(summary or "")[:300]
        existing["hint"] = str(hint or "")[:240]

        if duration_ms is not None:
            existing["duration_ms"] = max(0, int(duration_ms))
        elif step_id in self._started_at:
            existing["duration_ms"] = max(0, round((time.monotonic() - self._started_at[step_id]) * 1000))
        return {"type": "execution_step", **existing}

    def to_list(self) -> List[Dict[str, Any]]:
        """返回需落盘的步骤列表（过滤未实际执行的空壳步骤）。"""
        return [dict(self._steps[k]) for k in self._order if k in self._steps]
