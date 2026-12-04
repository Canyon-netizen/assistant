"""app.backend.session — 会话存储（A-031~A-040 的共同底座）。

职责：会话的增删改查 + 消息落盘。**只做存储**，不碰 HTTP、不碰 LLM。

存储位置：`memory_store/sessions/{session_id}.json`
    {
      "id": "...", "title": "...", "messages": [{role, content, ts}],
      "created_at": "...", "updated_at": "..."
    }

为什么单独一层：
A4 的十条 spec（历史列表 / 会话管理 / 会话内搜索 / 导出 / 收藏 / 编辑 /
反馈 / 上下文 / 打字指示器 / 快捷发送）全都要读写会话，且都要能独立成立。
把存储收在这里，上层（chat.py 的引擎、server.py 的路由）就不会各写一份。

降级：目录不可写 / 文件损坏一律不抛异常，返回空或 None，
     让"对话历史读不出来"不至于把整个 app 拖垮。
"""
from __future__ import annotations

import json
import hashlib
import os
import re
import tempfile
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional
from functools import wraps

from core.paths import data_root

APP_ROOT = Path(__file__).resolve().parents[2]
SESSIONS_DIR = data_root() / "sessions"

# 标题从首条用户消息截取，够短才好看
TITLE_MAX_LEN = 30
MAX_TITLE_LEN = 200

_locks_guard = threading.Lock()
_root_locks = {}


def message_snapshot(message):
    """绑定核查所用正文和来源；追加消息或报告本身不改变绑定。"""
    return {"content": message.get("content"), "ts": message.get("ts"),
            "sources": message.get("sources") or [], "message_id": message.get("message_id")}


