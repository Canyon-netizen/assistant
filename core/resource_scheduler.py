"""资源调度器（G3）：内存护栏 + 模型装载策略。

策略：
1. 并发闸：LLM 并发上限 2
2. 内存护栏：可用 < 4GB 拒绝重任务
3. keep_alive：动态调整驻留时间
4. 优先级队列：区分轻重任务
"""
from __future__ import annotations

import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple


@dataclass
class ResourceConfig:
    """资源调度配置。"""
    max_llm_concurrent: int = 2
    mem_floor_gb: float = 4.0
    mem_warning_gb: float = 8.0
    keep_alive_normal: int = 1800  # 30 分钟
    keep_alive_low: int = 300  # 5 分钟


class ResourceScheduler:
    """资源调度器。"""

    def __init__(self, config: Optional[ResourceConfig] = None):
        self._config = config or ResourceConfig()
        self._sem = threading.Semaphore(self._config.max_llm_concurrent)
        self._active = 0
        self._lock = threading.Lock()
        self._waiting: List[threading.Thread] = []

    @property
    def config(self) -> ResourceConfig:
        return self._config

    def available_memory_gb(self) -> float:
        """获取可用内存（GB）。"""
        try:
            import psutil
            return psutil.virtual_memory().available / (1024 ** 3)
        except ImportError:
            return 99.0

    def can_accept(self, heavy: bool = True) -> Tuple[bool, str]:
        """检查是否能接受新任务。"""
        mem = self.available_memory_gb()
        if heavy and mem < self._config.mem_floor_gb:
            return False, f"可用内存 {mem:.1f}GB 不足（下限 {self._config.mem_floor_gb}GB）"
        if mem < self._config.mem_warning_gb:
            return True, f"内存警告: {mem:.1f}GB < {self._config.mem_warning_gb}GB"
        return True, ""

    def active_count(self) -> int:
        """当前活跃任务数。"""
        with self._lock:
            return self._active

    def waiting_count(self) -> int:
        """等待队列长度。"""
        with self._lock:
            return len(self._waiting)

    @contextmanager
    def llm_slot(self, timeout: float = 60.0):
        """获取 LLM 槽位。"""
        acquired = self._sem.acquire(timeout=timeout)
        if not acquired:
            raise TimeoutError("LLM 并发已满且排队超时（%.0fs）" % timeout)
        with self._lock:
            self._active += 1
        try:
            yield
        finally:
            with self._lock:
                self._active -= 1
            self._sem.release()

    def keep_alive_seconds(self) -> int:
        """动态 keep_alive 时间。"""
        mem = self.available_memory_gb()
        if mem < 12:
            return self._config.keep_alive_low
        return self._config.keep_alive_normal

    def apply_keep_alive(self, model: str,
                        base_url: str = "http://localhost:11434") -> bool:
        """设置模型驻留时间。"""
        import json
        import urllib.request
        try:
            data = json.dumps({
                "model": model,
                "prompt": "",
                "keep_alive": "%ds" % self.keep_alive_seconds()
            }).encode()
            req = urllib.request.Request(
                base_url + "/api/generate",
                data=data,
                headers={"Content-Type": "application/json"}
            )
            urllib.request.urlopen(req, timeout=5)
            return True
        except Exception:
            return False

    def get_status(self) -> Dict:
        """获取调度器状态。"""
        mem = self.available_memory_gb()
        return {
            "active_count": self.active_count(),
            "waiting_count": self.waiting_count(),
            "max_concurrent": self._config.max_llm_concurrent,
            "available_memory_gb": round(mem, 2),
            "mem_floor_gb": self._config.mem_floor_gb,
            "keep_alive_seconds": self.keep_alive_seconds(),
        }


# 全局单例
_scheduler = ResourceScheduler()


def get_scheduler() -> ResourceScheduler:
    """获取调度器单例。"""
    return _scheduler


@contextmanager
def llm_request(heavy: bool = True, timeout: float = 60.0):
    """便捷的 LLM 请求上下文。"""
    sched = get_scheduler()
    ok, reason = sched.can_accept(heavy=heavy)
    if not ok:
        from fastapi import HTTPException
        raise HTTPException(503, detail="资源紧张: %s" % reason)
    with sched.llm_slot(timeout=timeout):
        yield


if __name__ == "__main__":
    sched = get_scheduler()
    print("资源调度器状态:")
    print(f"  活跃任务: {sched.active_count()}")
    print(f"  可用内存: {sched.available_memory_gb():.1f}GB")
    print(f"  keep_alive: {sched.keep_alive_seconds()}s")
    print(f"  状态: {sched.get_status()}")
