"""app.backend.feedback — 消息反馈（A-037）。

职责：记录用户对助手回复的 👍/👎，一条消息一个评分。
- 本地记录：`memory_store/feedback.json`（用户自己的评价历史，永远记录）
- 训练池：评级时尝试投喂 `training.pool.from_feedback`（**由池自己检查
  遥测同意门**，没同意就不入池，不抛异常）

语义：
- 同一消息再点同一个按钮 = 撤销评分；点另一个 = 改评。
- 评分存内容快照（会话可能被删/编辑，统计仍要完整）。
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.paths import data_root

APP_ROOT = Path(__file__).resolve().parents[2]
FEEDBACK_FILE = data_root() / "feedback.json"

VALID_RATINGS = ("up", "down")


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


class FeedbackManager:
    """反馈存储。失败一律不抛异常。"""

    def __init__(self, path: Optional[Path] = None) -> None:
        self.path = Path(path) if path else FEEDBACK_FILE

    def _read(self) -> List[Dict[str, Any]]:
        if not self.path.exists():
            return []
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except Exception as e:
            print(f"[feedback] 反馈文件损坏: {e}")
            return []

    def _write(self, items: List[Dict[str, Any]]) -> bool:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(
                json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            return True
        except Exception as e:
            print(f"[feedback] 写入反馈失败: {e}")
            return False

    @staticmethod
    def _is_same(f: Dict[str, Any], session_id: str, index: int) -> bool:
        return str(f.get("session_id")) == session_id and int(f.get("index", -1)) == index

    def get_rating(self, session_id: str, index: int) -> Optional[str]:
        for f in self._read():
            if self._is_same(f, session_id, index):
                return f.get("rating")
        return None

    def list(self) -> List[Dict[str, Any]]:
        items = self._read()
        items.sort(key=lambda x: x.get("ts") or "", reverse=True)
        return items

    def stats(self) -> Dict[str, int]:
        items = self._read()
        return {
            "up": sum(1 for f in items if f.get("rating") == "up"),
            "down": sum(1 for f in items if f.get("rating") == "down"),
            "total": len(items),
        }

    def submit(
        self,
        session_id: str,
        index: int,
        rating: str,
        content: str = "",
    ) -> Dict[str, Any]:
        """提交/撤销/改评。rating ∈ {up, down, ""}（空 = 撤销）。

        Returns:
            {"rating": "up"|"down"|None, "stats": {...}}
        """
        rating = (rating or "").strip().lower()
        items = self._read()
        current = None
        for f in items:
            if self._is_same(f, session_id, index):
                current = f.get("rating")
                break

        # 同键记录先删掉（再按需重建）
        items = [f for f in items if not self._is_same(f, session_id, index)]

        new_rating: Optional[str]
        if rating not in VALID_RATINGS:
            new_rating = None                     # 撤销
        elif rating == current:
            new_rating = None                     # 再点同一个 = 撤销
        else:
            new_rating = rating                   # 新评 / 改评

        if new_rating:
            items.append({
                "session_id": session_id,
                "index": index,
                "rating": new_rating,
                "content": str(content or "")[:500],
                "ts": _now(),
            })

        self._write(items)
        return {"rating": new_rating, "stats": self.stats()}


# ── 全局单例 ──

_manager: Optional[FeedbackManager] = None


def get_manager() -> FeedbackManager:
    global _manager
    if _manager is None:
        _manager = FeedbackManager()
    return _manager


def _feed_training_pool(session_id: str, index: int, rating: str) -> None:
    """把评级投喂训练池（G4）。

    池自己检查遥测同意门；这里只负责把"到被评消息为止"的对话切片送过去。
    一切失败静默 —— 反馈记录不能因为训练池坏了而丢。
    """
    try:
        from app.backend.session import get_store
        from training.pool import from_feedback

        session = get_store().load(session_id)
        if not session:
            return
        msgs = (session.get("messages") or [])[: index + 1]
        if len(msgs) < 2:
            return
        from_feedback(msgs, "like" if rating == "up" else "dislike")
    except Exception as e:
        print(f"[feedback] 投喂训练池失败（忽略）: {type(e).__name__}: {e}")


# ── FastAPI 路由 ──


def register_feedback_routes(app) -> None:
    """注册反馈端点。

        POST /api/feedback   body: {session_id, index, rating: "up"|"down"|""}
        GET  /api/feedback   列表 + 统计
    """
    mgr = get_manager()

    @app.post("/api/feedback")
    async def submit_feedback(body: dict):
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

        result = mgr.submit(
            session_id, index,
            str(body.get("rating") or ""),
            content=str(body.get("content") or ""),
        )
        if result["rating"]:
            _feed_training_pool(session_id, index, result["rating"])
        return {"status": "ok", **result}

    @app.get("/api/feedback")
    async def list_feedback():
        return {"feedback": mgr.list(), "stats": mgr.stats()}
