"""Skill 调用监控模块。

功能：
- 记录 skill 调用的名称、时间戳、延迟、成功率、错误信息
- 统计调用次数、平均延迟、失败率
- 支持按调用次数/延迟排序查询
- 线程安全

Usage:
    from telemetry.skill_monitor import get_skill_monitor, SkillCallRecord

    monitor = get_skill_monitor()
    monitor.record("arxiv_search", 150, True)
    monitor.record("pdf_parser", 2000, False, "File not found")

    stats = monitor.get_stats("arxiv_search")
    top = monitor.get_top_skills(5)
    slowest = monitor.get_slowest_skills(5)
    failure_rate = monitor.get_failure_rate()
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional
import logging
logger = logging.getLogger(__name__)


@dataclass
class SkillCallRecord:
    """单次 skill 调用的记录。"""
    skill_name: str
    timestamp: float  # Unix 时间戳
    latency_ms: float
    success: bool
    error: Optional[str] = None


class SkillMonitor:
    """Skill 调用监控器。"""

    def __init__(self, max_records: int = 10000):
        """初始化监控器。

        Args:
            max_records: 最大保留记录数（超过时删除最旧的）
        """
        self._records: List[SkillCallRecord] = []
        self._lock = threading.Lock()
        self._max_records = max_records
        # 快速统计缓存（按 skill name）
        self._stats_cache: Dict[str, Dict[str, Any]] = {}
        self._cache_dirty = True

    def record(
        self,
        name: str,
        latency: float,
        success: bool,
        error: Optional[str] = None,
    ) -> None:
        """记录一次 skill 调用。

        优雅降级：记录失败不影响业务。

        Args:
            name: skill 名称
            latency: 延迟（毫秒）
            success: 是否成功
            error: 错误信息（可选）
        """
        try:
            # 截断错误信息
            error_str = str(error)[:200] if error else None

            record = SkillCallRecord(
                skill_name=name,
                timestamp=time.time(),
                latency_ms=latency,
                success=success,
                error=error_str,
            )

            with self._lock:
                self._records.append(record)
                self._cache_dirty = True

                # 超过上限时删除最旧的记录
                if len(self._records) > self._max_records:
                    self._records = self._records[-self._max_records :]
        except Exception as _exc:
            # 监控失败不应影响业务
            logger.debug("Ignored error in telemetry/skill_monitor.py:92: %s", _exc)

    def get_stats(self, name: str) -> Dict[str, Any]:
        """获取单个 skill 的统计信息。

        Args:
            name: skill 名称

        Returns:
            {calls, avg_ms, success_rate, last_error}
        """
        with self._lock:
            records = [r for r in self._records if r.skill_name == name]

        if not records:
            return {
                "calls": 0,
                "avg_ms": 0.0,
                "success_rate": 0.0,
                "last_error": None,
            }

        calls = len(records)
        avg_ms = sum(r.latency_ms for r in records) / calls
        success_count = sum(1 for r in records if r.success)
        success_rate = success_count / calls

        # 找到最近的错误
        last_error = None
        for r in reversed(records):
            if not r.success and r.error:
                last_error = r.error
                break

        return {
            "calls": calls,
            "avg_ms": round(avg_ms, 2),
            "success_rate": round(success_rate, 4),
            "last_error": last_error,
        }

    def get_top_skills(self, limit: int = 10) -> List[Dict[str, Any]]:
        """获取调用次数最多的 skills。

        Args:
            limit: 返回数量

        Returns:
            [{name, calls, avg_ms, success_rate}, ...]
        """
        with self._lock:
            skill_names = set(r.skill_name for r in self._records)

        result = []
        for name in skill_names:
            stats = self.get_stats(name)
            result.append({
                "name": name,
                "calls": stats["calls"],
                "avg_ms": stats["avg_ms"],
                "success_rate": stats["success_rate"],
            })

        result.sort(key=lambda x: x["calls"], reverse=True)
        return result[:limit]

    def get_slowest_skills(self, limit: int = 10) -> List[Dict[str, Any]]:
        """获取平均延迟最高的 skills。

        Args:
            limit: 返回数量

        Returns:
            [{name, calls, avg_ms, success_rate}, ...]
        """
        with self._lock:
            skill_names = set(r.skill_name for r in self._records)

        result = []
        for name in skill_names:
            stats = self.get_stats(name)
            if stats["calls"] > 0:
                result.append({
                    "name": name,
                    "calls": stats["calls"],
                    "avg_ms": stats["avg_ms"],
                    "success_rate": stats["success_rate"],
                })

        result.sort(key=lambda x: x["avg_ms"], reverse=True)
        return result[:limit]

    def get_failure_rate(self) -> float:
        """获取整体失败率。

        Returns:
            失败率 (0.0 - 1.0)
        """
        with self._lock:
            if not self._records:
                return 0.0

            failures = sum(1 for r in self._records if not r.success)
            return round(failures / len(self._records), 4)

    def get_overview(self) -> Dict[str, Any]:
        """获取整体概览。

        Returns:
            {total_calls, unique_skills, failure_rate, avg_latency_ms}
        """
        with self._lock:
            total_calls = len(self._records)
            unique_skills = len(set(r.skill_name for r in self._records))

            if not self._records:
                return {
                    "total_calls": 0,
                    "unique_skills": 0,
                    "failure_rate": 0.0,
                    "avg_latency_ms": 0.0,
                }

            failures = sum(1 for r in self._records if not r.success)
            total_latency = sum(r.latency_ms for r in self._records)

            return {
                "total_calls": total_calls,
                "unique_skills": unique_skills,
                "failure_rate": round(failures / total_calls, 4),
                "avg_latency_ms": round(total_latency / total_calls, 2),
            }

    def clear(self) -> None:
        """清空所有记录（测试用）。"""
        with self._lock:
            self._records.clear()
            self._cache_dirty = True


# ────────── 全局单例 ─────────-

_global_monitor: Optional[SkillMonitor] = None
_monitor_lock = threading.Lock()


def get_skill_monitor() -> SkillMonitor:
    """获取全局 SkillMonitor 单例。"""
    global _global_monitor
    if _global_monitor is None:
        with _monitor_lock:
            if _global_monitor is None:
                _global_monitor = SkillMonitor()
    return _global_monitor


__all__ = ["SkillMonitor", "SkillCallRecord", "get_skill_monitor"]
