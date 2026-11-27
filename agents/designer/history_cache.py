"""agents.designer.history_cache — 历史缓存 (C-050-1)。"""
from __future__ import annotations

import hashlib
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple


@dataclass
class CacheEntry:
    key: str
    value: Any
    created_at: float = field(default_factory=time.time)
    last_accessed_at: float = field(default_factory=time.time)
    hit_count: int = 0
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "key": self.key,
            "value": self.value,
            "created_at": self.created_at,
            "last_accessed_at": self.last_accessed_at,
            "hit_count": self.hit_count,
            "metadata": self.metadata,
        }


class HistoryCache:
    """LLM 调用历史缓存(支持 TTL / LRU / 命中率统计)。

    用法:
        cache = HistoryCache(max_size=100, ttl_seconds=3600)
        cache.set("query-hash", "answer")
        value = cache.get("query-hash")
        stats = cache.get_stats()
    """

    def __init__(self, max_size: int = 100, ttl_seconds: Optional[float] = None) -> None:
        if max_size < 1:
            raise ValueError("max_size must be >= 1")
        self.max_size = max_size
        self.ttl_seconds = ttl_seconds
        self._cache: OrderedDict[str, CacheEntry] = OrderedDict()
        self._stats = {"hits": 0, "misses": 0, "evictions": 0, "expirations": 0}

    @staticmethod
    def make_key(prompt: str, **kwargs: Any) -> str:
        """从 prompt + 参数生成稳定 key。"""
        payload = prompt + "|" + str(sorted(kwargs.items()))
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]

    def set(self, key: str, value: Any, metadata: Optional[Dict[str, Any]] = None) -> None:
        """设置缓存(已存在则更新)。"""
        now = time.time()
        if key in self._cache:
            entry = self._cache[key]
            entry.value = value
            entry.last_accessed_at = now
            if metadata:
                entry.metadata.update(metadata)
            self._cache.move_to_end(key)
        else:
            if len(self._cache) >= self.max_size:
                # LRU 淘汰最旧的
                self._cache.popitem(last=False)
                self._stats["evictions"] += 1
            self._cache[key] = CacheEntry(
                key=key, value=value, metadata=metadata or {},
            )

    def get(self, key: str) -> Optional[Any]:
        """获取缓存。返回 None 表示 miss 或 expired。"""
        entry = self._cache.get(key)
        if entry is None:
            self._stats["misses"] += 1
            return None
        if self._is_expired(entry):
            del self._cache[key]
            self._stats["expirations"] += 1
            self._stats["misses"] += 1
            return None
        entry.last_accessed_at = time.time()
        entry.hit_count += 1
        self._cache.move_to_end(key)
        self._stats["hits"] += 1
        return entry.value

    def get_or_set(self, key: str, factory: Any, metadata: Optional[Dict[str, Any]] = None) -> Any:
        """获取或通过 factory 计算并缓存。"""
        value = self.get(key)
        if value is None:
            value = factory() if callable(factory) else factory
            self.set(key, value, metadata)
        return value

    def delete(self, key: str) -> bool:
        return self._cache.pop(key, None) is not None

    def clear(self) -> None:
        self._cache.clear()
        self._stats = {"hits": 0, "misses": 0, "evictions": 0, "expirations": 0}

    def _is_expired(self, entry: CacheEntry) -> bool:
        if self.ttl_seconds is None:
            return False
        return (time.time() - entry.created_at) > self.ttl_seconds

    def get_stats(self) -> Dict[str, Any]:
        total = self._stats["hits"] + self._stats["misses"]
        hit_rate = self._stats["hits"] / total if total > 0 else 0.0
        return {
            **self._stats,
            "size": len(self._cache),
            "max_size": self.max_size,
            "hit_rate": hit_rate,
            "total_requests": total,
        }

    def keys(self) -> List[str]:
        return list(self._cache.keys())

    def get_entry(self, key: str) -> Optional[CacheEntry]:
        entry = self._cache.get(key)
        if entry is None or self._is_expired(entry):
            return None
        return entry