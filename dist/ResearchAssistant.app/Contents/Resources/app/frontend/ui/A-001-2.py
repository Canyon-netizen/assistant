"""A-001-2 主题强调色(accent colors)"""

# Auto-generated for spec A-001-2
# Goal: 主题强调色(accent colors)

from typing import Literal

Accent = Literal['blue', 'green', 'purple', 'orange', 'pink']
PALETTE = {
    'blue': '#3b82f6', 'green': '#10b981',
    'purple': '#8b5cf6', 'orange': '#f97316',
    'pink': '#ec4899',
}

class AccentColors:
    def __init__(self, accent: Accent = 'blue'):
        self.accent = accent

    def hex(self) -> str:
        return PALETTE[self.accent]

    def available(self) -> list[str]:
        return list(PALETTE.keys())
