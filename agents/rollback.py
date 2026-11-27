"""agents.rollback — 事务回滚机制。

按 C-017-1 规格实现。提供：

- TransactionState enum: IDLE / PREPARED / EXECUTING / COMMITTED / ROLLING_BACK
  / ROLLED_BACK / FAILED
- Operation dataclass: 单一可回滚操作(op_id/operation_type/forward/backward/state)
- Transaction dataclass: 事务(txn_id/operations/state/snapshot/created_at/completed_at)
- RollbackManager: 主类,begin_transaction/register_operation/execute_operation/
  commit/rollback/get_transaction_status

设计要点：
- forward/backward 成对（正向执行 + 反向回滚）
- 事务快照支持（deepcopy 隔离）
- 回滚逆序执行
- 单个 backward 失败不中断整个回滚（记录 failed_rollbacks）
- max_operations 限制（防资源耗尽）
- 支持嵌套式操作（同事务内多步）
"""
from __future__ import annotations

import asyncio
import copy
import logging
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Awaitable, Callable, Dict, List, Optional, Union


logger = logging.getLogger(__name__)


# ────────────────────────── 类型 ──────────────────────────


class TransactionState(str, Enum):
    """事务生命周期状态。"""
    IDLE = "idle"
    PREPARED = "prepared"
    EXECUTING = "executing"
    COMMITTED = "committed"
    ROLLING_BACK = "rolling_back"
    ROLLED_BACK = "rolled_back"
    FAILED = "failed"


@dataclass
class Operation:
    """可回滚的单个操作。
    - forward(): 执行正向操作,返回结果存到 state 用于回滚
    - backward(state): 反向回滚,以正向结果为入参
    """
    op_id: str
    operation_type: str
    forward: Callable[[], Union[Any, Awaitable[Any]]]
    backward: Callable[[Any], Union[Any, Awaitable[Any]]]
    state: Any = None
    timestamp: float = field(default_factory=time.time)
    executed: bool = False


@dataclass
class Transaction:
    """一次事务。"""
    txn_id: str
    operations: List[Operation] = field(default_factory=list)
    state: TransactionState = TransactionState.IDLE
    snapshot: Optional[Dict[str, Any]] = None
    created_at: float = field(default_factory=time.time)
    completed_at: Optional[float] = None
    failed_rollbacks: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "txn_id": self.txn_id,
            "state": self.state.value,
            "operation_count": len(self.operations),
            "created_at": self.created_at,
            "completed_at": self.completed_at,
            "failed_rollbacks": list(self.failed_rollbacks),
        }


# ────────────────────────── RollbackManager ──────────────────────────


