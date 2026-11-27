"""app.shortcuts.chord — 组合键支持（Ctrl+K Ctrl+S）。

组合键：按下多个键序列后触发动作。
"""
from __future__ import annotations
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Set
import logging
logger = logging.getLogger(__name__)

# pynput 是可选依赖
try:
    from pynput import keyboard
    HAS_PYNPUT = True
except ImportError:
    HAS_PYNPUT = False


@dataclass
class ChordDefinition:
    """组合键定义。"""
    keys: List[str]  # 按键序列，如 ["ctrl+k", "ctrl+s"]
    callback: Callable
    description: str = ""
    timeout_ms: int = 2000  # 超时时间（毫秒）


class ChordManager:
    """组合键管理器。"""

    def __init__(self) -> None:
        self._chords: Dict[str, ChordDefinition] = {}
        self._listener: Optional[keyboard.Listener] = None
        self._active: bool = False
        self._pressed_keys: Set[str] = set()
        self._pending_keys: List[str] = []
        self._last_key_time: float = 0
        self._lock = threading.Lock()
        self._timeout_ms: int = 2000

    def register(self, chord_id: str, keys: List[str], callback: Callable, description: str = "", timeout_ms: int = 2000) -> bool:
        """注册组合键。

        Args:
            chord_id: 组合键唯一标识
            keys: 按键序列，如 ["ctrl+k", "ctrl+s"]
            callback: 触发时调用的回调
            description: 描述
            timeout_ms: 超时时间（毫秒）

        Returns:
            是否注册成功
        """
        if not HAS_PYNPUT:
            print(f"[chord] pynput 未安装，跳过注册: {chord_id}")
            return False

        # 标准化按键
        normalized_keys = [k.lower().strip() for k in keys]
        chord_def = ChordDefinition(
            keys=normalized_keys,
            callback=callback,
            description=description,
            timeout_ms=timeout_ms,
        )
        with self._lock:
            self._chords[chord_id] = chord_def
        return True

    def unregister(self, chord_id: str) -> bool:
        """注销组合键。"""
        with self._lock:
            if chord_id in self._chords:
                del self._chords[chord_id]
                return True
        return False

    def unregister_all(self) -> None:
        """注销所有组合键。"""
        with self._lock:
            self._chords.clear()

    def start(self) -> bool:
        """启动组合键监听。"""
        if not HAS_PYNPUT:
            print("[chord] pynput 未安装，跳过启动")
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
            self._active = True
            print(f"[chord] 已启动，监听 {len(self._chords)} 个组合键")
            return True
        except Exception as e:
            print(f"[chord] 启动失败: {e}")
            return False

    def stop(self) -> None:
        """停止组合键监听。"""
        with self._lock:
            if not self._active:
                return
            self._active = False
            self._pending_keys.clear()

        if self._listener is not None:
            try:
                self._listener.stop()
            except Exception as e:
                print(f"[chord] stop failed: {e}")
            self._listener = None
        print("[chord] 已停止")

    def _on_press(self, key) -> None:
        """按键按下回调。"""
        try:
            key_name = self._get_key_name(key)
            if not key_name:
                return

            current_time = time.time() * 1000  # 毫秒
            with self._lock:
                # 检查超时
                if self._pending_keys:
                    timeout = self._chords.get(list(self._chords.keys())[0], ChordDefinition(keys=[], callback=lambda: None)).timeout_ms
                    if current_time - self._last_key_time > timeout:
                        # 超时，清空pending
                        self._pending_keys.clear()

                self._pressed_keys.add(key_name)
                self._pending_keys.append(key_name)
                self._last_key_time = current_time

                # 检查是否匹配任何组合键
                self._check_chord()
        except Exception as e:
            print(f"[chord] on_press error: {e}")

    def _on_release(self, key) -> None:
        """按键释放回调。"""
        try:
            key_name = self._get_key_name(key)
            if key_name:
                with self._lock:
                    self._pressed_keys.discard(key_name)
        except Exception as _exc:
            logger.debug("Ignored error in app/shortcuts/chord.py:154: %s", _exc)

    def _check_chord(self) -> None:
        """检查是否匹配组合键。"""
        current_combo = "+".join(sorted(self._pending_keys))
        current_seq = tuple(self._pending_keys)

        with self._lock:
            for chord_id, chord_def in self._chords.items():
                expected_seq = tuple(chord_def.keys)
                # 检查是否是序列的前缀
                if len(current_seq) <= len(expected_seq):
                    if all(current_seq[i] == expected_seq[i] for i in range(len(current_seq))):
                        # 是前缀，可能还在输入中
                        if len(current_seq) == len(expected_seq):
                            # 完全匹配，触发
                            try:
                                chord_def.callback()
                            except Exception as e:
                                print(f"[chord] callback error: {e}")
                            # 清空pending
                            self._pending_keys.clear()
                        break

    def _get_key_name(self, key) -> Optional[str]:
        """获取按键名称。"""
        try:
            if hasattr(key, "char") and key.char is not None:
                return key.char.lower()
            if hasattr(key, "name"):
                name = key.name.upper()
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
                }
                return key_map.get(name, name.lower())
            return str(key).lower()
        except Exception:
            return None

    @property
    def is_active(self) -> bool:
        """是否正在监听。"""
        with self._lock:
            return self._active

    @property
    def registered_chords(self) -> List[str]:
        """已注册的组合键列表。"""
        with self._lock:
            return list(self._chords.keys())


# 全局实例
_chord_manager: Optional[ChordManager] = None
_chord_lock = threading.Lock()


def get_chord_manager() -> ChordManager:
    """获取全局组合键管理器。"""
    global _chord_manager
    with _chord_lock:
        if _chord_manager is None:
            _chord_manager = ChordManager()
        return _chord_manager
