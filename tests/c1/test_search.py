"""tests/c1/test_search.py — C-010 跨层搜索测试。

测试 MemoryManager 的跨层搜索功能。
"""
import pytest
from memory.manager import MemoryManager
import tempfile
import shutil


class TestCrossLayerSearch:
    """跨层搜索测试"""

    @pytest.fixture
    def mem_manager(self):
        tmp = tempfile.mkdtemp()
        mem = MemoryManager(root_dir=tmp, session_id="test", user_id="user1")
        yield mem
        shutil.rmtree(tmp, ignore_errors=True)

    def test_search_short_term(self, mem_manager):
        """测试搜索短期记忆"""
        mem_manager.short.set("project_alpha", "alpha project data")
        mem_manager.short.set("project_beta", "beta project data")

        results = mem_manager.search("alpha")

        # 应该找到短期记忆中的结果
        short_results = [r for r in results if r.get("layer") == "short_term"]
        assert len(short_results) > 0

    def test_search_mid_term(self, mem_manager):
        """测试搜索中期记忆"""
        mem_manager.mid.add_note("test_project", "python machine learning notes", tags=["python"])

        results = mem_manager.search("python")

        # 应该找到中期记忆中的结果
        mid_results = [r for r in results if r.get("layer") == "mid_term"]
        assert len(mid_results) > 0

    def test_search_long_term(self, mem_manager):
        """测试搜索长期记忆"""
        mem_manager.long.remember("favorite_topic", "natural language processing")

        results = mem_manager.search("natural")

        # 应该找到长期记忆中的结果
        long_results = [r for r in results if r.get("layer") == "long_term"]
        assert len(long_results) > 0

    def test_search_empty_query(self, mem_manager):
        """测试空查询"""
        mem_manager.short.set("key", "value")

        results = mem_manager.search("")
        assert len(results) == 0

    def test_search_no_results(self, mem_manager):
        """测试无结果"""
        mem_manager.short.set("key", "value")

        results = mem_manager.search("nonexistent_key_xyz")
        assert len(results) == 0

    def test_search_limit(self, mem_manager):
        """测试结果数量限制"""
        for i in range(30):
            mem_manager.short.set(f"key_{i}", f"value {i}")

        results = mem_manager.search("value", limit=5)
        assert len(results) <= 5

    def test_search_sorting(self, mem_manager):
        """测试结果排序（按时间倒序）"""
        import time
        mem_manager.short.set("new_key", "new value")
        time.sleep(0.01)
        mem_manager.short.set("old_key", "old value")

        results = mem_manager.search("value")

        # 新条目应该在前面
        if len(results) >= 2:
            first_updated = results[0].get("updated_at", 0)
            second_updated = results[1].get("updated_at", 0)
            assert first_updated >= second_updated
