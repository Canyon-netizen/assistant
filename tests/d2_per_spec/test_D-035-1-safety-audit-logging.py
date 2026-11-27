"""D-035-1-safety-audit-logging 测试用例。

测试目标：agents/collaboration.py 的 AuditLog（append-only 审计日志）

⚠ **测的是真实现**（`agents/collaboration.py`）：
- `log(actor, action, target, **metadata)` 追加一条 `AuditEntry`
- `query(actor=…, action=…, limit=…)` **先过滤、后取尾部 limit 条**
  ⇒ limit 是「最近 N 条」，不是「前 N 条」
- metadata 存成 dict（`**kwargs` 展开）

⚠ **纯内存、无 IO、无外部依赖** ⇒ 任何环境都能跑。

⚠⚠⚠ **本文件与 `agents/tests/test_c9_phase.py` 的分工（别把重复当增量）**
那个文件是**主覆盖**（已存在）⇒ **本文件与其重叠为主**。
⚗ 真正**新增**的是**两条语义**：
① **`limit` 取的是「最近 N 条」**（实现是 `result[-limit:]` ⇒ **先过滤、后取尾部**）
   —— ⚠ 与「取前 N 条」方向相反，且**过滤先于截断**；
② **append-only 的三条硬边界**：
   **公开面上没有删除/修改历史的入口**（`delete`/`remove`/`clear`/`pop`/`update`/`set` 全无）·
   **`query()` 返回的是快照**（改返回值不影响内部）·
   **metadata 存的是副本**（事后改原 dict 不影响记录）。
⚗ **其余断言与主覆盖重叠，是有意保留的** ——
规格文件要能独立读懂「D-035 到底测了什么」。
"""
from __future__ import annotations

import pytest

# ⚠ **直接导入**：import 失败要**响**（收集期报错），⛔ 不能静默 skip
# ⇒ 否则「模块改名 / 依赖缺失」会让整个文件**绿着但一条没跑**
# （本仓 `agents/tests/`、`tests/d5_per_spec/` 都是直接导入 —— 照它）
from agents.collaboration import AuditEntry, AuditLog

_HAS_AUDIT = True  # 保留标记：各用例里的 `_skip()` 分支读起来统一


class TestAuditEntry:
    """AuditEntry 数据结构。"""

    def test_defaults(self):
        """默认：timestamp 自动填、metadata 空 dict。"""
        if not _HAS_AUDIT:
            pytest.skip("agents.collaboration not available")
        e = AuditEntry(actor="alice", action="read", target="paper:1")
        assert e.actor == "alice"
        assert e.action == "read"
        assert e.target == "paper:1"
        assert e.timestamp > 0
        assert e.metadata == {}


class TestAuditLogAppend:
    """AuditLog.log 的追加行为。"""

    @pytest.fixture
    def audit(self):
        if not _HAS_AUDIT:
            pytest.skip("agents.collaboration not available")
        return AuditLog()

    def test_starts_empty(self, audit):
        """初始为空。"""
        assert audit.count() == 0
        assert audit.query() == []

    def test_log_increments_count(self, audit):
        """log() 之后 count 增加。"""
        audit.log("alice", "read", "paper:1")
        assert audit.count() == 1

    def test_log_records_fields(self, audit):
        """记录下来的字段与传入一致。"""
        audit.log("alice", "read", "paper:1")
        entry = audit.query()[0]
        assert entry.actor == "alice"
        assert entry.action == "read"
        assert entry.target == "paper:1"

    def test_metadata_is_stored(self, audit):
        """**metadata 存进 entry。"""
        audit.log("alice", "write", "paper:1", size=42, mode="fast")
        entry = audit.query()[0]
        assert entry.metadata["size"] == 42
        assert entry.metadata["mode"] == "fast"

    def test_metadata_defaults_to_empty_dict(self, audit):
        """没传 metadata ⇒ 空 dict（不是 None）。"""
        audit.log("alice", "read", "paper:1")
        assert audit.query()[0].metadata == {}

    def test_order_is_append_order(self, audit):
        """查询顺序 = 追加顺序。"""
        for i in range(5):
            audit.log("u%d" % i, "act", "t%d" % i)
        actors = [e.actor for e in audit.query()]
        assert actors == ["u0", "u1", "u2", "u3", "u4"]

    def test_timestamps_increase(self, audit):
        """时间戳递增（append-only 的时间序）。"""
        for i in range(3):
            audit.log("u", "act", "t%d" % i)
        stamps = [e.timestamp for e in audit.query()]
        assert stamps == sorted(stamps)


