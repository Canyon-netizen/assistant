"""
Public Market - 公开市场接口

提供公网市场的浏览和搜索功能（mock 模式）。
"""

from typing import Dict, Any, List, Optional
from dataclasses import dataclass, field
from datetime import datetime
import uuid


@dataclass
class PublicSkill:
    """公网 Skill"""
    skill_id: str
    name: str
    description: str
    author: str
    author_id: str
    yaml_content: str
    category: str
    tags: List[str] = field(default_factory=list)
    downloads: int = 0
    rating: float = 0.0
    ratings_count: int = 0
    created_at: float = 0
    updated_at: float = 0


class PublicMarket:
    """公网市场服务"""

    # 预置热门 Skills
    FEATURED_SKILLS = [
        {
            "name": "天气查询",
            "description": "查询全球城市天气",
            "category": "utility",
            "tags": ["天气", "实用", "API"],
            "yaml": """name: weather-query
version: 1.0.0
description: 查询天气
trigger:
  type: keyword
  pattern: 天气
response:
  type: template
  template: "天气查询功能"
"""
        },
        {
            "name": "翻译助手",
            "description": "多语言翻译",
            "category": "utility",
            "tags": ["翻译", "语言"],
            "yaml": """name: translator
version: 1.0.0
description: 翻译助手
trigger:
  type: keyword
  pattern: 翻译
response:
  type: template
  template: "翻译功能"
"""
        },
    ]

    def __init__(self):
        self.skills: Dict[str, PublicSkill] = {}
        self._load_featured()

    def _load_featured(self):
        """加载预置 Skills"""
        for i, data in enumerate(self.FEATURED_SKILLS):
            skill_id = f"featured_{i}"
            skill = PublicSkill(
                skill_id=skill_id,
                name=data["name"],
                description=data["description"],
                author="System",
                author_id="system",
                yaml_content=data["yaml"],
                category=data["category"],
                tags=data["tags"],
                downloads=100 + i * 50,
                rating=4.5,
                ratings_count=20,
                created_at=datetime.now().timestamp(),
                updated_at=datetime.now().timestamp()
            )
            self.skills[skill_id] = skill

    def browse(self, category: str = None, sort: str = "downloads") -> List[PublicSkill]:
        """浏览公网 Skills"""
        skills = list(self.skills.values())

        if category:
            skills = [s for s in skills if s.category == category]

        if sort == "downloads":
            skills.sort(key=lambda x: x.downloads, reverse=True)
        elif sort == "rating":
            skills.sort(key=lambda x: x.rating, reverse=True)
        elif sort == "newest":
            skills.sort(key=lambda x: x.created_at, reverse=True)

        return skills

    def search(self, query: str) -> List[PublicSkill]:
        """搜索公网 Skills"""
        query = query.lower()
        results = []

        for skill in self.skills.values():
            if (query in skill.name.lower() or
                query in skill.description.lower() or
                any(query in tag.lower() for tag in skill.tags)):
                results.append(skill)

        return results

    def get_by_id(self, skill_id: str) -> Optional[PublicSkill]:
        """获取 Skill"""
        return self.skills.get(skill_id)

    def get_categories(self) -> List[str]:
        """获取分类列表"""
        return list(set(s.category for s in self.skills.values()))
