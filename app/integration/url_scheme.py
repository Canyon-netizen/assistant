"""app.integration.url_scheme — assistant:// URL Scheme 处理。

注册并处理 assistant:// 协议，用于深度链接唤起应用。
"""
from __future__ import annotations
import re
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import parse_qs, urlparse

# URL Scheme 常量
SCHEME = "assistant"
DEFAULT_PORT = 7860


class URLScheme:
    """URL Scheme 处理器。"""

    # 支持的动作
    ACTIONS = {
        "chat": "打开对话",
        "search": "执行搜索",
        "session": "打开会话",
        "settings": "打开设置",
        "skill": "执行技能",
    }

    def __init__(self) -> None:
        self._handlers: Dict[str, Callable] = {}
        self._default_handler: Optional[Callable] = None

    def register_handler(self, action: str, handler: Callable) -> None:
        """注册动作处理器。"""
        self._handlers[action] = handler

    def set_default_handler(self, handler: Callable) -> None:
        """设置默认处理器。"""
        self._default_handler = handler

    def parse(self, url: str) -> Optional[Dict[str, Any]]:
        """解析 URL。

        Args:
            url: assistant://... 格式的 URL

        Returns:
            解析后的数据，包含 action, params 等字段
        """
        try:
            parsed = urlparse(url)
            if parsed.scheme != SCHEME:
                return None

            # 提取动作和路径
            path = parsed.netloc + parsed.path
            action = path.strip("/") if path else "chat"

            # 解析查询参数
            params = {}
            if parsed.query:
                query_params = parse_qs(parsed.query)
                # 简化：只取第一个值
                for key, values in query_params.items():
                    params[key] = values[0] if values else ""

            return {
                "action": action,
                "params": params,
                "raw_url": url,
            }
        except Exception as e:
            print(f"[url_scheme] parse failed: {e}")
            return None

    def handle(self, url: str) -> bool:
        """处理 URL。

        Args:
            url: 要处理的 URL

        Returns:
            是否成功处理
        """
        parsed = self.parse(url)
        if not parsed:
            return False

        action = parsed["action"]
        params = parsed["params"]

        # 查找处理器
        handler = self._handlers.get(action)
        if handler:
            try:
                handler(params)
                return True
            except Exception as e:
                print(f"[url_scheme] handler error: {e}")
                return False

        # 使用默认处理器
        if self._default_handler:
            try:
                self._default_handler(parsed)
                return True
            except Exception as e:
                print(f"[url_scheme] default handler error: {e}")
                return False

        return False

    def build_url(self, action: str, **params: str) -> str:
        """构建 URL。

        Args:
            action: 动作名称
            **params: 查询参数

        Returns:
            完整的 assistant:// URL
        """
        query = "&".join(f"{k}={v}" for k, v in params.items())
        if query:
            return f"{SCHEME}://{action}?{query}"
        return f"{SCHEME}://{action}"

    def get_actions(self) -> Dict[str, str]:
        """获取支持的动作列表。"""
        return dict(self.ACTIONS)


# 预定义的 URL 模板
URL_TEMPLATES = {
    "new_chat": "assistant://chat?new=1",
    "search": "assistant://search?q={query}",
    "open_session": "assistant://session?id={session_id}",
    "open_settings": "assistant://settings",
    "run_skill": "assistant://skill?name={skill_name}&input={input}",
}


def build_chat_url() -> str:
    """构建新建对话 URL。"""
    return URL_TEMPLATES["new_chat"]


def build_search_url(query: str) -> str:
    """构建搜索 URL。"""
    return URL_TEMPLATES["search"].format(query=query)


def build_session_url(session_id: str) -> str:
    """构建会话 URL。"""
    return URL_TEMPLATES["open_session"].format(session_id=session_id)


def build_settings_url() -> str:
    """构建设置 URL。"""
    return URL_TEMPLATES["open_settings"]


def build_skill_url(skill_name: str, input_text: str = "") -> str:
    """构建技能 URL。"""
    return URL_TEMPLATES["run_skill"].format(skill_name=skill_name, input=input_text)


# 全局实例
_url_scheme: Optional[URLScheme] = None


def get_url_scheme() -> URLScheme:
    """获取全局 URL Scheme 实例。"""
    global _url_scheme
    if _url_scheme is None:
        _url_scheme = URLScheme()
    return _url_scheme