class RollbackManager:
    """事务回滚管理器。

    用法：
        manager = RollbackManager()

        # 1. 开始事务
        txn_id = await manager.begin_transaction(snapshot={"count": 0})

        # 2. 注册可回滚操作（forward + backward）
        async def create_file():
            ...
            return file_id  # 返回 state

        async def delete_file(file_id):
            ...

        op_id = manager.register_operation(
            operation_type="create_file",
            forward=create_file,
            backward=delete_file,
        )

        # 3. 执行正向
        file_id = await manager.execute_operation(op_id)

        # 4a. 一切顺利 → 提交
        await manager.commit()

        # 4b. 出错 → 回滚（逆序执行 backward）
        await manager.rollback()
    """

    def __init__(self, max_operations: int = 100) -> None:
        if max_operations < 1:
            raise ValueError(f"max_operations must be >= 1, got {max_operations}")
        self.max_operations = max_operations
        self._transactions: Dict[str, Transaction] = {}
        self._current_txn: Optional[Transaction] = None

    # ── 事务生命周期 ──

    async def begin_transaction(
        self,
        txn_id: Optional[str] = None,
        snapshot: Optional[Dict[str, Any]] = None,
    ) -> str:
        """开始事务,返回 txn_id。"""
        txn_id = txn_id or uuid.uuid4().hex[:8]
        if txn_id in self._transactions:
            raise ValueError(f"txn_id '{txn_id}' 已存在")

        txn = Transaction(
            txn_id=txn_id,
            snapshot=copy.deepcopy(snapshot) if snapshot else {},
            state=TransactionState.PREPARED,
        )
        self._transactions[txn_id] = txn
        self._current_txn = txn
        logger.info("Transaction %s started", txn_id)
        return txn_id

    def register_operation(
        self,
        operation_type: str,
        forward: Callable[[], Union[Any, Awaitable[Any]]],
        backward: Callable[[Any], Union[Any, Awaitable[Any]]],
        op_id: Optional[str] = None,
    ) -> str:
        """注册可回滚操作,返回 op_id。"""
        if self._current_txn is None:
            raise RuntimeError("No active transaction; call begin_transaction() first")
        if len(self._current_txn.operations) >= self.max_operations:
            raise RuntimeError(f"超过 max_operations={self.max_operations}")

        op_id = op_id or uuid.uuid4().hex[:8]
        op = Operation(
            op_id=op_id,
            operation_type=operation_type,
            forward=forward,
            backward=backward,
        )
        self._current_txn.operations.append(op)
        return op_id

    async def execute_operation(self, op_id: str) -> Any:
        """执行已注册的正向操作。"""
        if self._current_txn is None:
            raise RuntimeError("No active transaction")

        op = self._find_operation(op_id)
        if op is None:
            raise ValueError(f"Operation {op_id} not found in current transaction")

        self._current_txn.state = TransactionState.EXECUTING
        result = await self._call(op.forward)
        op.state = result
        op.executed = True
        logger.info("Operation %s (%s) executed", op_id, op.operation_type)
        return result

    async def commit(self) -> bool:
        """提交事务(标记完成,清除当前事务指针)。"""
        if self._current_txn is None:
            raise RuntimeError("No active transaction")

        txn = self._current_txn
        txn.state = TransactionState.COMMITTED
        txn.completed_at = time.time()
        logger.info("Transaction %s committed", txn.txn_id)
        self._current_txn = None
        return True

    async def rollback(self) -> bool:
        """回滚事务(逆序执行 backward)。返回是否完全成功。"""
        if self._current_txn is None:
            raise RuntimeError("No active transaction")

        txn = self._current_txn
        txn.state = TransactionState.ROLLING_BACK
        txn.failed_rollbacks.clear()

        # 逆序回滚已执行的 ops
        for op in reversed(txn.operations):
            if not op.executed:
                # 没执行的 op 不需要回滚
                continue
            try:
                await self._call(op.backward, op.state)
                logger.info("Operation %s rolled back", op.op_id)
            except Exception as e:
                logger.error("Failed to rollback operation %s: %s", op.op_id, e)
                txn.failed_rollbacks.append(op.op_id)

        if txn.failed_rollbacks:
            txn.state = TransactionState.FAILED
            logger.error(
                "Transaction %s 部分回滚失败: %s",
                txn.txn_id, txn.failed_rollbacks,
            )
        else:
            txn.state = TransactionState.ROLLED_BACK
            logger.info("Transaction %s fully rolled back", txn.txn_id)

        txn.completed_at = time.time()
        self._current_txn = None
        return len(txn.failed_rollbacks) == 0

    # ── 状态查询 ──

    def get_transaction_status(self, txn_id: str) -> Optional[Dict[str, Any]]:
        txn = self._transactions.get(txn_id)
        if txn is None:
            return None
        return txn.to_dict()

    def list_transactions(self) -> List[Dict[str, Any]]:
        return [t.to_dict() for t in self._transactions.values()]

    def has_active_transaction(self) -> bool:
        return self._current_txn is not None

    # ── 内部 ──

    def _find_operation(self, op_id: str) -> Optional[Operation]:
        if self._current_txn is None:
            return None
        for op in self._current_txn.operations:
            if op.op_id == op_id:
                return op
        return None

    @staticmethod
    async def _call(fn: Callable[..., Any], *args: Any) -> Any:
        result = fn(*args)
        if asyncio.iscoroutine(result):
            result = await result
        return result