"""memory.short_term — 短期记忆（会话内，LRU 淘汰）。

C-001 的基础实现：
- OrderedDict + 访问时间戳，超容量淘汰最久未访问的条目
- 线程安全（set/get 都会被中间件线程碰）
- 写穿到 `{root}/short_term/{session_id}.json`——重启不丢"当前会话上下文"
  （小文件、低频写，代价可接受）

容量默认 500；每条记 (value, updated_at, access_count)。
"""
from __future__ import annotations

import json
import threading
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any, Dict, List, Optional
import logging
logger = logging.getLogger(__name__)


class ShortTermMemory:
    """会话级键值记忆。所有方法不抛异常。"""

    def __init__(self, root: Path, session_id: str = "default",
                 max_size: int = 500, persist: bool = True) -> None:
        self.root = Path(root)
        self.session_id = session_id or "default"
        self.max_size = max(1, int(max_size))
        self._cache: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()
        self._lock = threading.Lock()
        self._evictions = 0
        self._persist = persist
        self._path = self.root / "short_term" / f"{self._safe(self.session_id)}.json"
        self._load()

    # ── 内部 ──

    @staticmethod
    def _safe(s: str) -> str:
        return "".join(c for c in str(s) if c.isalnum() or c in "-_")[:64] or "default"

    def _load(self) -> None:
        if not self._persist:
            return
        try:
            if self._path.exists():
                data = json.loads(self._path.read_text(encoding="utf-8"))
                for k, v in (data.get("data") or {}).items():
                    self._cache[k] = {
                        "value": v.get("value"),
                        "updated_at": v.get("updated_at", 0),
                        "access_count": v.get("access_count", 0),
                    }
        except Exception as e:
            print(f"[memory.short] 读取失败（忽略）: {e}")

    def _save(self) -> None:
        """调用方必须已持锁。"""
        if not self._persist:
            return
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._path.write_text(json.dumps({
                "session_id": self.session_id,
                "saved_at": time.time(),
                "data": self._cache,
            }, ensure_ascii=False, default=str), encoding="utf-8")
        except (OSError, TypeError, ValueError) as _exc:
            logger.debug("Ignored error in memory/short_term.py:68: %s", _exc)

    # ── API ──

    def set(self, key: str, value: Any) -> None:
        key = str(key)
        with self._lock:
            if key in self._cache:
                self._cache.move_to_end(key)
                self._cache[key]["value"] = value
                self._cache[key]["updated_at"] = time.time()
            else:
                self._cache[key] = {"value": value, "updated_at": time.time(), "access_count": 0}
            while len(self._cache) > self.max_size:
                self._cache.popitem(last=False)   # 淘汰最久未用
                self._evictions += 1
            self._save()

    def get(self, key: str, default: Any = None) -> Any:
        with self._lock:
            item = self._cache.get(str(key))
            if item is None:
                return default
            self._cache.move_to_end(str(key))
            item["access_count"] = item.get("access_count", 0) + 1
            return item["value"]

    def delete(self, key: str) -> bool:
        with self._lock:
            hit = str(key) in self._cache
            self._cache.pop(str(key), None)
            if hit:
                self._save()
            return hit

    def keys(self) -> List[str]:
        with self._lock:
            return list(self._cache.keys())

    def snapshot(self) -> Dict[str, Any]:
        """main.py 兼容：{'data': {key: value}}。"""
        with self._lock:
            return {
                "session_id": self.session_id,
                "data": {k: v["value"] for k, v in self._cache.items()},
                "capacity": self.max_size,
                "size": len(self._cache),
                "evictions": self._evictions,
            }

    def stats(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "layer": "short_term",
                "session_id": self.session_id,
                "size": len(self._cache),
                "capacity": self.max_size,
                "evictions": self._evictions,
            }

    def clear(self) -> None:
        with self._lock:
            self._cache.clear()
            self._save()

    def search(self, query: str, limit: int = 20) -> List[Dict[str, Any]]:
        q = str(query or "").lower()
        if not q:
            return []
        hits: List[Dict[str, Any]] = []
        with self._lock:
            for k, v in self._cache.items():
                blob = f"{k} {v['value']}"
                if q in blob.lower():
                    hits.append({
                        "layer": "short_term",
                        "key": k,
                        "content": str(v["value"])[:300],
                        "updated_at": v.get("updated_at"),
                    })
        hits.sort(key=lambda x: x.get("updated_at") or 0, reverse=True)
        return hits[:limit]
