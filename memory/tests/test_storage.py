r"""Tests for memory.storage — C-003 SQLite storage + migration."""
from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest

from memory.storage import (
    SQLiteStorage,
    _safe_ident,
    migrate_json_object_to_sqlite,
    migrate_jsonl_to_sqlite,
    rollback_migration,
)


# ─── 标识符校验 ─────────────────────────────────────────────────────────────


class TestSafeIdent:
    def test_valid(self):
        assert _safe_ident("memory_kv") == "memory_kv"
        assert _safe_ident("Table_1") == "Table_1"

    def test_invalid_rejected(self):
        for bad in ["", "1abc", "drop;table", "with space"]:
            with pytest.raises(ValueError):
                _safe_ident(bad)


# ─── 基础 CRUD ─────────────────────────────────────────────────────────────


class TestCRUD:
    def test_set_and_get(self, tmp_path):
        db = SQLiteStorage(str(tmp_path / "test.db"), "kv")
        db.set("k1", {"a": 1})
        rec = db.get("k1")
        assert rec is not None
        assert rec["value"] == {"a": 1}
        assert rec["created_at"] > 0
        assert rec["updated_at"] > 0

    def test_overwrite_keeps_created_at(self, tmp_path):
        db = SQLiteStorage(str(tmp_path / "test.db"), "kv")
        db.set("k1", "v1")
        created = db.get("k1")["created_at"]
        import time as _t
        _t.sleep(0.01)
        db.set("k1", "v2")
        rec = db.get("k1")
        assert rec["value"] == "v2"
        assert rec["created_at"] == created  # 不变
        assert rec["updated_at"] >= created  # 更新

    def test_get_missing(self, tmp_path):
        db = SQLiteStorage(str(tmp_path / "test.db"), "kv")
        assert db.get("ghost") is None

    def test_delete(self, tmp_path):
        db = SQLiteStorage(str(tmp_path / "test.db"), "kv")
        db.set("k1", "v")
        assert db.delete("k1") is True
        assert db.delete("k1") is False  # 第二次不存在
        assert db.get("k1") is None

    def test_count_and_clear(self, tmp_path):
        db = SQLiteStorage(str(tmp_path / "test.db"), "kv")
        db.set("a", 1)
        db.set("b", 2)
        db.set("c", 3)
        assert db.count() == 3
        db.clear()
        assert db.count() == 0

    def test_metadata_persists(self, tmp_path):
        db = SQLiteStorage(str(tmp_path / "test.db"), "kv")
        db.set("k", "v", metadata={"src": "test", "version": 1})
        rec = db.get("k")
        assert rec["metadata"] == {"src": "test", "version": 1}


# ─── 扫描 ──────────────────────────────────────────────────────────────────


class TestScan:
    def test_scan_returns_by_updated_desc(self, tmp_path):
        db = SQLiteStorage(str(tmp_path / "test.db"), "kv")
        for i in range(5):
            db.set(f"k{i}", i)
        results = db.scan(limit=10)
        assert len(results) == 5
        # 默认倒序
        for a, b in zip(results, results[1:]):
            assert a["updated_at"] >= b["updated_at"]

    def test_scan_limit_offset(self, tmp_path):
        db = SQLiteStorage(str(tmp_path / "test.db"), "kv")
        for i in range(10):
            db.set(f"k{i}", i)
        first = db.scan(limit=3, offset=0)
        second = db.scan(limit=3, offset=3)
        assert len(first) == 3
        assert len(second) == 3
        # 不重叠
        keys = {r["key"] for r in first} & {r["key"] for r in second}
        assert keys == set()

    def test_scan_asc(self, tmp_path):
        db = SQLiteStorage(str(tmp_path / "test.db"), "kv")
        db.set("a", 1)
        db.set("b", 2)
        # ascending = updated_at 小的在前
        asc = db.scan(order_desc=False)
        assert asc[-1]["key"] == "b"


# ─── 复杂 value ─────────────────────────────────────────────────────────────


class TestComplexValues:
    def test_dict_value(self, tmp_path):
        db = SQLiteStorage(str(tmp_path / "test.db"), "kv")
        payload = {"nested": {"a": [1, 2, 3]}, "flag": True}
        db.set("k", payload)
        assert db.get("k")["value"] == payload

    def test_list_value(self, tmp_path):
        db = SQLiteStorage(str(tmp_path / "test.db"), "kv")
        db.set("k", [1, "two", {"three": 3}])
        assert db.get("k")["value"] == [1, "two", {"three": 3}]

    def test_unicode_value(self, tmp_path):
        db = SQLiteStorage(str(tmp_path / "test.db"), "kv")
        db.set("k", "中文 + emoji 🚀")
        assert db.get("k")["value"] == "中文 + emoji 🚀"


# ─── 线程安全 ──────────────────────────────────────────────────────────────


