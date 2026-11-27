"""A-007-1 动画(消息淡入 + 按钮加载)"""

# Auto-generated for spec A-007-1
# Goal: 动画(消息淡入 + 按钮加载)

from dataclasses import dataclass

@dataclass
class Animation:
    name: str
    duration_ms: int
    easing: str = 'ease-out'

class AnimationManager:
    FADE_IN = Animation('fadeInSlide', 200)
    TYPING = Animation('typingCursor', 1000)
    SPIN = Animation('spin', 1000, 'linear')

    def get(self, name: str):
        for a in (self.FADE_IN, self.TYPING, self.SPIN):
            if a.name == name:
                return a
        return None

    def css(self, anim) -> str:
        return f'animation: {anim.name} {anim.duration_ms}ms {anim.easing} forwards;'
