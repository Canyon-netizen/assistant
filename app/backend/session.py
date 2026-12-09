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

import asyncio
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
from core.time_utils import local_now_iso_seconds as _now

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


def _task_links(session: Dict[str, Any]) -> set[str]:
    values = session.get("research_task_ids")
    if not isinstance(values, list):
        return set()
    return {value for value in values if isinstance(value, str) and re.fullmatch(r"[a-f0-9]{32}", value)}


def contained_path(base, name):
    """规范化后验证目录边界，并拒绝符号链接逃逸。"""
    root = str(Path(base).resolve())
    candidate = os.path.normpath(os.path.join(root, str(name)))
    if not candidate.startswith(root + os.sep):
        raise ValueError("路径越界")
    candidate = str(Path(candidate).resolve())
    if not candidate.startswith(root + os.sep):
        raise ValueError("路径越界")
    return Path(candidate)


def _safe_id(session_id: str) -> Optional[str]:
    """校验 session_id，防止 `../` 之类的路径穿越。"""
    if not session_id or not isinstance(session_id, str):
        return None
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", session_id):
        return None
    return session_id


_EN_STOP = set("the and for with from that this model paper project code test chat ai llm api run new fix bug doc docs".split())
_ZH_STOP = set("研究 项目 课题 论文 实验 对话 分析 方案 问题 方法 测试 总结 一下 可以 什么 怎么 需要 我们 现在 这个 那个 进行 使用 相关 结果 数据 模型 任务 计划 系统 功能 界面 工作 当前 已有 实现 设计 优化 改进".split())


def _classification_terms(text):
    terms = set(re.findall(r"[a-z0-9][a-z0-9_-]{1,}", text.lower())) - _EN_STOP
    for span in re.findall(r"[\u4e00-\u9fff]+", text):
        for size in range(2, 5):
            terms.update(span[i:i + size] for i in range(len(span) - size + 1)
                         if not any(stop in span[i:i + size] for stop in _ZH_STOP))
    return terms


