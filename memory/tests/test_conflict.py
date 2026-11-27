r"""Tests for memory.conflict — C-008 conflict detection."""
from __future__ import annotations

import threading
from typing import Any, Dict, List

import pytest

from memory.conflict import (
    ConflictDetector,
    ConflictStrategy,
    VersionedValue,
    _default_merge,
)


# ─── VersionedValue ──────────────────────────────────────────────────────────


class TestVersionedValue:
    def test_to_dict_round_trip(self):
        v = VersionedValue(value="x", version=3, timestamp=1.0, author="alice")
        d = v.to_dict()
        assert d == {"value": "x", "version": 3, "timestamp": 1.0, "author": "alice"}


# ─── 默认合并函数 ────────────────────────────────────────────────────────────


class TestDefaultMerge:
    def test_dict_shallow_merge(self):
        out = _default_merge({"a": 1}, {"b": 2})
        assert out == {"a": 1, "b": 2}

    def test_dict_new_value_wins_on_overlap(self):
        out = _default_merge({"a": 1}, {"a": 2})
        assert out == {"a": 2}

    def test_list_concat(self):
        out = _default_merge([1, 2], [3, 4])
        assert out == [1, 2, 3, 4]

    def test_scalar_falls_back_to_lww(self):
        assert _default_merge(1, 2) == 2
        assert _default_merge("a", "b") == "b"

    def test_heterogeneous_falls_back_to_lww(self):
        """dict + list 不能合并，降级到 LWW（新值）。"""
        assert _default_merge({"a": 1}, [1, 2]) == [1, 2]


# ─── LAST_WRITE_WINS ─────────────────────────────────────────────────────────


class TestLastWriteWins:
    def test_first_write_succeeds(self):
        det = ConflictDetector(strategy=ConflictStrategy.LAST_WRITE_WINS)
        r = det.write("k", "v1", "u1")
        assert r["success"] is True
        assert r["conflict"] is False
        assert r["previous_version"] is None
        assert r["new_version"] == 1

    def test_overwrite_increments_version(self):
        det = ConflictDetector()
        det.write("k", "v1", "u1")
        r = det.write("k", "v2", "u2")
        assert r["conflict"] is True  # 是"冲突"但按 LWW 解决
        assert r["success"] is True
        assert r["previous_version"] == 1
        assert r["new_version"] == 2

    def test_value_after_overwrite(self):
        det = ConflictDetector()
        det.write("k", "v1", "u1")
        det.write("k", "v2", "u2")
        v = det.read("k")
        assert v.value == "v2"
        assert v.version == 2
        assert v.author == "u2"


# ─── FIRST_WRITE_WINS ────────────────────────────────────────────────────────


class TestFirstWriteWins:
    def test_first_write_succeeds(self):
        det = ConflictDetector(strategy=ConflictStrategy.FIRST_WRITE_WINS)
        r = det.write("k", "v1", "u1")
        assert r["success"] is True
        assert r["new_version"] == 1

    def test_second_write_rejected(self):
        det = ConflictDetector(strategy=ConflictStrategy.FIRST_WRITE_WINS)
        det.write("k", "v1", "u1")
        r = det.write("k", "v2", "u2")
        assert r["success"] is False
        assert r["conflict"] is True
        assert r["reason"] == "first_write_wins"
        assert r["new_version"] is None

    def test_value_unchanged_after_rejection(self):
        det = ConflictDetector(strategy=ConflictStrategy.FIRST_WRITE_WINS)
        det.write("k", "v1", "u1")
        det.write("k", "v2", "u2")
        v = det.read("k")
        assert v.value == "v1"


# ─── REJECT ──────────────────────────────────────────────────────────────────


class TestReject:
    def test_first_write_succeeds(self):
        det = ConflictDetector(strategy=ConflictStrategy.REJECT)
        r = det.write("k", "v1", "u1")
        assert r["success"] is True

    def test_second_write_rejected(self):
        det = ConflictDetector(strategy=ConflictStrategy.REJECT)
        det.write("k", "v1", "u1")
        r = det.write("k", "v2", "u2")
        assert r["success"] is False
        assert r["reason"] == "rejected"


