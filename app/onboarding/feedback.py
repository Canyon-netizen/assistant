"""app.onboarding.feedback — 首次使用反馈收集。

在关键节点收集用户反馈，用于产品改进。
数据本地存储，不上传云端。
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.paths import data_root

APP_ROOT = Path(__file__).resolve().parents[2]
STATE_FILE = data_root() / "onboarding_feedback.json"


class FeedbackType(str):
    """反馈类型。"""
    ONBOARDING_COMPLETE = "onboarding_complete"     # 引导完成反馈
    FIRST_QUESTION = "first_question"               # 首次提问反馈
    CITATION_USEFUL = "citation_useful"             # 引用是否有帮助
    SEARCH_RESULT = "search_result"                  # 检索结果反馈
    GENERAL = "general"                              # 通用反馈


class Rating(int):
    """评分常量。"""
    VERY_SATISFIED = 5
    SATISFIED = 4
    NEUTRAL = 3
    DISSATISFIED = 2
    VERY_DISSATISFIED = 1


class FeedbackCollector:
    """反馈收集器。"""

    def __init__(self) -> None:
        self._data: Dict[str, Any] = self._load()

    def _load(self) -> Dict[str, Any]:
        """加载历史反馈。"""
        try:
            if STATE_FILE.exists():
                data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
                if isinstance(data, dict) and isinstance(data.get("feedbacks"), list):
                    return data
        except (OSError, json.JSONDecodeError, ValueError):
            pass
        return {"feedbacks": []}

    def _save(self) -> None:
        """保存反馈。"""
        try:
            STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
            STATE_FILE.write_text(
                json.dumps(self._data, ensure_ascii=False, indent=2),
                encoding="utf-8"
            )
        except Exception as e:
            print(f"[feedback] 保存失败: {e}")

    # ── 收集反馈 ──

    def add(
        self,
        feedback_type: str,
        rating: Optional[int] = None,
        comment: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """添加一条反馈。"""
        # 防御性校验
        if rating is not None:
            if not isinstance(rating, int) or rating < 1 or rating > 5:
                raise ValueError("rating must be 1-5")

        feedback = {
            "type": feedback_type,
            "timestamp": time.time(),
            "rating": rating,
            "comment": (comment.strip() if comment else None),
            "metadata": metadata or {},
        }

        self._data.setdefault("feedbacks", []).append(feedback)
        self._save()

        return {"status": "ok", "feedback": feedback}

    def add_onboarding_feedback(
        self,
        rating: int,
        comment: Optional[str] = None,
        would_recommend: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """添加引导完成反馈。"""
        return self.add(
            feedback_type=FeedbackType.ONBOARDING_COMPLETE,
            rating=rating,
            comment=comment,
            metadata={"would_recommend": would_recommend} if would_recommend is not None else None,
        )

    def add_citation_feedback(
        self,
        useful: bool,
        comment: Optional[str] = None,
    ) -> Dict[str, Any]:
        """添加引用有用性反馈。"""
        return self.add(
            feedback_type=FeedbackType.CITATION_USEFUL,
            rating=5 if useful else 1,
            comment=comment,
        )

    # ── 查询 ──

    def get_by_type(self, feedback_type: str) -> List[Dict[str, Any]]:
        """获取指定类型的反馈。"""
        return [
            f for f in self._data.get("feedbacks", [])
            if f.get("type") == feedback_type
        ]

    def get_recent(self, limit: int = 10) -> List[Dict[str, Any]]:
        """获取最近的反馈。"""
        feedbacks = self._data.get("feedbacks", [])
        return sorted(feedbacks, key=lambda x: x.get("timestamp", 0), reverse=True)[:limit]

    def get_average_rating(self, feedback_type: Optional[str] = None) -> Optional[float]:
        """计算平均评分。"""
        feedbacks = self._data.get("feedbacks", [])
        if feedback_type:
            feedbacks = [f for f in feedbacks if f.get("type") == feedback_type]

        ratings = [f.get("rating") for f in feedbacks if f.get("rating") is not None]
        if not ratings:
            return None
        return sum(ratings) / len(ratings)

    def get_stats(self) -> Dict[str, Any]:
        """获取反馈统计。"""
        feedbacks = self._data.get("feedbacks", [])

        # 按类型统计
        by_type: Dict[str, int] = {}
        for f in feedbacks:
            t = f.get("type", "unknown")
            by_type[t] = by_type.get(t, 0) + 1

        # 评分统计
        ratings = [f.get("rating") for f in feedbacks if f.get("rating") is not None]

        return {
            "total_count": len(feedbacks),
            "by_type": by_type,
            "average_rating": sum(ratings) / len(ratings) if ratings else None,
            "rating_distribution": {
                str(i): ratings.count(i) for i in range(1, 6)
            } if ratings else {},
        }

    # ── 管理 ──

    def clear(self) -> None:
        """清除所有反馈（调试用）。"""
        self._data = {"feedbacks": []}
        self._save()


# ────────────────────────── 模块级便捷函数 ──────────────────────────

_COLLECTOR: Optional[FeedbackCollector] = None


def get_collector() -> FeedbackCollector:
    """获取收集器单例。"""
    global _COLLECTOR
    if _COLLECTOR is None:
        _COLLECTOR = FeedbackCollector()
    return _COLLECTOR


def collect_feedback(
    feedback_type: str,
    rating: Optional[int] = None,
    comment: Optional[str] = None,
    metadata: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """便捷函数：收集反馈。"""
    collector = get_collector()
    return collector.add(feedback_type, rating, comment, metadata)
