"""工作流重试策略。

支持节点执行的重试机制。
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Optional

from workflow_editor.error_policy import ErrorAction, ErrorPolicy

logger = logging.getLogger(__name__)


@dataclass
class RetryConfig:
    """重试配置。"""
    max_attempts: int = 3
    initial_delay: float = 1.0  # 初始延迟（秒）
    max_delay: float = 60.0  # 最大延迟（秒）
    backoff_factor: float = 2.0  # 退避因子
    jitter: bool = True  # 是否添加随机抖动


class RetryStrategy:
    """重试策略。"""

    def __init__(self, config: Optional[RetryConfig] = None):
        self.config = config or RetryConfig()

    def calculate_delay(self, attempt: int) -> float:
        """计算重试延迟（指数退避）。"""
        delay = min(
            self.config.initial_delay * (self.config.backoff_factor ** attempt),
            self.config.max_delay
        )
        if self.config.jitter:
            import random
            delay *= (0.5 + random.random())  # 0.5 ~ 1.5 倍
        return delay

    async def execute_with_retry(self, func: Callable,
                                  *args, **kwargs) -> Any:
        """执行函数并自动重试。"""
        last_exception = None

        for attempt in range(self.config.max_attempts):
            try:
                if asyncio.iscoroutinefunction(func):
                    return await func(*args, **kwargs)
                else:
                    return await asyncio.to_thread(func, *args, **kwargs)
            except Exception as e:
                last_exception = e
                logger.warning(f"执行失败 (尝试 {attempt + 1}/{self.config.max_attempts}): {e}")

                if attempt < self.config.max_attempts - 1:
                    delay = self.calculate_delay(attempt)
                    logger.info(f"等待 {delay:.2f} 秒后重试...")
                    await asyncio.sleep(delay)

        # 所有重试都失败
        raise last_exception


class RetryPolicy:
    """基于错误策略的重试管理器。"""

    def __init__(self):
        self._strategies: Dict[str, RetryStrategy] = {}

    def get_strategy(self, node_id: str) -> RetryStrategy:
        """获取节点的重试策略。"""
        return self._strategies.get(node_id, RetryStrategy())

    def set_strategy(self, node_id: str, strategy: RetryStrategy) -> None:
        """设置节点的重试策略。"""
        self._strategies[node_id] = strategy

    def remove_strategy(self, node_id: str) -> bool:
        """移除节点的重试策略。"""
        if node_id in self._strategies:
            del self._strategies[node_id]
            return True
        return False


# 全局单例
retry_policy = RetryPolicy()
