"""A-008-1 骨架屏(loading skeleton)"""

# Auto-generated for spec A-008-1
# Goal: 骨架屏(loading skeleton)

from dataclasses import dataclass

@dataclass
class SkeletonLine:
    width_percent: int

class SkeletonScreen:
    def __init__(self, lines: int = 3):
        self.lines = [SkeletonLine(width_percent=80 - i * 20) for i in range(lines)]

    def html(self) -> str:
        line_html = ''.join(
            f'<div class="line-skeleton" style="width: {l.width_percent}%"></div>'
            for l in self.lines
        )
        return f'<div class="msg skeleton"><div class="avatar-skeleton"></div><div class="content-skeleton">{line_html}</div></div>'