def message_fingerprint(message):
    data = json.dumps(message_snapshot(message), ensure_ascii=False,
                      sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def _locked(method):
    @wraps(method)
    def call(self, *args, **kwargs):
        with self._lock:
            return method(self, *args, **kwargs)
    return call


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _safe_id(session_id: str) -> Optional[str]:
    """校验 session_id，防止 `../` 之类的路径穿越。"""
    if not session_id or not isinstance(session_id, str):
        return None
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", session_id):
        return None
    return session_id


class SessionStore:
    """会话存储。I/O 失败返回空值；重试绑定失效抛 ValueError/LookupError。"""

    def __init__(self, root: Optional[Path] = None) -> None:
        self.dir = Path(root) if root else SESSIONS_DIR
        with _locks_guard:
            self._lock = _root_locks.setdefault(str(self.dir.resolve()), threading.RLock())
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
        except Exception as e:
            print(f"[session] 会话目录不可用（无法保存历史）: {e}")

    # ── 路径 ──

    def _path(self, session_id: str) -> Optional[Path]:
        sid = _safe_id(session_id)
        return (self.dir / f"{sid}.json") if sid else None

    # ── 读 ──

    @_locked
    def load(self, session_id: str) -> Optional[Dict[str, Any]]:
        """读一个会话。不存在/损坏返回 None。"""
        p = self._path(session_id)
        if p is None or not p.exists():
            return None
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except Exception as e:
            print(f"[session] 会话 {session_id} 损坏: {e}")
            return None
        if not isinstance(data, dict):
            return None
        data.setdefault("id", session_id)
        data.setdefault("title", "新对话")
        data.setdefault("messages", [])
        return data

    def list(self, search: str = "", limit: int = 200) -> List[Dict[str, Any]]:
        """列出会话（按更新时间倒序）。

        Args:
            search: 关键词；非空时在**标题**和消息内容里做不区分大小写的匹配
            limit:  最多返回条数
        """
        if not self.dir.exists():
            return []

        out: List[Dict[str, Any]] = []
        try:
            files = list(self.dir.glob("*.json"))
        except Exception:
            return []

        for f in files:
            s = self.load(f.stem)
            if not s:
                continue
            if search:
                if not self._matches(s, search):
                    continue
            # 列表不需要整份消息，只给数量和预览
            out.append({
                "id": s.get("id"),
                "title": s.get("title") or "新对话",
                "message_count": len(s.get("messages") or []),
                "created_at": s.get("created_at"),
                "updated_at": s.get("updated_at"),
                "preview": self._preview(s),
                "project_id": (s.get("research_project") or {}).get("id", "") if isinstance(s.get("research_project"), dict) else "",
            })

        out.sort(key=lambda x: x.get("updated_at") or "", reverse=True)
        return out[:limit]

    @staticmethod
    def _matches(s: Dict[str, Any], query: str) -> bool:
        q = query.lower()
        if q in (s.get("title") or "").lower():
            return True
        for m in s.get("messages") or []:
            if q in str(m.get("content") or "").lower():
                return True
        return False

    @staticmethod
    def _preview(s: Dict[str, Any]) -> str:
        for m in s.get("messages") or []:
            if m.get("role") == "user" and m.get("content"):
                text = str(m["content"]).strip().replace("\n", " ")
                return text[:60]
        return ""

    # ── 写 ──

    @_locked
    def save(self, session: Dict[str, Any]) -> bool:
        """整份写回。"""
        sid = _safe_id(str(session.get("id") or ""))
        p = self._path(sid) if sid else None
        if p is None:
            return False
        session["updated_at"] = _now()
        tmp = None
        try:
            payload = json.dumps(session, ensure_ascii=False, indent=2, allow_nan=False)
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.dir,
                                             prefix=".session-", delete=False) as handle:
                tmp = Path(handle.name)
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, p)
            return True
        except Exception as e:
            print(f"[session] 保存会话失败: {e}")
            return False
        finally:
            if tmp is not None:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass

    @_locked
    def create(self, title: str = "", session_id: Optional[str] = None, *, research_project=None) -> Optional[Dict[str, Any]]:
        """新建会话。不带 title 时先留空，等首条消息再定标题。"""
        sid = _safe_id(session_id) if session_id else uuid.uuid4().hex[:16]
        if sid is None:
            sid = uuid.uuid4().hex[:16]

        session = {
            "id": sid,
            "title": (title or "").strip()[:MAX_TITLE_LEN],
            "messages": [],
            "created_at": _now(),
            "updated_at": _now(),
        }
        if research_project is not None:
            session['research_project'] = dict(research_project)
        return session if self.save(session) else None

    @_locked
    def append_message(
        self, session_id: str, role: str, content: str, **extra: Any
    ) -> Optional[Dict[str, Any]]:
        """追加一条消息并落盘。

        会话不存在时自动创建（前端可能只在本地有 session_id）。
        首条用户消息会自动成为标题。
        """
        session = self.load(session_id)
        if session is None:
            path = self._path(session_id)
            if path is not None and (path.exists() or path.is_symlink()):
                # 已有坏文件不能被当成新会话覆盖，尤其不能丢失原课题身份。
                return None
            session = self.create(session_id=session_id)
            if session is None:
                return None

        msg: Dict[str, Any] = {"role": role, "content": content, "ts": _now()}
        msg.update(extra)
        msg["message_id"] = uuid.uuid4().hex

        session.setdefault("messages", []).append(msg)

        if role == "assistant" and extra.get("generation_status") not in {"failed", "stopped", "interrupted", "truncated"}:
            try:
                from app.backend import config as cfg_mod
                from core.session_handoff import build_session_handoff_snapshot, extract_last_model_identity

                provider, model = extract_last_model_identity(session["messages"], session.get("handoff_summary"))
                session["handoff_summary"] = build_session_handoff_snapshot(
                    session["messages"], last_provider=provider, last_model=model,
                    known_secrets=(getattr(cfg_mod.config.llm, "llm_api_key", ""),),
                )
            except Exception:
                pass

        # 首条用户消息 → 标题
        if role == "user" and not (session.get("title") or "").strip():
            session["title"] = self.derive_title(content)

        return session if self.save(session) else None

    @staticmethod
    def derive_title(text: str) -> str:
        """从消息内容推导标题。"""
        t = " ".join(str(text or "").split())
        if not t:
            return "新对话"
        return t[:TITLE_MAX_LEN] + ("…" if len(t) > TITLE_MAX_LEN else "")

    @_locked
    def rename(self, session_id: str, title: str) -> bool:
        session = self.load(session_id)
        if session is None:
            return False
        session["title"] = (title or "").strip()[:MAX_TITLE_LEN] or "新对话"
        return self.save(session)

    @_locked
    def delete(self, session_id: str) -> bool:
        p = self._path(session_id)
        if p is None or not p.exists():
            return False
        try:
            p.unlink()
            return True
        except Exception as e:
            print(f"[session] 删除会话失败: {e}")
            return False

    @_locked
    def truncate_after(self, session_id: str, index: int) -> Optional[Dict[str, Any]]:
        """保留 messages[:index+1]，丢掉后面的（编辑消息后重新生成用）。"""
        session = self.load(session_id)
        if session is None:
            return None
        msgs = session.get("messages") or []
        if index < 0 or index >= len(msgs):
            return session
        session["messages"] = msgs[: index + 1]
        session.pop("handoff_summary", None)
        return session if self.save(session) else None

    @_locked
    def edit_user_message(self, session_id, index, content):
        """编辑与截断在一次事务中完成，不覆盖同时追加的核查报告。"""
        session = self.load(session_id)
        msgs = (session or {}).get("messages") or []
        if not session or not 0 <= index < len(msgs) or msgs[index].get("role") != "user":
            return None
        msgs[index]["content"] = content
        session["messages"] = msgs[:index + 1]
        session.pop("handoff_summary", None)
        if index == 0:
            session["title"] = self.derive_title(content)
        return session if self.save(session) else None

    @_locked
    def set_message_review(self, session_id, index, fingerprint, report):
        return self.set_message_report(session_id, index, fingerprint, "claim_review", report)

    @_locked
    def set_message_report(self, session_id, index, fingerprint, field, report):
        """核查在锁外运行；只给仍匹配的助手回复提交报告，不复活已删会话。"""
        if field not in {"claim_review", "source_verification"}:
            return "storage_error"
        session = self.load(session_id)
        msgs = (session or {}).get("messages") or []
        if not session or not 0 <= index < len(msgs):
            return "changed"
        message = msgs[index]
        if message.get("role") != "assistant" or message_fingerprint(message) != fingerprint:
            return "changed"
        message[field] = report
        return "saved" if self.save(session) else "storage_error"

    @_locked
    def set_message_revision(self, session_id, index, fingerprint, report_id, draft):
        """原答及核查报告同时匹配才能写入，不能复活被删除的消息。"""
        session = self.load(session_id)
        messages = (session or {}).get("messages") or []
        if not session or not 0 <= index < len(messages):
            return "changed"
        message = messages[index]
        report = message.get("claim_review") or {}
        if (message.get("role") != "assistant" or message.get("scoped") is not True
                or message_fingerprint(message) != fingerprint
                or not isinstance(report, dict)
                or report.get("fingerprint") != fingerprint or report.get("report_id") != report_id):
            return "changed"
        if draft.get('mode')=='preserve_qualifier':
            from app.backend.claim_review import select_claim,prepare
            try:
                selected,_=select_claim(dict(qualifier_span=draft.get('qualifier_span')),message,prepare(message)[0])
                if selected['id']!=draft.get('claim_id') or selected['span']!=draft.get('original_span'):return "changed"
                if draft.get('patch_protocol')=='v1':
                    from app.backend.claim_revision import qualifier_patch_targets
                    from core.claim_revision import compose_qualifier_patch
                    targets=qualifier_patch_targets(message,selected)
                    if (targets!=draft.get('patch_targets') or compose_qualifier_patch(selected['text'],targets,draft.get('patch_replacements'))!=draft.get('proposed_text')):return "changed"
            except (ValueError,TypeError,KeyError):return "changed"
        message["claim_revision"] = draft
        return "saved" if self.save(session) else "storage_error"

    @_locked
    def append_retry_user(self, session_id: str, binding: dict) -> Optional[Dict[str, Any]]:
        """同一事务重新校验失败快照后追加原问题，不创建已被删除的会话。"""
        from app.backend.generation_attempts import resolve_retry
        session = self.load(session_id)
        request = resolve_retry(session, binding)
        saved = self.append_message(session_id, "user", request["message"])
        return {"session": saved, "request": request} if saved else None

    @_locked
    def append_assistant_if_current(self, session_id: str, user_fingerprint: str,
                                    content: str, **extra) -> Optional[Dict[str, Any]]:
        """生成期间的删除、编辑和后续提问不能被旧结果复活或错接。"""
        session = self.load(session_id)
        messages = (session or {}).get("messages") or []
        if (not messages or messages[-1].get("role") != "user"
                or message_fingerprint(messages[-1]) != user_fingerprint):
            return None
        return self.append_message(session_id, "assistant", content, **extra)

    def find_in_session(self, session_id: str, query: str) -> List[Dict[str, Any]]:
        """在当前会话内搜索消息（A-033 用）。"""
        session = self.load(session_id)
        if session is None or not query:
            return []
        q = query.lower()
        hits: List[Dict[str, Any]] = []
        for i, m in enumerate(session.get("messages") or []):
            content = str(m.get("content") or "")
            if q in content.lower():
                # 命中位置前后各取一段，方便前端高亮
                pos = content.lower().find(q)
                start = max(0, pos - 40)
                hits.append({
                    "index": i,
                    "role": m.get("role"),
                    "snippet": content[start:start + 120],
                    "match_start": pos - start,
                    "ts": m.get("ts"),
                })
        return hits


