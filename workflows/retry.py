"""workflows.retry — 步骤重试策略 (C-063-1)。"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Union


@dataclass
class RetryPolicy:
    max_attempts: int = 3
    backoff: str = "exponential"     # none/linear/exponential
    base_delay: float = 0.1
    max_delay: float = 5.0
    retryable_exceptions: tuple = (Exception,)

    def calculate_delay(self, attempt: int) -> float:
        if self.backoff == "none":
            d = 0
        elif self.backoff == "linear":
            d = self.base_delay * attempt
        else:
            d = self.base_delay * (2 ** (attempt - 1))
        return min(d, self.max_delay)


class RetryRunner:
    """按策略重试步骤执行。"""

    def __init__(self, policy: Optional[RetryPolicy] = None) -> None:
        self.policy = policy or RetryPolicy()
        self.attempts_log: List[Dict[str, Any]] = []

    def execute(self, step_id: str, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        last_exc: Optional[Exception] = None
        for attempt in range(1, self.policy.max_attempts + 1):
            t0 = time.time()
            try:
                result = fn(*args, **kwargs)
                self.attempts_log.append({
                    "step_id": step_id, "attempt": attempt,
                    "status": "ok", "elapsed_ms": int((time.time() - t0) * 1000),
                })
                return result
            except self.policy.retryable_exceptions as e:
                last_exc = e
                delay = self.policy.calculate_delay(attempt)
                self.attempts_log.append({
                    "step_id": step_id, "attempt": attempt,
                    "status": "failed", "error": str(e),
                    "elapsed_ms": int((time.time() - t0) * 1000),
                    "delay_ms": int(delay * 1000),
                })
                if attempt < self.policy.max_attempts and delay > 0:
                    time.sleep(delay)
        if last_exc is not None:
            raise last_exc
        raise RuntimeError("retry exhausted with no exception recorded")

    def reset(self) -> None:
        self.attempts_log.clear()

    def get_log(self) -> List[Dict[str, Any]]:
        return list(self.attempts_log)