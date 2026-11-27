"""本地遥测采集器（G-010）。

铁律（写死在代码里，不靠配置）：
1. 默认关闭——未同意前 record() 直接 return
2. 只写本地 ~/.assistant/telemetry/events.jsonl
3. 绝不记录：消息内容、文件内容、API key、路径全名（只留扩展名）
4. 用户可一键删除全部遥测数据
"""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any, Dict

TELEMETRY_DIR = Path(os.environ.get(
    "TELEMETRY_DIR", os.path.expanduser("~/.assistant/telemetry")))
CONSENT_FILE = TELEMETRY_DIR / "consent.json"

ALLOWED_FIELDS = {
    "skill", "skill_ok", "latency_ms", "model", "route_source",
    "mode", "error_type", "tokens_in", "tokens_out", "file_ext",
}


class TelemetryCollector:
    def __init__(self) -> None:
        self._enabled = self._load_consent()
        self._lock = threading.Lock()

    def _load_consent(self) -> bool:
        try:
            return bool(json.loads(CONSENT_FILE.read_text()).get("enabled", False))
        except Exception:
            return False                          # 默认关

    @property
    def enabled(self) -> bool:
        return self._enabled

    def set_enabled(self, enabled: bool) -> None:
        TELEMETRY_DIR.mkdir(parents=True, exist_ok=True)
        CONSENT_FILE.write_text(json.dumps({
            "enabled": bool(enabled),
            "changed_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        }, ensure_ascii=False))
        self._enabled = bool(enabled)

    def record(self, event: str, **fields: Any) -> None:
        """记录事件（字段白名单过滤）。未同意时静默丢弃。"""
        if not self._enabled:
            return
        clean: Dict[str, Any] = {k: v for k, v in fields.items()
                                 if k in ALLOWED_FIELDS}
        clean["ts"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        clean["event"] = event
        TELEMETRY_DIR.mkdir(parents=True, exist_ok=True)
        with self._lock:
            with open(TELEMETRY_DIR / "events.jsonl", "a", encoding="utf-8") as f:
                f.write(json.dumps(clean, ensure_ascii=False) + "\n")

    def delete_all(self) -> int:
        """删除全部遥测数据，返回删除的文件数。"""
        removed = 0
        if TELEMETRY_DIR.exists():
            for f in TELEMETRY_DIR.glob("events*.jsonl"):
                f.unlink()
                removed += 1
        return removed


TEL = TelemetryCollector()
