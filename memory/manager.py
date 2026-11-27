"""memory.manager — 三层记忆的统一入口。

    MemoryManager(root_dir, session_id="default", user_id="default")
        .short  ShortTermMemory   会话内 LRU（写穿 JSON）
        .mid    MidTermMemory     项目级笔记（JSONL）
        .long   LongTermMemory    用户级事实（profile.json）

契约（core.contracts.MemoryLike）：
    remember(key, value) → 写入短期 + 长期（长期 = 跨会话"记得你"）
    recall(key, default) → 短期 → 长期 → default

附加能力：
    search(query)        跨三层检索（C-010 基础版）
    export_all()/import_all()  整仓导出/导入（C-009 基础版，数据用户所有权）
    stats()              各层计数（C-002 容量观察）
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from memory.long_term import LongTermMemory
from memory.mid_term import MidTermMemory
from memory.short_term import ShortTermMemory
import logging
logger = logging.getLogger(__name__)


class MemoryManager:
    """三层记忆管理器（满足 MemoryLike 契约）。所有方法不抛异常。"""

    def __init__(self, root_dir: str = "memory_store", session_id: str = "default",
                 user_id: str = "default", short_capacity: int = 500) -> None:
        self.root = Path(root_dir)
        try:
            self.root.mkdir(parents=True, exist_ok=True)
        except OSError as _exc:
            logger.debug("Ignored error in memory/manager.py:37: %s", _exc)
        self.session_id = session_id or "default"
        self.user_id = user_id or "default"

        self.short = ShortTermMemory(self.root, session_id=self.session_id,
                                     max_size=short_capacity)
        self.mid = MidTermMemory(self.root)
        self.long = LongTermMemory(self.root, user_id=self.user_id)

    # ── MemoryLike 契约 ──

    def remember(self, key: str, value: Any) -> None:
        """记一件事：短期（本会话立刻可用）+ 长期（下次启动还在）。"""
        self.short.set(key, value)
        self.long.remember(key, value)

    def recall(self, key: str, default: Any = None) -> Any:
        """先找本会话，再找长期记忆。"""
        v = self.short.get(key, None)
        if v is not None:
            return v
        v = self.long.recall(key, None)
        return default if v is None else v

    # ── 跨层检索（C-010 基础版） ──

    def search(self, query: str, limit: int = 20) -> List[Dict[str, Any]]:
        """三层各查一遍，合并按时间倒序。"""
        out: List[Dict[str, Any]] = []
        for fn in (self.short.search, self.mid.search, self.long.search):
            try:
                out.extend(fn(query, limit=limit))
            except Exception as _exc:
                logger.debug("Skipped item after error in memory/manager.py:70: %s", _exc)
                continue
        out.sort(key=lambda x: x.get("updated_at") or x.get("ts") or 0, reverse=True)
        return out[:limit]

    # ── 导出 / 导入（C-009 基础版） ──

    def export_all(self) -> Dict[str, Any]:
        """整仓快照（JSON 可序列化）。"""
        return {
            "version": 1,
            "exported_at": time.time(),
            "session_id": self.session_id,
            "user_id": self.user_id,
            "short": self.short.snapshot()["data"],
            "mid": {p: self.mid.notes(p, limit=100000) for p in self.mid.list_projects()},
            "long": self.long.profile(),
        }

    def export_to_file(self, path: str) -> bool:
        try:
            Path(path).write_text(
                json.dumps(self.export_all(), ensure_ascii=False, indent=2, default=str),
                encoding="utf-8")
            return True
        except Exception as e:
            print(f"[memory] 导出失败: {e}")
            return False

    def import_all(self, bundle: Dict[str, Any]) -> Dict[str, int]:
        """导入快照（合并语义，不删已有内容）。"""
        n = {"short": 0, "mid": 0, "long": 0}
        try:
            for k, v in (bundle.get("short") or {}).items():
                self.short.set(k, v)
                n["short"] += 1
            for project, notes in (bundle.get("mid") or {}).items():
                for note in notes or []:
                    # ⚠⚠ 2026-10-04 补：`paper_id` / `section` 必须一起搬。
                    #   原来只搬 text/tags/source ⇒ **导出再导入，锚点全丢**：
                    #   导入后的摘录在界面上是**一整条看着正常的内容**，
                    #   但点不回去、也分不出属于哪篇论文 ——
                    #   而「分不出属于哪篇论文的摘录」在读论文时**没有意义**。
                    #   症状是静默的：导入回 ok，条数一条不少，
                    #   用户却发现「我明明记了是哪篇的」。
                    #   ⇒ 「系统丢数据」在读码上完全看不出来。
                    if self.mid.add_note(
                            project, note.get("text", ""),
                            tags=note.get("tags"),
                            source=note.get("source", ""),
                            paper_id=note.get("paper_id", ""),
                            section=note.get("section", "")):
                        n["mid"] += 1
            for k, v in (bundle.get("long") or {}).items():
                self.long.remember(k, v)
                n["long"] += 1
        except Exception as e:
            print(f"[memory] 导入部分失败: {e}")
        return n

    def import_from_file(self, path: str) -> Dict[str, int]:
        try:
            bundle = json.loads(Path(path).read_text(encoding="utf-8"))
            return self.import_all(bundle)
        except Exception as e:
            print(f"[memory] 导入失败: {e}")
            return {"short": 0, "mid": 0, "long": 0}

    # ── 视图 ──

    def stats(self) -> Dict[str, Any]:
        return {
            "session_id": self.session_id,
            "user_id": self.user_id,
            "short": self.short.stats(),
            "mid": self.mid.stats(),
            "long": self.long.stats(),
        }

    def __repr__(self) -> str:
        return (f"MemoryManager(session={self.session_id}, user={self.user_id}, "
                f"root={self.root})")
