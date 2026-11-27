"""
Version Manager - Skill 版本管理

支持版本历史、回滚、比较差异。
"""

import os
import yaml
import json
import hashlib
import time
from typing import Dict, Any, List, Optional
from dataclasses import dataclass, asdict
from datetime import datetime
import logging
logger = logging.getLogger(__name__)


@dataclass
class Version:
    """版本信息"""
    version_id: str
    skill_id: str
    version: str
    yaml_content: str
    content_hash: str
    created_at: float
    created_by: str
    message: str = ""


class VersionManager:
    """Skill 版本管理器"""

    def __init__(self, storage_dir: str = "data/skill_versions"):
        self.storage_dir = storage_dir
        os.makedirs(storage_dir, exist_ok=True)

    def _get_skill_dir(self, skill_id: str) -> str:
        """获取 Skill 版本存储目录"""
        dir_path = os.path.join(self.storage_dir, skill_id)
        os.makedirs(dir_path, exist_ok=True)
        return dir_path

    def _get_version_file(self, skill_id: str, version_id: str) -> str:
        """获取版本文件路径"""
        return os.path.join(self._get_skill_dir(skill_id), f"{version_id}.json")

    def _compute_hash(self, content: str) -> str:
        """计算内容哈希"""
        return hashlib.sha256(content.encode('utf-8')).hexdigest()[:16]

    def _get_latest_version(self, skill_id: str) -> Optional[str]:
        """获取最新版本号"""
        dir_path = self._get_skill_dir(skill_id)

        if not os.path.exists(dir_path):
            return None

        versions = []
        for filename in os.listdir(dir_path):
            if filename.endswith('.json'):
                version_id = filename[:-5]
                try:
                    with open(os.path.join(dir_path, filename), 'r') as f:
                        data = json.load(f)
                        versions.append((data.get('version', ''), version_id))
                except (OSError, UnicodeError, json.JSONDecodeError, AttributeError) as _exc:
                    logger.debug("Ignored error in skills/skill_builder/version.py:66: %s", _exc)

        if not versions:
            return None

        versions.sort(key=lambda x: x[0], reverse=True)
        return versions[0][1]

    def create_version(self, skill_id: str, yaml_content: str,
                       message: str = "", created_by: str = "user") -> Version:
        """创建新版本"""
        content_hash = self._compute_hash(yaml_content)

        # 检查是否有变化
        latest_version_id = self._get_latest_version(skill_id)

        if latest_version_id:
            latest_file = self._get_version_file(skill_id, latest_version_id)
            try:
                with open(latest_file, 'r') as f:
                    latest_data = json.load(f)
                    if latest_data.get('content_hash') == content_hash:
                        return Version(
                            version_id=latest_version_id,
                            skill_id=skill_id,
                            version=latest_data.get('version', '1.0.0'),
                            yaml_content=yaml_content,
                            content_hash=content_hash,
                            created_at=latest_data.get('created_at', 0),
                            created_by=created_by,
                            message=latest_data.get('message', '')
                        )
            except (OSError, UnicodeError, json.JSONDecodeError, AttributeError, TypeError, ValueError) as _exc:
                logger.debug("Ignored error in skills/skill_builder/version.py:99: %s", _exc)

        # 生成新版本号
        if latest_version_id:
            latest_file = self._get_version_file(skill_id, latest_version_id)
            with open(latest_file, 'r') as f:
                latest_data = json.load(f)
                current_version = latest_data.get('version', '1.0.0')

            parts = current_version.split('.')
            if len(parts) == 3:
                parts[2] = str(int(parts[2]) + 1)
                new_version = '.'.join(parts)
            else:
                new_version = '1.0.0'
        else:
            new_version = '1.0.0'

        version_id = f"v{int(time.time())}_{content_hash}"

        version = Version(
            version_id=version_id,
            skill_id=skill_id,
            version=new_version,
            yaml_content=yaml_content,
            content_hash=content_hash,
            created_at=time.time(),
            created_by=created_by,
            message=message
        )

        version_file = self._get_version_file(skill_id, version_id)
        with open(version_file, 'w') as f:
            json.dump(asdict(version), f, indent=2)

        self._update_index(skill_id, version)

        return version

    def _update_index(self, skill_id: str, version: Version):
        """更新索引文件"""
        index_file = os.path.join(self._get_skill_dir(skill_id), "index.json")

        versions = []
        if os.path.exists(index_file):
            try:
                with open(index_file, 'r') as f:
                    versions = json.load(f)
            except (OSError, UnicodeError, json.JSONDecodeError) as _exc:
                logger.debug("Ignored error in skills/skill_builder/version.py:148: %s", _exc)

        versions.append({
            "version_id": version.version_id,
            "version": version.version,
            "content_hash": version.content_hash,
            "created_at": version.created_at,
            "created_by": version.created_by,
            "message": version.message
        })

        versions.sort(key=lambda x: x.get('created_at', 0), reverse=True)

        with open(index_file, 'w') as f:
            json.dump(versions, f, indent=2)

    def get_versions(self, skill_id: str) -> List[Dict[str, Any]]:
        """获取版本列表"""
        index_file = os.path.join(self._get_skill_dir(skill_id), "index.json")

        if not os.path.exists(index_file):
            return []

        try:
            with open(index_file, 'r') as f:
                versions = json.load(f)
            return versions
        except (OSError, UnicodeError, json.JSONDecodeError):
            return []

    def get_version(self, skill_id: str, version_id: str) -> Optional[Version]:
        """获取指定版本"""
        version_file = self._get_version_file(skill_id, version_id)

        if not os.path.exists(version_file):
            return None

        try:
            with open(version_file, 'r') as f:
                data = json.load(f)
            return Version(**data)
        except (OSError, UnicodeError, json.JSONDecodeError, TypeError, ValueError):
            return None

    def rollback(self, skill_id: str, version_id: str) -> Optional[Version]:
        """回滚到指定版本"""
        version = self.get_version(skill_id, version_id)

        if not version:
            return None

        new_version = self.create_version(
            skill_id,
            version.yaml_content,
            message=f"回滚到版本 {version.version}",
            created_by=version.created_by
        )

        return new_version

    def compare_versions(self, skill_id: str, version_id1: str,
                        version_id2: str) -> Dict[str, Any]:
        """比较两个版本的差异"""
        v1 = self.get_version(skill_id, version_id1)
        v2 = self.get_version(skill_id, version_id2)

        if not v1 or not v2:
            return {"error": "Version not found"}

        return {
            "version1": v1.version,
            "version2": v2.version,
            "v1_lines": len(v1.yaml_content.split('\n')),
            "v2_lines": len(v2.yaml_content.split('\n')),
            "content1": v1.yaml_content,
            "content2": v2.yaml_content,
            "hash1": v1.content_hash,
            "hash2": v2.content_hash,
            "identical": v1.content_hash == v2.content_hash
        }
