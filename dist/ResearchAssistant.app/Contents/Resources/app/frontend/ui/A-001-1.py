"""A-001-1 主题切换(明暗/system 跟随)"""

# Auto-generated for spec A-001-1
# Goal: 主题切换(明暗/system 跟随)

from __future__ import annotations
from typing import Literal

Theme = Literal['light', 'dark', 'system']

class ThemeSwitcher:
    def __init__(self, current: Theme = 'system'):
        self.current = current

    def set_theme(self, theme: Theme) -> None:
        self.current = theme

    def resolve(self, system_dark: bool) -> str:
        if self.current == 'system':
            return 'dark' if system_dark else 'light'
        return self.current