def _project_features(project):
    title = str(project.get("title") or "").strip().lower()
    workspace = Path(project["workspace_dir"]).name.lower() if project.get("workspace_dir") else ""
    terms = {}
    fields = [(title, 3.0), (workspace, 2.5), (str(project.get("objective") or ""), 1.0)]
    fields.extend((tag, 2.0) for tag in project.get("direction_tags", []) if isinstance(tag, str))
    for text, weight in fields:
        for term in _classification_terms(text):
            effective = weight * (0.35 if weight <= 1.0 and len(term) == 2 and all("\u4e00" <= ch <= "\u9fff" for ch in term) else 1.0)
            terms[term] = max(terms.get(term, 0), effective)
    phrases = set()
    for text in (title, workspace):
        for phrase in [text, *re.split(r"→|->|：|:|\||-|·", text)]:
            phrase = phrase.strip()
            if len(phrase) >= 3:
                phrases.add(phrase)
    return terms, phrases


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
        if not sid:
            return None
        try:
            return contained_path(self.dir, f"{sid}.json")
        except ValueError:
            return None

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

    def list(
        self,
        search: str = "",
        limit: int = 200,
        *,
        offset: int = 0,
        project_id: Optional[str] = None,
        unassigned: bool = False,
        include_archived: bool = True,
        archived_only: bool = False,
        include_total: bool = False,
        origin: str = "",
        task_id: str = "",
    ) -> Any:
        """列出会话（置顶优先，其后按更新时间倒序），支持按项目/未归类/归档状态筛选与分页。"""
        if not self.dir.exists():
            return ([], 0, 0) if include_total else []

        out: List[Dict[str, Any]] = []
        empty_count = 0
        try:
            files = list(self.dir.glob("*.json"))
        except Exception:
            return ([], 0, 0) if include_total else []

        target_pid = (project_id or "").strip()
        for f in files:
            s = self.load(f.stem)
            if not s:
                continue
            if task_id and task_id not in _task_links(s):
                continue
            session_origin = "autoresearch" if isinstance(s.get("autoresearch"), dict) else "chat"
            if origin and origin != session_origin:
                continue
            is_archived = bool(s.get("archived"))
            if archived_only and not is_archived:
                continue
            if not include_archived and is_archived:
                continue
            msgs = s.get("messages") or []
            if len(msgs) == 0:
                empty_count += 1
            if search and not self._matches(s, search):
                continue
            pid = (s.get("research_project") or {}).get("id", "") if isinstance(s.get("research_project"), dict) else ""
            if unassigned and pid:
                continue
            if not unassigned and target_pid and pid != target_pid:
                continue
            # 列表不需要整份消息，只给数量和预览
            out.append({
                "origin": session_origin,
                "autoresearch": s.get("autoresearch") if session_origin == "autoresearch" else None,
                "id": s.get("id"),
                "title": s.get("title") or "新对话",
                "message_count": len(msgs),
                "created_at": s.get("created_at"),
                "updated_at": s.get("updated_at"),
                "preview": self._preview(s),
                "project_id": pid,
                "pinned": bool(s.get("pinned")),
                "pinned_at": str(s.get("pinned_at") or ""),
                "archived": is_archived,
                "archived_at": str(s.get("archived_at") or ""),
            })

        out.sort(
            key=lambda x: (1 if x.get("pinned") else 0, x.get("pinned_at") or "", x.get("updated_at") or ""),
            reverse=True,
        )
        safe_offset = max(0, int(offset or 0))
        safe_limit = max(1, min(int(limit or 200), 1000))
        page = out[safe_offset : safe_offset + safe_limit]
        if include_total:
            return page, len(out), empty_count
        return page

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
        return self._write_session(session, touch=True)

    def _write_session(self, session: Dict[str, Any], *, touch: bool = True) -> bool:
        """原子替换会话文件，可保留历史排序时间。"""
        sid = _safe_id(str(session.get("id") or ""))
        p = self._path(sid) if sid else None
        if p is None:
            return False
        if touch or "updated_at" not in session:
            session["updated_at"] = _now()
        tmp = None
        try:
            payload = json.dumps(session, ensure_ascii=False, indent=2, allow_nan=False)
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.dir,
                                             prefix=".session-", delete=False) as handle:
                tmp = contained_path(self.dir, handle.name)
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            p = contained_path(self.dir, p)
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
    def set_project(self, session_id: str, project: Optional[Dict[str, Any]],
                    *, touch: bool = False) -> Optional[Dict[str, Any]]:
        """调整归属，同课题保留文献范围。"""
        session = self.load(session_id)
        if session is None:
            return None
        if project is None:
            session.pop("research_project", None)
        else:
            if not isinstance(project, dict):
                raise ValueError("项目须为对象")
            pid = project.get("id")
            title = project.get("title_at_bind", project.get("title"))
            if not isinstance(pid, str) or not re.fullmatch(r"[a-f0-9]{32}", pid):
                raise ValueError("项目 ID 格式不合法")
            if not isinstance(title, str) or not 1 <= len(title.strip()) <= 120:
                raise ValueError("项目标题须为 1 至 120 字符的文本")
            previous = session.get("research_project")
            binding = {"id": pid, "title_at_bind": title.strip()}
            if isinstance(previous, dict) and previous.get("id") == pid and "literature" in previous:
                binding["literature"] = previous["literature"]
            session["research_project"] = binding
        return session if self._write_session(session, touch=touch) else None

    @_locked
    def set_task_link(self, session_id: str, task_id: str, linked: bool) -> None:
        session = self.load(session_id)
        if session is None:
            raise KeyError("会话不存在")
        previous = _task_links(session)
        updated = previous | {task_id} if linked else previous - {task_id}
        if updated == previous:
            return
        if updated:
            session["research_task_ids"] = sorted(updated)
        else:
            session.pop("research_task_ids", None)
        if not self._write_session(session, touch=False):
            raise OSError("会话关联写入失败")

    @_locked
    def set_pinned(self, session_id: str, pinned: bool) -> Optional[Dict[str, Any]]:
        """切换会话置顶状态，保留原更新时间。"""
        session = self.load(session_id)
        if session is None:
            return None
        flag = bool(pinned)
        session["pinned"] = flag
        session["pinned_at"] = (session.get("pinned_at") or _now()) if flag else ""
        return session if self._write_session(session, touch=False) else None

    @_locked
    def set_archived(self, session_id: str, archived: bool) -> Optional[Dict[str, Any]]:
        """切换会话归档状态，保留原更新时间与消息正文。"""
        session = self.load(session_id)
        if session is None:
            return None
        flag = bool(archived)
        session["archived"] = flag
        session["archived_at"] = (session.get("archived_at") or _now()) if flag else ""
        return session if self._write_session(session, touch=False) else None

    @_locked
    def cleanup_empty(self, *, dry_run: bool = False, exclude_ids: Optional[List[str]] = None) -> Dict[str, Any]:
        """预览或清理 0 条消息的空会话。"""
        excluded = {str(x) for x in (exclude_ids or []) if x}
        if not self.dir.exists():
            return {"status": "ok", "dry_run": bool(dry_run), "empty_count": 0, "deleted_count": 0, "sessions": []}
        targets: List[Dict[str, Any]] = []
        for path in sorted(self.dir.glob("*.json")):
            if path.stem in excluded:
                continue
            session = self.load(path.stem)
            if session is None:
                continue
            if len(session.get("messages") or []) == 0:
                targets.append({
                    "id": session.get("id") or path.stem,
                    "title": session.get("title") or "新对话",
                    "updated_at": session.get("updated_at") or "",
                })
        deleted_ids: List[str] = []
        if not dry_run:
            for item in targets:
                if self.delete(item["id"]):
                    deleted_ids.append(item["id"])
        return {
            "status": "ok",
            "dry_run": bool(dry_run),
            "empty_count": len(targets),
            "deleted_count": len(deleted_ids),
            "deleted_ids": deleted_ids,
            "sessions": targets,
        }

    @_locked
    def auto_classify(self, projects: List[Dict[str, Any]], *, dry_run: bool = False,
                      include_bound: bool = False) -> Dict[str, Any]:
        """以本地词项与短语保守分类，不依赖模型或网络。"""
        active = [p for p in projects if p.get("status") == "active"]
        result = dict(status="ok", dry_run=bool(dry_run), total_scanned=0,
                      classified_count=0, skipped_already_bound=0, unmatched_count=0, classified=[])
        if not active:
            return result
        features = [_project_features(p) for p in active]
        if len(active) >= 2:
            shared = set.intersection(*(set(terms) for terms, _ in features))
            for terms, _ in features:
                for term in shared:
                    terms[term] *= 0.15
        active_ids = {p["id"] for p in active}
        for path in sorted(self.dir.glob("*.json")):
            session = self.load(path.stem)
            if session is None:
                continue
            result["total_scanned"] += 1
            binding = session.get("research_project")
            if not include_bound and isinstance(binding, dict) and binding.get("id") in active_ids:
                result["skipped_already_bound"] += 1
                continue
            title = str(session.get("title") or "").lower()
            msgs = [m for m in (session.get("messages") or [])[:6] if isinstance(m, dict)]
            user_body = "\n".join(str(m.get("content") or "") for m in msgs if m.get("role") == "user")[:1800].lower()
            asst_body = "\n".join(str(m.get("content") or "") for m in msgs if m.get("role") != "user")[:1200].lower()
            title_terms = _classification_terms(title)
            user_terms = _classification_terms(user_body)
            asst_terms = _classification_terms(asst_body)
            scores = []
            for project, (terms, phrases) in zip(active, features):
                hits = {}
                for t, w in terms.items():
                    mult = 2.5 * (t in title_terms) + 1.0 * (t in user_terms) + 0.2 * (t in asst_terms)
                    if mult > 0:
                        hits[t] = w * mult
                for phrase in phrases:
                    bonus = 6.0 * (phrase in title) + 3.5 * (phrase in user_body) + 1.0 * (phrase in asst_body)
                    if bonus:
                        hits[phrase] = hits.get(phrase, 0) + bonus
                scores.append((sum(hits.values()), project, sorted(hits, key=hits.get, reverse=True)))
            scores.sort(key=lambda item: item[0], reverse=True)
            score, project, hits = scores[0]
            second = scores[1][0] if len(scores) > 1 else 0
            if score < 3.5 or (second > 0 and score < second * 1.35):
                result["unmatched_count"] += 1
                continue
            if not dry_run and self.set_project(path.stem, project, touch=False) is None:
                result["unmatched_count"] += 1
                continue
            result["classified"].append(dict(session_id=path.stem, title=session.get("title", ""),
                project_id=project["id"], project_title=project["title"], score=round(score, 2),
                matched_terms=hits[:5]))
        result["classified_count"] = len(result["classified"])
        return result

    @_locked
    def create(
        self,
        title: str = "",
        session_id: Optional[str] = None,
        *,
        research_project=None,
        autoresearch: Optional[Dict[str, Any]] = None,
        task_origin: str = "",
    ) -> Optional[Dict[str, Any]]:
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
        if isinstance(autoresearch, dict):
            session["autoresearch"] = dict(autoresearch)
        if research_project is not None:
            session['research_project'] = dict(research_project)
        if task_origin:
            session["task_chat_origin"] = task_origin
            session["research_task_ids"] = [task_origin]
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

        # 首条用户消息 → 标题（同时把默认「新会话 / 新对话 / 课题 · XXX」替换为首句摘要）
        current_title = (session.get("title") or "").strip()
        binding = session.get("research_project")
        default_project_title = f"课题 · {binding.get('title_at_bind', '')}" if isinstance(binding, dict) else ""
        if role == "user" and (
            not current_title
            or (len(session.get("messages") or []) == 1 and current_title in {"新会话", "新对话", default_project_title})
        ):
            session["title"] = self.derive_title(content)

        saved = self.save(session)
        if saved and isinstance(binding, dict) and binding.get("id"):
            try:
                from app.backend.research_projects import ProjectStore
                ProjectStore().touch_activity(binding["id"])
            except Exception:
                pass
        return session if saved else None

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
        from core.harness.compaction import invalidate_compaction_on_edit

        session = self.load(session_id)
        if session is None:
            return None
        msgs = session.get("messages") or []
        if index < 0 or index >= len(msgs):
            return session
        session["messages"] = msgs[: index + 1]
        session.pop("handoff_summary", None)
        invalidate_compaction_on_edit(session, index)
        return session if self.save(session) else None

    @_locked
    def edit_user_message(self, session_id, index, content):
        """编辑与截断在一次事务中完成，不覆盖同时追加的核查报告。"""
        from core.harness.compaction import invalidate_compaction_on_edit

        session = self.load(session_id)
        msgs = (session or {}).get("messages") or []
        if not session or not 0 <= index < len(msgs) or msgs[index].get("role") != "user":
            return None
        msgs[index]["content"] = content
        session["messages"] = msgs[:index + 1]
        session.pop("handoff_summary", None)
        if index == 0:
            session["title"] = self.derive_title(content)
        invalidate_compaction_on_edit(session, index)
        return session if self.save(session) else None

    @_locked
    def acquire_compaction_lock(
        self,
        session_id: str,
        *,
        stale_seconds: float = 180.0,
    ) -> tuple[bool, Optional[Dict[str, Any]], str]:
        """获取会话压缩锁；已过期遗留锁会自动回收。"""
        from datetime import timezone
        from core.harness.compaction import is_lock_active, normalize_compaction_state

        session = self.load(session_id)
        if session is None:
            return False, None, "会话不存在"
        state = normalize_compaction_state(session.get("compaction"))
        if is_lock_active(state, stale_seconds=stale_seconds):
            return False, session, "当前会话正在压缩上下文，请稍候"
        state["status"] = "running"
        state["lock_started_at"] = datetime.now(timezone.utc).isoformat()
        session["compaction"] = state
        if not self.save(session):
            return False, session, "无法写入压缩锁状态"
        return True, session, ""

    @_locked
    def commit_compaction(
        self,
        session_id: str,
        checkpoint: Dict[str, Any],
    ) -> Optional[Dict[str, Any]]:
        """提交压缩检查点并释放锁，同时保留原始消息不动。"""
        from core.harness.compaction import MAX_HISTORY_ENTRIES, normalize_compaction_state

        session = self.load(session_id)
        if session is None:
            return None
        state = normalize_compaction_state(session.get("compaction"))
        state["status"] = "idle"
        state["lock_started_at"] = None
        state["active"] = dict(checkpoint)
        history = list(state.get("history") or [])
        history.append({
            "created_at": checkpoint.get("created_at"),
            "shadowed_count": checkpoint.get("shadowed_count"),
            "summary_tokens": checkpoint.get("summary_tokens"),
            "saved_tokens": checkpoint.get("saved_tokens"),
            "trigger": checkpoint.get("trigger"),
            "mode": checkpoint.get("mode"),
        })
        state["history"] = history[-MAX_HISTORY_ENTRIES:]
        session["compaction"] = state
        session.pop("handoff_summary", None)
        return session if self.save(session) else None

    @_locked
    def release_compaction_lock(
        self,
        session_id: str,
        *,
        error: str = "",
    ) -> Optional[Dict[str, Any]]:
        """释放压缩锁（异常或无需压缩时清理 running 状态）。"""
        from core.harness.compaction import normalize_compaction_state

        session = self.load(session_id)
        if session is None:
            return None
        state = normalize_compaction_state(session.get("compaction"))
        state["status"] = "idle"
        state["lock_started_at"] = None
        if error:
            state["last_error"] = str(error)[:240]
        session["compaction"] = state
        return session if self.save(session) else None

    @_locked
    def clear_compaction(self, session_id: str) -> Optional[Dict[str, Any]]:
        """恢复完整上下文视图（仅移除 active 检查点，保留历史压缩记录）。"""
        from core.harness.compaction import normalize_compaction_state

        session = self.load(session_id)
        if session is None:
            return None
        state = normalize_compaction_state(session.get("compaction"))
        state["status"] = "idle"
        state["lock_started_at"] = None
        state["active"] = None
        session["compaction"] = state
        session.pop("handoff_summary", None)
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
    async def list_sessions(
        search: str = "",
        limit: int = 200,
        offset: int = 0,
        project_id: str = "",
        unassigned: bool = False,
        include_archived: bool = True,
        archived_only: bool = False,
        origin: str = "",
    ):
        page, total, empty_count = store.list(
            search=search,
            limit=limit,
            offset=offset,
            project_id=project_id,
            unassigned=unassigned,
            include_archived=include_archived,
            archived_only=archived_only,
            include_total=True,
            origin=origin,
        )
        safe_offset = max(0, int(offset or 0))
        safe_limit = max(1, min(int(limit or 200), 1000))
        return {
            "sessions": page,
            "total": total,
            "offset": safe_offset,
            "limit": safe_limit,
            "has_more": safe_offset + len(page) < total,
            "empty_count": empty_count,
        }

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

    @app.post("/api/chat/sessions/auto-classify")
    async def auto_classify_sessions(body: dict | None = None):
        import asyncio
        from app.backend.research_projects import ProjectStore
        from app.backend.project_directions import DirectionStore

        def classify():
            projects = ProjectStore().list(include_archived=False)
            for project in projects:
                project["direction_tags"] = []
                try:
                    active = DirectionStore().list(project["id"])["active"]
                    if active:
                        project["direction_tags"] = [d["tag"] for d in active["body"]["directions"]]
                except Exception:
                    pass
            return store.auto_classify(projects, dry_run=bool((body or {}).get("dry_run", False)),
                                       include_bound=bool((body or {}).get("include_bound", False)))
        return await asyncio.to_thread(classify)

    @app.patch("/api/chat/sessions/{session_id}/project")
    async def set_session_project(session_id: str, body: dict):
        import asyncio
        from fastapi import HTTPException
        from app.backend.research_projects import ProjectStore

        def bind():
            if store.load(session_id) is None:
                raise HTTPException(404, "会话不存在")
            if "project_id" not in body:
                raise HTTPException(422, "须提供 project_id")
            pid = body["project_id"]
            project = None
            if pid is not None and pid != "":
                if not isinstance(pid, str) or not re.fullmatch(r"[a-f0-9]{32}", pid):
                    raise HTTPException(422, "项目 ID 格式不合法")
                try:
                    project = ProjectStore().get(pid)
                except KeyError as exc:
                    raise HTTPException(404, "科研项目不存在") from exc
                if project["status"] != "active":
                    raise HTTPException(409, "课题已归档，请先恢复再归类对话")
            updated = store.set_project(session_id, project, touch=False)
            if updated is None:
                raise HTTPException(503, "会话写入失败")
            return {"status": "ok", "session": updated}
        return await asyncio.to_thread(bind)

    @app.patch("/api/chat/sessions/{session_id}/pin")
    async def pin_session(session_id: str, body: dict):
        from fastapi import HTTPException
        if not isinstance(body, dict) or type(body.get("pinned")) is not bool:
            raise HTTPException(422, "pinned 须为布尔值")
        updated = store.set_pinned(session_id, body["pinned"])
        if updated is None:
            raise HTTPException(404, "会话不存在")
        return {"status": "ok", "session": updated}

    @app.patch("/api/chat/sessions/{session_id}/archive")
    async def archive_session(session_id: str, body: dict):
        from fastapi import HTTPException
        if not isinstance(body, dict) or type(body.get("archived")) is not bool:
            raise HTTPException(422, "archived 须为布尔值")
        updated = store.set_archived(session_id, body["archived"])
        if updated is None:
            raise HTTPException(404, "会话不存在")
        return {"status": "ok", "session": updated}

    @app.post("/api/chat/sessions/batch-assign")
    async def batch_assign_sessions(body: dict):
        import asyncio
        from fastapi import HTTPException
        from app.backend.research_projects import ProjectStore

        if not isinstance(body, dict):
            raise HTTPException(422, "请求体须为对象")

        def run():
            assignments = body.get("assignments")
            pairs: List[tuple[str, str]] = []
            if isinstance(assignments, list):
                for item in assignments:
                    if isinstance(item, dict) and isinstance(item.get("session_id"), str):
                        pairs.append((item["session_id"], str(item.get("project_id") or "")))
            elif isinstance(body.get("session_ids"), list):
                target_pid = str(body.get("project_id") or "")
                for sid in body["session_ids"]:
                    if isinstance(sid, str):
                        pairs.append((sid, target_pid))
            else:
                raise HTTPException(422, "须提供 session_ids 或 assignments")

            project_cache: Dict[str, Optional[Dict[str, Any]]] = {"": None}
            pstore = ProjectStore()
            for _, pid in pairs:
                if pid in project_cache:
                    continue
                if not re.fullmatch(r"[a-f0-9]{32}", pid):
                    raise HTTPException(422, "项目 ID 格式不合法")
                try:
                    proj = pstore.get(pid)
                except KeyError as exc:
                    raise HTTPException(404, "科研项目不存在") from exc
                if proj["status"] != "active":
                    raise HTTPException(409, "课题已归档，请先恢复再归类对话")
                project_cache[pid] = proj

            updated_ids: List[str] = []
            for sid, pid in pairs:
                if store.set_project(sid, project_cache[pid], touch=False) is not None:
                    updated_ids.append(sid)
            return {"status": "ok", "updated_count": len(updated_ids), "updated_ids": updated_ids}

        return await asyncio.to_thread(run)

    @app.post("/api/chat/sessions/batch-delete")
    async def batch_delete_sessions(body: dict):
        from fastapi import HTTPException
        if not isinstance(body, dict) or not isinstance(body.get("session_ids"), list):
            raise HTTPException(422, "须提供 session_ids 列表")
        session_ids = [sid for sid in body["session_ids"] if isinstance(sid, str)]

        def _delete_many() -> List[str]:
            return [sid for sid in session_ids if store.delete(sid)]

        deleted_ids = await asyncio.to_thread(_delete_many)
        return {"status": "ok", "deleted_count": len(deleted_ids), "deleted_ids": deleted_ids}

    @app.post("/api/chat/sessions/cleanup-empty")
    async def cleanup_empty_sessions(body: dict | None = None):
        payload = body if isinstance(body, dict) else {}
        exclude_ids = payload.get("exclude_ids") if isinstance(payload.get("exclude_ids"), list) else []
        return await asyncio.to_thread(
            store.cleanup_empty,
            dry_run=bool(payload.get("dry_run", False)),
            exclude_ids=exclude_ids,
        )

    @app.get("/api/chat/sessions/{session_id}")
    async def get_session(session_id: str):
        session = await asyncio.to_thread(store.load, session_id)
        if session is None:
            return {"status": "error", "error": "会话不存在"}
        return {"status": "ok", "session": session}

    @app.post("/api/chat/sessions/{session_id}/rename")
    async def rename_session(session_id: str, body: dict = None):
        title = (body or {}).get("title", "")
        ok = await asyncio.to_thread(store.rename, session_id, title)
        return {"status": "ok" if ok else "error",
                "error": None if ok else "会话不存在"}

    @app.delete("/api/chat/sessions/{session_id}")
    async def delete_session(session_id: str):
        ok = await asyncio.to_thread(store.delete, session_id)
        return {"status": "ok" if ok else "error",
                "error": None if ok else "会话不存在"}

    @app.get("/api/chat/sessions/{session_id}/search")
    async def search_in_session(session_id: str, q: str = ""):
        return {"results": await asyncio.to_thread(store.find_in_session, session_id, q)}

    @app.post("/api/chat/sessions/{session_id}/messages")
    async def append_message(session_id: str, body: dict):
        body = body or {}
        # sources 等附加字段一并透传（G-016 的引用信息靠它落盘）
        extra = {k: v for k, v in body.items() if k not in ("role", "content")}
        session = await asyncio.to_thread(
            store.append_message,
            session_id,
            role=body.get("role", "user"),
            content=body.get("content", ""),
            **extra,
        )
        if session is None:
            return {"status": "error", "error": "写入失败"}
        return {"status": "ok", "session": session}
