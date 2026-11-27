"""memory.session — 跨会话状态追踪（C-007）。

SessionManager: 会话管理器，支持会话创建、上下文更新、历史记录
Session: 会话数据结构
"""
from __future__ import annotations

import uuid
import time
from typing import Any, Dict, Optional, List
from dataclasses import dataclass, field
from collections import defaultdict
import threading


@dataclass
class Session:
    """会话数据"""
    session_id: str
    user_id: str
    created_at: float
    last_active: float
    context: Dict[str, Any] = field(default_factory=dict)
    history: List[Dict[str, Any]] = field(default_factory=list)
    metadata: Dict[str, Any] = field(default_factory=dict)


class SessionManager:
    """会话管理器"""

    def __init__(self, session_timeout: int = 3600):
        self.session_timeout = session_timeout
        self._sessions: Dict[str, Session] = {}
        self._user_sessions: Dict[str, List[str]] = defaultdict(list)
        self._lock = threading.Lock()

    def create_session(self, user_id: str, metadata: Optional[Dict] = None) -> Session:
        """创建新会话"""
        session_id = str(uuid.uuid4())
        now = time.time()

        session = Session(
            session_id=session_id,
            user_id=user_id,
            created_at=now,
            last_active=now,
            metadata=metadata or {}
        )

        with self._lock:
            self._sessions[session_id] = session
            self._user_sessions[user_id].append(session_id)

        return session

    def get_session(self, session_id: str) -> Optional[Session]:
        """获取会话"""
        with self._lock:
            session = self._sessions.get(session_id)
            if session and time.time() - session.last_active < self.session_timeout:
                session.last_active = time.time()
                return session
            return None

    def get_user_active_session(self, user_id: str) -> Optional[Session]:
        """获取用户的活跃会话"""
        with self._lock:
            session_ids = self._user_sessions.get(user_id, [])
            for sid in reversed(session_ids):
                session = self._sessions.get(sid)
                if session and time.time() - session.last_active < self.session_timeout:
                    session.last_active = time.time()
                    return session
            return None

    def update_context(self, session_id: str, key: str, value: Any) -> bool:
        """更新会话上下文"""
        session = self.get_session(session_id)
        if session:
            session.context[key] = value
            return True
        return False

    def add_to_history(self, session_id: str, entry: Dict[str, Any]) -> bool:
        """添加历史记录"""
        session = self.get_session(session_id)
        if session:
            session.history.append({
                **entry,
                "timestamp": time.time()
            })
            return True
        return False

    def cleanup_expired(self) -> int:
        """清理过期会话"""
        now = time.time()
        expired = []

        with self._lock:
            for sid, session in self._sessions.items():
                if now - session.last_active > self.session_timeout:
                    expired.append(sid)

            for sid in expired:
                if sid in self._sessions:
                    uid = self._sessions[sid].user_id
                    del self._sessions[sid]
                    if uid in self._user_sessions and sid in self._user_sessions[uid]:
                        self._user_sessions[uid].remove(sid)

        return len(expired)

    def get_all_sessions(self, user_id: Optional[str] = None) -> List[Session]:
        """获取所有会话（可选按用户过滤）"""
        with self._lock:
            if user_id:
                return [s for s in self._sessions.values() if s.user_id == user_id]
            return list(self._sessions.values())

    def delete_session(self, session_id: str) -> bool:
        """删除会话"""
        with self._lock:
            if session_id in self._sessions:
                uid = self._sessions[session_id].user_id
                del self._sessions[session_id]
                if uid in self._user_sessions and session_id in self._user_sessions[uid]:
                    self._user_sessions[uid].remove(session_id)
                return True
            return False
