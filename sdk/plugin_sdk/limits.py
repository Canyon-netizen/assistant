"""插件资源限制。

限制插件使用的系统资源。
"""
from __future__ import annotations

import resource
import sys
from typing import Dict, Optional
import logging
logger = logging.getLogger(__name__)


class ResourceLimits:
    """资源限制配置。"""

    DEFAULT_LIMITS = {
        "cpu_time": 60,  # 秒
        "memory": 256 * 1024 * 1024,  # 256MB
        "open_files": 100,
        "processes": 10,
    }

    def __init__(self, limits: Dict[str, int] = None):
        self.limits = limits or self.DEFAULT_LIMITS.copy()

    def apply(self) -> bool:
        """应用资源限制。"""
        if sys.platform == "darwin":
            # macOS 上设置资源限制
            try:
                # 内存限制
                if "memory" in self.limits:
                    soft, hard = resource.getrlimit(resource.RLIMIT_AS)
                    resource.setrlimit(resource.RLIMIT_AS,
                                     (self.limits["memory"], hard))

                # CPU 时间限制
                if "cpu_time" in self.limits:
                    soft, hard = resource.getrlimit(resource.RLIMIT_CPU)
                    resource.setrlimit(resource.RLIMIT_CPU,
                                     (self.limits["cpu_time"], hard))

                return True
            except (ValueError, OSError):
                return False
        return False


class ResourceMonitor:
    """资源使用监控器。"""

    def __init__(self):
        self._initial_usage: Dict[str, int] = {}

    def start_monitoring(self) -> None:
        """开始监控。"""
        if sys.platform == "darwin":
            try:
                usage = resource.getrusage(resource.RUSAGE_SELF)
                self._initial_usage = {
                    "utime": usage.ru_utime,
                    "stime": usage.ru_stime,
                    "maxrss": usage.ru_maxrss,
                }
            except Exception as _exc:
                logger.debug("Ignored error in sdk/plugin_sdk/limits.py:64: %s", _exc)

    def get_current_usage(self) -> Dict[str, int]:
        """获取当前资源使用情况。"""
        if sys.platform == "darwin":
            try:
                usage = resource.getrusage(resource.RUSAGE_SELF)
                return {
                    "utime": usage.ru_utime,
                    "stime": usage.ru_stime,
                    "maxrss": usage.ru_maxrss,
                }
            except Exception as _exc:
                logger.debug("Ignored error in sdk/plugin_sdk/limits.py:77: %s", _exc)
        return {}


# 全局实例
resource_limits = ResourceLimits()
resource_monitor = ResourceMonitor()
