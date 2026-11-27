"""
Team Market - 团队共享市场

团队内 Skill 共享功能。
"""

from typing import Dict, Any, List, Optional
from dataclasses import dataclass, field
from datetime import datetime
import uuid


@dataclass
class TeamSkill:
    """团队 Skill"""
    skill_id: str
    name: str
    description: str
    owner_id: str
    team_id: str
    yaml_content: str
    category: str
    tags: List[str] = field(default_factory=list)
    downloads: int = 0
    rating: float = 0.0
    created_at: float = 0
    updated_at: float = 0
    is_public: bool = False


class TeamMarket:
    """团队市场服务"""

    def __init__(self):
        self.skills: Dict[str, TeamSkill] = {}

    def publish(self, skill_data: Dict[str, Any], owner_id: str, team_id: str) -> TeamSkill:
        """发布 Skill 到团队市场"""
        skill_id = str(uuid.uuid4())

        skill = TeamSkill(
            skill_id=skill_id,
            name=skill_data.get('name', ''),
            description=skill_data.get('description', ''),
            owner_id=owner_id,
            team_id=team_id,
            yaml_content=skill_data.get('yaml_content', ''),
            category=skill_data.get('category', 'general'),
            tags=skill_data.get('tags', []),
            created_at=datetime.now().timestamp(),
            updated_at=datetime.now().timestamp(),
            is_public=skill_data.get('is_public', True)
        )

        self.skills[skill_id] = skill
        return skill

    def get_team_skills(self, team_id: str, category: str = None) -> List[TeamSkill]:
        """获取团队的所有 Skill"""
        skills = [s for s in self.skills.values() if s.team_id == team_id]

        if category:
            skills = [s for s in skills if s.category == category]

        return sorted(skills, key=lambda x: x.downloads, reverse=True)

    def search(self, team_id: str, query: str) -> List[TeamSkill]:
        """搜索团队 Skill"""
        skills = self.get_team_skills(team_id)
        query = query.lower()

        results = []
        for skill in skills:
            if (query in skill.name.lower() or
                query in skill.description.lower() or
                any(query in tag.lower() for tag in skill.tags)):
                results.append(skill)

        return results

    def get_by_id(self, skill_id: str) -> Optional[TeamSkill]:
        """获取 Skill"""
        return self.skills.get(skill_id)

    def download(self, skill_id: str, user_id: str) -> Optional[TeamSkill]:
        """下载/安装团队 Skill"""
        if skill_id not in self.skills:
            return None

        skill = self.skills[skill_id]
        skill.downloads += 1

        return skill

    def rate(self, skill_id: str, user_id: str, rating: float) -> bool:
        """评分"""
        if skill_id not in self.skills:
            return False

        skill = self.skills[skill_id]

        if skill.rating > 0:
            skill.rating = (skill.rating + rating) / 2
        else:
            skill.rating = rating

        return True

    def update(self, skill_id: str, skill_data: Dict[str, Any]) -> bool:
        """更新 Skill"""
        if skill_id not in self.skills:
            return False

        skill = self.skills[skill_id]
        skill.name = skill_data.get('name', skill.name)
        skill.description = skill_data.get('description', skill.description)
        skill.category = skill_data.get('category', skill.category)
        skill.tags = skill_data.get('tags', skill.tags)
        skill.yaml_content = skill_data.get('yaml_content', skill.yaml_content)
        skill.updated_at = datetime.now().timestamp()

        return True

    def delete(self, skill_id: str) -> bool:
        """删除 Skill"""
        if skill_id in self.skills:
            del self.skills[skill_id]
            return True
        return False
