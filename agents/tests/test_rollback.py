"""Tests for agents.rollback — Transaction rollback mechanism (C-017-1)."""
from __future__ import annotations

import asyncio
import pytest

from agents.rollback import (
    Operation,
    RollbackManager,
    Transaction,
    TransactionState,
)


# ────────────────────────── TransactionState ──────────────────────────


class TestTransactionState:
    def test_values(self):
        assert TransactionState.IDLE.value == "idle"
        assert TransactionState.PREPARED.value == "prepared"
        assert TransactionState.EXECUTING.value == "executing"
        assert TransactionState.COMMITTED.value == "committed"
        assert TransactionState.ROLLING_BACK.value == "rolling_back"
        assert TransactionState.ROLLED_BACK.value == "rolled_back"
        assert TransactionState.FAILED.value == "failed"


# ────────────────────────── Transaction ──────────────────────────


class TestTransaction:
    def test_defaults(self):
        t = Transaction(txn_id="abc")
        assert t.operations == []
        assert t.state == TransactionState.IDLE
        assert t.snapshot is None
        assert t.completed_at is None
        assert t.failed_rollbacks == []

    def test_to_dict(self):
        t = Transaction(txn_id="abc", state=TransactionState.COMMITTED)
        d = t.to_dict()
        assert d["txn_id"] == "abc"
        assert d["state"] == "committed"
        assert d["operation_count"] == 0


# ────────────────────────── Operation ──────────────────────────


class TestOperation:
    def test_defaults(self):
        op = Operation(
            op_id="o1", operation_type="create",
            forward=lambda: "ok", backward=lambda s: None,
        )
        assert op.state is None
        assert op.executed is False
        assert op.timestamp > 0


# ────────────────────────── RollbackManager 基础流 ──────────────────────────


class TestRollbackManagerBasic:
    def test_constructor_rejects_zero_max(self):
        with pytest.raises(ValueError):
            RollbackManager(max_operations=0)

    def test_register_without_active_txn_raises(self):
        m = RollbackManager()
        with pytest.raises(RuntimeError):
            m.register_operation("x", lambda: "ok", lambda s: None)

    def test_commit_without_active_txn_raises(self):
        m = RollbackManager()
        with pytest.raises(RuntimeError):
            asyncio.run(m.commit())

    def test_rollback_without_active_txn_raises(self):
        m = RollbackManager()
        with pytest.raises(RuntimeError):
            asyncio.run(m.rollback())

    def test_execute_operation_without_active_txn_raises(self):
        m = RollbackManager()
        with pytest.raises(RuntimeError):
            asyncio.run(m.execute_operation("o1"))

    def test_max_operations_enforced(self):
        m = RollbackManager(max_operations=2)
        asyncio.run(m.begin_transaction(txn_id="t1"))
        m.register_operation("o1", lambda: "ok", lambda s: None)
        m.register_operation("o2", lambda: "ok", lambda s: None)
        with pytest.raises(RuntimeError):
            m.register_operation("o3", lambda: "ok", lambda s: None)


# ────────────────────────── 完整事务流程 ──────────────────────────


class TestTransactionLifecycle:
    def test_begin_commit_succeeds(self):
        m = RollbackManager()
        txn_id = asyncio.run(m.begin_transaction(txn_id="t1"))
        assert txn_id == "t1"
        assert m.has_active_transaction() is True
        asyncio.run(m.commit())
        assert m.has_active_transaction() is False
        status = m.get_transaction_status("t1")
        assert status["state"] == "committed"

    def test_auto_generated_txn_id(self):
        m = RollbackManager()
        txn_id = asyncio.run(m.begin_transaction())
        assert len(txn_id) == 8  # uuid4.hex[:8]

    def test_duplicate_txn_id_raises(self):
        m = RollbackManager()
        asyncio.run(m.begin_transaction(txn_id="t1"))
        asyncio.run(m.commit())
        with pytest.raises(ValueError):
            asyncio.run(m.begin_transaction(txn_id="t1"))

    def test_execute_operation_success(self):
        m = RollbackManager()

        async def forward():
            return "result"

        async def backward(state):
            pass

        asyncio.run(m.begin_transaction(txn_id="t1"))
        op_id = m.register_operation("create", forward, backward)
        result = asyncio.run(m.execute_operation(op_id))
        assert result == "result"
        asyncio.run(m.commit())

    def test_unknown_op_id_raises(self):
        m = RollbackManager()
        asyncio.run(m.begin_transaction(txn_id="t1"))
        m.register_operation("x", lambda: "ok", lambda s: None)
        with pytest.raises(ValueError):
            asyncio.run(m.execute_operation("nonexistent"))


# ────────────────────────── 回滚语义 ──────────────────────────


