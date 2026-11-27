"""工作流错误策略。

定义错误处理策略。
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from enum import Enum
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger(__name__)


class ErrorAction(str, Enum):
    """错误处理动作。"""
    STOP = "stop"  # 停止执行
    RETRY = "retry"  # 重试
    FALLBACK = "fallback"  # 使用备用方案
    CONTINUE = "continue"  # 继续执行
    COMPENSATE = "compensate"  # 执行补偿


@dataclass
class ErrorPolicy:
    """错误处理策略。"""
    action: ErrorAction = ErrorAction.STOP
    max_retries: int = 3
    retry_delay: float = 1.0  # 秒
    fallback_handler: Optional[str] = None  # 备用节点 ID
    error_branch: Optional[str] = None  # 错误分支节点 ID
    log_errors: bool = True
    notification: bool = False


class ErrorPolicyManager:
    """错误策略管理器。"""

    def __init__(self):
        self._policies: Dict[str, ErrorPolicy] = {}
        self._global_policy = ErrorPolicy()

    def set_policy(self, node_id: str, policy: ErrorPolicy) -> None:
        """为节点设置错误策略。"""
        self._policies[node_id] = policy

    def get_policy(self, node_id: str) -> ErrorPolicy:
        """获取节点的错误策略。"""
        return self._policies.get(node_id, self._global_policy)

    def set_global_policy(self, policy: ErrorPolicy) -> None:
        """设置全局默认策略。"""
        self._global_policy = policy

    def remove_policy(self, node_id: str) -> bool:
        """移除节点的错误策略。"""
        if node_id in self._policies:
            del self._policies[node_id]
            return True
        return False

    def list_policies(self) -> Dict[str, ErrorPolicy]:
        """列出所有策略。"""
        return dict(self._policies)

    def should_retry(self, node_id: str, attempt: int) -> bool:
        """判断是否应该重试。"""
        policy = self.get_policy(node_id)
        return (
            policy.action == ErrorAction.RETRY and
            attempt < policy.max_retries
        )

    def get_retry_delay(self, node_id: str, attempt: int) -> float:
        """获取重试延迟。"""
        policy = self.get_policy(node_id)
        # 指数退避
        return policy.retry_delay * (2 ** attempt)
