"""app.integration.clipboard — 剪贴板监听/写入。

支持读取/写入系统剪贴板，监听剪贴板变化。
"""
from __future__ import annotations
import threading
import time
from typing import Callable, Optional

# 可选依赖
try:
    import pyperclip
    HAS_PYPERCLIP = True
except ImportError:
    HAS_PYPERCLIP = False


class ClipboardManager:
    """剪贴板管理器。"""

    def __init__(self) -> None:
        self._last_content = ""
        self._monitor_thread: Optional[threading.Thread] = None
        self._monitoring = False
        self._callbacks = []

    def read(self) -> str:
        """读取剪贴板内容。"""
        if HAS_PYPERCLIP:
            try:
                return pyperclip.paste()
            except Exception as e:
                print(f"[clipboard] read failed: {e}")
        # 降级方案
        return self._read_fallback()

    def write(self, text: str) -> bool:
        """写入剪贴板。"""
        if HAS_PYPERCLIP:
            try:
                pyperclip.copy(text)
                return True
            except Exception as e:
                print(f"[clipboard] write failed: {e}")
        # 降级方案
        return self._write_fallback(text)

    def _read_fallback(self) -> str:
        """降级读取剪贴板。"""
        import subprocess
        import sys
        try:
            if sys.platform == "darwin":
                result = subprocess.run(
                    ["pbpaste"],
                    capture_output=True,
                    text=True,
                    timeout=2,
                )
                return result.stdout
            elif sys.platform.startswith("win"):
                result = subprocess.run(
                    ["powershell", "-Command", "Get-Clipboard"],
                    capture_output=True,
                    text=True,
                    timeout=2,
                )
                return result.stdout
            else:
                result = subprocess.run(
                    ["xclip", "-selection", "clipboard", "-o"],
                    capture_output=True,
                    text=True,
                    timeout=2,
                )
                return result.stdout
        except Exception as e:
            print(f"[clipboard] fallback read failed: {e}")
            return ""

    def _write_fallback(self, text: str) -> bool:
        """降级写入剪贴板。"""
        import subprocess
        import sys
        try:
            if sys.platform == "darwin":
                subprocess.run(
                    ["pbcopy"],
                    input=text,
                    capture_output=True,
                    timeout=2,
                )
                return True
            elif sys.platform.startswith("win"):
                subprocess.run(
                    ["powershell", "-Command", f"Set-Clipboard -Value '{text}'"],
                    capture_output=True,
                    timeout=2,
                )
                return True
            else:
                subprocess.run(
                    ["xclip", "-selection", "clipboard", "-i"],
                    input=text,
                    capture_output=True,
                    timeout=2,
                )
                return True
        except Exception as e:
            print(f"[clipboard] fallback write failed: {e}")
            return False

    def start_monitor(self, interval: float = 1.0) -> bool:
        """开始监听剪贴板变化。"""
        if self._monitoring:
            return True

        self._monitoring = True
        self._last_content = self.read()

        def monitor():
            while self._monitoring:
                time.sleep(interval)
                current = self.read()
                if current != self._last_content:
                    self._last_content = current
                    self._notify_change(current)

        self._monitor_thread = threading.Thread(target=monitor, daemon=True)
        self._monitor_thread.start()
        return True

    def stop_monitor(self) -> None:
        """停止监听。"""
        self._monitoring = False
        if self._monitor_thread:
            self._monitor_thread.join(timeout=2)
            self._monitor_thread = None

    def add_change_callback(self, callback: Callable[[str], None]) -> None:
        """添加变化回调。"""
        self._callbacks.append(callback)

    def _notify_change(self, content: str) -> None:
        """通知剪贴板变化。"""
        for cb in self._callbacks:
            try:
                cb(content)
            except Exception as e:
                print(f"[clipboard] callback error: {e}")


# 全局实例
_clipboard_manager: Optional[ClipboardManager] = None


def get_clipboard_manager() -> ClipboardManager:
    """获取全局剪贴板管理器。"""
    global _clipboard_manager
    if _clipboard_manager is None:
        _clipboard_manager = ClipboardManager()
    return _clipboard_manager
