"""app.integration.file_association — 文件类型关联。

关联 .paper / .skill 文件类型，应用启动时打开关联文件。
"""
from __future__ import annotations
import json
from pathlib import Path
from typing import Any, Dict, List, Optional

# 配置文件
_ASSOCIATION_FILE = Path(__file__).resolve().parents[2] / "data" / "file_associations.json"


class FileAssociation:
    """文件类型关联管理器。"""

    # 支持的文件类型
    SUPPORTED_TYPES = {
        ".paper": {
            "mime": "application/x-research-paper",
            "description": "科研论文文件",
            "handler": "handle_paper",
        },
        ".skill": {
            "mime": "application/x-skill",
            "description": "Skill 技能文件",
            "handler": "handle_skill",
        },
        ".session": {
            "mime": "application/x-chat-session",
            "description": "会话导出文件",
            "handler": "handle_session",
        },
    }

    def __init__(self, config_file: Optional[Path] = None) -> None:
        self._file = config_file or _ASSOCIATION_FILE
        self._file.parent.mkdir(parents=True, exist_ok=True)
        self._associations: Dict[str, Dict[str, Any]] = {}
        self._handlers: Dict[str, callable] = {}
        self._load()

    def _load(self) -> None:
        """加载配置。"""
        try:
            if self._file.exists():
                self._associations = json.loads(self._file.read_text(encoding="utf-8"))
        except Exception as e:
            print(f"[file_association] load failed: {e}")
            self._associations = {}

    def save(self) -> bool:
        """保存配置。"""
        try:
            self._file.write_text(json.dumps(self._associations, ensure_ascii=False, indent=2), encoding="utf-8")
            return True
        except Exception as e:
            print(f"[file_association] save failed: {e}")
            return False

    def register(self, extension: str, handler: Optional[callable] = None) -> bool:
        """注册文件类型关联。

        Args:
            extension: 文件扩展名（如 ".paper"）
            handler: 处理函数

        Returns:
            是否成功
        """
        ext = extension.lower()
        if not ext.startswith("."):
            ext = "." + ext

        if ext not in self.SUPPORTED_TYPES:
            print(f"[file_association] unsupported type: {ext}")
            return False

        self._associations[ext] = {
            "registered": True,
            "type_info": self.SUPPORTED_TYPES[ext],
        }

        if handler:
            self._handlers[ext] = handler

        return self.save()

    def unregister(self, extension: str) -> bool:
        """注销文件类型关联。"""
        ext = extension.lower()
        if ext in self._associations:
            self._associations[ext]["registered"] = False
            return self.save()
        return True

    def is_registered(self, extension: str) -> bool:
        """检查文件类型是否已注册。"""
        ext = extension.lower()
        return self._associations.get(ext, {}).get("registered", False)

    def get_handler(self, extension: str) -> Optional[callable]:
        """获取文件类型对应的处理函数。"""
        ext = extension.lower()
        return self._handlers.get(ext)

    def handle_file(self, file_path: str) -> bool:
        """处理打开的文件。"""
        path = Path(file_path)
        ext = path.suffix.lower()

        handler = self.get_handler(ext)
        if handler:
            try:
                handler(str(path))
                return True
            except Exception as e:
                print(f"[file_association] handle failed: {e}")

        # 没有注册的处理函数，返回 False 让调用者处理
        return False

    def get_supported_types(self) -> Dict[str, Dict[str, str]]:
        """获取支持的文件类型列表。"""
        return dict(self.SUPPORTED_TYPES)

    def get_registered_types(self) -> List[str]:
        """获取已注册的文件类型列表。"""
        return [ext for ext, info in self._associations.items() if info.get("registered")]


# 全局实例
_file_association: Optional[FileAssociation] = None


def get_file_association() -> FileAssociation:
    """获取全局文件关联实例。"""
    global _file_association
    if _file_association is None:
        _file_association = FileAssociation()
    return _file_association
