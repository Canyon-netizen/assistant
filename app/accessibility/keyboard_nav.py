"""键盘全导航模块 - Tab 顺序 + 焦点环。

A9 无障碍规格实现。
遵循"防御性输入 + 优雅降级"模板。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Optional, List


@dataclass
class KeyboardNavConfig:
    """键盘导航配置。"""
    enable_focus_trap: bool = True
    enable_roving_list: bool = True
    enable_global_keys: bool = True
    focusable_selector: str = (
        "a[href],button:not([disabled]),input:not([disabled]),"
        "textarea:not([disabled]),select,[tabindex]:not([tabindex='-1'])"
    )


@dataclass
class KeyboardNavState:
    """键盘导航状态。"""
    last_focused_element: Optional[str] = None
    active_list_id: Optional[str] = None


class KeyboardNav:
    """键盘导航管理器。

    提供：
    - 弹窗焦点陷阱（Focus Trap）
    - 列表方向键导航（Roving Tabindex）
    - 全局快捷键（/ 聚焦搜索、F6 区域跳转、Esc 回输入框）
    """

    def __init__(self, config: Optional[KeyboardNavConfig] = None):
        self._config = config or KeyboardNavConfig()
        self._state = KeyboardNavState()
        self._roving_handlers: List[dict] = []

    def get_config(self) -> KeyboardNavConfig:
        """获取配置（防御性返回）。"""
        return self._config

    def set_last_focused(self, element_id: Optional[str]) -> None:
        """记录焦点元素（供弹窗关闭后恢复）。"""
        if element_id:
            self._state.last_focused_element = element_id

    def get_last_focused(self) -> Optional[str]:
        """获取上次焦点元素。"""
        return self._state.last_focused_element

    def generate_focus_trap_js(self) -> str:
        """生成焦点陷阱 JavaScript 代码。"""
        selector = self._config.focusable_selector.replace("'", "\\'")
        return f"""
(function() {{
  const FOCUSABLE = '{selector}';
  let lastFocused = null;
  window._a11yFocusTrap = function(modalId) {{
    const modal = document.getElementById(modalId);
    if (!modal) return;
    lastFocused = document.activeElement;
  }};
  window._a11yRestoreFocus = function() {{
    if (lastFocused) {{
      try {{ lastFocused.focus(); }} catch(e) {{}}
      lastFocused = null;
    }}
  }};
  document.addEventListener('keydown', function(e) {{
    const modal = document.querySelector('.settings-bg.open, .modal-bg:not([style*="display: none"])');
    if (!modal) return;
    if (e.key === 'Escape') {{
      const closeBtn = modal.querySelector('[data-close], .settings-close, .modal-close');
      if (closeBtn) closeBtn.click();
      return;
    }}
    if (e.key !== 'Tab') return;
    const items = Array.from(modal.querySelectorAll(FOCUSABLE)).filter(el => {{
      const style = window.getComputedStyle(el);
      return style.display !== 'none' && style.visibility !== 'hidden' && el.offsetParent !== null;
    }});
    if (!items.length) return;
    const first = items[0], last = items[items.length - 1];
    if (e.shiftKey && document.activeElement === first) {{
      e.preventDefault(); last.focus();
    }} else if (!e.shiftKey && document.activeElement === last) {{
      e.preventDefault(); first.focus();
    }}
  }});
}})();
"""

    def generate_roving_list_js(self, list_id: str, item_selector: str) -> str:
        """生成列表方向键导航 JavaScript 代码。"""
        return f"""
(function() {{
  const list = document.getElementById('{list_id}');
  if (!list) return;
  list.setAttribute('role', 'listbox');
  list.setAttribute('aria-label', '{list_id}');
  const items = list.querySelectorAll('{item_selector}');
  items.forEach((el, i) => {{
    el.setAttribute('role', 'option');
    el.setAttribute('tabindex', i === 0 ? '0' : '-1');
  }});
  list.addEventListener('keydown', function(e) {{
    const current = document.activeElement;
    if (!current || !list.contains(current)) return;
    const allItems = Array.from(list.querySelectorAll('{item_selector}'));
    const idx = allItems.indexOf(current);
    if (idx < 0) return;
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {{
      e.preventDefault();
      const delta = e.key === 'ArrowDown' ? 1 : -1;
      const nextIdx = (idx + delta + allItems.length) % allItems.length;
      allItems.forEach(el => el.setAttribute('tabindex', '-1'));
      allItems[nextIdx].setAttribute('tabindex', '0');
      allItems[nextIdx].focus();
    }} else if (e.key === 'Enter' || e.key === ' ') {{
      e.preventDefault();
      current.click();
    }}
  }});
}})();
"""

    def generate_global_keys_js(self) -> str:
        """生成全局快捷键 JavaScript 代码。"""
        return """
(function() {
  document.addEventListener('keydown', function(e) {
    const inInput = ['TEXTAREA', 'INPUT'].includes(document.activeElement?.tagName);
    if (inInput && e.key !== 'Escape') return;

    // / 聚焦搜索
    if (e.key === '/' && !inInput) {
      e.preventDefault();
      const search = document.getElementById('history-search') || document.getElementById('search-input');
      if (search) search.focus();
    }

    // F6 区域间跳转
    if (e.key === 'F6') {
      e.preventDefault();
      const regions = ['history-search', 'session-list', 'messages', 'input'];
      const cur = document.activeElement?.id;
      const idx = cur && regions.includes(cur) ? regions.indexOf(cur) : -1;
      const next = regions[(idx + 1) % regions.length];
      const el = document.getElementById(next);
      if (el) el.focus();
    }

    // Esc 焦点回输入框
    if (e.key === 'Escape') {
      const input = document.getElementById('input');
      if (input && document.activeElement !== input) {
        input.focus();
      }
    }
  });
})();
"""

    def generate_all_js(self) -> str:
        """生成所有键盘导航 JavaScript 代码。"""
        return (
            self.generate_focus_trap_js()
            + self.generate_roving_list_js('session-list', '.session-item')
            + self.generate_roving_list_js('skill-list', '.skill-item')
            + self.generate_global_keys_js()
        )

    @staticmethod
    def get_focusable_selector() -> str:
        """获取焦点元素选择器（静态方法）。"""
        return (
            "a[href],button:not([disabled]),input:not([disabled]),"
            "textarea:not([disabled]),select,[tabindex]:not([tabindex='-1'])"
        )
