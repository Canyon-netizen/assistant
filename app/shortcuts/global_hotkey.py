"""app.shortcuts.global_hotkey — 全局热键注册（PyWebView + 系统 API）。

支持 macOS/Windows/Linux 三平台，无对应平台 API 时优雅降级。
"""
from __future__ import annotations
import sys
import threading
from typing import Callable, Dict, List, Optional, Set
import logging
logger = logging.getLogger(__name__)

# pynput 是可选依赖
try:
    from pynput import keyboard
    HAS_PYNPUT = True
except ImportError:
    HAS_PYNPUT = False

# 平台检测
IS_MAC = sys.platform == "darwin"
IS_WINDOWS = sys.platform.startswith("win")
IS_LINUX = sys.platform.startswith("linux")


class GlobalHotkeyManager:
    """全局热键管理器。"""

    def __init__(self) -> None:
        self._hotkeys: Dict[str, Callable] = {}
        self._listener: Optional[keyboard.Listener] = None
        self._active: bool = False
        self._pressed_keys: Set[str] = set()
        self._lock = threading.Lock()

    def register(self, combo: str, callback: Callable) -> bool:
        """注册热键。

        Args:
            combo: 热键组合，如 "ctrl+shift+r"
            callback: 触发时调用的回调

        Returns:
            是否注册成功
        """
        if not HAS_PYNPUT:
            print(f"[global_hotkey] pynput 未安装，跳过注册: {combo}")
            return False

        combo_normalized = self._normalize_combo(combo)
        with self._lock:
            if self._active:
                print(f"[global_hotkey] 已激活，无法注册新热键: {combo}")
                return False
            self._hotkeys[combo_normalized] = callback
        return True

    def unregister(self, combo: str) -> bool:
        """注销热键。"""
        combo_normalized = self._normalize_combo(combo)
        with self._lock:
            if combo_normalized in self._hotkeys:
                del self._hotkeys[combo_normalized]
                return True
        return False

    def unregister_all(self) -> None:
        """注销所有热键。"""
        with self._lock:
            self._hotkeys.clear()

    def start(self) -> bool:
        """启动热键监听。"""
        if not HAS_PYNPUT:
            print("[global_hotkey] pynput 未安装，跳过启动")
            return False

        with self._lock:
            if self._active:
                return True

        try:
            self._listener = keyboard.Listener(
                on_press=self._on_press,
                on_release=self._on_release,
            )
            self._listener.start()
            with self._lock:
                self._active = True
            print(f"[global_hotkey] 已启动，监听 {len(self._hotkeys)} 个热键")
            return True
        except Exception as e:
            print(f"[global_hotkey] 启动失败: {e}")
            return False

    def stop(self) -> None:
        """停止热键监听。"""
        with self._lock:
            if not self._active:
                return
            self._active = False

        if self._listener is not None:
            try:
                self._listener.stop()
            except Exception as e:
                print(f"[global_hotkey] stop failed: {e}")
            self._listener = None
        print("[global_hotkey] 已停止")

    def _normalize_combo(self, combo: str) -> str:
        """标准化热键组合字符串。"""
        return combo.lower().replace(" ", "").strip()

    def _on_press(self, key) -> None:
        """按键按下回调。"""
        try:
            key_name = self._get_key_name(key)
            if key_name:
                self._pressed_keys.add(key_name)
                current_combo = self._build_combo()
                if current_combo:
                    callback = self._hotkeys.get(current_combo)
                    if callback:
                        try:
                            callback()
                        except Exception as e:
                            print(f"[global_hotkey] callback error: {e}")
        except Exception as e:
            print(f"[global_hotkey] on_press error: {e}")

    def _on_release(self, key) -> None:
        """按键释放回调。"""
        try:
            key_name = self._get_key_name(key)
            if key_name:
                self._pressed_keys.discard(key_name)
        except Exception as _exc:
            logger.debug("Ignored error in app/shortcuts/global_hotkey.py:135: %s", _exc)

    def _get_key_name(self, key) -> Optional[str]:
        """获取按键名称。"""
        try:
            # 特殊键
            if hasattr(key, "char") and key.char is not None:
                return key.char.lower()
            # 功能键和控制键
            if hasattr(key, "name"):
                name = key.name.upper()
                # 映射常见键名
                key_map = {
                    "CTRL": "ctrl",
                    "CMD": "cmd",
                    "META": "cmd",
                    "ALT": "alt",
                    "SHIFT": "shift",
                    "ESC": "esc",
                    "SPACE": "space",
                    "TAB": "tab",
                    "ENTER": "enter",
                    "BACKSPACE": "backspace",
                    "DELETE": "delete",
                    "UP": "up",
                    "DOWN": "down",
                    "LEFT": "left",
                    "RIGHT": "right",
                    "F1": "f1",
                    "F2": "f2",
                    "F3": "f3",
                    "F4": "f4",
                    "F5": "f5",
                    "F6": "f6",
                    "F7": "f7",
                    "F8": "f8",
                    "F9": "f9",
                    "F10": "f10",
                    "F11": "f11",
                    "F12": "f12",
                }
                return key_map.get(name, name.lower())
            return str(key).lower()
        except Exception:
            return None

    def _build_combo(self) -> str:
        """根据当前按下的键构建组合。"""
        if not self._pressed_keys:
            return ""
        # 按固定顺序排列
        order = ["ctrl", "cmd", "alt", "shift"]
        parts = []
        for modifier in order:
            if modifier in self._pressed_keys:
                parts.append(modifier)
        # 添加普通键
        for key in sorted(self._pressed_keys):
            if key not in order:
                parts.append(key)
        return "+".join(parts)

    @property
    def is_active(self) -> bool:
        """是否正在监听。"""
        with self._lock:
            return self._active

    @property
    def registered_hotkeys(self) -> List[str]:
        """已注册的热键列表。"""
        with self._lock:
            return list(self._hotkeys.keys())


# 全局实例
_manager: Optional[GlobalHotkeyManager] = None
_manager_lock = threading.Lock()


def get_hotkey_manager() -> GlobalHotkeyManager:
    """获取全局热键管理器。"""
    global _manager
    with _manager_lock:
        if _manager is None:
            _manager = GlobalHotkeyManager()
        return _manager
