"""app.backend.favorite — 消息收藏（A-035）。

职责：收藏/取消收藏/列出收藏。存储为单个 JSON 文件，不碰会话本身。

存储：`memory_store/favorites.json`
    [{"session_id", "index", "content", "role", "ts", "session_title"}]

设计：
- 收藏记录里**存内容快照**——消息索引会因编辑/删除而漂移，
  快照保证收藏列表永远可渲染；跳转失败时至少还能看到内容。
- 同一 (session_id, index) 唯一；重复收藏 = 取消（toggle）。
- 所有方法不抛异常（降级优先）。
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.paths import data_root

APP_ROOT = Path(__file__).resolve().parents[2]
FAVORITES_FILE = data_root() / "favorites.json"


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


class FavoriteManager:
    """收藏存储。失败一律返回空/False，不抛异常。"""

    def __init__(self, path: Optional[Path] = None) -> None:
        self.path = Path(path) if path else FAVORITES_FILE

    # ── 内部 ──

    def _read(self) -> List[Dict[str, Any]]:
        if not self.path.exists():
            return []
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except Exception as e:
            print(f"[favorite] 收藏文件损坏: {e}")
            return []

    def _write(self, items: List[Dict[str, Any]]) -> bool:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(
                json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            return True
        except Exception as e:
            print(f"[favorite] 写入收藏失败: {e}")
            return False

    @staticmethod
    def _key(session_id: str, index: int) -> str:
        return f"{session_id}:{index}"

    # ── 对外 ──

    def list(self) -> List[Dict[str, Any]]:
        """全部收藏（新的在前）。"""
        items = self._read()
        items.sort(key=lambda x: x.get("ts") or "", reverse=True)
        return items

    def is_favorite(self, session_id: str, index: int) -> bool:
        k = self._key(session_id, index)
        return any(self._key(str(f.get("session_id")), int(f.get("index", -1))) == k
                   for f in self._read())

    def toggle(
        self,
        session_id: str,
        index: int,
        content: str = "",
        role: str = "",
        session_title: str = "",
    ) -> Dict[str, Any]:
        """收藏 ↔ 取消收藏。

        Returns:
            {"favorited": bool, "count": int}
        """
        items = self._read()
        k = self._key(session_id, index)
        existing = [
            f for f in items
            if self._key(str(f.get("session_id")), int(f.get("index", -1))) != k
        ]

        if len(existing) < len(items):     # 命中 → 取消
            self._write(existing)
            return {"favorited": False, "count": len(existing)}

        existing.insert(0, {          # 未命中 → 收藏
            "session_id": session_id,
            "index": index,
            "content": str(content or "")[:500],
            "role": role or "",
            "session_title": session_title or "",
            "ts": _now(),
        })
        self._write(existing)
        return {"favorited": True, "count": len(existing)}

    def remove(self, session_id: str, index: int) -> bool:
        items = self._read()
        k = self._key(session_id, index)
        remaining = [
            f for f in items
            if self._key(str(f.get("session_id")), int(f.get("index", -1))) != k
        ]
        if len(remaining) == len(items):
            return False
        return self._write(remaining)


# ── 全局单例 ──

_manager: Optional[FavoriteManager] = None


def get_manager() -> FavoriteManager:
    global _manager
    if _manager is None:
        _manager = FavoriteManager()
    return _manager


# ── FastAPI 路由 ──


def register_favorite_routes(app) -> None:
    """注册收藏端点。

        GET    /api/favorites                         列表
        POST   /api/favorites                         切换（body: session_id, index, content?, role?）
        DELETE /api/favorites/{session_id}/{index}    删除
    """
    mgr = get_manager()

    @app.get("/api/favorites")
    async def list_favorites():
        return {"favorites": mgr.list()}

    @app.post("/api/favorites")
    async def toggle_favorite(body: dict):
        body = body or {}
        session_id = str(body.get("session_id") or "")
        if not session_id:
            return {"status": "error", "error": "session_id 不能为空"}
        try:
            index = int(body.get("index", -1))
        except (TypeError, ValueError):
            return {"status": "error", "error": "index 必须是整数"}
        if index < 0:
            return {"status": "error", "error": "index 无效"}

        result = mgr.toggle(
            session_id,
            index,
            content=str(body.get("content") or ""),
            role=str(body.get("role") or ""),
            session_title=str(body.get("session_title") or ""),
        )
        return {"status": "ok", **result}

    @app.delete("/api/favorites/{session_id}/{index}")
    async def delete_favorite(session_id: str, index: int):
        ok = mgr.remove(session_id, index)
        return {"status": "ok" if ok else "error",
                "error": None if ok else "收藏不存在"}