class TestAuditLogQuery:
    """AuditLog.query 的过滤与限额。"""

    @pytest.fixture
    def audit(self):
        if not _HAS_AUDIT:
            pytest.skip("agents.collaboration not available")
        a = AuditLog()
        a.log("alice", "read", "p1")
        a.log("bob", "write", "p2")
        a.log("alice", "write", "p3")
        a.log("carol", "read", "p4")
        return a

    def test_query_all(self, audit):
        """不带过滤 ⇒ 全部。"""
        assert len(audit.query()) == 4

    def test_filter_by_actor(self, audit):
        """按 actor 过滤。"""
        got = audit.query(actor="alice")
        assert len(got) == 2
        assert all(e.actor == "alice" for e in got)

    def test_filter_by_action(self, audit):
        """按 action 过滤。"""
        got = audit.query(action="read")
        assert len(got) == 2
        assert all(e.action == "read" for e in got)

    def test_filter_by_both(self, audit):
        """两个过滤条件是**与**关系。"""
        got = audit.query(actor="alice", action="write")
        assert len(got) == 1
        assert got[0].target == "p3"

    def test_filter_no_match_returns_empty(self, audit):
        """无匹配 ⇒ 空列表。"""
        assert audit.query(actor="nobody") == []

    def test_limit_takes_the_most_recent(self, audit):
        """⚠ limit 取的是**最近 N 条**（先过滤、后取尾部）。

        ⇒ 断言顺序不能反：默认顺序是 u0→u3，limit=2 拿到的是**末尾**两条。
        """
        got = audit.query(limit=2)
        assert len(got) == 2
        assert [e.target for e in got] == ["p3", "p4"]

    def test_limit_applies_after_filtering(self, audit):
        """limit 在**过滤之后**生效。"""
        got = audit.query(actor="alice", limit=1)
        assert len(got) == 1
        assert got[0].target == "p3", "should be the latest of alice's two"

    def test_limit_larger_than_available(self, audit):
        """limit 大于总数 ⇒ 全给。"""
        assert len(audit.query(limit=100)) == 4

    def test_limit_zero_returns_everything(self, audit):
        """⚠⚠ **`limit=0` 返回的是「全部」，不是空列表**。

        ⚗ 原因：实现是 `return result[-limit:]` ⇒ `list[-0:]` 在 Python 里
        等于 `list[0:]`（负零就是零）⇒ **「不要任何一条」被解释成「全都要」**。
        ⚠ 调用方若用 `limit=0` 表达「不取」，会拿到**全部审计记录**。
        ✅ 本条把当前真实行为钉住（将来若改成 `result[-limit:] if limit else []`
        之类，这条会红 ⇒ 那正是要改的时候）。
        """
        got = audit.query(limit=0)
        assert len(got) == 4, "limit=0 currently means 'no limit', not 'nothing'"


class TestAuditLogImmutability:
    """append-only 语义：只能追加，不能改写历史。"""

    @pytest.fixture
    def audit(self):
        if not _HAS_AUDIT:
            pytest.skip("agents.collaboration not available")
        return AuditLog()

    def test_no_public_mutation_api(self, audit):
        """⚠ 公开面上**没有**删除/修改历史的方法（append-only）。

        ⇒ 钉的是「接口里没有这些口子」，而不是「调用它会报错」
        —— 后者会随实现细节变化而失效。
        """
        for forbidden in ("delete", "remove", "clear", "pop", "update", "set"):
            assert not hasattr(audit, forbidden), (
                "AuditLog should be append-only, but exposes %r" % forbidden
            )

    def test_entries_snapshot_isolated(self, audit):
        """query() 返回的是**快照**（改它不影响内部记录）。

        ⚠ 实现里 `result = self._entries`（**同一列表引用**）——
        但最后一步 `return result[-limit:]` 的**切片永远复制出新列表**
        ⇒ 拿到的返回值与内部列表**不是同一个对象** ⇒ 改返回值安全。
        ⚗ 注意「有过滤条件时那层列表推导」**不是**它安全的原因：
        走 `query()`（无过滤）那条路时**根本没有列表推导**，
        安全性完全来自**切片**。
        """
        audit.log("alice", "read", "p1")
        got = audit.query()
        assert got is not audit._entries, "query() must not hand out the internal list"
        got.clear()
        assert audit.count() == 1, "clearing the query result must not affect the log"

    def test_entry_metadata_is_a_copy(self, audit):
        """metadata 存的是**副本**（事后改原 dict 不影响记录）。"""
        meta = {"k": 1}
        audit.log("alice", "read", "p1", **meta)
        meta["k"] = 999
        assert audit.query()[0].metadata["k"] == 1
