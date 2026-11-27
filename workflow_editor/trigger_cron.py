"""工作流触发器 - 定时触发（Cron）。

支持基于 Cron 表达式的定时触发。
"""
from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional

from croniter import croniter
import logging
logger = logging.getLogger(__name__)


@dataclass
class CronTriggerConfig:
    """Cron 触发器配置。"""
    cron: str = "0 8 * * *"  # 默认每天 8 点执行
    timezone: str = "local"


class CronTrigger:
    """Cron 定时触发器。"""

    def __init__(self, config: Optional[CronTriggerConfig] = None,
                 on_trigger: Optional[Callable] = None):
        self.config = config or CronTriggerConfig()
        self.on_trigger = on_trigger
        self._task: Optional[asyncio.Task] = None
        self._running = False
        self._last_run: Optional[datetime] = None

    def validate_cron(self, cron: str) -> bool:
        """验证 Cron 表达式是否有效。"""
        try:
            croniter(cron)
            return True
        except (KeyError, ValueError):
            return False

    def get_next_run(self, from_time: Optional[datetime] = None) -> Optional[datetime]:
        """获取下一次执行时间。"""
        try:
            base = from_time or datetime.now()
            cron = croniter(self.config.cron, base)
            return cron.get_next(datetime)
        except (KeyError, ValueError):
            return None

    def get_next_runs(self, count: int = 5) -> List[datetime]:
        """获取接下来 N 次执行时间。"""
        try:
            cron = croniter(self.config.cron, datetime.now())
            return [cron.get_next(datetime) for _ in range(count)]
        except (KeyError, ValueError):
            return []

    async def start(self) -> None:
        """启动触发器。"""
        if self._running:
            return
        self._running = True
        self._task = asyncio.create_task(self._run_loop())

    async def stop(self) -> None:
        """停止触发器。"""
        self._running = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

    async def _run_loop(self) -> None:
        """运行触发循环。"""
        while self._running:
            try:
                now = datetime.now()
                next_run = self.get_next_run()

                if next_run:
                    # 计算等待时间
                    wait_seconds = (next_run - now).total_seconds()
                    if wait_seconds > 0:
                        await asyncio.sleep(wait_seconds)

                    # 触发
                    if self._running and self.on_trigger:
                        self._last_run = datetime.now()
                        await self._safe_trigger()

            except asyncio.CancelledError:
                break
            except Exception:
                # 出错后等待一段时间再重试
                await asyncio.sleep(60)

    async def _safe_trigger(self) -> None:
        """安全地调用触发回调。"""
        try:
            if self.on_trigger:
                if asyncio.iscoroutinefunction(self.on_trigger):
                    await self.on_trigger(self)
                else:
                    self.on_trigger(self)
        except Exception as _exc:
            logger.debug("Ignored error in workflow_editor/trigger_cron.py:108: %s", _exc)

    def to_dict(self) -> Dict[str, Any]:
        """转换为字典。"""
        return {
            "cron": self.config.cron,
            "timezone": self.config.timezone,
            "running": self._running,
            "last_run": self._last_run.isoformat() if self._last_run else None,
            "next_run": self.get_next_run().isoformat() if self.get_next_run() else None,
        }
