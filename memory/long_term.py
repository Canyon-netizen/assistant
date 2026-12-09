"""memory.long_term — 长期记忆（用户级，跨会话/跨项目持久）。

结构：`{root}/long_term/{user_id}/`
- `profile.json`：用户事实（key → {value, updated_at}）——"它记得你"
- `users.jsonl` 不建：用户 = 目录

C-005（画像自动提取）/C-006（字段衰减）/C-008（冲突检测）后续迭代做；
本版提供事实存取 + 画像视图的基础。
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional


# 桌面单进程中，聊天与设置会各建实例；同一目录必须共用读改写锁。
_LOCKS: Dict[str, threading.RLock] = {}
_LOCKS_GUARD = threading.Lock()
MAX_PROFILE_BYTES = 4 * 1024 * 1024


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("个人记忆含重复字段")
        result[key] = value
    return result


class LongTermMemory:
    """用户级事实：兼容接口返回降级值，产品的严格读写接口向上传递错误。"""

    def __init__(self, root: Path, user_id: str = "default") -> None:
        self.root = Path(root) / "long_term"
        self.user_id = self._safe_id(user_id)
        with _LOCKS_GUARD:
            self._lock = _LOCKS.setdefault(str(self.root.resolve()), threading.RLock())
        try:
            self.root.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            print(f"[memory.long] 目录不可用（降级为纯内存）: {e}")

    @staticmethod
    def _safe_id(s: str) -> str:
        sid = re.sub(r"[^A-Za-z0-9_\-]", "-", str(s or "default")).strip("-")
        return (sid or "default")[:64]

    def _user_dir(self, user_id: Optional[str] = None) -> Path:
        return self.root / self._safe_id(user_id or self.user_id)

    def _facts_path(self, user_id: Optional[str] = None) -> Path:
        return self._user_dir(user_id) / "profile.json"

    # ── 事实读写 ──

    def _read_document(self, user_id: Optional[str] = None) -> Dict[str, Any]:
        """严格读取；文件损坏不当空库，否则下一次写入会吞掉旧数据。"""
        p = self._facts_path(user_id)
        if p.is_symlink():
            raise ValueError("个人记忆文件不能是符号链接")
        try:
            if not p.is_file() and p.exists():
                raise ValueError("个人记忆路径不是普通文件")
            with p.open("rb") as source:
                raw = source.read(MAX_PROFILE_BYTES + 1)
        except FileNotFoundError:
            return {"facts": {}}
        if len(raw) > MAX_PROFILE_BYTES:
            raise ValueError("个人记忆文件超过读取上限")
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object)
        if not isinstance(data, dict) or not isinstance(data.get("facts"), dict):
            raise ValueError("个人记忆文件结构不正确")
        if "chat_enabled" in data and type(data["chat_enabled"]) is not bool:
            raise ValueError("个人记忆开关结构不正确")
        if "auto_record_enabled" in data and type(data["auto_record_enabled"]) is not bool:
            raise ValueError("个人记忆自动记录开关结构不正确")
        for key, item in data["facts"].items():
            if not isinstance(key, str) or not isinstance(item, dict) or "value" not in item:
                raise ValueError("个人记忆事实结构不正确")
        return data

    def _write_document(self, data: Dict[str, Any], user_id: Optional[str] = None) -> None:
        p = self._facts_path(user_id)
        data = dict(data, user_id=self._safe_id(user_id or self.user_id), updated_at=time.time())
        raw = json.dumps(data, ensure_ascii=False, default=str, allow_nan=False).encode("utf-8")
        if len(raw) > MAX_PROFILE_BYTES:
            raise ValueError("个人记忆文件超过保存上限")
        p.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(dir=p.parent, prefix=".profile-", delete=False) as out:
                temporary = Path(out.name)
                out.write(raw)
                out.flush()
                os.fsync(out.fileno())
            os.replace(temporary, p)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def snapshot(self) -> Dict[str, Any]:
        """产品读接口：错误向上传递，调用方决定如何呈现降级。"""
        with self._lock:
            return self._read_document()

    def set_chat_enabled(self, enabled: bool) -> Dict[str, Any]:
        return self.set_settings(chat_enabled=enabled)

    def set_auto_record_enabled(self, enabled: bool) -> Dict[str, Any]:
        return self.set_settings(auto_record_enabled=enabled)

    def set_settings(
        self,
        *,
        chat_enabled: Optional[bool] = None,
        auto_record_enabled: Optional[bool] = None,
    ) -> Dict[str, Any]:
        if chat_enabled is not None and type(chat_enabled) is not bool:
            raise ValueError("enabled 必须是真正的布尔值")
        if auto_record_enabled is not None and type(auto_record_enabled) is not bool:
            raise ValueError("auto_record 必须是真正的布尔值")
        with self._lock:
            data = self._read_document()
            if chat_enabled is not None:
                data["chat_enabled"] = chat_enabled
            if auto_record_enabled is not None:
                data["auto_record_enabled"] = auto_record_enabled
            self._write_document(data)
            return data

    def put_fact(self, key: str, value: Any) -> Dict[str, Any]:
        with self._lock:
            data = self._read_document()
            old = data["facts"].get(key) or {}
            data["facts"][key] = {"value": value, "updated_at": time.time(),
                                  "access_count": old.get("access_count", 0)}
            self._write_document(data)
            return data

    def delete_fact(self, key: str) -> bool:
        with self._lock:
            data = self._read_document()
            if key not in data["facts"]:
                return False
            del data["facts"][key]
            self._write_document(data)
            return True

    def _read_facts(self, user_id: Optional[str] = None) -> Dict[str, Dict[str, Any]]:
        try:
            return self._read_document(user_id)["facts"]
        except (OSError, ValueError, TypeError):
            return {}

    def _write_facts(self, facts: Dict[str, Dict[str, Any]], user_id: Optional[str] = None) -> bool:
        try:
            with self._lock:
                data = self._read_document(user_id)
                data["facts"] = facts
                self._write_document(data, user_id)
            return True
        except Exception as e:
            print(f"[memory.long] 写入失败: {e}")
            return False

    def remember(self, key: str, value: Any) -> bool:
        key = str(key).strip()
        if not key:
            return False
        try:
            self.put_fact(key, value)
            return True
        except (OSError, ValueError, TypeError):
            return False

    def recall(self, key: str, default: Any = None) -> Any:
        try:
            with self._lock:
                data = self._read_document()
                item = data["facts"].get(str(key))
                if item is None:
                    return default
                item["access_count"] = item.get("access_count", 0) + 1
                self._write_document(data)
                return item.get("value")
        except (OSError, ValueError, TypeError):
            return default

    def forget(self, key: str) -> bool:
        try:
            return self.delete_fact(str(key))
        except (OSError, ValueError, TypeError):
            return False

    # ── 视图 ──

    def profile(self, user_id: Optional[str] = None) -> Dict[str, Any]:
        """用户画像视图（main.py 兼容：facts 的平铺）。"""
        facts = self._read_facts(user_id)
        return {k: v.get("value") for k, v in facts.items()}

    def list_users(self) -> List[str]:
        try:
            return sorted(p.name for p in self.root.iterdir() if p.is_dir())
        except OSError:
            return []

    # ── 跨层检索接口 ──

    def search(self, query: str, limit: int = 20) -> List[Dict[str, Any]]:
        q = str(query or "").lower()
        if not q:
            return []
        hits: List[Dict[str, Any]] = []
        with self._lock:
            for user in self.list_users():
                for k, v in self._read_facts(user).items():
                    blob = f"{k} {v.get('value')}"
                    if q in blob.lower():
                        hits.append({
                            "layer": "long_term",
                            "user": user,
                            "key": k,
                            "content": str(v.get("value"))[:300],
                            "updated_at": v.get("updated_at"),
                        })
        hits.sort(key=lambda x: x.get("updated_at") or 0, reverse=True)
        return hits[:limit]

    def stats(self) -> Dict[str, Any]:
        users = self.list_users()
        total = sum(len(self._read_facts(u)) for u in users)
        return {
            "layer": "long_term",
            "users": len(users),
            "facts": total,
            "root": str(self.root),
        }
