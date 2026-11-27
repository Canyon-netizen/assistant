"""工作流补偿机制。

支持事务回滚和补偿操作。
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger(__name__)


@dataclass
class CompensationAction:
    """补偿动作。"""
    node_id: str
    action_type: str  # "undo", "rollback", "cleanup"
    handler: Optional[Callable] = None
    params: Dict[str, Any] = field(default_factory=dict)


class CompensationManager:
    """补偿事务管理器。"""

    def __init__(self):
        self._actions: Dict[str, List[CompensationAction]] = {}  # execution_id -> actions
        self._completed: Dict[str, List[str]] = {}  # execution_id -> completed node_ids

    def register_compensation(self, execution_id: str, node_id: str,
                            action_type: str = "undo",
                            handler: Optional[Callable] = None,
                            params: Optional[Dict[str, Any]] = None) -> None:
        """注册补偿动作。"""
        if execution_id not in self._actions:
            self._actions[execution_id] = []
        self._actions[execution_id].append(
            CompensationAction(
                node_id=node_id,
                action_type=action_type,
                handler=handler,
                params=params or {}
            )
        )

    def mark_completed(self, execution_id: str, node_id: str) -> None:
        """标记节点已成功完成。"""
        if execution_id not in self._completed:
            self._completed[execution_id] = []
        if node_id not in self._completed[execution_id]:
            self._completed[execution_id].append(node_id)

    async def execute_compensation(self, execution_id: str,
                                   failed_node_id: str) -> List[Dict[str, Any]]:
        """执行补偿操作。"""
        results = []

        # 获取已完成的节点
        completed = self._completed.get(execution_id, [])

        # 获取补偿动作（逆序执行）
        actions = self._actions.get(execution_id, [])
        for action in reversed(actions):
            if action.node_id in completed:
                try:
                    result = await self._execute_action(action)
                    results.append({
                        "node_id": action.node_id,
                        "action_type": action.action_type,
                        "success": True,
                        "result": result
                    })
                except Exception as e:
                    logger.error(f"补偿动作执行失败: {action.node_id}, {e}")
                    results.append({
                        "node_id": action.node_id,
                        "action_type": action.action_type,
                        "success": False,
                        "error": str(e)
                    })

        return results

    async def _execute_action(self, action: CompensationAction) -> Any:
        """执行单个补偿动作。"""
        if action.handler:
            if asyncio.iscoroutinefunction(action.handler):
                return await action.handler(action.params)
            else:
                return action.handler(action.params)
        # 默认实现：记录日志
        logger.info(f"执行补偿: {action.node_id}, type={action.action_type}")
        return {"compensated": True, "node_id": action.node_id}

    def clear_execution(self, execution_id: str) -> None:
        """清除执行的补偿记录。"""
        self._actions.pop(execution_id, None)
        self._completed.pop(execution_id, None)

    def get_pending_compensations(self, execution_id: str) -> List[CompensationAction]:
        """获取待执行的补偿动作列表。"""
        completed = self._completed.get(execution_id, [])
        all_actions = self._actions.get(execution_id, [])
        return [a for a in all_actions if a.node_id not in completed]


# 全局单例
compensation_manager = CompensationManager()
