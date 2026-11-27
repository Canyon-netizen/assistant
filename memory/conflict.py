"""memory.conflict — 多客户端写入冲突检测。

C-008-1 的核心：
- VersionedValue：value + 版本号 + 时间戳 + 作者；版本号自增保证因果顺序
- ConflictStrategy：LAST_WRITE_WINS / FIRST_WRITE_WINS / MERGE / REJECT
- ConflictDetector：单进程内的并发安全版本化存储；RLock 保证线程安全

设计取舍：spec 还提到 Lamport Timestamp，但本步只做"单进程内的版本号"。
跨进程的 Lamport 在 Stage 3 的 C2-Orchestrator 之前都用不到。
"""
from __future__ import annotations

import threading
import time
from copy import deepcopy
from dataclasses import dataclass
from enum import Enum
from typing import Any, Callable, Dict, List, Optional


class ConflictStrategy(Enum):
    """冲突解决策略。

    LAST_WRITE_WINS: 默认，新值覆盖旧值（最常见）
    FIRST_WRITE_WINS: 首次写入锁定，后续写入被拒绝
    REJECT: 与 FWW 类似，但语义更"严格"——只在 key 不存在时成功
    MERGE: 通过 _merge_fn 合并新旧值（自定义合并函数）
    """
    LAST_WRITE_WINS = "last_write_wins"
    FIRST_WRITE_WINS = "first_write_wins"
    REJECT = "reject"
    MERGE = "merge"


@dataclass
class VersionedValue:
    """带版本号的单条记录。"""
    value: Any
    version: int
    timestamp: float
    author: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "value": self.value,
            "version": self.version,
            "timestamp": self.timestamp,
            "author": self.author,
        }


# 合并函数签名：(existing_value, new_value) -> merged_value
MergeFn = Callable[[Any, Any], Any]


# 默认合并函数：对两个 dict 做浅合并（新值优先），列表拼接，其他类型走 LWW
def _default_merge(existing: Any, new: Any) -> Any:
    if isinstance(existing, dict) and isinstance(new, dict):
        merged = dict(existing)
        merged.update(new)
        return merged
    if isinstance(existing, list) and isinstance(new, list):
        return list(existing) + list(new)
    # 标量 / 异构：退化为 LWW
    return new


class ConflictDetector:
    """带版本号 + 冲突解决的 KV 存储（线程安全）。

    Args:
        strategy: 冲突策略（默认 LWW）
        merge_fn: MERGE 策略下的合并函数；None 时用 _default_merge
    """

    def __init__(
        self,
        strategy: ConflictStrategy = ConflictStrategy.LAST_WRITE_WINS,
        merge_fn: Optional[MergeFn] = None,
    ) -> None:
        self.strategy = strategy
        self._merge_fn: MergeFn = merge_fn or _default_merge
        self._versions: Dict[str, VersionedValue] = {}
        self._lock = threading.RLock()
        # 冲突审计日志：每次 write 的结果（按时间顺序）
        self._audit_log: List[Dict[str, Any]] = []

    def set_merge_function(self, fn: MergeFn) -> None:
        """设置自定义合并函数（MERGE 策略）。"""
        self._merge_fn = fn

    def read(self, key: str) -> Optional[VersionedValue]:
        """读取某 key 的当前版本快照；不存在返回 None。"""
        with self._lock:
            v = self._versions.get(key)
            return None if v is None else deepcopy(v)

    def write(self, key: str, value: Any, author: str) -> Dict[str, Any]:
        """写入一个值；返回结果字典而不是抛异常，让调用方决定下一步。

        Returns:
            {
              "success": bool,        # 是否成功写入
              "conflict": bool,       # 是否触发冲突策略
              "previous_version": int | None,
              "new_version": int | None,
              "value": 当前最终值（success=true 时）,
              "reason": 拒绝原因（拒绝时）,
              "merged": bool,         # MERGE 策略生效时为 true
            }
        """
        with self._lock:
            existing = self._versions.get(key)
            result: Dict[str, Any] = {
                "success": True,
                "conflict": False,
                "previous_version": existing.version if existing else None,
                "merged": False,
            }

            if existing:
                result.update(self._resolve_conflict(existing, value))

            if result["success"]:
                new_version = (existing.version + 1) if existing else 1
                stored_value = result.get("value", value)
                self._versions[key] = VersionedValue(
                    value=stored_value,
                    version=new_version,
                    timestamp=time.time(),
                    author=author,
                )
                result["new_version"] = new_version
                result["value"] = stored_value
            else:
                # 拒绝路径：明确标记无新版本号，便于上层区分
                result["new_version"] = None
                result["value"] = existing.value

            self._audit_log.append({
                "key": key,
                "author": author,
                "timestamp": time.time(),
                **result,
            })
            return result

    # ── 冲突策略分发 ──

    def _resolve_conflict(
        self,
        existing: VersionedValue,
        new_value: Any,
    ) -> Dict[str, Any]:
        """返回策略相关的字段：conflict / success / value / merged / reason。"""
        if self.strategy == ConflictStrategy.LAST_WRITE_WINS:
            return {"conflict": True, "value": new_value}
        if self.strategy == ConflictStrategy.FIRST_WRITE_WINS:
            return {
                "success": False,
                "conflict": True,
                "reason": "first_write_wins",
                "value": existing.value,
            }
        if self.strategy == ConflictStrategy.REJECT:
            return {
                "success": False,
                "conflict": True,
                "reason": "rejected",
                "value": existing.value,
            }
        if self.strategy == ConflictStrategy.MERGE:
            try:
                merged = self._merge_fn(existing.value, new_value)
            except Exception as e:  # noqa: BLE001
                # 合并函数异常 → 降级为 LWW，不让监控失灵
                return {
                    "conflict": True,
                    "value": new_value,
                    "merged": False,
                    "merge_error": str(e),
                }
            return {"conflict": True, "value": merged, "merged": True}
        # 不应到达
        return {"conflict": True, "value": new_value}

    def get_conflict_status(self, key: str) -> Dict[str, Any]:
        """查询某 key 的版本信息；不存在时 exists=False。"""
        with self._lock:
            v = self._versions.get(key)
            if v is None:
                return {"exists": False, "key": key}
            return {
                "exists": True,
                "key": key,
                "version": v.version,
                "timestamp": v.timestamp,
                "author": v.author,
            }

    # ── 审计与维护 ──

    def get_audit_log(self, key: Optional[str] = None) -> List[Dict[str, Any]]:
        """返回审计日志；key 过滤则只返回该 key 的写入记录。"""
        with self._lock:
            if key is None:
                return list(self._audit_log)
            return [r for r in self._audit_log if r["key"] == key]

    def clear_audit_log(self) -> None:
        with self._lock:
            self._audit_log.clear()

    def keys(self) -> List[str]:
        with self._lock:
            return list(self._versions.keys())

    def delete(self, key: str) -> bool:
        """删除某 key；返回是否存在并被删除。"""
        with self._lock:
            return self._versions.pop(key, None) is not None

    def __len__(self) -> int:
        with self._lock:
            return len(self._versions)