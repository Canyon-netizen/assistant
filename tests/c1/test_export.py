"""tests/c1/test_export.py — C-009 导出导入测试。

测试 MemoryManager 的导出导入功能。
"""
import pytest
import json
import tempfile
from pathlib import Path
import shutil
from memory.manager import MemoryManager


class TestExportImport:
    """导出导入测试"""

    @pytest.fixture
    def mem_manager(self):
        tmp = tempfile.mkdtemp()
        mem = MemoryManager(root_dir=tmp, session_id="test", user_id="user1")
        yield mem
        shutil.rmtree(tmp, ignore_errors=True)

    def test_export_all(self, mem_manager):
        """测试导出全部"""
        mem_manager.remember("name", "Alice")
        mem_manager.short.set("temp", "value")

        exported = mem_manager.export_all()

        assert "version" in exported
        assert "short" in exported
        assert "mid" in exported
        assert "long" in exported

    def test_export_to_file(self, mem_manager):
        """测试导出到文件"""
        mem_manager.remember("key1", "value1")

        tmp_file = tempfile.mktemp(suffix=".json")
        success = mem_manager.export_to_file(tmp_file)

        assert success is True
        assert Path(tmp_file).exists()

        # 验证内容
        with open(tmp_file) as f:
            data = json.load(f)
            assert "short" in data

        Path(tmp_file).unlink()

    def test_import_all(self, mem_manager):
        """测试导入全部"""
        bundle = {
            "short": {"imported_key": "imported_value"},
            "mid": {},
            "long": {"fact1": "fact_value"},
        }

        result = mem_manager.import_all(bundle)

        assert result["short"] == 1
        assert result["long"] == 1

    def test_import_from_file(self, mem_manager):
        """测试从文件导入"""
        bundle = {
            "version": 1,
            "short": {"test_key": "test_value"},
            "mid": {},
            "long": {},
        }

        tmp_file = tempfile.mktemp(suffix=".json")
        with open(tmp_file, "w") as f:
            json.dump(bundle, f)

        result = mem_manager.import_from_file(tmp_file)

        assert result["short"] == 1

        Path(tmp_file).unlink()

    def test_import_merge_semantics(self, mem_manager):
        """测试导入合并语义（不删除已有内容）"""
        mem_manager.short.set("existing", "value1")

        bundle = {
            "short": {"new_key": "new_value"},
            "mid": {},
            "long": {},
        }

        mem_manager.import_all(bundle)

        # 已有内容应该保留
        assert mem_manager.short.get("existing") == "value1"
        # 新内容应该添加
        assert mem_manager.short.get("new_key") == "new_value"

    def test_stats(self, mem_manager):
        """测试统计信息"""
        mem_manager.remember("key1", "value1")
        mem_manager.short.set("temp", "temp_value")

        stats = mem_manager.stats()

        assert "short" in stats
        assert "mid" in stats
        assert "long" in stats
