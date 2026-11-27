"""app.integration.deep_link — 深度链接 + OAuth 回跳。

处理 deep link 和 OAuth 授权回调。
"""
from __future__ import annotations
import json
import threading
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import parse_qs, urlparse
import logging
logger = logging.getLogger(__name__)

# 深度链接存储
_DEEP_LINK_FILE = Path(__file__).resolve().parents[2] / "data" / "deep_links.json"


class DeepLink:
    """深度链接处理器。"""

    def __init__(self, data_file: Optional[Path] = None) -> None:
        self._file = data_file or _DEEP_LINK_FILE
        self._file.parent.mkdir(parents=True, exist_ok=True)
        self._handlers: Dict[str, Callable] = {}
        self._oauth_callbacks: Dict[str, Callable] = {}
        self._lock = threading.Lock()

    def register_handler(self, scheme: str, handler: Callable) -> None:
        """注册处理器。"""
        self._handlers[scheme] = handler

    def register_oauth_callback(self, provider: str, callback: Callable) -> None:
        """注册 OAuth 回调。"""
        self._oauth_callbacks[provider] = callback

    def handle_url(self, url: str) -> bool:
        """处理深度链接 URL。

        Args:
            url: 深度链接 URL

        Returns:
            是否成功处理
        """
        try:
            parsed = urlparse(url)
            scheme = parsed.scheme

            handler = self._handlers.get(scheme)
            if handler:
                handler(url)
                return True

            # 检查是否是 OAuth 回调
            if "oauth" in url or "callback" in url:
                return self._handle_oauth_callback(url)

            return False
        except Exception as e:
            print(f"[deep_link] handle_url failed: {e}")
            return False

    def _handle_oauth_callback(self, url: str) -> bool:
        """处理 OAuth 回调。"""
        try:
            parsed = urlparse(url)
            query = parse_qs(parsed.query)

            # 提取 OAuth 参数
            code = query.get("code", [None])[0]
            state = query.get("state", [None])[0]
            error = query.get("error", [None])[0]

            if error:
                print(f"[deep_link] OAuth error: {error}")
                return False

            if code and state:
                # 查找对应的 provider
                for provider, callback in self._oauth_callbacks.items():
                    if state.startswith(provider):
                        callback(code, state, query)
                        return True

            return False
        except Exception as e:
            print(f"[deep_link] oauth callback failed: {e}")
            return False

    def save_pending_link(self, link_data: Dict[str, Any]) -> bool:
        """保存待处理的深度链接。"""
        try:
            with self._lock:
                existing = []
                if self._file.exists():
                    try:
                        existing = json.loads(self._file.read_text(encoding="utf-8"))
                    except Exception as _exc:
                        logger.debug("Ignored error in app/integration/deep_link.py:96: %s", _exc)
                existing.append(link_data)
                # 只保留最近 50 条
                existing = existing[-50:]
                self._file.write_text(json.dumps(existing, ensure_ascii=False, indent=2), encoding="utf-8")
            return True
        except Exception as e:
            print(f"[deep_link] save failed: {e}")
            return False

    def get_pending_links(self, limit: int = 10) -> List[Dict[str, Any]]:
        """获取待处理的深度链接。"""
        try:
            with self._lock:
                if self._file.exists():
                    data = json.loads(self._file.read_text(encoding="utf-8"))
                    return data[-limit:]
        except Exception as e:
            print(f"[deep_link] load failed: {e}")
        return []

    def clear_pending_links(self) -> bool:
        """清空待处理的深度链接。"""
        try:
            with self._lock:
                if self._file.exists():
                    self._file.unlink()
            return True
        except Exception as e:
            print(f"[deep_link] clear failed: {e}")
            return False


# OAuth 状态管理
class OAuthState:
    """OAuth 状态管理。"""

    def __init__(self) -> None:
        self._states: Dict[str, Dict[str, Any]] = {}
        self._lock = threading.Lock()

    def create(self, provider: str, redirect_uri: str, **extra: Any) -> str:
        """创建 OAuth 状态。"""
        import secrets
        state = f"{provider}:{secrets.token_urlsafe(16)}"
        with self._lock:
            self._states[state] = {
                "provider": provider,
                "redirect_uri": redirect_uri,
                "created_at": __import__("time").time(),
                **extra,
            }
        return state

    def get(self, state: str) -> Optional[Dict[str, Any]]:
        """获取 OAuth 状态。"""
        with self._lock:
            return self._states.get(state)

    def remove(self, state: str) -> bool:
        """移除 OAuth 状态。"""
        with self._lock:
            if state in self._states:
                del self._states[state]
                return True
        return False

    def cleanup(self, max_age: int = 600) -> None:
        """清理过期的状态。"""
        import time
        with self._lock:
            now = time.time()
            expired = [s for s, data in self._states.items() if now - data["created_at"] > max_age]
            for s in expired:
                del self._states[s]


# 全局实例
_deep_link: Optional[DeepLink] = None
_oauth_state: Optional[OAuthState] = None


def get_deep_link() -> DeepLink:
    """获取全局深度链接实例。"""
    global _deep_link
    if _deep_link is None:
        _deep_link = DeepLink()
    return _deep_link


def get_oauth_state() -> OAuthState:
    """获取全局 OAuth 状态实例。"""
    global _oauth_state
    if _oauth_state is None:
        _oauth_state = OAuthState()
    return _oauth_state
