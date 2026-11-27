"""tests/c1/test_storage.py — C-003 SQLite 迁移测试。

测试 SQLiteStorage 的基本操作和迁移功能。
"""
import pytest
import tempfile
import os
from pathlib import Path
from memory.storage import SQLiteStorage, migrate_json_object_to_sqlite


class TestSQLiteStorage:
    """SQLite 存储测试"""

    @pytest.fixture
    def db_path(self):
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        yield path
        if os.path.exists(path):
            os.unlink(path)

    def test_basic_get_set(self, db_path):
        """测试基本存取"""
        store = SQLiteStorage(db_path, "test")

        store.set("key1", {"name": "Alice", "age": 30})
        result = store.get("key1")

        assert result is not None
        assert result["value"]["name"] == "Alice"
        assert result["value"]["age"] == 30

    def test_update_existing(self, db_path):
        """测试更新已有键"""
        store = SQLiteStorage(db_path, "test")

        store.set("key1", {"value": 1})
        store.set("key1", {"value": 2})

        result = store.get("key1")
        assert result["value"]["value"] == 2

    def test_delete(self, db_path):
        """测试删除"""
        store = SQLiteStorage(db_path, "test")

        store.set("key1", {"data": "test"})
        assert store.get("key1") is not None

        store.delete("key1")
        assert store.get("key1") is None

    def test_scan(self, db_path):
        """测试扫描"""
        store = SQLiteStorage(db_path, "test")

        for i in range(10):
            store.set(f"key{i}", {"index": i})

        results = store.scan(limit=5)
        assert len(results) == 5

    def test_count(self, db_path):
        """测试计数"""
        store = SQLiteStorage(db_path, "test")

        for i in range(5):
            store.set(f"key{i}", {"i": i})

        assert store.count() == 5

    def test_metadata(self, db_path):
        """测试元数据存储"""
        store = SQLiteStorage(db_path, "test")

        store.set("key1", {"data": "test"}, metadata={"source": "import", "verified": True})
        result = store.get("key1")

        assert result["metadata"]["source"] == "import"
        assert result["metadata"]["verified"] is True


class TestMigration:
    """迁移测试"""

    @pytest.fixture
    def temp_dir(self):
        tmp = tempfile.mkdtemp()
        yield Path(tmp)
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)

    def test_migrate_json_object(self, temp_dir):
        """测试 JSON 对象迁移"""
        # 创建测试 JSON 文件 - 需要 facts 键
        json_file = temp_dir / "test.json"
        json_file.write_text('{"facts": {"name": {"value": "Alice", "updated_at": 1234567890}, "role": {"value": "researcher", "updated_at": 1234567890}}}')

        db_path = temp_dir / "test.db"
        store = SQLiteStorage(str(db_path), "facts")

        result = migrate_json_object_to_sqlite(json_file, store)

        assert result["imported"] == 2

        name_result = store.get("name")
        assert name_result is not None
        assert name_result["value"] == "Alice"
