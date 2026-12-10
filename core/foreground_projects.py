"""Process-local tracking of active foreground turns in bound project chats."""

from collections import Counter
from contextlib import contextmanager
from threading import Lock

_lock = Lock()
_turns: Counter[str] = Counter()


def busy(project_id: str) -> bool:
    with _lock:
        return _turns[project_id] > 0


@contextmanager
def turn(project_id: str):
    if not project_id:
        yield
        return
    with _lock:
        _turns[project_id] += 1
    try:
        yield
    finally:
        with _lock:
            _turns[project_id] -= 1
            if not _turns[project_id]:
                del _turns[project_id]