# ─── MERGE ──────────────────────────────────────────────────────────────────


class TestMerge:
    def test_dict_merge(self):
        det = ConflictDetector(strategy=ConflictStrategy.MERGE)
        det.write("k", {"a": 1}, "u1")
        r = det.write("k", {"b": 2}, "u2")
        assert r["success"] is True
        assert r["merged"] is True
        assert det.read("k").value == {"a": 1, "b": 2}

    def test_list_concat(self):
        det = ConflictDetector(strategy=ConflictStrategy.MERGE)
        det.write("k", [1, 2], "u1")
        det.write("k", [3, 4], "u2")
        assert det.read("k").value == [1, 2, 3, 4]

    def test_custom_merge_fn(self):
        det = ConflictDetector(strategy=ConflictStrategy.MERGE)
        det.set_merge_function(lambda old, new: f"{old}|{new}")
        det.write("k", "a", "u1")
        det.write("k", "b", "u2")
        assert det.read("k").value == "a|b"

    def test_merge_fn_exception_falls_back_to_lww(self):
        def bad_fn(_o, _n):
            raise RuntimeError("nope")

        det = ConflictDetector(strategy=ConflictStrategy.MERGE)
        det.set_merge_function(bad_fn)
        det.write("k", "v1", "u1")
        r = det.write("k", "v2", "u2")
        assert r["success"] is True
        assert r["merged"] is False
        assert "merge_error" in r
        # 降级 LWW
        assert det.read("k").value == "v2"


# ─── get_conflict_status ─────────────────────────────────────────────────────


class TestConflictStatus:
    def test_missing_key(self):
        det = ConflictDetector()
        assert det.get_conflict_status("nope") == {"exists": False, "key": "nope"}

    def test_existing_key(self):
        det = ConflictDetector()
        det.write("k", "v1", "u1")
        status = det.get_conflict_status("k")
        assert status["exists"] is True
        assert status["version"] == 1
        assert status["author"] == "u1"


# ─── 审计日志 ───────────────────────────────────────────────────────────────


class TestAuditLog:
    def test_records_every_write(self):
        det = ConflictDetector()
        det.write("k", "v1", "u1")
        det.write("k", "v2", "u2")
        log = det.get_audit_log()
        assert len(log) == 2
        assert log[0]["key"] == "k"
        assert log[1]["author"] == "u2"

    def test_filter_by_key(self):
        det = ConflictDetector()
        det.write("k1", 1, "u1")
        det.write("k2", 2, "u1")
        det.write("k1", 3, "u2")
        log = det.get_audit_log(key="k1")
        assert len(log) == 2
        assert all(r["key"] == "k1" for r in log)

    def test_clear_audit(self):
        det = ConflictDetector()
        det.write("k", "v1", "u1")
        det.clear_audit_log()
        assert det.get_audit_log() == []


# ─── 删除与查询 ──────────────────────────────────────────────────────────────


class TestMisc:
    def test_delete(self):
        det = ConflictDetector()
        det.write("k", "v", "u1")
        assert det.delete("k") is True
        assert det.read("k") is None

    def test_delete_missing(self):
        det = ConflictDetector()
        assert det.delete("ghost") is False

    def test_keys_returns_all(self):
        det = ConflictDetector()
        det.write("a", 1, "u1")
        det.write("b", 2, "u1")
        assert sorted(det.keys()) == ["a", "b"]

    def test_len(self):
        det = ConflictDetector()
        assert len(det) == 0
        det.write("a", 1, "u1")
        det.write("b", 2, "u1")
        assert len(det) == 2


# ─── 线程安全 ────────────────────────────────────────────────────────────────


class TestThreadSafety:
    """多线程并发写不应破坏版本号单调性。"""

    def test_concurrent_writes_keep_versions_monotonic(self):
        det = ConflictDetector()
        errors: List[str] = []

        def writer(author: str):
            try:
                for i in range(50):
                    det.write("k", i, author)
            except Exception as e:  # noqa: BLE001
                errors.append(str(e))

        threads = [threading.Thread(target=writer, args=(f"u{i}",)) for i in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert errors == []
        # 最终版本号 = 总写入次数
        assert det.read("k").version == 200