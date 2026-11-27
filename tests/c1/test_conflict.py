"""tests/c1/test_conflict.py — C-008 冲突检测测试。

测试 ConflictDetector 的并发写入冲突处理功能。
"""
import pytest
import time
import threading
from memory.conflict import ConflictDetector, ConflictStrategy, VersionedValue


class TestConflictDetector:
    """冲突检测器测试"""

    def test_last_write_wins(self):
        """测试最后写入胜出策略"""
        detector = ConflictDetector(strategy=ConflictStrategy.LAST_WRITE_WINS)

        detector.write("key1", {"value": 1}, "user1")
        result = detector.write("key1", {"value": 2}, "user2")

        assert result["success"] is True
        assert result["conflict"] is True

        value = detector.read("key1")
        assert value.value["value"] == 2

    def test_first_write_wins(self):
        """测试先写入胜出策略"""
        detector = ConflictDetector(strategy=ConflictStrategy.FIRST_WRITE_WINS)

        detector.write("key1", {"value": 1}, "user1")
        result = detector.write("key1", {"value": 2}, "user2")

        assert result["success"] is False
        assert result["conflict"] is True

    def test_reject_strategy(self):
        """测试拒绝策略"""
        detector = ConflictDetector(strategy=ConflictStrategy.REJECT)

        detector.write("key1", {"value": 1}, "user1")
        result = detector.write("key1", {"value": 2}, "user2")

        assert result["success"] is False

    def test_merge_strategy(self):
        """测试合并策略"""
        detector = ConflictDetector(strategy=ConflictStrategy.MERGE)

        def merge_fn(old, new):
            return {**old, **new}

        detector.set_merge_function(merge_fn)
        detector.write("key1", {"a": 1}, "user1")
        result = detector.write("key1", {"b": 2}, "user2")

        assert result["conflict"] is True
        assert result["merged"] is True

        value = detector.read("key1")
        assert value.value == {"a": 1, "b": 2}

    def test_read_nonexistent(self):
        """测试读取不存在的键"""
        detector = ConflictDetector()
        value = detector.read("nonexistent")
        assert value is None

    def test_get_conflict_status(self):
        """测试获取冲突状态"""
        detector = ConflictDetector()
        detector.write("key1", {"value": 1}, "user1")

        status = detector.get_conflict_status("key1")
        assert status["exists"] is True
        assert status["version"] == 1
        assert status["author"] == "user1"

    def test_version_increment(self):
        """测试版本号递增"""
        detector = ConflictDetector()

        detector.write("key1", {"v": 1}, "user1")
        detector.write("key1", {"v": 2}, "user1")
        detector.write("key1", {"v": 3}, "user1")

        value = detector.read("key1")
        assert value.version == 3


class TestVersionedValue:
    """版本值测试"""

    def test_creation(self):
        """测试创建"""
        vv = VersionedValue(
            value={"data": "test"},
            version=1,
            timestamp=time.time(),
            author="user1"
        )

        assert vv.value["data"] == "test"
        assert vv.version == 1
        assert vv.author == "user1"


class TestConcurrency:
    """并发测试"""

    def test_concurrent_writes(self):
        """测试并发写入"""
        detector = ConflictDetector(strategy=ConflictStrategy.LAST_WRITE_WINS)
        errors = []

        def writer(user_id):
            try:
                for i in range(100):
                    detector.write("shared_key", {"user": user_id, "i": i}, user_id)
            except Exception as e:
                errors.append(e)

        threads = [threading.Thread(target=writer, args=(f"user{i}",)) for i in range(5)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert len(errors) == 0
