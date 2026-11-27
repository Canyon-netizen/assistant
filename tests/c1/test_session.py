"""tests/c1/test_session.py — C-007 跨会话追踪测试。

测试 SessionManager 的会话管理功能。
"""
import pytest
import time
import threading
from memory.session import SessionManager, Session


class TestSessionManager:
    """会话管理器测试"""

    def test_create_session(self):
        """测试创建会话"""
        mgr = SessionManager()
        session = mgr.create_session("user1")

        assert session.user_id == "user1"
        assert session.session_id is not None
        assert session.context == {}
        assert session.history == []

    def test_get_session(self):
        """测试获取会话"""
        mgr = SessionManager()
        session = mgr.create_session("user1")

        retrieved = mgr.get_session(session.session_id)
        assert retrieved is not None
        assert retrieved.session_id == session.session_id

    def test_update_context(self):
        """测试更新上下文"""
        mgr = SessionManager()
        session = mgr.create_session("user1")

        mgr.update_context(session.session_id, "last_topic", "python")
        mgr.update_context(session.session_id, "preference", "dark_mode")

        updated = mgr.get_session(session.session_id)
        assert updated.context["last_topic"] == "python"
        assert updated.context["preference"] == "dark_mode"

    def test_add_to_history(self):
        """测试添加历史记录"""
        mgr = SessionManager()
        session = mgr.create_session("user1")

        mgr.add_to_history(session.session_id, {"role": "user", "content": "Hello"})
        mgr.add_to_history(session.session_id, {"role": "assistant", "content": "Hi!"})

        updated = mgr.get_session(session.session_id)
        assert len(updated.history) == 2
        assert "timestamp" in updated.history[0]

    def test_session_timeout(self):
        """测试会话超时"""
        mgr = SessionManager(session_timeout=1)
        session = mgr.create_session("user1")

        # 会话应该存在
        assert mgr.get_session(session.session_id) is not None

        # 等待超时
        time.sleep(1.5)

        # 会话应该过期
        assert mgr.get_session(session.session_id) is None

    def test_cleanup_expired(self):
        """测试清理过期会话"""
        mgr = SessionManager(session_timeout=1)
        s1 = mgr.create_session("user1")
        s2 = mgr.create_session("user2")

        time.sleep(1.5)

        count = mgr.cleanup_expired()
        assert count == 2

    def test_get_user_active_session(self):
        """测试获取用户活跃会话"""
        mgr = SessionManager()
        session = mgr.create_session("user1")

        active = mgr.get_user_active_session("user1")
        assert active is not None
        assert active.session_id == session.session_id

    def test_thread_safety(self):
        """测试线程安全"""
        mgr = SessionManager()
        errors = []

        def worker(user_id):
            try:
                for _ in range(50):
                    s = mgr.create_session(user_id)
                    mgr.get_session(s.session_id)
                    mgr.update_context(s.session_id, "key", "value")
            except Exception as e:
                errors.append(e)

        threads = [threading.Thread(target=worker, args=(f"user{i}",)) for i in range(10)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert len(errors) == 0

    def test_delete_session(self):
        """测试删除会话"""
        mgr = SessionManager()
        session = mgr.create_session("user1")

        assert mgr.delete_session(session.session_id) is True
        assert mgr.get_session(session.session_id) is None

    def test_get_all_sessions(self):
        """测试获取所有会话"""
        mgr = SessionManager()
        mgr.create_session("user1")
        mgr.create_session("user1")
        mgr.create_session("user2")

        all_sessions = mgr.get_all_sessions()
        assert len(all_sessions) == 3

        user1_sessions = mgr.get_all_sessions("user1")
        assert len(user1_sessions) == 2
