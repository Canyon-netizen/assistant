"""工作流执行历史记录。

用于记录和回放工作流的执行历史。
"""
from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from workflow_editor.executor import ExecutionContext, ExecutionStatus

HISTORY_DIR = Path(__file__).resolve().parents[2] / "data" / "workflow_history"
HISTORY_DIR.mkdir(parents=True, exist_ok=True)


@dataclass
class HistoryEntry:
    """执行历史条目。"""
    execution_id: str
    workflow_id: str
    workflow_name: str
    status: str
    start_time: float
    end_time: Optional[float] = None
    node_results: Dict[str, Any] = field(default_factory=dict)
    node_errors: Dict[str, str] = field(default_factory=dict)
    context: Dict[str, Any] = field(default_factory=dict)
    metadata: Dict[str, Any] = field(default_factory=dict)


class ExecutionHistory:
    """工作流执行历史管理器。"""

    def __init__(self, history_dir: Path = HISTORY_DIR):
        self.history_dir = history_dir
        self.history_dir.mkdir(parents=True, exist_ok=True)

    def save(self, ctx: ExecutionContext) -> str:
        """保存执行上下文到历史记录。"""
        entry = HistoryEntry(
            execution_id=ctx.execution_id,
            workflow_id=ctx.workflow_id,
            workflow_name=ctx.workflow.name,
            status=ctx.status.value if isinstance(ctx.status, ExecutionStatus) else ctx.status,
            start_time=ctx.start_time or time.time(),
            end_time=ctx.end_time,
            node_results=ctx.node_results,
            node_errors=ctx.node_errors,
            context=ctx.metadata,
        )

        path = self.history_dir / f"{entry.execution_id}.json"
        path.write_text(
            json.dumps({
                "execution_id": entry.execution_id,
                "workflow_id": entry.workflow_id,
                "workflow_name": entry.workflow_name,
                "status": entry.status,
                "start_time": entry.start_time,
                "end_time": entry.end_time,
                "node_results": entry.node_results,
                "node_errors": entry.node_errors,
                "context": entry.context,
                "metadata": entry.metadata,
            }, ensure_ascii=False, indent=2),
            encoding="utf-8"
        )
        return entry.execution_id

    def load(self, execution_id: str) -> Optional[HistoryEntry]:
        """加载指定执行的历史记录。"""
        path = self.history_dir / f"{execution_id}.json"
        if not path.exists():
            return None

        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return HistoryEntry(
                execution_id=data["execution_id"],
                workflow_id=data["workflow_id"],
                workflow_name=data["workflow_name"],
                status=data["status"],
                start_time=data["start_time"],
                end_time=data.get("end_time"),
                node_results=data.get("node_results", {}),
                node_errors=data.get("node_errors", {}),
                context=data.get("context", {}),
                metadata=data.get("metadata", {}),
            )
        except (json.JSONDecodeError, KeyError):
            return None

    def list(self, workflow_id: Optional[str] = None,
             limit: int = 100) -> List[HistoryEntry]:
        """列出历史记录。"""
        entries = []
        for path in sorted(self.history_dir.glob("*.json"), reverse=True):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if workflow_id and data.get("workflow_id") != workflow_id:
                    continue
                entries.append(HistoryEntry(
                    execution_id=data["execution_id"],
                    workflow_id=data["workflow_id"],
                    workflow_name=data["workflow_name"],
                    status=data["status"],
                    start_time=data["start_time"],
                    end_time=data.get("end_time"),
                    node_results=data.get("node_results", {}),
                    node_errors=data.get("node_errors", {}),
                    context=data.get("context", {}),
                    metadata=data.get("metadata", {}),
                ))
            except (json.JSONDecodeError, KeyError):
                continue
            if len(entries) >= limit:
                break
        return entries

    def delete(self, execution_id: str) -> bool:
        """删除历史记录。"""
        path = self.history_dir / f"{execution_id}.json"
        if path.exists():
            path.unlink()
            return True
        return False

    def clear(self, workflow_id: Optional[str] = None) -> int:
        """清空历史记录。"""
        count = 0
        for path in self.history_dir.glob("*.json"):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if workflow_id and data.get("workflow_id") != workflow_id:
                    continue
                path.unlink()
                count += 1
            except (json.JSONDecodeError, KeyError):
                continue
        return count


# 全局单例
execution_history = ExecutionHistory()
