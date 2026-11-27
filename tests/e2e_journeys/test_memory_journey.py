"""E2E 旅程测试 - 记忆系统场景。

测试场景：
- 用户输入偏好"我喜欢简短回答"
- 验证：写入 long_term memory
- 新会话开始 → 验证偏好被加载
- 会话容量溢出 → 验证 short_term 淘汰

说明：三层的真实构造签名与历史测试写法不同，本文件按实际 API 改写：
- `LongTermMemory(root, user_id)` —— 没有 `persist` 参数（长期记忆**总是**落盘，
  这正是"跨会话持久"的被测行为）；方法是 `remember` / `recall`，不是 set/get。
- `MidTermMemory(root)` —— 没有 `user_id`（它按 **project_id** 组织，
  `user_id` 参数从来不存在），也没有 `persist`；方法是
  `add_note(project_id, text)` / `notes(project_id)`，不是 set/get。
- `ShortTermMemory(root, session_id, max_size, persist)` —— 签名一致，未改动。

运行方式：
    pytest tests/e2e_journeys/test_memory_journey.py -v
"""

from __future__ import annotations

import time

import pytest


@pytest.fixture
def temp_root(tmp_path):
    """创建临时目录用于测试"""
    return tmp_path


class TestMemoryJourney:
    """记忆系统场景测试"""

    def test_preference_write_to_long_term(self, temp_root):
        """验证用户偏好写入长期记忆"""
        from memory.long_term import LongTermMemory

        memory = LongTermMemory(root=temp_root, user_id="test_user")

        # 用户设置偏好
        preference = {"response_length": "short", "tone": "casual", "language": "zh-CN"}
        memory.remember("user_preference", preference)

        # 验证偏好已写入
        saved = memory.recall("user_preference")
        assert saved is not None
        assert saved.get("response_length") == "short"
        assert saved.get("language") == "zh-CN"

        # 确实落到了磁盘（长期记忆的核心承诺）
        assert (temp_root / "long_term" / "test_user" / "profile.json").exists()
        assert "user_preference" in memory.profile()

    def test_preference_loaded_in_new_session(self, temp_root):
        """验证新会话加载用户偏好"""
        from memory.long_term import LongTermMemory

        user_id = "test_user_002"

        # 1) 在第一个会话中设置偏好
        memory1 = LongTermMemory(root=temp_root, user_id=user_id)
        preference = {"response_length": "short", "tone": "casual"}
        memory1.remember("user_preference", preference)

        # 2) 新会话开始，加载偏好（全新的实例，只认磁盘）
        memory2 = LongTermMemory(root=temp_root, user_id=user_id)
        loaded_preference = memory2.recall("user_preference")

        # 验证偏好被加载
        assert loaded_preference is not None
        assert loaded_preference.get("response_length") == "short"
        assert loaded_preference.get("tone") == "casual"

    def test_long_term_isolated_by_user(self, temp_root):
        """不同 user_id 的偏好互不串味"""
        from memory.long_term import LongTermMemory

        alice = LongTermMemory(root=temp_root, user_id="alice")
        bob = LongTermMemory(root=temp_root, user_id="bob")

        alice.remember("lang", "zh-CN")
        bob.remember("lang", "en-US")

        assert alice.recall("lang") == "zh-CN"
        assert bob.recall("lang") == "en-US"
        assert LongTermMemory(root=temp_root, user_id="carol").recall("lang") is None
        assert sorted(LongTermMemory(root=temp_root, user_id="alice").list_users()) == ["alice", "bob"]

    def test_short_term_memory_expiry(self, temp_root):
        """验证短期记忆的容量淘汰机制（LRU）"""
        from memory.short_term import ShortTermMemory

        session_id = "test_expiry_session"
        memory = ShortTermMemory(root=temp_root, session_id=session_id, persist=False, max_size=100)

        # 添加会话数据（时间戳用于旅程描述，与淘汰机制无关）
        memory.set("session_data", {"message": "Hello", "timestamp": time.time()})
        assert memory.get("session_data") is not None

        # 写入远超容量的数据，触发淘汰
        for i in range(600):
            memory.set(f"msg_{i}", {"content": f"message {i}"})

        stats = memory.stats()
        assert stats["capacity"] == 100
        assert stats["size"] == 100, "容量上限应生效"
        assert stats["evictions"] > 0, "应发生过淘汰"

        # 最老的数据被淘汰，最新的留下
        assert memory.get("session_data") is None
        assert memory.get("msg_0") is None
        assert memory.get("msg_599") == {"content": "message 599"}

    def test_memory_journey_full_flow(self, temp_root):
        """完整记忆旅程：设置偏好 → 新会话加载 → 会话记忆"""
        from memory.short_term import ShortTermMemory
        from memory.long_term import LongTermMemory
        from memory.mid_term import MidTermMemory

        user_id = "test_user_003"
        session_id = "test_full_journey"

        # 1) 用户设置偏好到长期记忆
        long_term = LongTermMemory(root=temp_root, user_id=user_id)
        preference = {"response_length": "brief", "language": "zh-CN"}
        long_term.remember("preference", preference)

        # 2) 新会话开始，加载偏好
        loaded_pref = long_term.recall("preference")
        assert loaded_pref.get("response_length") == "brief"

        # 3) 创建短期记忆（会话级）
        short_term = ShortTermMemory(root=temp_root, session_id=session_id, persist=False)

        # 4) 添加会话消息
        short_term.set("msg_0", {"role": "user", "content": "找一些论文"})
        short_term.set("msg_1", {"role": "assistant", "content": "已找到 5 篇论文"})

        # 5) 添加中间层记忆（跨会话，按 project 归档）
        mid_term = MidTermMemory(root=temp_root)
        assert mid_term.add_note("proj_003", "machine learning", tags=["ml"]) is True

        # 6) 验证所有层级
        assert long_term.recall("preference") is not None
        assert short_term.get("msg_0") is not None
        notes = mid_term.notes("proj_003")
        assert len(notes) == 1
        assert notes[0]["text"] == "machine learning"
        assert notes[0]["tags"] == ["ml"]

        # 三层都能被跨层检索命中
        assert any(h["layer"] == "long_term" for h in long_term.search("brief"))
        assert any(h["layer"] == "mid_term" for h in mid_term.search("machine learning"))
        assert short_term.search("找一些论文"), "短期记忆应可搜索"

    def test_session_isolation(self, temp_root):
        """验证会话隔离（内存态 + 重新打开后的磁盘态）"""
        from memory.short_term import ShortTermMemory

        # 创建两个独立会话（落盘，重开后仍能各自读回）
        session_a = ShortTermMemory(root=temp_root, session_id="session_a", persist=True)
        session_b = ShortTermMemory(root=temp_root, session_id="session_b", persist=True)

        # 会话 A 存储数据
        session_a.set("data", {"content": "Session A data"})

        # 会话 B 存储数据
        session_b.set("data", {"content": "Session B data"})

        # 验证会话隔离
        assert session_a.get("data")["content"] == "Session A data"
        assert session_b.get("data")["content"] == "Session B data"

        # 每个 session_id 一个独立文件，磁盘上也不会串味
        assert (temp_root / "short_term" / "session_a.json").exists()
        assert (temp_root / "short_term" / "session_b.json").exists()

        # 新开一个同 id 的实例，只能读回自己那份
        reopened_a = ShortTermMemory(root=temp_root, session_id="session_a")
        reopened_b = ShortTermMemory(root=temp_root, session_id="session_b")
        assert reopened_a.get("data")["content"] == "Session A data"
        assert reopened_b.get("data")["content"] == "Session B data"

        # 没写过的会话读不到别人的东西
        assert ShortTermMemory(root=temp_root, session_id="session_c").get("data") is None

    def test_preference_persistence_across_sessions(self, temp_root):
        """验证跨会话偏好持久化"""
        from memory.long_term import LongTermMemory

        user_id = "persistent_user"

        # 会话 1: 设置偏好
        memory1 = LongTermMemory(root=temp_root, user_id=user_id)
        memory1.remember("style_preference", {"detail_level": "high", "format": "markdown"})

        # 模拟会话关闭...

        # 会话 2: 验证偏好持久化（全新实例，无内存状态）
        memory2 = LongTermMemory(root=temp_root, user_id=user_id)
        saved_style = memory2.recall("style_preference")

        assert saved_style is not None
        assert saved_style["detail_level"] == "high"
        assert saved_style["format"] == "markdown"

        # forget 后应真正消失
        assert memory2.forget("style_preference") is True
        assert LongTermMemory(root=temp_root, user_id=user_id).recall("style_preference") is None

    def test_memory_layers_interaction(self, temp_root):
        """验证记忆层级交互"""
        from memory.short_term import ShortTermMemory
        from memory.mid_term import MidTermMemory
        from memory.long_term import LongTermMemory

        user_id = "layer_test_user"
        session_id = "layer_test_session"

        long_term = LongTermMemory(root=temp_root, user_id=user_id)
        mid_term = MidTermMemory(root=temp_root)
        short_term = ShortTermMemory(root=temp_root, session_id=session_id, persist=False)

        # 长期记忆：用户画像
        long_term.remember("user_profile", {"name": "Test User", "expertise": "ML"})

        # 中期记忆：最近主题（按 project 归档，不是 user）
        project_id = "rag_project"
        mid_term.add_note(project_id, "Retrieval-Augmented Generation", tags=["rag"])

        # 短期记忆：当前会话
        short_term.set("current_query", "Find papers on RAG")

        # 验证各层数据
        assert long_term.recall("user_profile")["expertise"] == "ML"
        assert mid_term.notes(project_id)[0]["text"] == "Retrieval-Augmented Generation"
        assert short_term.get("current_query") == "Find papers on RAG"

        # 同一条线索在三层里都能被检索到（这是"分层记忆"的意义）
        assert long_term.search("ML")
        assert mid_term.search("Retrieval-Augmented Generation")
        assert short_term.search("Find papers on RAG")