class TestThreadSafety:
    def test_concurrent_writes_no_corruption(self, tmp_path):
        db = SQLiteStorage(str(tmp_path / "test.db"), "kv")

        def writer(author: str):
            for i in range(20):
                db.set(f"{author}-{i}", i)

        threads = [threading.Thread(target=writer, args=(f"u{i}",)) for i in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert db.count() == 80


# ─── 持久化 ────────────────────────────────────────────────────────────────


class TestPersistence:
    def test_data_survives_close_reopen(self, tmp_path):
        path = tmp_path / "persist.db"
        db = SQLiteStorage(str(path), "kv")
        db.set("k", "v")
        db.close()
        # 新实例应能读到
        db2 = SQLiteStorage(str(path), "kv")
        assert db2.get("k")["value"] == "v"


# ─── in-memory ─────────────────────────────────────────────────────────────


class TestInMemory:
    def test_memory_db_works(self):
        db = SQLiteStorage(":memory:", "kv")
        db.set("k", "v")
        assert db.get("k")["value"] == "v"


# ─── 事务 ──────────────────────────────────────────────────────────────────


class TestTransaction:
    def test_rollback_on_exception(self, tmp_path):
        db = SQLiteStorage(str(tmp_path / "test.db"), "kv")
        with pytest.raises(RuntimeError):
            with db.transaction() as conn:
                conn.execute(
                    f"INSERT INTO {db.table_name} (key, value, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?)",
                    ("k1", '"v1"', 1.0, 1.0),
                )
                raise RuntimeError("boom")
        # 回滚 → k1 不应存在
        assert db.get("k1") is None


# ─── JSON 迁移 ─────────────────────────────────────────────────────────────


class TestMigrateJsonObject:
    def test_imports_facts(self, tmp_path):
        profile = tmp_path / "profile.json"
        profile.write_text(json.dumps({
            "user_id": "u1",
            "updated_at": 100.0,
            "facts": {
                "name": {"value": "Alice", "updated_at": 100.0, "access_count": 0},
                "research": {"value": "ML", "updated_at": 200.0, "access_count": 1},
            },
        }, ensure_ascii=False), encoding="utf-8")
        db = SQLiteStorage(str(tmp_path / "mem.db"), "long_facts")
        result = migrate_json_object_to_sqlite(profile, db)
        assert result["imported"] == 2
        assert result["skipped"] == 0
        assert result["error"] is None
        # 备份存在
        assert Path(result["backup_path"]).exists()
        # 数据真的写进了 SQLite
        assert db.get("name")["value"] == "Alice"
        assert db.get("research")["value"] == "ML"

    def test_missing_source(self, tmp_path):
        db = SQLiteStorage(str(tmp_path / "mem.db"), "kv")
        result = migrate_json_object_to_sqlite(tmp_path / "ghost.json", db)
        assert "error" in result

    def test_skips_non_dict_facts(self, tmp_path):
        profile = tmp_path / "profile.json"
        profile.write_text(json.dumps({
            "facts": {
                "good": {"value": "x", "updated_at": 1.0},
                "bad": "not a dict",  # 应跳过
            },
        }), encoding="utf-8")
        db = SQLiteStorage(str(tmp_path / "mem.db"), "kv")
        result = migrate_json_object_to_sqlite(profile, db)
        assert result["imported"] == 1
        assert result["skipped"] == 1

    def test_backup_preserves_original_content(self, tmp_path):
        profile = tmp_path / "profile.json"
        original = '{"facts": {"k": {"value": "v", "updated_at": 1.0}}}'
        profile.write_text(original, encoding="utf-8")
        db = SQLiteStorage(str(tmp_path / "mem.db"), "kv")
        migrate_json_object_to_sqlite(profile, db)
        assert profile.read_text(encoding="utf-8") == original  # 原文件不动


# ─── JSONL 迁移 ────────────────────────────────────────────────────────────


class TestMigrateJsonl:
    def test_imports_notes(self, tmp_path):
        notes = tmp_path / "notes.jsonl"
        notes.write_text(
            json.dumps({"ts": 100.0, "text": "first"}) + "\n" +
            json.dumps({"ts": 200.0, "text": "second"}) + "\n" +
            json.dumps({"ts": 300.0, "text": "third"}) + "\n",
            encoding="utf-8",
        )
        db = SQLiteStorage(str(tmp_path / "mem.db"), "mid_notes")
        result = migrate_jsonl_to_sqlite(notes, db)
        assert result["imported"] == 3
        assert result["error"] is None
        # 按 ts 倒序：200 应排最后
        results = db.scan()
        assert results[0]["key"] == "300.0"
        assert results[0]["value"]["text"] == "third"

    def test_skips_corrupt_lines(self, tmp_path):
        notes = tmp_path / "notes.jsonl"
        notes.write_text(
            json.dumps({"ts": 1.0, "text": "ok"}) + "\n"
            + "{ broken\n"
            + json.dumps({"ts": 2.0, "text": "ok2"}) + "\n",
            encoding="utf-8",
        )
        db = SQLiteStorage(str(tmp_path / "mem.db"), "kv")
        result = migrate_jsonl_to_sqlite(notes, db)
        assert result["imported"] == 2
        assert result["skipped"] == 1


# ─── Rollback ──────────────────────────────────────────────────────────────


class TestRollback:
    def test_rollback_restores_original(self, tmp_path):
        profile = tmp_path / "profile.json"
        original = '{"facts": {"k": {"value": "v", "updated_at": 1.0}}}'
        profile.write_text(original, encoding="utf-8")
        db = SQLiteStorage(str(tmp_path / "mem.db"), "kv")
        result = migrate_json_object_to_sqlite(profile, db)
        backup = Path(result["backup_path"])

        # 故意覆盖原文件
        profile.write_text("CORRUPTED", encoding="utf-8")

        # 回滚
        assert rollback_migration(backup, profile) is True
        assert profile.read_text(encoding="utf-8") == original

    def test_rollback_missing_backup(self, tmp_path):
        assert rollback_migration(tmp_path / "ghost.bak", tmp_path / "x.json") is False