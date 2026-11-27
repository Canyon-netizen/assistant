"""
Stats - 使用统计 Dashboard

提供 Skill 使用统计功能。
"""

from typing import Dict, Any, List
from dataclasses import dataclass
from datetime import datetime


@dataclass
class SkillStats:
    """Skill 统计"""
    skill_id: str
    views: int = 0
    downloads: int = 0
    ratings: int = 0
    avg_rating: float = 0.0


class AnalyticsService:
    """统计分析服务"""

    def __init__(self):
        self.stats: Dict[str, SkillStats] = {}

    def record_view(self, skill_id: str):
        """记录浏览"""
        if skill_id not in self.stats:
            self.stats[skill_id] = SkillStats(skill_id)
        self.stats[skill_id].views += 1

    def record_download(self, skill_id: str):
        """记录下载"""
        if skill_id not in self.stats:
            self.stats[skill_id] = SkillStats(skill_id)
        self.stats[skill_id].downloads += 1

    def record_rating(self, skill_id: str, rating: float):
        """记录评分"""
        if skill_id not in self.stats:
            self.stats[skill_id] = SkillStats(skill_id)

        stats = self.stats[skill_id]
        old_count = stats.ratings
        old_avg = stats.avg_rating

        new_count = old_count + 1
        new_avg = (old_avg * old_count + rating) / new_count

        stats.ratings = new_count
        stats.avg_rating = new_avg

    def get_stats(self, skill_id: str) -> Dict[str, Any]:
        """获取统计"""
        stats = self.stats.get(skill_id, SkillStats(skill_id))
        return {
            "skill_id": stats.skill_id,
            "views": stats.views,
            "downloads": stats.downloads,
            "ratings": stats.ratings,
            "avg_rating": round(stats.avg_rating, 2)
        }

    def get_dashboard(self, user_id: str = "") -> Dict[str, Any]:
        """获取仪表盘数据"""
        return {
            "total_skills": len(self.stats),
            "total_downloads": sum(s.downloads for s in self.stats.values()),
            "total_views": sum(s.views for s in self.stats.values()),
            "skills": [self.get_stats(s.skill_id) for s in self.stats.values()]
        }
