"""
Browse - 分类浏览

提供按分类浏览 Skills 功能。
"""

from typing import Dict, Any, List


class CategoryService:
    """分类服务"""

    CATEGORIES = {
        "utility": {"name": "实用工具", "icon": "🛠️", "description": "日常实用工具"},
        "ai": {"name": "AI 助手", "icon": "🤖", "description": "AI 智能功能"},
        "productivity": {"name": "效率提升", "icon": "⚡", "description": "提高工作效率"},
        "entertainment": {"name": "娱乐", "icon": "🎮", "description": "娱乐休闲"},
        "information": {"name": "资讯", "icon": "📰", "description": "信息查询"},
        "finance": {"name": "金融", "icon": "💰", "description": "金融相关"},
        "developer": {"name": "开发者", "icon": "💻", "description": "开发工具"},
    }

    def get_all(self) -> List[Dict]:
        """获取所有分类"""
        return [
            {"id": k, **v} for k, v in self.CATEGORIES.items()
        ]

    def get_by_id(self, category_id: str) -> Dict:
        """获取分类"""
        return self.CATEGORIES.get(category_id)

    def get_category_name(self, category_id: str) -> str:
        """获取分类名称"""
        cat = self.CATEGORIES.get(category_id)
        return cat["name"] if cat else category_id
