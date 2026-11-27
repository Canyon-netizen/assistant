"""
Ratings - 评分与评论系统

提供 Skill 评分和评论功能。
"""

from typing import Dict, Any, List
from dataclasses import dataclass
from datetime import datetime
import uuid


@dataclass
class Rating:
    """评分"""
    rating_id: str
    skill_id: str
    user_id: str
    score: int
    comment: str
    created_at: float


class RatingService:
    """评分服务"""

    def __init__(self):
        self.ratings: Dict[str, List[Rating]] = {}

    def add_rating(self, skill_id: str, user_id: str, score: int, comment: str = "") -> Rating:
        """添加评分"""
        rating_id = str(uuid.uuid4())

        rating = Rating(
            rating_id=rating_id,
            skill_id=skill_id,
            user_id=user_id,
            score=min(5, max(1, score)),
            comment=comment,
            created_at=datetime.now().timestamp()
        )

        if skill_id not in self.ratings:
            self.ratings[skill_id] = []

        self.ratings[skill_id].append(rating)
        return rating

    def get_ratings(self, skill_id: str) -> List[Rating]:
        """获取评分列表"""
        return self.ratings.get(skill_id, [])

    def get_average_rating(self, skill_id: str) -> float:
        """获取平均评分"""
        ratings = self.ratings.get(skill_id, [])
        if not ratings:
            return 0.0
        return sum(r.score for r in ratings) / len(ratings)

    def get_rating_count(self, skill_id: str) -> int:
        """获取评分数量"""
        return len(self.ratings.get(skill_id, []))

    def has_rated(self, skill_id: str, user_id: str) -> bool:
        """检查用户是否已评分"""
        ratings = self.ratings.get(skill_id, [])
        return any(r.user_id == user_id for r in ratings)
