"""
Privacy - 隐私级别

提供 Skill 隐私级别分类功能。
"""

from enum import Enum
from typing import Dict, Any, List


class PrivacyLevel(Enum):
    """隐私级别"""
    PUBLIC = "public"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class PrivacyService:
    """隐私服务"""

    PRIVACY_LABELS = {
        PrivacyLevel.PUBLIC: {
            "name": "公开",
            "icon": "🔓",
            "description": "不收集或访问任何个人数据",
            "color": "green"
        },
        PrivacyLevel.LOW: {
            "name": "低",
            "icon": "🔍",
            "description": "访问基本使用数据",
            "color": "blue"
        },
        PrivacyLevel.MEDIUM: {
            "name": "中",
            "icon": "⚠️",
            "description": "可能访问聊天记录等数据",
            "color": "orange"
        },
        PrivacyLevel.HIGH: {
            "name": "高",
            "icon": "🔒",
            "description": "访问敏感个人数据",
            "color": "red"
        }
    }

    def analyze(self, yaml_content: str) -> PrivacyLevel:
        """分析 Skill 的隐私级别"""
        content = yaml_content.lower()

        if 'memory' in content or 'history' in content:
            return PrivacyLevel.MEDIUM

        if 'database' in content or 'file' in content:
            return PrivacyLevel.HIGH

        if 'http' in content or 'api' in content:
            return PrivacyLevel.LOW

        return PrivacyLevel.PUBLIC

    def get_label(self, level: PrivacyLevel) -> Dict[str, Any]:
        """获取隐私标签"""
        return self.PRIVACY_LABELS.get(level, {})

    def get_all_levels(self) -> List[Dict[str, Any]]:
        """获取所有隐私级别"""
        return [
            {
                "level": level.value,
                **label
            } for level, label in self.PRIVACY_LABELS.items()
        ]
