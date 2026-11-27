"""A-002-1 字体系统(等宽 + 可调大小)"""

# Auto-generated for spec A-002-1
# Goal: 字体系统(等宽 + 可调大小)

from typing import Literal

Family = Literal['system', 'monospace', 'chinese']
Size = Literal['small', 'medium', 'large', 'xlarge']
SCALES = {'small': 0.85, 'medium': 1.0, 'large': 1.15, 'xlarge': 1.3}
FAMILIES = {
    'system': '-apple-system, BlinkMacSystemFont, sans-serif',
    'monospace': 'SF Mono, Menlo, Monaco, Courier New, monospace',
    'chinese': 'Source Han Sans SC, Noto Sans SC, sans-serif',
}

class FontSystem:
    def __init__(self, family: Family = 'system', size: Size = 'medium'):
        self.family = family
        self.size = size

    def scale(self) -> float:
        return SCALES[self.size]

    def family_str(self) -> str:
        return FAMILIES[self.family]
