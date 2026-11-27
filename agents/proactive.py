"""agents.proactive — C8 主动能力 10 个模块 (C-071~C-080)。

包括:日报/周报/论文提醒/任务提醒/数据告警/会议简报/智能建议/
闲置检测/习惯学习/智能回顾。
"""
from __future__ import annotations

import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional
import logging
logger = logging.getLogger(__name__)


# ────────────────────────── C-071 日报 ──────────────────────────


@dataclass
class DailyReport:
    date: str
    items: List[str] = field(default_factory=list)
    summary: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {"date": self.date, "items": list(self.items), "summary": self.summary}


class DailyReportBuilder:
    """每日报告构建。"""

    def __init__(self) -> None:
        self._events: List[Dict[str, Any]] = []

    def add_event(self, event_type: str, description: str) -> None:
        self._events.append({
            "type": event_type, "description": description,
            "ts": time.time(),
        })

    def build(self, date: str) -> DailyReport:
        type_counter = Counter(e["type"] for e in self._events)
        items = [f"{e['type']}: {e['description']}" for e in self._events]
        summary = ", ".join(f"{k}={v}" for k, v in type_counter.most_common())
        return DailyReport(date=date, items=items, summary=summary)

    def clear(self) -> None:
        self._events.clear()


# ────────────────────────── C-072 周报 ──────────────────────────


class WeeklyReportBuilder:
    """周报:聚合 7 天数据。"""

    def __init__(self) -> None:
        self._daily: Dict[str, List[str]] = defaultdict(list)

    def add_day(self, date: str, items: List[str]) -> None:
        self._daily[date].extend(items)

    def build(self, week_start: str) -> Dict[str, Any]:
        all_items = []
        for day, items in sorted(self._daily.items()):
            all_items.extend(items)
        type_counter = Counter(
            item.split(":", 1)[0] if ":" in item else "other" for item in all_items
        )
        return {
            "week_start": week_start,
            "total_items": len(all_items),
            "days": len(self._daily),
            "by_type": dict(type_counter),
        }


# ────────────────────────── C-073 论文提醒 ──────────────────────────


class PaperAlert:
    """论文订阅提醒:用户关注关键词/作者,新论文命中则告警。"""

    def __init__(self) -> None:
        self._subscriptions: Dict[str, Dict[str, set]] = defaultdict(
            lambda: {"keywords": set(), "authors": set()}
        )

    def subscribe(self, user: str, keywords: List[str], authors: List[str] = None) -> None:
        self._subscriptions[user]["keywords"].update(k.lower() for k in keywords if k)
        self._subscriptions[user]["authors"].update(authors or [])

    def check_paper(self, user: str, paper: Dict[str, Any]) -> List[str]:
        """返回命中用户订阅的匹配项列表。"""
        subs = self._subscriptions[user]
        matched: List[str] = []
        title = paper.get("title", "").lower()
        for kw in subs["keywords"]:
            if kw and kw in title:
                matched.append(f"keyword:{kw}")
        for author in subs["authors"]:
            if author.lower() in (a.lower() for a in paper.get("authors", [])):
                matched.append(f"author:{author}")
        return matched


# ────────────────────────── C-074 任务提醒 ──────────────────────────


@dataclass
class Task:
    name: str
    due_at: float
    done: bool = False
    reminded: bool = False


class TaskReminder:
    """任务到期提醒。"""

    def __init__(self) -> None:
        self._tasks: List[Task] = []

    def add(self, task: Task) -> None:
        self._tasks.append(task)

    def get_due(self, now: Optional[float] = None) -> List[Task]:
        now = now or time.time()
        return [t for t in self._tasks if not t.done and t.due_at <= now and not t.reminded]

    def mark_reminded(self, task: Task) -> None:
        task.reminded = True

    def mark_done(self, task: Task) -> None:
        task.done = True


# ────────────────────────── C-075 数据告警 ──────────────────────────


