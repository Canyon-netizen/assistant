"""app.windows.floating_panel — 浮动面板（可拖拽/置顶/半透明）。

支持创建浮动在主窗口上方的面板，可拖拽、可置顶、可调整透明度。
"""
from __future__ import annotations
import json
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

# PyWebView 类型标注
Window = Any


@dataclass
class FloatingPanelConfig:
    """浮动面板配置。"""
    panel_id: str
    title: str = ""
    width: int = 300
    height: int = 200
    x: int = 100
    y: int = 100
    is_on_top: bool = True
    opacity: float = 1.0
    is_visible: bool = True
    url: str = ""  # 如果为空则使用 HTML 内容
    html_content: str = ""
    extra: Dict[str, Any] = field(default_factory=dict)


class FloatingPanelManager:
    """浮动面板管理器。"""

    def __init__(self, state_dir: Optional[Path] = None) -> None:
        if state_dir is None:
            state_dir = Path(__file__).resolve().parents[2] / "data"
        self._state_file = state_dir / "floating_panels.json"
        self._state_dir = state_dir
        self._state_dir.mkdir(parents=True, exist_ok=True)
        self._panels: Dict[str, FloatingPanelConfig] = {}
        self._windows: Dict[str, Window] = {}
        self._callbacks: Dict[str, List[Callable]] = {}
        self._lock = threading.Lock()
        self._load()

    def _load(self) -> None:
        """加载保存的面板状态。"""
        try:
            if self._state_file.exists():
                data = json.loads(self._state_file.read_text(encoding="utf-8"))
                for pid, item in data.items():
                    self._panels[pid] = FloatingPanelConfig(
                        panel_id=pid,
                        title=item.get("title", ""),
                        width=item.get("width", 300),
                        height=item.get("height", 200),
                        x=item.get("x", 100),
                        y=item.get("y", 100),
                        is_on_top=item.get("is_on_top", True),
                        opacity=item.get("opacity", 1.0),
                        is_visible=item.get("is_visible", True),
                        url=item.get("url", ""),
                        html_content=item.get("html_content", ""),
                        extra=item.get("extra", {}),
                    )
        except Exception as e:
            print(f"[floating_panel] load failed: {e}")

    def save(self) -> bool:
        """保存面板状态。"""
        data = {}
        for pid, panel in self._panels.items():
            data[pid] = {
                "title": panel.title,
                "width": panel.width,
                "height": panel.height,
                "x": panel.x,
                "y": panel.y,
                "is_on_top": panel.is_on_top,
                "opacity": panel.opacity,
                "is_visible": panel.is_visible,
                "url": panel.url,
                "html_content": panel.html_content,
                "extra": panel.extra,
            }
        try:
            self._state_file.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            return True
        except Exception as e:
            print(f"[floating_panel] save failed: {e}")
            return False

    def create(self, config: FloatingPanelConfig) -> bool:
        """创建浮动面板。"""
        with self._lock:
            self._panels[config.panel_id] = config
        self.save()
        return True

    def get(self, panel_id: str) -> Optional[FloatingPanelConfig]:
        """获取面板配置。"""
        with self._lock:
            return self._panels.get(panel_id)

    def get_all(self) -> List[FloatingPanelConfig]:
        """获取所有面板配置。"""
        with self._lock:
            return list(self._panels.values())

    def update(self, panel_id: str, **kwargs: Any) -> bool:
        """更新面板配置。"""
        with self._lock:
            if panel_id not in self._panels:
                return False
            panel = self._panels[panel_id]
            for key, value in kwargs.items():
                if hasattr(panel, key):
                    setattr(panel, key, value)
        self.save()
        self._notify_change(panel_id)
        return True

    def delete(self, panel_id: str) -> bool:
        """删除面板。"""
        with self._lock:
            if panel_id in self._panels:
                del self._panels[panel_id]
                self._windows.pop(panel_id, None)
        self.save()
        return True

    def register_window(self, panel_id: str, window: Window) -> None:
        """注册面板窗口。"""
        with self._lock:
            self._windows[panel_id] = window

    def get_window(self, panel_id: str) -> Optional[Window]:
        """获取面板窗口。"""
        with self._lock:
            return self._windows.get(panel_id)

    def set_callback(self, event: str, callback: Callable) -> None:
        """设置回调。"""
        if event not in self._callbacks:
            self._callbacks[event] = []
        self._callbacks[event].append(callback)

    def _notify_change(self, panel_id: str) -> None:
        """通知变更。"""
        callbacks = self._callbacks.get("change", [])
        for cb in callbacks:
            try:
                cb(panel_id)
            except Exception as e:
                print(f"[floating_panel] callback error: {e}")

    def toggle_visibility(self, panel_id: str) -> bool:
        """切换面板可见性。"""
        with self._lock:
            if panel_id not in self._panels:
                return False
            panel = self._panels[panel_id]
            panel.is_visible = not panel.is_visible
            window = self._windows.get(panel_id)
        if window:
            try:
                if panel.is_visible:
                    window.show()
                else:
                    window.hide()
            except Exception as e:
                print(f"[floating_panel] toggle_visibility failed: {e}")
        self.save()
        return True

    def toggle_always_on_top(self, panel_id: str) -> bool:
        """切换置顶状态。"""
        with self._lock:
            if panel_id not in self._panels:
                return False
            panel = self._panels[panel_id]
            panel.is_on_top = not panel.is_on_top
        self.save()
        return True

    def set_opacity(self, panel_id: str, opacity: float) -> bool:
        """设置透明度。"""
        opacity = max(0.1, min(1.0, opacity))
        with self._lock:
            if panel_id not in self._panels:
                return False
            self._panels[panel_id].opacity = opacity
        self.save()
        return True


# 全局实例
_manager: Optional[FloatingPanelManager] = None
_manager_lock = threading.Lock()


def get_floating_panel_manager() -> FloatingPanelManager:
    """获取全局浮动面板管理器。"""
    global _manager
    with _manager_lock:
        if _manager is None:
            _manager = FloatingPanelManager()
        return _manager
