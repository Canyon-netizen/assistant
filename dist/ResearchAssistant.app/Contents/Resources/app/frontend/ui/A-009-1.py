"""A-009-1 滚动行为(自动滚 + 保留用户位置)"""

# Auto-generated for spec A-009-1
# Goal: 滚动行为(自动滚 + 保留用户位置)

class ScrollBehavior:
    THRESHOLD_PX = 100

    def __init__(self):
        self.user_scrolled_up = False

    def on_scroll(self, scroll_top: int, scroll_height: int, client_height: int) -> None:
        distance_from_bottom = scroll_height - scroll_top - client_height
        self.user_scrolled_up = distance_from_bottom > self.THRESHOLD_PX

    def should_auto_scroll(self) -> bool:
        return not self.user_scrolled_up