class DataAlert:
    """数据阈值告警(指标超过阈值时触发)。"""

    def __init__(self) -> None:
        self._rules: List[Dict[str, Any]] = []

    def add_rule(self, metric: str, op: str, threshold: float, callback: Callable[[], None]) -> None:
        self._rules.append({
            "metric": metric, "op": op, "threshold": threshold, "callback": callback,
        })

    def evaluate(self, values: Dict[str, float]) -> List[str]:
        triggered: List[str] = []
        for rule in self._rules:
            v = values.get(rule["metric"])
            if v is None:
                continue
            op = rule["op"]
            threshold = rule["threshold"]
            if (op == ">" and v > threshold) or \
               (op == "<" and v < threshold) or \
               (op == "==" and v == threshold):
                try:
                    rule["callback"]()
                except Exception as _exc:
                    logger.debug("Ignored error in agents/proactive.py:163: %s", _exc)
                triggered.append(f"{rule['metric']}{op}{threshold}")
        return triggered


# ────────────────────────── C-076 会议简报 ──────────────────────────


@dataclass
class MeetingBrief:
    title: str
    agenda: List[str] = field(default_factory=list)
    related_docs: List[str] = field(default_factory=list)
    key_points: List[str] = field(default_factory=list)


class MeetingBriefBuilder:
    """根据议题和相关文档生成会议简报。"""

    def build(self, title: str, agenda: List[str], docs: List[str] = None) -> MeetingBrief:
        key_points = [f"议题 {i+1}: {a}" for i, a in enumerate(agenda)]
        return MeetingBrief(
            title=title,
            agenda=agenda,
            related_docs=docs or [],
            key_points=key_points,
        )


# ────────────────────────── C-077 智能建议 ──────────────────────────


class SmartSuggester:
    """基于上下文的智能建议(如:检测用户在做某事,主动给相关 skill)。"""

    RULES = [
        ("arxiv", "arxiv_search"),
        ("github", "github_search"),
        ("代码", "code_reproduce"),
        ("latex", "latex_compile"),
        ("翻译", "translation"),
    ]

    def suggest(self, context: str) -> List[str]:
        ctx = context.lower()
        suggestions = [skill for kw, skill in self.RULES if kw in ctx]
        return list(dict.fromkeys(suggestions))  # 去重保序


# ────────────────────────── C-078 闲置检测 ──────────────────────────


class IdleDetector:
    """检测用户闲置时长(超过阈值则触发节能/通知)。"""

    def __init__(self, threshold_seconds: float = 300.0) -> None:
        if threshold_seconds <= 0:
            raise ValueError("threshold must be > 0")
        self.threshold_seconds = threshold_seconds
        self._last_active = time.time()

    def ping(self) -> None:
        """用户活跃时调用。"""
        self._last_active = time.time()

    def is_idle(self) -> bool:
        return (time.time() - self._last_active) > self.threshold_seconds

    def idle_duration(self) -> float:
        return time.time() - self._last_active


# ────────────────────────── C-079 习惯学习 ──────────────────────────


class HabitLearner:
    """从用户行为中学习习惯(最常做的查询类型 + 时段)。"""

    def __init__(self) -> None:
        self._actions: List[Dict[str, Any]] = []

    def record(self, action_type: str) -> None:
        self._actions.append({"type": action_type, "hour": time.localtime().tm_hour})

    def frequent_actions(self, top_k: int = 3) -> List[tuple]:
        counter = Counter(a["type"] for a in self._actions)
        return counter.most_common(top_k)

    def peak_hours(self) -> List[int]:
        """返回最常活动的时段(小时)。"""
        hour_counter = Counter(a["hour"] for a in self._actions)
        return [h for h, _ in hour_counter.most_common(3)]


# ────────────────────────── C-080 智能回顾 ──────────────────────────


class SmartRecap:
    """会话/任务结束时的智能回顾(总结做了什么 + 接下来)。"""

    def recap(
        self,
        completed: List[str],
        in_progress: List[str] = None,
        suggested_next: List[str] = None,
    ) -> Dict[str, Any]:
        return {
            "completed": list(completed),
            "in_progress": list(in_progress or []),
            "suggested_next": list(suggested_next or []),
            "summary": f"已完成 {len(completed)} 项,进行中 {len(in_progress or [])} 项",
        }