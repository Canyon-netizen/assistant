"""app.shortcuts.shortcut_editor — 用户自定义快捷键 UI。"""
from __future__ import annotations
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

SHORTCUTS_FILE = Path(__file__).resolve().parents[2] / "data" / "shortcuts.json"


@dataclass
class Shortcut:
    """快捷键定义。"""
    action: str
    combo: str
    description: str = ""
    enabled: bool = True


class ShortcutEditor:
    """快捷键编辑器：管理用户自定义快捷键。"""

    # 默认快捷键
    DEFAULT_SHORTCUTS = {
        "new_session": Shortcut("new_session", "ctrl+n", "新建对话"),
        "open_search": Shortcut("open_search", "ctrl+k", "打开搜索"),
        "open_settings": Shortcut("open_settings", "ctrl+,", "打开设置"),
        "toggle_sidebar": Shortcut("toggle_sidebar", "ctrl+b", "切换侧栏"),
        "quick_command": Shortcut("quick_command", "ctrl+shift+p", "快速命令"),
        "screenshot": Shortcut("screenshot", "ctrl+shift+s", "截图"),
    }

    def __init__(self, shortcuts_file: Optional[Path] = None) -> None:
        self._file = shortcuts_file or SHORTCUTS_FILE
        self._shortcuts: Dict[str, Shortcut] = {}
        self._change_callbacks: List[Callable] = []
        self._ensure_data_dir()
        self._load()

    def _ensure_data_dir(self) -> None:
        """确保数据目录存在。"""
        self._file.parent.mkdir(parents=True, exist_ok=True)

    def _load(self) -> None:
        """加载快捷键配置。"""
        # 先加载默认快捷键
        self._shortcuts = dict(self.DEFAULT_SHORTCUTS)

        # 加载用户自定义
        try:
            if self._file.exists():
                data = json.loads(self._file.read_text(encoding="utf-8"))
                for action, item in data.items():
                    if action in self._shortcuts:
                        # 更新已有快捷键
                        self._shortcuts[action] = Shortcut(
                            action=action,
                            combo=item.get("combo", ""),
                            description=item.get("description", self._shortcuts[action].description),
                            enabled=item.get("enabled", True),
                        )
                    else:
                        # 新增快捷键
                        self._shortcuts[action] = Shortcut(
                            action=action,
                            combo=item.get("combo", ""),
                            description=item.get("description", ""),
                            enabled=item.get("enabled", True),
                        )
        except Exception as e:
            print(f"[shortcut_editor] load failed: {e}")

    def save(self) -> bool:
        """保存快捷键配置。"""
        data = {}
        for action, shortcut in self._shortcuts.items():
            data[action] = {
                "combo": shortcut.combo,
                "description": shortcut.description,
                "enabled": shortcut.enabled,
            }
        try:
            self._file.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            self._notify_change()
            return True
        except Exception as e:
            print(f"[shortcut_editor] save failed: {e}")
            return False

    def get(self, action: str) -> Optional[Shortcut]:
        """获取快捷键。"""
        return self._shortcuts.get(action)

    def get_all(self) -> Dict[str, Shortcut]:
        """获取所有快捷键。"""
        return dict(self._shortcuts)

    def set(self, action: str, combo: str, description: str = "") -> bool:
        """设置快捷键。"""
        if action in self._shortcuts:
            self._shortcuts[action].combo = combo
            if description:
                self._shortcuts[action].description = description
        else:
            self._shortcuts[action] = Shortcut(action=action, combo=combo, description=description)
        return self.save()

    def delete(self, action: str) -> bool:
        """删除快捷键。"""
        if action in self._shortcuts:
            del self._shortcuts[action]
            return self.save()
        return True

    def reset(self) -> bool:
        """重置为默认快捷键。"""
        self._shortcuts = dict(self.DEFAULT_SHORTCUTS)
        return self.save()

    def add_change_callback(self, callback: Callable) -> None:
        """添加变更回调。"""
        self._change_callbacks.append(callback)

    def _notify_change(self) -> None:
        """通知变更。"""
        for callback in self._change_callbacks:
            try:
                callback()
            except Exception as e:
                print(f"[shortcut_editor] callback error: {e}")

    def to_dict(self) -> Dict[str, Any]:
        """转换为字典（供前端使用）。"""
        return {
            action: {
                "combo": shortcut.combo,
                "description": shortcut.description,
                "enabled": shortcut.enabled,
            }
            for action, shortcut in self._shortcuts.items()
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any], shortcuts_file: Optional[Path] = None) -> "ShortcutEditor":
        """从字典创建（用于导入配置）。"""
        editor = cls(shortcuts_file=shortcuts_file)
        editor._shortcuts = {}
        for action, item in data.items():
            editor._shortcuts[action] = Shortcut(
                action=action,
                combo=item.get("combo", ""),
                description=item.get("description", ""),
                enabled=item.get("enabled", True),
            )
        return editor


# 全局实例
_editor: Optional[ShortcutEditor] = None


def get_shortcut_editor() -> ShortcutEditor:
    """获取全局快捷键编辑器。"""
    global _editor
    if _editor is None:
        _editor = ShortcutEditor()
    return _editor
