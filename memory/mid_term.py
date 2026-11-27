"""memory.mid_term — 中期记忆（项目级，跨会话持久）。

结构：`{root}/mid_term/{project_id}/notes.jsonl`（append-only）
- 一条 note：{"ts", "text", "tags": [...], "source": ...}
- 项目就是子目录；`default` 是缺省项目
- `list_projects()` 扫描目录（main.py / 面板用）

为什么 JSONL 不 SQLite（C-003 才迁）：追加写最简单、崩溃安全、
人类可读；等检索需求上来（C-003/C-004）再迁库，接口不变。
"""
from __future__ import annotations

import json
import re
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional
import logging
logger = logging.getLogger(__name__)


class MidTermMemory:
    """项目级笔记记忆。所有方法不抛异常。"""

    #: 单条笔记正文的存储上限（字）。
    #:
    #: ⚠ 这个 4000 是 `7abfd4b`（2026-09-20）带进来的，**至今没找到它
    #:   当初的理由** —— 相邻三个字段（tags/source/section）都写了注释，
    #:   只有它是裸的。在不知道理由之前改上限 = 替原作者做决定。
    #:   2026-10-03 这一笔只做「把截断这件事说出来」，不动上限本身。
    NOTE_TEXT_MAX = 4000

    def __init__(self, root: Path) -> None:
        self.root = Path(root) / "mid_term"
        self._lock = threading.Lock()
        try:
            self.root.mkdir(parents=True, exist_ok=True)
        except Exception as e:
            print(f"[memory.mid] 目录不可用（降级为纯内存）: {e}")

    @staticmethod
    def _safe_id(s: str) -> str:
        sid = re.sub(r"[^A-Za-z0-9_\-]", "-", str(s or "default")).strip("-")
        return (sid or "default")[:64]

    # ── 项目 ──

    def list_projects(self) -> List[str]:
        try:
            return sorted(p.name for p in self.root.iterdir() if p.is_dir())
        except OSError:
            return []

    def ensure_project(self, project_id: str) -> Path:
        p = self.root / self._safe_id(project_id)
        try:
            p.mkdir(parents=True, exist_ok=True)
        except OSError as _exc:
            logger.debug("Ignored error in memory/mid_term.py:57: %s", _exc)
        return p

    # ── 笔记 ──

    def add_note(self, project_id: str, text: str, tags: Optional[List[str]] = None,
                 source: str = "", paper_id: str = "", section: str = "") -> bool:
        """写一条笔记。

        ## 2026-10-03 加 `paper_id` / `section` 两个锚点字段

        原来只有 `ts / text / tags / source` 四项，于是笔记只能是
        「一段话 + 一点标签」—— 对读论文的场景来说，
        **「这句话是从哪篇哪一节来的」这个信息整个丢了**。
        不是「没接线」：记一条笔记时根本没法表达锚点。

        ## 向后兼容

        字段恒定写出（空串也是空串），理由是读侧可以无条件 `.get()`；
        **老笔记里没有这两个键**，读侧同样只能 `.get()` —— 两边都用
        `.get()` 就不会炸。写入侧不因为老笔记缺键而补写（那是另一回事，
        补写等于篡改历史）。

        锚点**不做校验**：论文 id 可能是还没导入的、可能已删。
        在这里校验会让笔记写不进去，而**丢掉用户刚打的那句话**
        比留一条指向空处的摘录糟糕得多。存在性由读侧如实标注
        （`paper_exists`），见 `app/backend/server.py` 的 GET 端点。

        ## 为什么本函数还返回 `bool`（2026-10-03）

        「正文被截到 4000 字」这个事实必须能报到界面上，否则用户看到
        「✓ 已保存」+ 草稿被清空，而磁盘上只剩前 4000 字 ——
        实测 6000 字的摘录**丢了 2000 字且零提示**，那是不可恢复的丢数据。

        但**不能**把本函数的返回值改成 dict：`tests/e2e_journeys/
        test_memory_journey.py:144` 断言 `... is True`、
        `memory/tests/test_notes_anchor.py:186` 断言 `... is False`。
        ⇒ 新增 `add_note_detailed()`（返回事实 dict 或 `None`），
          本函数委托它并返回 `bool`，既有判据与调用方一行不改。
        """
        return self.add_note_detailed(
            project_id, text, tags=tags, source=source,
            paper_id=paper_id, section=section) is not None

    def add_note_detailed(self, project_id: str, text: str,
                          tags: Optional[List[str]] = None,
                          source: str = "", paper_id: str = "",
                          section: str = "") -> Optional[Dict[str, Any]]:
        """写一条笔记并**如实报告**发生了什么。失败返回 `None`。

        返回 dict 的字段：
            stored_chars  实际落盘多少字
            total_chars   用户提交了多少字
            truncated     是否被截断（`total_chars > stored_chars`）

        为什么不直接去掉截断：4000 这个上限是 `7abfd4b`（2026-09-20）
        带进来的，我至今没找到它当初的理由（相邻三个字段都有注释，
        它没有）。**在不知道理由之前改上限，是在替原作者做决定。**
        ⇒ 这一笔只做「把事实说出来」，上限本身留到有人能给出理由时再议。

        为什么要用 `Optional[Dict]` 而不是 bool：见 `add_note` 的
        docstring —— 既有判据钉着 `is True` / `is False`。
        """
        raw = str(text or "").strip()
        if not raw:
            return None
        note = {
            "ts": time.time(),
            "text": raw[:self.NOTE_TEXT_MAX],
            "tags": [str(t)[:40] for t in (tags or [])][:10],
            "source": str(source)[:120],
            "paper_id": str(paper_id or "")[:120],
            "section": str(section or "")[:200],
        }
        path = self.ensure_project(project_id) / "notes.jsonl"
        with self._lock:
            try:
                with open(path, "a", encoding="utf-8") as f:
                    f.write(json.dumps(note, ensure_ascii=False) + "\n")
                return {
                    "stored_chars": len(note["text"]),
                    "total_chars": len(raw),
                    "truncated": len(note["text"]) < len(raw),
                    "limit": self.NOTE_TEXT_MAX,
                }
            except Exception as e:
                print(f"[memory.mid] 写入失败: {e}")
                return False

    def notes(self, project_id: str, limit: Optional[int] = 100) -> List[Dict[str, Any]]:
        """某项目的全部笔记，**ts 降序**（最新在前）。

        `limit=None` 表示**不限**。`notes_for_paper` 需要它：先取全部
        再按 paper 筛，而不是先截断再筛 —— 后者会让老论文的摘录
        被最近写的笔记挤掉，表现为「翻不到以前摘的东西」。
        """
        path = self.root / self._safe_id(project_id) / "notes.jsonl"
        if not path.exists():
            return []
        out: List[Dict[str, Any]] = []
        try:
            with open(path, encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        out.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue
        except (OSError, UnicodeError):
            return []
        out.sort(key=lambda x: x.get("ts") or 0, reverse=True)
        return out if limit is None else out[:max(0, int(limit))]

    def notes_for_paper(self, project_id: str, paper_id: str,
                        limit: int = 200) -> List[Dict[str, Any]]:
        """某篇论文的摘录，**按阅读顺序**（ts 升序）返回。

        ⚠⚠ 排序方向与 `notes()` **故意相反**：
          · `notes()`  → ts **降序**（最新写的在前）。它是「笔记流」，
            用户找的是「我刚写了什么」。
          · 本函数      → ts **升序**（最早写的在前）。它是「一篇论文的
            阅读轨迹」，顺序本身就是信息 —— 用户是从头往下读的，
            摘录按读到的先后排才有意义；倒过来排等于把阅读顺序打乱。

        两个函数方向不一致是**刻意的**，不是笔误。改任何一边之前
        先想清楚在量哪个顺序。

        `paper_id` 为空 → 返回空列表：一条**没有锚点**的笔记不属于
        任何一篇论文，把它塞进来会让「这篇论文我读过什么」变成噪音。
        """
        pid = str(paper_id or "").strip()
        if not pid:
            return []
        # 先取**全部**再过滤：`notes(limit=N)` 是「取最新的 N 条」，
        # 在这里用它就等于先截断再按 paper 筛 —— 老论文的摘录会被
        # 挤掉，表现为「翻不到以前摘的东西」。`None` = 不限。
        rows = [n for n in self.notes(project_id, limit=None)
                if str(n.get("paper_id") or "") == pid]
        rows.sort(key=lambda x: x.get("ts") or 0)      # 升序 = 阅读顺序
        return rows[:max(0, int(limit))]

    def count_notes_for_paper(self, project_id: str, paper_id: str) -> int:
        """这篇论文**共有**多少条摘录（不受 `limit` 影响）。

        ## 为什么需要它（2026-10-03）

        `notes_for_paper` 按 ts **升序**排（阅读顺序，见它的 docstring），
        然后 `[:limit]` —— 于是 `limit` 用尽时**被丢掉的是最新的那批**。
        前端 `excerptNotesUrl` 硬编码 `limit=200`，所以：

            铺 200 条 → 记第 201 条 → POST 回 ok、界面弹「✓ 已保存」
            → 面板 count 仍是 200，**刚记的那条不在列表里**
            → 落盘其实有 201 条

        用户会以为没保存成功，于是反复重记（写进磁盘的是重复条目），
        或以为系统丢数据。**「保存成功但读不回来」+「截断不可见」**。

        ⚠ 这里**只报事实，不改切片方向**。升序 + 取前 N 条 =
          「只显示最早的 N 条」，也是一种自洽的产品选择（保阅读轨迹开头）。
          改成取最新 N 条就丢掉了开头的轨迹，是另一种产品选择 ——
          那该由人拍板，不该在修「不可见」时顺手换掉。
        ⇒ 这一笔让界面能说「只显示最早 200 条，共 201 条」，
          **取舍仍然摆在明面上**。
        """
        pid = str(paper_id or "").strip()
        if not pid:
            return 0
        return sum(1 for n in self.notes(project_id, limit=None)
                   if str(n.get("paper_id") or "") == pid)

    def count_notes(self, project_id: str) -> int:
        """这个项目**共有**多少条笔记（不受 `limit` 影响）。

        ## 为什么需要它（2026-10-04）

        `notes()` 按 ts **降序**排完再 `[:limit]`，所以 limit 用尽时
        被丢掉的是**最早**那批。而 `GET /api/memory/notes` 只在
        **带 `paper_id`** 时才给 `total`（那个分支要按篇筛，
        `count` 与总数天然不等）。

        ⇒ 走**全局笔记流**（不带 paper_id）的那条路上，
        界面拿到的只有 `count` = 返回条数，**无法知道还有没有更多**。
        而 `count` 恰好等于 `len(notes)` ⇒ 两者相等时看不出差别 ——
        于是「显示 200 条」会被读成「一共就 200 条」。

        这是本项目反复在治的那族里最安静的一种：
        **没有任何错误、没有假绿，界面只是少显示了一部分而不说。**

        ⚠ 与 `count_notes_for_paper` **刻意不同**：那条返回**精确总数**
          （按篇筛完数出来），这条不筛因而可以只数行数 ——
          但两条都**不许在读不到时返回 0**（调用方要按
          「读不到」处理，不能渲染成「一条都没有」）。
        """
        path = self.root / self._safe_id(project_id) / "notes.jsonl"
        if not path.exists():
            # 文件不存在 = 这个项目**一条都没记过**，这是个**肯定结论**。
            # 与「读不到」（抛异常，由调用方转成 total=None）严格分开。
            return 0
        n = 0
        try:
            with open(path, encoding="utf-8") as f:
                for line in f:
                    if line.strip():
                        n += 1
        except OSError:
            # 读不动 ⇒ 抛出去，让调用方给 None（**不是** 0）
            raise
        return n

    # ── 跨层检索接口 ──

    def search(self, query: str, limit: int = 20) -> List[Dict[str, Any]]:
        q = str(query or "").lower()
        if not q:
            return []
        hits: List[Dict[str, Any]] = []
        for project in self.list_projects():
            for note in self.notes(project, limit=500):
                blob = f"{note.get('text','')} {' '.join(note.get('tags') or [])}"
                if q in blob.lower():
                    hits.append({
                        "layer": "mid_term",
                        "project": project,
                        "content": str(note.get("text"))[:300],
                        "ts": note.get("ts"),
                        # ⚠⚠ 2026-10-04 补：锚点必须一起带出来。
                        #   原来只有上面四个键 —— 也就是说**搜到了也不知道它
                        #   属于哪篇论文的哪一节**：用户看到一条命中，却没法回到
                        #   记下它的地方。摘录的**全部价值**就是那个锚点
                        #   （`papers.js` 写入时实带 paper_id + section），
                        #   搜索这一层把它扔掉，等于「记了但找不回来」。
                        #   ⚠ 与 `/api/memory/notes` 的返回**同源同键**，
                        #     两个消费端才能对着同一份契约写。
                        "paper_id": note.get("paper_id") or "",
                        "section": note.get("section") or "",
                    })
        hits.sort(key=lambda x: x.get("ts") or 0, reverse=True)
        return hits[:limit]

    def stats(self) -> Dict[str, Any]:
        projects = self.list_projects()
        total = sum(len(self.notes(p, limit=100000)) for p in projects)
        return {
            "layer": "mid_term",
            "projects": len(projects),
            "notes": total,
            "root": str(self.root),
        }
