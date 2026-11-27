"""A-010-1 深色主题细节(代码/链接/按钮)"""

# Auto-generated for spec A-010-1
# Goal: 深色主题细节(代码/链接/按钮)

from dataclasses import dataclass, field

@dataclass
class DarkColors:
    bg_code: str = '#1a1f26'
    fg_code: str = '#e8eaed'
    keyword: str = '#c678dd'
    string: str = '#98c379'
    number: str = '#d19a66'
    comment: str = '#5c6370'
    function: str = '#61afef'
    cls_name: str = '#e5c07b'
    link: str = '#4a9eff'

class DarkThemeDetails:
    def css_vars(self) -> dict:
        c = DarkColors()
        return {
            '--dark-bg-code': c.bg_code,
            '--dark-fg-code': c.fg_code,
            '--dark-link': c.link,
        }
