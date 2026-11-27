"""本地资源调度（G-009）：并发闸 + 内存护栏 + keep_alive 策略。

策略：
1. LLM 并发上限 2（统一内存架构，更多只会互相拖慢）
2. 可用内存 < 4GB 拒绝重任务（503 + 中文提示）
3. keep_alive 动态：内存紧 5min / 宽松 30min
"""
from __future__ import annotations

import threading
import time
from contextlib import contextmanager
from typing import Tuple
import logging
logger = logging.getLogger(__name__)


class ResourceScheduler:
    def __init__(self, max_llm_concurrent: int = 2, mem_floor_gb: float = 4.0):
        self._sem = threading.Semaphore(max_llm_concurrent)
        self._mem_floor = mem_floor_gb
        self._active = 0
        self._lock = threading.Lock()
        self.max_llm_concurrent = max_llm_concurrent

    def available_memory_gb(self) -> float:
        try:
            import psutil
            return psutil.virtual_memory().available / (1024 ** 3)
        except ImportError:
            return 99.0

    def can_accept(self, heavy: bool = True) -> Tuple[bool, str]:
        if heavy and self.available_memory_gb() < self._mem_floor:
            return False, ("可用内存 %.1fGB 不足（下限 %.0fGB）"
                           % (self.available_memory_gb(), self._mem_floor))
        return True, ""

    def active_count(self) -> int:
        with self._lock:
            return self._active

    @contextmanager
    def llm_slot(self, timeout: float = 60.0):
        """LLM 调用槽位：满则排队，超时抛 TimeoutError。"""
        acquired = self._sem.acquire(timeout=timeout)
        if not acquired:
            raise TimeoutError("LLM 并发已满且排队超时（%ds）" % timeout)
        with self._lock:
            self._active += 1
        try:
            yield
        finally:
            with self._lock:
                self._active -= 1
            self._sem.release()

    def keep_alive_seconds(self) -> int:
        return 300 if self.available_memory_gb() < 12 else 1800

    def apply_keep_alive(self, model: str,
                         base_url: str = "http://localhost:11434") -> None:
        """给 ollama 设置模型驻留时间（空 generate 带 keep_alive）。"""
        import json
        import urllib.request
        try:
            req = urllib.request.Request(
                base_url + "/api/generate",
                data=json.dumps({"model": model, "prompt": "",
                                 "keep_alive": "%ds" % self.keep_alive_seconds()}
                                ).encode(),
                headers={"Content-Type": "application/json"})
            urllib.request.urlopen(req, timeout=5)
        except Exception as _exc:
            logger.debug("Ignored error in app/backend/resources.py:72: %s", _exc)


SCHEDULER = ResourceScheduler()
