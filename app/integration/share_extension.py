"""app.integration.share_extension — 系统分享面板接收。

接收来自其他应用的分享内容（如 macOS Share Menu / Windows Share）。
"""
from __future__ import annotations
import json
from pathlib import Path
from typing import Any, Dict, List, Optional
import logging
logger = logging.getLogger(__name__)

# 分享数据存储
_SHARE_DATA_FILE = Path(__file__).resolve().parents[2] / "data" / "shared_data.json"


class ShareExtension:
    """分享扩展：接收系统分享面板的内容。"""

    def __init__(self, data_file: Optional[Path] = None) -> None:
        self._file = data_file or _SHARE_DATA_FILE
        self._file.parent.mkdir(parents=True, exist_ok=True)
        self._handlers: List[callable] = []

    def receive(self, data: Dict[str, Any]) -> bool:
        """接收分享数据。

        Args:
            data: 分享数据，包含 type, content, source 等字段

        Returns:
            是否成功接收
        """
        # 添加时间戳
        import time
        data["received_at"] = time.time()

        # 保存到文件
        try:
            existing = []
            if self._file.exists():
                try:
                    existing = json.loads(self._file.read_text(encoding="utf-8"))
                except Exception as _exc:
                    logger.debug("Ignored error in app/integration/share_extension.py:41: %s", _exc)
            existing.append(data)
            # 只保留最近 100 条
            existing = existing[-100:]
            self._file.write_text(json.dumps(existing, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception as e:
            print(f"[share] save failed: {e}")
            return False

        # 触发处理器
        for handler in self._handlers:
            try:
                handler(data)
            except Exception as e:
                print(f"[share] handler error: {e}")

        return True

    def get_shared(self, limit: int = 10) -> List[Dict[str, Any]]:
        """获取已接收的分享数据。"""
        try:
            if self._file.exists():
                data = json.loads(self._file.read_text(encoding="utf-8"))
                return data[-limit:]
        except Exception as e:
            print(f"[share] load failed: {e}")
        return []

    def clear(self) -> bool:
        """清空分享数据。"""
        try:
            self._file.unlink(missing_ok=True)
            return True
        except Exception as e:
            print(f"[share] clear failed: {e}")
            return False

    def add_handler(self, handler: callable) -> None:
        """添加分享处理器。"""
        self._handlers.append(handler)


# 全局实例
_share_extension: Optional[ShareExtension] = None


def get_share_extension() -> ShareExtension:
    """获取全局分享扩展实例。"""
    global _share_extension
    if _share_extension is None:
        _share_extension = ShareExtension()
    return _share_extension