# ── 全局单例 ──

_store: Optional[SessionStore] = None
_store_guard = threading.Lock()


def get_store() -> SessionStore:
    global _store
    with _store_guard:
        if _store is None:
            _store = SessionStore()
    return _store


# ── FastAPI 路由 ──

def register_session_routes(app) -> None:
    """注册会话相关端点。

    路径按 A-031/A-032/A-033 的调用方式定：
        GET    /api/chat/sessions                 列表（可选 ?search=）
        POST   /api/chat/sessions                 新建
        GET    /api/chat/sessions/{sid}           读取
        POST   /api/chat/sessions/{sid}/rename    重命名
        DELETE /api/chat/sessions/{sid}           删除
        GET    /api/chat/sessions/{sid}/search    会话内搜索（?q=）
        POST   /api/chat/sessions/{sid}/messages  追加消息
    """
    store = get_store()

    @app.get("/api/chat/sessions")
    async def list_sessions(search: str = "", limit: int = 200):
        return {"sessions": store.list(search=search, limit=limit)}

    @app.post("/api/chat/sessions")
    async def create_session(body: dict = None):
        if 'project_id' in (body or {}):
            import asyncio
            import sqlite3
            from fastapi import HTTPException
            from app.backend.project_chat import create_project_session
            from app.backend.research_projects import ProjectConflict, ProjectStorageError
            try:
                session = await asyncio.to_thread(create_project_session, store, body)
            except ProjectConflict as exc:
                raise HTTPException(409, str(exc)) from exc
            except (ProjectStorageError, OSError, sqlite3.Error) as exc:
                raise HTTPException(503, '课题会话不可用：'+str(exc)) from exc
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
            except KeyError as exc:
                raise HTTPException(404, '科研项目不存在') from exc
            return {'status': 'ok', 'session': session}
        title = (body or {}).get("title", "")
        session = store.create(title=title)
        if session is None:
            return {"status": "error", "error": "会话目录不可写"}
        return {"status": "ok", "session": session}

    @app.get("/api/chat/sessions/{session_id}")
    async def get_session(session_id: str):
        session = store.load(session_id)
        if session is None:
            return {"status": "error", "error": "会话不存在"}
        return {"status": "ok", "session": session}

    @app.post("/api/chat/sessions/{session_id}/rename")
    async def rename_session(session_id: str, body: dict = None):
        title = (body or {}).get("title", "")
        ok = store.rename(session_id, title)
        return {"status": "ok" if ok else "error",
                "error": None if ok else "会话不存在"}

    @app.delete("/api/chat/sessions/{session_id}")
    async def delete_session(session_id: str):
        ok = store.delete(session_id)
        return {"status": "ok" if ok else "error",
                "error": None if ok else "会话不存在"}

    @app.get("/api/chat/sessions/{session_id}/search")
    async def search_in_session(session_id: str, q: str = ""):
        return {"results": store.find_in_session(session_id, q)}

    @app.post("/api/chat/sessions/{session_id}/messages")
    async def append_message(session_id: str, body: dict):
        body = body or {}
        # sources 等附加字段一并透传（G-016 的引用信息靠它落盘）
        extra = {k: v for k, v in body.items() if k not in ("role", "content")}
        session = store.append_message(
            session_id,
            role=body.get("role", "user"),
            content=body.get("content", ""),
            **extra,
        )
        if session is None:
            return {"status": "error", "error": "写入失败"}
        return {"status": "ok", "session": session}
