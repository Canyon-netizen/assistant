"""
Permissions - Skill 权限管理

实现权限请求、审批工作流。
"""

from enum import Enum
from typing import Dict, Any, List, Optional
from dataclasses import dataclass, field
from datetime import datetime
import uuid


class PermissionType(Enum):
    """权限类型"""
    NETWORK = "network"
    FILE_READ = "file_read"
    FILE_WRITE = "file_write"
    EXECUTE_CODE = "execute_code"
    DATABASE = "database"
    API_ACCESS = "api_access"


class PermissionStatus(Enum):
    """权限状态"""
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    REVOKED = "revoked"


@dataclass
class Permission:
    """权限信息"""
    permission_id: str
    skill_id: str
    permission_type: PermissionType
    requested_at: float
    requested_by: str
    reason: str
    status: PermissionStatus = PermissionStatus.PENDING
    reviewed_at: Optional[float] = None
    reviewed_by: Optional[str] = None
    review_comment: Optional[str] = None


class PermissionManager:
    """权限管理器"""

    PERMISSION_DEFINITIONS = {
        PermissionType.NETWORK: {
            "name": "网络访问",
            "description": "允许 Skill 发起 HTTP 请求访问外部服务",
            "risk": "中",
            "requires_approval": True
        },
        PermissionType.FILE_READ: {
            "name": "文件读取",
            "description": "允许 Skill 读取指定目录下的文件",
            "risk": "中",
            "requires_approval": True
        },
        PermissionType.FILE_WRITE: {
            "name": "文件写入",
            "description": "允许 Skill 写入文件到指定目录",
            "risk": "高",
            "requires_approval": True
        },
        PermissionType.EXECUTE_CODE: {
            "name": "代码执行",
            "description": "允许 Skill 执行自定义代码",
            "risk": "高",
            "requires_approval": True
        },
        PermissionType.DATABASE: {
            "name": "数据库访问",
            "description": "允许 Skill 访问数据库",
            "risk": "高",
            "requires_approval": True
        },
        PermissionType.API_ACCESS: {
            "name": "API 访问",
            "description": "允许 Skill 访问特定 API",
            "risk": "中",
            "requires_approval": True
        },
    }

    def __init__(self):
        self.permissions: Dict[str, Permission] = {}

    def request_permission(self, skill_id: str, permission_type: PermissionType,
                          requested_by: str, reason: str) -> Permission:
        """申请权限"""
        permission_id = str(uuid.uuid4())

        permission = Permission(
            permission_id=permission_id,
            skill_id=skill_id,
            permission_type=permission_type,
            requested_at=datetime.now().timestamp(),
            requested_by=requested_by,
            reason=reason
        )

        self.permissions[permission_id] = permission
        return permission

    def approve_permission(self, permission_id: str, reviewed_by: str,
                         comment: str = "") -> bool:
        """批准权限"""
        if permission_id not in self.permissions:
            return False

        permission = self.permissions[permission_id]
        permission.status = PermissionStatus.APPROVED
        permission.reviewed_at = datetime.now().timestamp()
        permission.reviewed_by = reviewed_by
        permission.review_comment = comment

        return True

    def reject_permission(self, permission_id: str, reviewed_by: str,
                         comment: str = "") -> bool:
        """拒绝权限"""
        if permission_id not in self.permissions:
            return False

        permission = self.permissions[permission_id]
        permission.status = PermissionStatus.REJECTED
        permission.reviewed_at = datetime.now().timestamp()
        permission.reviewed_by = reviewed_by
        permission.review_comment = comment

        return True

    def revoke_permission(self, permission_id: str) -> bool:
        """撤销权限"""
        if permission_id not in self.permissions:
            return False

        permission = self.permissions[permission_id]
        permission.status = PermissionStatus.REVOKED

        return True

    def get_permission(self, permission_id: str) -> Optional[Permission]:
        """获取权限"""
        return self.permissions.get(permission_id)

    def get_skill_permissions(self, skill_id: str) -> List[Permission]:
        """获取 Skill 的所有权限"""
        return [p for p in self.permissions.values() if p.skill_id == skill_id]

    def get_pending_permissions(self) -> List[Permission]:
        """获取待审批的权限"""
        return [p for p in self.permissions.values()
                if p.status == PermissionStatus.PENDING]

    def check_permission(self, skill_id: str, permission_type: PermissionType) -> bool:
        """检查权限是否已批准"""
        for p in self.permissions.values():
            if (p.skill_id == skill_id and
                p.permission_type == permission_type and
                p.status == PermissionStatus.APPROVED):
                return True
        return False

    def get_permission_types(self) -> List[Dict[str, Any]]:
        """获取权限类型列表"""
        return [
            {
                "type": ptype.value,
                "name": info["name"],
                "description": info["description"],
                "risk": info["risk"],
                "requires_approval": info["requires_approval"]
            } for ptype, info in self.PERMISSION_DEFINITIONS.items()
        ]
