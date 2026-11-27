"""A-003-1 消息气泡(用户右/AI 左/系统居中/错误/成功)"""

# Auto-generated for spec A-003-1
# Goal: 消息气泡(用户右/AI 左/系统居中/错误/成功)

from typing import Literal

Role = Literal['user', 'assistant', 'system', 'error', 'success']

class MessageBubble:
    def __init__(self, role: Role, content: str):
        self.role = role
        self.content = content

    def css_class(self) -> str:
        return f'msg {self.role}'

    def is_left_aligned(self) -> bool:
        return self.role in ('assistant', 'system', 'error', 'success')

    def is_right_aligned(self) -> bool:
        return self.role == 'user'