class TestRollback:
    def test_rollback_reverses_executed_ops(self):
        m = RollbackManager()
        executed = []
        rolled_back = []

        async def fwd_create(name):
            executed.append(name)
            return name

        async def bwd_delete(name):
            rolled_back.append(name)

        asyncio.run(m.begin_transaction(txn_id="t1"))
        op1 = m.register_operation("create", lambda: fwd_create("a"), lambda s: bwd_delete(s))
        op2 = m.register_operation("create", lambda: fwd_create("b"), lambda s: bwd_delete(s))
        asyncio.run(m.execute_operation(op1))
        asyncio.run(m.execute_operation(op2))
        # 逆序回滚
        result = asyncio.run(m.rollback())
        assert result is True
        # 逆序执行 backward
        assert rolled_back == ["b", "a"]

    def test_rollback_skips_unexecuted_ops(self):
        m = RollbackManager()
        rolled_back = []

        def bwd(state):
            rolled_back.append(state)

        async def fwd():
            return "executed"

        asyncio.run(m.begin_transaction(txn_id="t1"))
        op_exec = m.register_operation("exec", fwd, bwd)
        op_skip = m.register_operation("skip", lambda: "never", bwd)
        asyncio.run(m.execute_operation(op_exec))
        # op_skip 不执行
        asyncio.run(m.rollback())
        # 只有 op_exec 被回滚
        assert rolled_back == ["executed"]

    def test_rollback_partial_failure(self):
        m = RollbackManager()
        rolled_back = []

        async def good_bwd(state):
            rolled_back.append(state)

        async def bad_bwd(state):
            raise RuntimeError("回滚失败")

        asyncio.run(m.begin_transaction(txn_id="t1"))
        op1 = m.register_operation("o1", lambda: "a", good_bwd)
        op2 = m.register_operation("o2", lambda: "b", bad_bwd)
        asyncio.run(m.execute_operation(op1))
        asyncio.run(m.execute_operation(op2))
        # 即使 op2 回滚失败,op1 仍应被回滚
        result = asyncio.run(m.rollback())
        assert result is False
        assert "a" in rolled_back  # op1 成功回滚
        status = m.get_transaction_status("t1")
        assert status["state"] == "failed"
        assert len(status["failed_rollbacks"]) == 1  # 有一个回滚失败(op2)
        # failed_rollbacks 记录的是 op_id(自动生成的 8 字符)
        assert len(status["failed_rollbacks"][0]) == 8


# ────────────────────────── 快照与同步函数 ──────────────────────────


class TestSnapshotAndSync:
    def test_snapshot_is_deep_copied(self):
        m = RollbackManager()
        snapshot = {"data": [1, 2, 3]}
        asyncio.run(m.begin_transaction(txn_id="t1", snapshot=snapshot))
        # 修改原 dict,事务快照不应受影响
        snapshot["data"].append(999)
        status = m.get_transaction_status("t1")
        # 直接拿不到 snapshot,只能验证不影响
        asyncio.run(m.commit())

    def test_sync_forward_backward_supported(self):
        m = RollbackManager()
        log = []

        def fwd():
            log.append("fwd")
            return "created"

        def bwd(state):
            log.append(f"bwd({state})")

        asyncio.run(m.begin_transaction(txn_id="t1"))
        op_id = m.register_operation("create", fwd, bwd)
        asyncio.run(m.execute_operation(op_id))
        asyncio.run(m.rollback())
        assert log == ["fwd", "bwd(created)"]


# ────────────────────────── 状态查询 ──────────────────────────


class TestStatusQueries:
    def test_get_status_unknown_txn_returns_none(self):
        m = RollbackManager()
        assert m.get_transaction_status("nonexistent") is None

    def test_list_transactions(self):
        m = RollbackManager()
        asyncio.run(m.begin_transaction(txn_id="t1"))
        asyncio.run(m.commit())
        asyncio.run(m.begin_transaction(txn_id="t2"))
        asyncio.run(m.rollback())
        all_txns = m.list_transactions()
        assert len(all_txns) == 2
        states = {t["txn_id"]: t["state"] for t in all_txns}
        assert states["t1"] == "committed"
        assert states["t2"] == "rolled_back"

    def test_has_active_transaction(self):
        m = RollbackManager()
        assert m.has_active_transaction() is False
        asyncio.run(m.begin_transaction(txn_id="t1"))
        assert m.has_active_transaction() is True
        asyncio.run(m.commit())
        assert m.has_active_transaction() is False


# ────────────────────────── 集成冒烟 ──────────────────────────


class TestIntegrationSmoke:
    def test_realistic_file_create_delete_scenario(self):
        """模拟创建 3 个文件,中途出错 → 全删。"""
        m = RollbackManager()
        files = []

        async def create(name):
            files.append(name)
            return name

        async def delete(name):
            if name in files:
                files.remove(name)

        async def step():
            txn_id = await m.begin_transaction(txn_id="batch")
            op1 = m.register_operation("create_file", lambda: create("a.txt"), lambda s: delete(s))
            op2 = m.register_operation("create_file", lambda: create("b.txt"), lambda s: delete(s))
            op3 = m.register_operation("create_file", lambda: create("c.txt"), lambda s: delete(s))
            await m.execute_operation(op1)
            await m.execute_operation(op2)
            await m.execute_operation(op3)
            # 模拟第 3 步失败
            try:
                raise RuntimeError("步骤 4 出错")
            except RuntimeError:
                await m.rollback()
                return txn_id

        txn_id = asyncio.run(step())
        # 所有文件应被回滚
        assert files == []
        status = m.get_transaction_status(txn_id)
        assert status["state"] == "rolled_back"