"""用户反馈收集（G-011）。

收集用户评分、文本反馈、可选 trace，存入本地 JSONL。
"""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

FEEDBACK_DIR = Path(os.environ.get(
    "FEEDBACK_DIR", os.path.expanduser("~/.assistant/feedback")))
FEEDBACK_FILE = FEEDBACK_DIR / "feedback.jsonl"

ALLOWED_RATINGS = {"like", "dislike", "neutral"}


class FeedbackCollector:
    def __init__(self) -> None:
        self._lock = threading.Lock()

    def collect(
        self,
        rating: str,
        text: str = "",
        session_id: Optional[str] = None,
        trace: Optional[Dict[str, Any]] = None,
    ) -> bool:
        """收集反馈。rating 必须是 like/dislike/neutral。"""
        if rating not in ALLOWED_RATINGS:
            return False

        FEEDBACK_DIR.mkdir(parents=True, exist_ok=True)

        entry: Dict[str, Any] = {
            "rating": rating,
            "text": text,
            "session_id": session_id or "",
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
        }
        if trace:
            # 只保留 trace 的关键字段，避免敏感信息
            safe_trace = {
                k: v for k, v in trace.items()
                if k in {"skill", "model", "latency_ms", "mode"}
            }
            if safe_trace:
                entry["trace"] = safe_trace

        with self._lock:
            with open(FEEDBACK_FILE, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        return True

    def list_recent(self, limit: int = 100) -> List[Dict[str, Any]]:
        """列出最近 N 条反馈。"""
        if not FEEDBACK_FILE.exists():
            return []
        with self._lock:
            lines = FEEDBACK_FILE.read_text(encoding="utf-8").strip().split("\n")
        entries = [json.loads(ln) for ln in lines[-limit:] if ln.strip()]
        return entries

    def stats(self) -> Dict[str, int]:
        """统计各评级数量。"""
        if not FEEDBACK_FILE.exists():
            return {}
        result = {r: 0 for r in ALLOWED_RATINGS}
        with self._lock:
            with open(FEEDBACK_FILE, encoding="utf-8") as f:
                for ln in f:
                    if ln.strip():
                        r = json.loads(ln).get("rating")
                        if r in result:
                            result[r] += 1
        return result


FEEDBACK = FeedbackCollector()
