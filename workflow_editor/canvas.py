"""工作流编辑器画布。

前端画布视口与坐标系统。
"""
from __future__ import annotations

from typing import Any, Callable, Dict, Optional, Tuple


class CanvasViewport:
    """画布视口 - 支持平移和缩放。"""

    MIN_SCALE = 0.25
    MAX_SCALE = 2.5

    def __init__(self, viewport_el: Any = None, world_el: Any = None,
                 on_change: Optional[Callable] = None):
        self.viewport = viewport_el
        self.world = world_el
        self.scale = 1.0
        self.tx = 0.0
        self.ty = 0.0
        self.on_change = on_change or (lambda s, tx, ty: None)

    def screen_to_world(self, client_x: float, client_y: float) -> Tuple[float, float]:
        """屏幕坐标转换为世界坐标。"""
        if self.viewport:
            r = self.viewport.getBoundingClientRect()
            return (
                (client_x - r.left - self.tx) / self.scale,
                (client_y - r.top - self.ty) / self.scale,
            )
        return (client_x, client_y)

    def world_to_screen(self, x: float, y: float) -> Tuple[float, float]:
        """世界坐标转换为屏幕坐标。"""
        if self.viewport:
            r = self.viewport.getBoundingClientRect()
            return (
                r.left + x * self.scale + self.tx,
                r.top + y * self.scale + self.ty,
            )
        return (x, y)

    def apply(self) -> None:
        """应用变换。"""
        if self.world:
            self.world.style.transform = f"translate({self.tx}px, {self.ty}px) scale({self.scale})"
        self.on_change(self.scale, self.tx, self.ty)

    def zoom_at(self, factor: float, client_x: float, client_y: float) -> None:
        """以指定点为锚点缩放。"""
        next_scale = min(self.MAX_SCALE, max(self.MIN_SCALE, self.scale * factor))
        if self.viewport:
            r = self.viewport.getBoundingClientRect()
            px = client_x - r.left
            py = client_y - r.top
            self.tx = px - (px - self.tx) * (next_scale / self.scale)
            self.ty = py - (py - self.ty) * (next_scale / self.scale)
        self.scale = next_scale
        self.apply()

    def pan_by(self, dx: float, dy: float) -> None:
        """平移画布。"""
        self.tx += dx
        self.ty += dy
        self.apply()

    def set_scale(self, scale: float) -> None:
        """设置缩放比例。"""
        self.scale = min(self.MAX_SCALE, max(self.MIN_SCALE, scale))
        self.apply()

    def reset(self) -> None:
        """重置视口。"""
        self.scale = 1.0
        self.tx = 0.0
        self.ty = 0.0
        self.apply()

    def fit_to_content(self, content_bounds: Dict[str, float]) -> None:
        """适应内容。"""
        if not self.viewport or not content_bounds:
            return

        r = self.viewport.getBoundingClientRect()
        width = content_bounds.get("width", r.width)
        height = content_bounds.get("height", r.height)
        offset_x = content_bounds.get("x", 0)
        offset_y = content_bounds.get("y", 0)

        # 计算缩放
        scale_x = (r.width - 40) / width if width > 0 else 1.0
        scale_y = (r.height - 40) / height if height > 0 else 1.0
        self.scale = min(scale_x, scale_y, self.MAX_SCALE)

        # 计算平移
        self.tx = (r.width - width * self.scale) / 2 - offset_x * self.scale
        self.ty = (r.height - height * self.scale) / 2 - offset_y * self.scale

        self.apply()


# 全局视口实例
viewport = CanvasViewport()
