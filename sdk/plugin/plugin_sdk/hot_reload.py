"""插件热重载。

支持插件代码的热重载。
"""
from __future__ import annotations

import hashlib
import logging
import time
from pathlib import Path
from typing import Any, Callable, Dict, Optional

logger = logging.getLogger(__name__)


class HotReload:
    """插件热重载器。"""

    def __init__(self, check_interval: float = 1.0):
        self.check_interval = check_interval
        self._file_hashes: Dict[str, str] = {}
        self._callbacks: Dict[str, Callable] = {}
        self._running = False

    def watch(self, plugin_name: str, plugin_dir: Path) -> None:
        """监视插件目录的文件变化。"""
        key = f"{plugin_name}:{plugin_dir}"
        # 记录初始文件哈希
        self._file_hashes[key] = self._compute_dir_hash(plugin_dir)

    def unwatch(self, plugin_name: str, plugin_dir: Path) -> None:
        """取消监视。"""
        key = f"{plugin_name}:{plugin_dir}"
        self._file_hashes.pop(key, None)
        self._callbacks.pop(key, None)

    def on_change(self, plugin_name: str, plugin_dir: Path,
                 callback: Callable) -> None:
        """设置文件变化回调。"""
        key = f"{plugin_name}:{plugin_dir}"
        self._callbacks[key] = callback

    def check_changes(self) -> Dict[str, bool]:
        """检查文件变化。"""
        changes = {}
        for key, old_hash in list(self._file_hashes.items()):
            plugin_dir = Path(key.split(":", 1)[1])
            if not plugin_dir.exists():
                continue

            new_hash = self._compute_dir_hash(plugin_dir)
            if new_hash != old_hash:
                changes[key] = True
                self._file_hashes[key] = new_hash
                # 触发回调
                callback = self._callbacks.get(key)
                if callback:
                    try:
                        callback(plugin_dir)
                    except Exception as e:
                        logger.error(f"热重载回调失败: {key}: {e}")
            else:
                changes[key] = False

        return changes

    def _compute_dir_hash(self, directory: Path) -> str:
        """计算目录的哈希值。"""
        hasher = hashlib.md5()
        for path in sorted(directory.rglob("*.py")):
            try:
                content = path.read_bytes()
                hasher.update(content)
            except OSError:
                pass
        return hasher.hexdigest()


class FileWatcher:
    """文件监视器。"""

    def __init__(self):
        self._watchers: Dict[str, Any] = {}

    def watch_file(self, path: Path, callback: Callable) -> None:
        """监视单个文件。"""
        if not path.exists():
            return
        mtime = path.stat().st_mtime
        self._watchers[str(path)] = {"path": path, "mtime": mtime, "callback": callback}

    def check(self) -> None:
        """检查文件变化。"""
        for key, watcher in list(self._watchers.items()):
            path = watcher["path"]
            if not path.exists():
                continue
            mtime = path.stat().st_mtime
            if mtime != watcher["mtime"]:
                watcher["mtime"] = mtime
                try:
                    watcher["callback"](path)
                except Exception as e:
                    logger.error(f"文件监视回调失败: {path}: {e}")


# 全局实例
hot_reload = HotReload()
