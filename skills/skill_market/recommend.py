"""
Recommend - 推荐引擎

基于用户历史推荐 Skills。
"""

from typing import Dict, Any, List, Set
from collections import defaultdict


class RecommendationService:
    """推荐服务"""

    def __init__(self):
        self.user_skills: Dict[str, Set[str]] = defaultdict(set)
        self.skill_tags: Dict[str, List[str]] = {}

    def record_install(self, user_id: str, skill_id: str):
        """记录安装"""
        self.user_skills[user_id].add(skill_id)

    def register_skill_tags(self, skill_id: str, tags: List[str]):
        """注册 Skill 标签"""
        self.skill_tags[skill_id] = tags

    def get_recommendations(self, user_id: str, limit: int = 10) -> List[str]:
        """获取推荐"""
        user_installed = self.user_skills.get(user_id, set())

        user_tags = set()
        for skill_id in user_installed:
            if skill_id in self.skill_tags:
                user_tags.update(self.skill_tags[skill_id])

        recommendations = []
        for skill_id, tags in self.skill_tags.items():
            if skill_id not in user_installed:
                if any(t in user_tags for t in tags):
                    recommendations.append(skill_id)

        return recommendations[:limit]

    def get_popular_skills(self, limit: int = 10) -> List[str]:
        """获取热门 Skills（基于安装量）"""
        skill_counts = []
        for user_id, skills in self.user_skills.items():
            for skill_id in skills:
                skill_counts.append(skill_id)

        from collections import Counter
        counter = Counter(skill_counts)
        return [s for s, _ in counter.most_common(limit)]
