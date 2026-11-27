"""减少动画模式模块。

A9 无障碍规格实现。
遵循"防御性输入 + 优雅降级"模板。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional


@dataclass
class MotionReduceConfig:
    """减少动画配置。"""
    enabled: bool = False
    follow_system: bool = True


class MotionReduce:
    """减少动画模式管理器。

    提供：
    - prefers-reduced-motion 监听
    - CSS 动画/过渡禁用
    """

    def __init__(self, config: Optional[MotionReduceConfig] = None):
        self._config = config or MotionReduceConfig()

    def get_config(self) -> MotionReduceConfig:
        """获取配置。"""
        return self._config

    def set_enabled(self, enabled: bool) -> None:
        """设置减少动画模式。"""
        self._config.enabled = enabled

    def is_enabled(self) -> bool:
        """检查是否启用。"""
        return self._config.enabled

    def generate_css(self) -> str:
        """生成减少动画 CSS。"""
        return """
/* 减少动画模式 (A-079-3) */
@media (prefers-reduced-motion: reduce) {
  *,
  *::before,
  *::after {
    animation-duration: 0.01ms !important;
    animation-iteration-count: 1 !important;
    transition-duration: 0.01ms !important;
    scroll-behavior: auto !important;
  }
}
[data-motion-reduce="true"] *,
[data-motion-reduce="true"] *::before,
[data-motion-reduce="true"] *::after {
  animation-duration: 0.01ms !important;
  animation-iteration-count: 1 !important;
  transition-duration: 0.01ms !important;
  scroll-behavior: auto !important;
}
"""

    def generate_js(self) -> str:
        """生成减少动画 JavaScript。"""
        return """
(function() {
  const STORAGE_KEY = 'motion_reduce';
  const SYSTEM_KEY = 'motion_reduce_follow_system';

  window.MotionReduce = {
    set: function(enabled) {
      document.documentElement.setAttribute('data-motion-reduce', enabled ? 'true' : 'false');
      try { localStorage.setItem(STORAGE_KEY, enabled ? '1' : '0'); } catch {}
    },
    get: function() {
      try { return localStorage.getItem(STORAGE_KEY) === '1'; } catch { return false; }
    },
    setFollowSystem: function(enabled) {
      try { localStorage.setItem(SYSTEM_KEY, enabled ? '1' : '0'); } catch {}
      if (enabled) this._syncFromSystem();
    },
    _syncFromSystem: function() {
      try {
        if (localStorage.getItem(SYSTEM_KEY) !== '1') return;
        const mq = window.matchMedia('(prefers-reduced-motion: reduce)');
        const apply = function() {
          document.documentElement.setAttribute('data-motion-reduce', mq.matches ? 'true' : 'false');
        };
        apply();
        mq.addEventListener('change', apply);
      } catch {}
    },
    init: function() {
      this._syncFromSystem();
      const saved = this.get();
      if (saved !== undefined) this.set(saved);
    }
  };
  window.MotionReduce.init();
})();
"""
