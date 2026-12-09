"""app.backend.arxiv_pull_api — 「把订阅的新论文拉进论文库」的 HTTP 触发口。

## 为什么需要这个文件（2026-10-06）

接上「每日自动扫论文」（`68ce49e`）之后，下一个断点立刻暴露：

    扫到的论文在应用里**读不了**。`daily_papers` 给的每条只有
    title/abstract/url，界面上只能点开 arxiv.org 的网页；
    全文、章节、带引用的回答，全都用不上。

而**能力早就齐了**——实测（`db/arxiv_pull.run_pull`）：

    fetched=1 → fulltext.downloaded=1 → ingest: papers=1, chunks=87

整条「检索 → 限速下载全文 → `ingest_arxiv` 落库（chunks + FTS + papers_fts）」
是现成的，784 篇实证。**缺的只是一个 HTTP 入口。**

⚠ 本来准备另写一条「下载 PDF → `indexer.pipeline.index_pdf` → 入库」，
   技术上**实测能跑通**（真下 2.2MB PDF、真入库 30 块）。
   那是错的：它会写出 `source="manual"` 的论文、走 `chunk_by_section`
   而不是 arxiv 链路自己的 `_replace_chunks`、`meta_json` 结构还不一样
   ⇒ 同一份库两套写入路径。
   ⇒ **能力已存在时，正确答案是加触发口，不是重写。**

## 为什么必须后台线程 + 进度端点

实测一篇 23.3 秒（限速 3s + 下载 + 解析）。5 篇就是 2 分钟，
500 篇是 4 小时。同步 HTTP 请求必然超时 ⇒ 前端只能看到「转圈然后失败」。

沿用 `onboarding.IndexJob` 的三口径计数法（别把它们混成一个「完成」）：
`done`=尝试数 / `ingested`=真正入库数 / `errors`=失败数。

## 降级要显式

入库成功但 embedding 不可用时，论文**能全文搜到、语义搜不到**，
而 `db/arxiv_source._replace_chunks` 是 `except Exception: vecs = None`
**静默**吞掉。⇒ 本模块在返回里带 `embed` 字段说清这一层有没有做，
不让「能搜到」被读成「各方面都好了」。
"""
from __future__ import annotations

import asyncio
import json
import sqlite3
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from core.file_io import atomic_json_write
from core.paths import data_root
from core import pull_state

logger = logging.getLogger(__name__)
_STATE_LOCK = threading.RLock()


# ── 任务状态 ──────────────────────────────────────────────────

class _PullState:
    """一次拉取任务的进度。口径与 `onboarding.IndexJob` 对齐。"""

    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.status = "idle"      # idle/running/done/error/cancelled
        self.subscription = ""
        self.done = 0             # 尝试数
        self.ingested = 0         # 真正入库数
        self.errors = 0
        self.failures: List[Dict[str, str]] = []
        self.current = ""
        self.report: Dict[str, Any] = {}
        self.error: Optional[str] = None
        self.started_at: Optional[float] = None
        self.finished_at: Optional[float] = None
        # ⚠ 这一轮跑在**哪个库**上。⚠ 状态文件必须绑定到具体那个库
        #   （2026-10-07 踩死过：副本库跑一次把真库标成「20 分钟前成功过」）
        #   ⇒ `_persist_state` 靠它判断「能不能往共享状态文件写」。
        self.db_path: str = ""
        self._cancel = False

    def reset(self, subscription: str) -> None:
        with self.lock:
            self.status = "running"
            self.subscription = subscription
            self.done = self.ingested = self.errors = 0
            self.failures = []
            self.current = ""
            self.report = {}
            self.error = None
            self.started_at = time.time()
            self.finished_at = None
            self._cancel = False

    def record(self, *, done: int = 0, ingested: int = 0,
               failure: Optional[Dict[str, str]] = None) -> None:
        with self.lock:
            self.done += done
            self.ingested += ingested
            if failure:
                self.errors += 1
                self.failures.append(failure)

    def cancel(self) -> bool:
        with self.lock:
            if self.status != "running":
                return False
            self._cancel = True
            return True

    def payload(self) -> Dict[str, Any]:
        with self.lock:
            ingested = self.ingested
            out = {
                "status": self.status,
                "subscription": self.subscription,
                "done": self.done,
                "ingested": ingested,
                "errors": self.errors,
                "failures": list(self.failures),
                "current": self.current,
                "report": dict(self.report),
                "error": self.error,
                "started_at": self.started_at,
                "finished_at": self.finished_at,
                # ⚠ 这一轮跑在哪个库上（`_persist_state` 靠它判断
                #   「能不能往共享状态文件写」—— 状态必须绑定到具体那个库）。
                "db_path": self.db_path,
            }
            # 向量与打标两层单列，前端/用户能直接看到「请求了没有、成了没有」。
            if self.report.get("embedding"):
                out["embedding"] = dict(self.report.get("embedding") or {})
            if self.report.get("post_ingest"):
                out["autotag"] = dict(self.report.get("post_ingest") or {})
        # ⚠⚠ **「入库 N 篇」不等于「拿到 N 篇全文」** —— 这一层不说，
        #   界面上「已入库 20 篇」会被读成 20 篇都能全文检索。
        #   实测（2026-10-06 真打副本库，smoke 订阅 fulltext_limit=1）：
        #       fetched=20  downloaded=1  ingest: papers=20, chunks=75
        #       入库 20 篇里 **18 篇只有 1 块 = 仅摘要**（1432 字符），
        #       只有 2 篇是真全文（多块）。
        #   原因：`fulltext_limit` 只限**下载**（`fetch_fulltexts(limit=…)`），
        #   而 `ingest_arxiv` 照单全收；没有全文时它用**摘要**建 1 块兜底。
        #   这是既有行为（不是本模块引入的），但本模块是第一个把它
        #   暴露给界面的地方 ⇒ 差异必须由本模块报出来。
        if ingested:
            out["searchable_by"] = ["fts"]
            fulltext_only = self._count_with_fulltext()
            out["with_fulltext"] = fulltext_only
            out["abstract_only"] = max(0, ingested - fulltext_only)
            if out["abstract_only"]:
                out["notice"] = (
                    "入库 %d 篇，其中**只有 %d 篇拿到全文**，另 %d 篇目前"
                    "仅含摘要（可被摘要检索命中，问细节会检索不到）。"
                    "全文按 arXiv 限速 3 秒/篇下载，可再拉一次提高全文覆盖。"
                    % (ingested, fulltext_only, out["abstract_only"]))
            if not out["report"].get("embed_done"):
                out["semantic_ready"] = False
                detail = ""
                emb = out.get("embedding") or {}
                state = emb.get("state") or ""
                if state == "unavailable":
                    detail = "嵌入后端不可用：%s" % (emb.get("detail") or "")
                elif state == "busy":
                    detail = "嵌入后端太慢：%s" % (emb.get("detail") or "")
                elif state == "degraded":
                    detail = "请求了向量但一条都没算成：%s" % (emb.get("detail") or "")
                elif state == "disabled":
                    detail = "调用方显式关闭了向量"
                else:
                    detail = "需本地 ollama + bge-m3"
                out["notice"] = (out.get("notice", "") + " "
                                 "另：本轮未算向量，语义检索还搜不到它们（%s）"
                                 % detail).strip()
            tag = out.get("autotag") or {}
            if tag.get("state") == "ok":
                out["notice"] = (out.get("notice", "") + " "
                                 "另：本批已自动打标 %d 篇（%d 篇有标签）。"
                                 % (int(tag.get("papers") or 0),
                                    int(tag.get("tagged") or 0))).strip()
            elif tag.get("state") in ("unavailable", "error"):
                out["notice"] = (out.get("notice", "") + " "
                                 "自动打标未执行：%s"
                                 % (tag.get("reason") or "原因未给出")).strip()
        return out

    def _count_with_fulltext(self) -> int:
        """本轮入库的论文里，有多少是**多块**的（= 真全文，不是摘要兜底）。

        判据：一篇论文的正文全文会被 `chunk_by_section` 切成多块；
        只有摘要时恰好 1 块。⇒ 块数 > 1 即「有全文」。

        ⚠ 只数**本轮**（`started_at` 之后入库）的，不数全库 ——
          库里本来就有 788 篇多块的，把它们算进来会得出
          「with_fulltext=788 > ingested=20」这种荒谬结果。
        全库口径是另一个量，两者不能混。
        """
        if not self.started_at:
            return 0
        try:
            from core.paths import data_path
            import sqlite3
            p = Path(self.db_path) if self.db_path else Path(data_path("papers.db"))
            if not p.is_file():
                return 0
            con = sqlite3.connect(p.resolve().as_uri() + "?mode=ro", uri=True)
            try:
                con.execute("PRAGMA query_only=ON")
                # ⚠⚠ 两个时区坑叠在一起，每一个都会让这个数**静默变 0**：
                #   ① `added_at` 存的是 **TEXT `YYYY-MM-DD HH:MM:SS`**（实测
                #      `typeof(added_at)` = 'text'），不是 unix 秒。
                #      按 unix 秒去比 → 永远不匹配，且不报错。
                #   ② 那是 **UTC**（实测本轮入库 05:52:54，而本地是 13:52，
                #      正好差 8 小时）。用 `time.strftime`（本地时区）去比
                #      → 窗口整体偏 8 小时，同样永远不匹配。
                #   ⇒ 两个都错的话，「本轮 2 篇有全文」会被说成「0 篇有全文」，
                #      而界面照样显示「已入库 20 篇」。
                cutoff = time.strftime("%Y-%m-%d %H:%M:%S",
                                       time.gmtime(self.started_at - 10))
                row = con.execute(
                    "SELECT COUNT(*) FROM ("
                    "  SELECT p.id FROM papers p JOIN chunks c ON c.paper_id = p.id"
                    "  WHERE p.added_at >= ?"
                    "  GROUP BY p.id HAVING COUNT(*) > 1"
                    ")", (cutoff,)).fetchone()
                return int(row[0]) if row else 0
            finally:
                con.close()
        except Exception:                       # noqa: BLE001
            # 查不到就说查不到，不猜一个数出来当「全文篇数」
            return 0


JOB = _PullState()


# ── 数据库位置（跟论文库面板同一条路径，不要硬编码）──────────

def _papers_db() -> str:
    """论文库文件。与 `core.paths.data_path("papers.db")` 同一处解析。"""
    from core.paths import data_path
    return str(data_path("papers.db"))


def _library_paper_count() -> Optional[int]:
    """当前这个库里**有几篇论文** —— ⚠⚠ **只读打开**。

    ⚠⚠ **必须 `mode=ro`**：普通 `sqlite3.connect(path)` 对不存在的路径会
      **新建一个空库** ⇒ 状态接口跑一次 ⇒ 「那个库不见了」这件事
      就被**自己的副作用洗白**成「库在，只是空的」
      ⇒ 那正是本轮实测踩到的坑（体检跑完，路径就「存在」了）。
    ⚠ 读不出来 ⇒ 返回 `None`（「不知道」），⛔ **不许折成 0**。
    """
    import sqlite3
    try:
        from app.backend.library import db_path
        p = Path(db_path())
        if not p.is_file():
            return None
        conn = sqlite3.connect(p.as_uri() + "?mode=ro", uri=True)
        try:
            row = conn.execute("SELECT COUNT(*) FROM papers").fetchone()
            return int(row[0]) if row else None
        finally:
            conn.close()
    except Exception as e:                                  # noqa: BLE001
        logger.warning("读当前论文库的篇数失败：%s: %s", type(e).__name__, e)
        return None


# ── 拉取状态文件（**沿用既有的那一个**，不另立真相） ──────────
#
# ⚠⚠ **为什么是既有的那一个**（2026-10-21 查实）
#
#   `memory_store/arxiv_pull_state.json` **早就在**，写它的是**夜间任务**
#   `scripts/papers/arxiv_pull.py`（`install_arxiv_pull.py` 装 launchd 跑它），
#   既有契约是：
#
#       {"last_run": <epoch>, "last_ok": <epoch>, "last_ok_at": "YYYY-MM-DD HH:MM:SS",
#        "last_result": "ok"|"failed", "last_new": N, "last_errors": [...],
#        "db": "<库路径>", "last_fulltext": {...}|None, "served_labels": [...]}
#
#   读它的既有消费方有**三个**（都不是我能改的）：
#     · `scripts/papers/arxiv_pull.py::_due_verdict`（**调度该不该跑**）
#     · `scripts/papers/install_arxiv_pull.py::cmd_status`（装 launchd 前的唯一入口）
#     · `scripts/papers/doctor_papers.py::_pull_state_health`（**日更有没有在跑**）
#
#   ⇒ 我这一轮**第一版**想自己写一个同名文件 ⇒ **两个写入方写同一个文件**
#     ⇒ 谁后写谁覆盖 ⇒ 真相分叉（而这三个消费方都只读那一个）。
#   ⇒ 改成：**面板也写这一个文件**，按**同一套键**、**读-改-写合并**。
#
#   ⚠⚠ **合并而不是覆盖**（2026-10-07 踩死过的那条纪律）：
#     夜间任务靠 `served_labels`（轮转游标）与 `last_ok_at`（漏跑检测的时钟）
#     ⇒ 面板那一写若整体覆盖，就会把游标与时钟抹掉 ⇒ 漏跑检测当场失灵。
#     ⇒ **只更新自己那几个键。**
#
#   ⚠⚠ **状态必须绑定到具体那个库**（同族事故，2026-10-07）：
#     拿副本库跑一次却把状态写进真库 ⇒ `--if-due` 会让真夜间任务
#     整整 20 小时不拉任何东西（文件里 `last_result: ok`，看不出异常）。
#     ⇒ 面板**只往默认库对应的那个状态文件**写；写到别的库上就**不写**。

#: 状态文件名。⚠ 与 `scripts/papers/arxiv_pull.py::_state_path`、
#: `scripts/papers/doctor_papers.py::_pull_state_health` **同一个**。
STATE_NAME = "arxiv_pull_state.json"

#: ⚠ 面板这一轮写进状态文件的键见 `_persist_state()` 里的 `record` ——
#:   前五个（`last_run` / `last_result` / `last_new` / `last_errors` / `db`）
#:   是**既有契约的键** ⇒ 面板用同样的名字、同样的语义写 ⇒
#:   那三个消费方（`_due_verdict` / `cmd_status` / `_pull_state_health`）
#:   不用改一行就仍然读得懂。
#: ⚠ `last_ok` / `last_ok_at` **只在成功时更新** —— 这条纪律是 2026-10-14 修的：
#:   一次完全失败的运行会把「上次成功」刷成「刚刚成功过」⇒ 漏跑检测失灵。
#: ⚠ `last_body_split` 是**面板新加的键**，⚠ **不能叫 `last_fulltext`** ——
#:   那个键是夜间任务记「全文**下载腿**」成败的（attempted/downloaded/cached/failed），
#:   同名不同义 ⇒ 覆盖它会让 `install_arxiv_pull status` 打出垃圾。
#: ⚠ `last_source` 用来分清是谁跑的（面板 / 夜间任务）。


def state_path() -> Path:
    """拉取状态文件。与 `scripts/papers/arxiv_pull.py::_state_path` 同一处解析。"""
    return Path(data_root()) / STATE_NAME


def _read_state_file(path: Path) -> Dict[str, Any]:
    """读状态文件；读不出来就当空 dict（**不抛**，降级优先）。"""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def save_state(record: Dict[str, Any]) -> bool:
    """把面板这一轮的记录**并进**既有的状态文件（**读-改-写**）。

    ⚠ **写不进去就返回 False，不抛**（降级优先）：磁盘满 / 权限不足，
      都不该让**已经成功的那次拉取**变成失败。
    ⚠ **合并而不是覆盖** —— 见上面那段「为什么是既有的那一个」。
    """
    try:
        with _STATE_LOCK:
            p = state_path()
            merged = _read_state_file(p)
            merged.update(record)
            atomic_json_write(p, merged)
        return True
    except Exception:                           # noqa: BLE001
        logger.warning("拉取记录落盘失败（不影响本次拉取结果）", exc_info=True)
        return False


def load_state() -> Tuple[Optional[Dict[str, Any]], str, str]:
    """读上一次**已结束**的拉取记录。

    返回 `(记录, 状态, 原因)`：

    | 状态 | 含义 | 界面能说什么 |
    |---|---|---|
    | `"ok"` | 读到了 | 「上次拉取…」 |
    | `"missing"` | 文件不存在 | 「还没有拉取过」 |
    | `"unreadable"` | 文件在但读不出来 | 「读不出来」——**不能说「还没有拉取过」** |

    ⚠ 三档必须分开：**「读不到」被说成「没有」就是这个缺陷本身**。
    """
    try:
        p = state_path()
    except Exception as e:                      # noqa: BLE001
        return None, "unreadable", "%s: %s" % (type(e).__name__, e)
    try:
        if not p.is_file():
            return None, "missing", ""
        raw = p.read_text(encoding="utf-8")
    except OSError as e:
        return None, "unreadable", "%s: %s" % (type(e).__name__, e)
    try:
        data = json.loads(raw)
    except (ValueError, TypeError) as e:
        return None, "unreadable", "记录文件不是合法 JSON（%s）" % (e,)
    if not isinstance(data, dict):
        return None, "unreadable", "记录文件的内容不是一个对象"
    return data, "ok", ""


def _last_run_view(st: Dict[str, Any], db_path: str = "",
                   paper_count: Optional[int] = None) -> Dict[str, Any]:
    """把状态文件映射成面板能直接用的形状。

    ⚠ 状态文件的键是**夜间任务那套契约**（`last_result` / `last_new` / …），
      而面板要说的是「上次拉取」 ⇒ 这里做一次**显式**映射，
      ⛔ 不把状态文件原样塞给前端（那样前端就得知道两套键名，
      而两套会各自漂 ⇒ 面板就会出现「数字对不上」的怪事）。

    ⚠⚠ **2026-10-21 第十七轮：加 `db_matches`** ——
      这份状态**说的是不是当前这个库**。状态文件是**共享**的
      （夜间任务、面板、试跑都写它）⇒ 一次对着**别的库**的运行
      会把生产面板的「上次拉取」覆盖掉（实测：生产状态里记着一批
      写进临时库的 59 篇，而面板当时就显示那 59 篇）。
      ⇒ 调度那一侧早就有这道闸（`scripts/papers/arxiv_pull.py::_due_verdict`
      的 `other_db`）⇒ **这里用同一把尺子**（`core/pull_state.py`）。
      ⇒ ⛔ 不是「不显示」而是**照实说**：这份记录是另一个库的。

    ⚠⚠ **光比路径不够**（2026-10-21 实测）：实测那一次的状态
      `db` 与当前路径**逐字相同** ⇒ 判绿
      ⇒ 但那个库**已经被搬走** ⇒ 「入库 59 篇」说的东西现在不在库里。
      ⇒ 所以判决有**四档**（`core/pull_state.binding`）：
        `ok` / `other_db` / `missing_db`（指向的库现在不存在）/ `unknown_db`。
    """
    result = str(st.get("last_result") or "")
    errors = list(st.get("last_errors") or [])
    # ⚖ 判决只有一份（`core/pull_state.binding`）⇒ 面板 / 体检 / 调度三处
    #   不会各自漂；⚠ `db_path` 为空（调用方没给当前库）时照样算 ⇒
    #   「不知道是哪个库」会落成 `unknown_db`，⛔ 不会被说成「另一个库」。
    bind = pull_state.binding(st, db_path)
    # ⚖⚠ **内容核对**：状态说入库 N 篇，当前这个库里到底有几篇？
    #   「那个库不见了」**不能靠存在性判**（体检自己会把空库建出来 ⇒ 洗白）
    #   ⇒ ⇒ 问一个不会被副作用改掉的问题。
    content = pull_state.content_check(st, paper_count)
    out: Dict[str, Any] = {
        # ⚠ `last_result` 只有 ok / failed 两种（既有契约）⇒ 映射成面板那套。
        "status": {"ok": "done", "failed": "error"}.get(result, result),
        "ingested": int(st.get("last_new") or 0),
        "errors": len(errors),
        "failures": errors,
        "error": str(errors[0]) if errors else "",
        "source": str(st.get("last_source") or ""),
        "db": str(st.get("db") or ""),
        # ⚠⚠ **这份记录说的是不是当前这个库，而且那个库现在还在不在**
        #   （判决只有一份：`core/pull_state.binding` ⇒ 面板 / 体检 / 调度
        #   三处不会各自漂）。
        #   ⚠ `db_matches` 保留（**只判身份**）⇒ 前端以 `db_binding` 为准。
        "db_matches": bind["same"],
        "db_binding": bind,
        # ⚠ 内容核对（`contradiction` = 那次入库不在这个库里）
        "content_check": content,
        # ⚠ 时刻用 `last_run`（**最后一次运行**）而不是 `last_ok`
        #   （最后一次**成功**）—— 上一次失败时，拿 `last_ok` 报日期
        #   会把「今天失败了」说成「今天成功过」。
        "finished_at": float(st.get("last_run") or 0),
        "last_ok_at": str(st.get("last_ok_at") or ""),
    }
    # ⚖⚠ 全文/摘要的拆分有**两个来源**（`core/pull_state.body_split`）：
    #   ① 面板自己那轮写 `last_body_split`（最准）
    #   ② 夜间任务写 `last_fulltext`（attempted/downloaded/cached/failed）
    # ⇒ 原来只认 ① ⇒ **面板回落读夜间任务的状态时说不出「全文几篇」**
    # ⇒ 而「有全文 / 只有摘要」正是界面四件事第 ① 件要的那一档。
    split = pull_state.body_split(st)
    if split is not None:
        out["with_fulltext"], out["abstract_only"] = split
    return out


def _persist_state() -> bool:
    """把当前作业的终态**并进**既有状态文件（**只在它已经结束时**才有意义）。

    ⚠ `JOB.payload()` 自己拿锁 ⇒ **必须在 `with JOB.lock` 之外调**，
      否则 `threading.Lock` 不可重入 ⇒ 当场死锁（症状是「安静地不返回」）。

    ⚠⚠ **只往默认库的状态文件写**（2026-10-07 那条纪律的延续）：
      面板的 API 允许指定别的库（测试 / 多实例 / 便携模式）⇒
      往共享状态文件里写「副本库跑过」会**污染真库的漏跑检测**
      （`_due_verdict` 只认 `db` 相符的那条 ⇒ 真库会被当成「另一个库的记录」
      ⇒ 或者永远该跑、或者永远不该跑，取决于谁最后写的）。
      ⇒ 库路径对不上 ⇒ **不写**，并把这件事说清楚。
    """
    try:
        payload = JOB.payload()
    except Exception:                           # noqa: BLE001
        logger.warning("读取作业状态失败（不影响本次拉取结果）", exc_info=True)
        return False

    db_path = payload.get("db_path") or ""
    if db_path and not _is_default_db(db_path):
        logger.info("拉取跑在非默认库（%s）⇒ 不写共享状态文件"
                    "（避免污染真库的漏跑检测）", db_path)
        return False

    ok = str(payload.get("status") or "") == "done"
    record: Dict[str, Any] = {
        "last_run": time.time(),
        "last_result": "ok" if ok else (
            "failed" if str(payload.get("status") or "") == "error" else "cancelled"),
        "last_new": int(payload.get("ingested") or 0),
        "last_errors": [str(x.get("error") or x) if isinstance(x, dict) else str(x)
                        for x in (payload.get("failures") or [])][:10],
        "db": db_path or _papers_db(),
        "last_source": "gui",
        "last_subscription": str(payload.get("subscription") or ""),
    }
    # ⚠⚠ **`last_ok` / `last_ok_at` 只在成功时更新**（2026-10-14 的纪律）：
    #   一次失败的运行若把「上次成功」刷成「刚刚成功过」，
    #   ⇒ `doctor_papers._pull_state_health` 的漏跑检测当场失灵。
    if ok:
        record["last_ok"] = time.time()
        record["last_ok_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    # ⚠ 全文/摘要的拆分：面板这一轮自己数得出的那两个数。
    if "with_fulltext" in payload:
        record["last_body_split"] = {
            "with_fulltext": int(payload.get("with_fulltext") or 0),
            "abstract_only": int(payload.get("abstract_only") or 0),
        }
    return save_state(record)


def _is_default_db(db_path: str) -> bool:
    """这个库路径是不是默认的那个（`data_path("papers.db")`）。"""
    try:
        return (os.path.realpath(str(db_path))
                == os.path.realpath(str(_papers_db())))
    except OSError:
        return False


# ── 后台线程 ─────────────────────────────────────────────────

def _embed_decision(explicit: Optional[bool]):
    """本轮是否算向量：显式参数优先，否则按嵌入后端可达性自动决定。

    返回 (flag, state, detail)。state ∈ ok / disabled / unavailable / busy / unknown。
    ⚠ 自动决定不是「猜好」：探针说不可用/太慢就不请求，并把原因写进报告；
      说可用才请求；请求了但一条向量都没算成，由调用方标 degraded。
    """
    if explicit is not None:
        flag = bool(explicit)
        return flag, ("ok" if flag else "disabled"), (
            "调用方显式要求向量" if flag else "调用方显式关闭向量")
    try:
        from app.backend.library import _probe_embed_backend
        probe, detail = _probe_embed_backend()
    except Exception as exc:                 # noqa: BLE001 —— 探针坏了不阻塞入库
        return False, "unknown", "嵌入探针不可用：%s" % type(exc).__name__
    detail = str(detail or "")
    if probe is True:
        return True, "ok", detail or "嵌入后端可用"
    if probe == "busy":
        return False, "busy", detail or "嵌入后端在跑，但算一条向量的时间超过检索超时"
    if probe is False:
        return False, "unavailable", detail or "嵌入后端不可用"
    return False, "unknown", detail or "嵌入后端状态未知"


def _auto_tag_after_ingest(conn, ids):
    """入库后对**本批论文**打受控标签；失败只记录，不连累入库。"""
    if not ids:
        return {"state": "skipped", "reason": "本轮没有论文入库"}
    try:
        from scripts.papers.tag_papers import apply_tags
    except Exception as exc:                 # noqa: BLE001 —— 打包版可能不带 scripts/
        return {"state": "unavailable",
                "reason": "打标模块不可导入（可能未随应用打包）：%s"
                          % type(exc).__name__}
    try:
        out = apply_tags(conn, ids, apply=True)
        return dict(out, state="ok")
    except Exception as exc:                 # noqa: BLE001 —— 打标失败不连累入库
        logger.warning("入库后自动打标失败：%s: %s", type(exc).__name__, exc)
        return {"state": "error",
                "reason": "%s: %s" % (type(exc).__name__, str(exc)[:200])}


def _count_embeddings(conn, ids) -> int:
    """本批论文实际带向量的块数；查不到就 0（调用方会标 degraded）。"""
    if not ids:
        return 0
    try:
        q = ("SELECT COUNT(*) FROM embeddings e JOIN chunks c ON c.id=e.chunk_id "
             "WHERE c.paper_id IN (%s)" % ",".join("?" * len(ids)))
        return int(conn.execute(q, list(ids)).fetchone()[0])
    except Exception:                        # noqa: BLE001
        return 0


def _run(subscriptions: Any, *, fulltext_limit: Optional[int],
         embed: Optional[bool], db_path: str, seen: Optional[List[str]] = None) -> None:
    """把 `subscriptions`（单个 dict 或 list）**逐个**跑完 `run_pull`，写进 JOB。

    ## ⚠⚠⚠ 2026-10-12：改成接受**列表**（原来只收单个）

    原来 `start_from_scan` 对每个启用订阅各调一次 `start()`，而 `start()`
    开头就是 `if JOB.status == "running": return {"status": "running"}`
    （`JOB` 是模块级单例）⇒ **只有第一个订阅真的起了线程**，
    其余每次都撞上「已有拉取任务在跑」。

    实测本机 3 个启用订阅（`steering` / `controllability` / `agent_rl`）⇒
    **只有 `steering` 每天入库**，
    另两个方向**一次都轮不上** —— 与 `queries_from_library` 那个
    「排序取前 N ⇒ 永久饿死」同族，而这条是**产品里每天真跑的那条**。

    ⇒ 现在一个线程**顺序**跑完全部订阅：单例只占一次，
      每个订阅都轮到，且进度能报「第 i/N 个」。

    ⚠ 顺序跑而不是并发：全文下载限速 3 秒/篇（实测一轮 19.5 分钟），
      并发只会互相拖慢并把限速打乱。

    ⚠ **进度只能从返回值拿，不能靠 progress 回调** ——
      第一版我按「`run_pull` 会转发 progress」写了回调，读完源码才发现：
      `run_pull` 把 `progress` 接到了自己身上，但调 `ingest_arxiv` /
      `fetch_fulltexts` 时**两个都没传**（`db/arxiv_pull.py:238`）。
      而那两个函数的回调签名是**位置参数**
      （`progress(added, chunks_n, skipped, updated)` 与
      `progress(n, ok+cached, len(errors))`），不是事件 dict。
      ⇒ 那个回调**永远不会被调用**，
      界面会一直显示 0/0 直到任务结束 —— 一个「看起来在跑」的死进度条。

      真能拿到的实时信号只有 `run_pull` 的**返回值**，所以进度在结束时
      一次性结算；`current` 改用「订阅名 + 正在处理」这种不撒谎的说法。
    """
    conn = None
    subs = (subscriptions if isinstance(subscriptions, list) else [subscriptions])
    # ⚠⚠ **自己记下跑了哪些订阅**（2026-10-21 补）。
    #   原来订阅名只由 `start_many` 的 `JOB.reset()` 写进内存 ⇒
    #   落盘的记录里 `subscription` 会是空的 ⇒
    #   界面上「上次拉的是哪个订阅」根本查不到。
    #   而 `_run` 手里**本来就有**这份名单 ⇒ 记它自己知道的，
    #   比依赖调用方先记过一遍更可靠。
    with JOB.lock:
        JOB.subscription = " → ".join(
            str(s.get("name") or "?") for s in subs if isinstance(s, dict))
        # ⚠ 这一轮跑在**哪个库**上（`_persist_state` 靠它判断
        #   「能不能往共享状态文件写」—— 状态必须绑定到具体那个库，
        #   2026-10-07 踩死过：副本库跑一次把真库标成「20 分钟前成功过」）。
        JOB.db_path = str(db_path or "")
    try:
        from db import connect
        from db.arxiv_pull import run_pull

        conn = connect(db_path)
        embed_flag, embed_state, embed_detail = _embed_decision(embed)
        for i, subscription in enumerate(subs):
            with JOB.lock:
                if JOB._cancel:
                    JOB.status = "cancelled"
                    JOB.finished_at = time.time()
                    return
                JOB.current = (
                    "正在拉取订阅 %d/%d：%s（检索 arXiv 并下载全文，限速 3 秒/篇）…"
                    % (i + 1, len(subs), subscription.get("name") or "?")
                ) if len(subs) > 1 else \
                    "正在检索 arXiv 并下载全文（限速 3 秒/篇）…"

            report = run_pull(
                conn, subscription,
                # ⚠⚠ 2026-11-11：`seen` 必须**显式传**。
                #   `run_pull(conn, subscription, seen=None, ...)` 的 seen 是**独立
                #   关键字参数**，`fetch_new_detailed` 的整段去重（arxiv_daily.py:421
                #   `known = set(seen or [])` + :444 `if aid in known: continue`）
                #   **只认这个参数**。
                #   ⚠ 第一版把它 `dict(sub, seen=...)` 塞进 subscription ⇒
                #   run_pull 从头到尾没读它 ⇒ **去重是假的**，
                #   每天都会把同一批论文重新抓一遍（入库是 upsert，所以不产生重复行，
                #   但会白跑一遍网络与全文下载）。
                #   与「以为做了防御性处理其实没做」同一族。
                seen=seen,
                download_fulltext=True,
                fulltext_limit=fulltext_limit,
                embed=embed_flag,
                dest_root=Path(data_root()) / "papers",
                post_ingest=_auto_tag_after_ingest,
            )

            # 本批实际带向量的块数：请求了向量不等于真算成了 ——
            # index_pdf/_replace_chunks 遇到后端错误会静默降级，
            # 这一层必须把「请求了但 0 条」说成 degraded，不能算 ok。
            ids = [str(x) for x in ((report.get("ingest") or {}).get("ids")
                                    or []) if str(x or "")]
            vectors = _count_embeddings(conn, ids)
            state = embed_state
            if embed_flag and ids and vectors == 0:
                state = "degraded"
            report["embedding"] = {"requested": bool(embed_flag), "state": state,
                                   "detail": embed_detail, "vectors": vectors}
            report["embed_done"] = bool(embed_flag and vectors > 0)

            with JOB.lock:
                # ⚠⚠ 这里是**累加**，不是赋值 —— 多个订阅的结果要合起来，
                #   否则跑完第 2 个会把第 1 个的入库数盖掉。
                ft = report.get("fulltext") or {}
                JOB.done += int(ft.get("attempted") or 0)
                JOB.ingested += int((report.get("ingest") or {}).get("papers") or 0)
                for msg in (report.get("errors") or []):
                    JOB.errors += 1
                    JOB.failures.append({"arxiv_id": "-", "error": str(msg)})
                # ⚠ `embed_done` 必须跨订阅**取或**，不能被后一轮的 False 抹掉。
                merged = dict(report)
                merged["embed_done"] = bool(merged.get("embed_done")) or \
                    bool((JOB.report or {}).get("embed_done"))
                JOB.report = merged
                # ⚠ `ok=False` 不是「没有新论文」——
                #   检索全线失败与「今天真没新论文」在这个字段上一样，
                #   界面上必须分开说。错误已经在 errors/failures 里。
                if not report.get("ok") and not JOB.failures:
                    JOB.error = (report.get("errors")
                                 or ["拉取未成功，原因未给出"])[0]
                JOB.finished_at = time.time()

        with JOB.lock:
            JOB.current = ""
            # ⚠⚠ 整批跑完再定状态。**中途**任何一个订阅失败都不该把
            #   已经成功入库的那些判成 failed。
            JOB.status = "error" if (JOB.error or JOB.errors) else "done"

    except Exception as e:                      # noqa: BLE001
        with JOB.lock:
            JOB.status = "error"
            JOB.error = "%s: %s" % (type(e).__name__, e)
            JOB.failures.append({"arxiv_id": "-",
                                 "error": f"{type(e).__name__}: {e}"})
            JOB.finished_at = time.time()
        logger.exception("arXiv 拉取任务失败")
    finally:
        # ⚠⚠ **终态落盘放在 `finally`** —— done / error / cancelled
        #   **三条终态路径全都要落**。只放在成功那条上，
        #   ⇒ 失败与取消不留痕 ⇒ 重启后界面回到「还没有拉取过」，
        #   而事实是「上次拉取失败了」。那正是本轮要治的谎话。
        # ⚠ 落盘失败**不影响**本次拉取的结果（`save_state` 自己吞异常）。
        _persist_state()
        if conn is not None:
            try:
                conn.close()
            except (sqlite3.Error, OSError):
                pass


def _seen_history_excluding(targets: Any) -> Optional[List[str]]:
    """历史上**已告知过用户**的 arxiv_id（订阅 seen 历史），并**减掉本轮目标**。

    ## 为什么需要它（2026-10-17 审计 §2.1）

    `run_pull(seen=…)` 的 seen 在 `fetch_new_detailed` 里是**跳过**语义
    （`known = set(seen or [])` → `if aid in known: continue`）。
    而自动入库要做的恰恰是**入库本轮扫描到的那批** ⇒ 目标绝不能进 seen。

    ## seen 从哪来

    `skills/arxiv_daily` 的 `seen` 历史是正确的「已告知」记录：
    `run_digest` / `daily_papers.scan_once` 在结果落盘后才推进它
    （`_merge_seen`），也就是「这批论文用户已经看到了」。

    ⚠⚠⚠ **必须减掉 `targets`**：`daily_papers.scan_once` 在 `finish()` 里
    已经把**本轮扫到的 id 合并进历史**，而 `start_from_scan` 是在它之后
    才被调用的 ⇒ 不减就等于把原 bug 原样保留（目标又跑进 seen）。
    这是本条最容易被漏掉的一步：数据源本身没错，错的是**时序**。

    ## 失败时返回 None（= 不去重）

    读配置失败 / 配置损坏 ⇒ 宁可不跳过任何论文（最多白跑一次网络，入库是
    upsert 不会产生重复行），也不要因为「读不到历史」把**本轮目标**当成历史
    —— 那正是原 bug 的方向。失败不抛：调用方是扫描线程，抛出去会连累扫描。
    """
    try:
        from skills.research import arxiv_daily as ad
        data = ad._load(ad._config_path())
        hist = data.get("seen")
        if not isinstance(hist, dict):
            return None
        wanted = {str(x).strip() for x in (targets or []) if str(x or "").strip()}
        out: List[str] = []
        seen = set()
        for items in hist.values():
            # 形状只保证到 dict（_load 的契约）；条目本身坏了就别遍历成字符。
            if not isinstance(items, (list, tuple)):
                continue
            for aid in items:
                aid = str(aid or "").strip()
                if aid and aid not in wanted and aid not in seen:
                    seen.add(aid)
                    out.append(aid)
        return out[:2000] or None   # 与 `ad.SEEN_CAP` 同量级，别无界传下去
    except Exception as e:          # noqa: BLE001 —— 读不到历史不该阻塞入库
        logger.info("读取订阅 seen 历史失败，本轮不做历史去重：%s: %s",
                    type(e).__name__, e)
        return None


def start_from_scan(result: Dict[str, Any]) -> Dict[str, Any]:
    """每日扫描之后，把扫到的新论文**入库**（自动迭代的那根接线）。

    ## 为什么需要这个函数（2026-11-11）

    「arXiv 自动迭代」一直断在这里，而**两边都早就存在**：

    | 环节 | 位置 | 状态 |
    |---|---|---|
    | 每日扫描（真查 arXiv → 落盘 → 通知） | `daily_papers.scan_once`，由 `proactive_scheduler._maybe_run_daily_papers` 在 **app 启动时**就起 | **一直在跑** |
    | 抓取入库（下载全文 → `ingest_arxiv` → 有向量） | `db.arxiv_pull.run_pull` | **零生产调用方** |

    ⚠ `grep -rn run_pull app/` 只命中本文件与前端注释 ⇒
    能力早就在（784 篇实证），**入口只有面板按钮 / CLI / launchd**。
    ⇒ 扫到的论文停在通知里，**不进论文库** ⇒ 「自动迭代」不是自动的。

    ⚠ 而沙箱里 launchd / cron / nohup **三条无人值守路都封死**（实测 EPERM/EIO），
    所以「装 launchd」只能由用户手动；本函数是**不依赖 launchd 的那一条**：
    app 一启动，调度就在（`server.py` lifespan 起 `run_c8_scheduler`）。

    ## 三条必须同时成立的前提

    1. **只在 automatic 扫描后触发** —— 手动点「扫描」不该顺带入库
       （那是用户在读论文列表，不是在要落库）。由调用方传 `source` 判定。
    2. **不阻塞扫描线程** —— 实测一轮 `run_pull` 19.5 分钟
       （13 式 / 591 篇命中），而扫描跑在 `paper_scan` 后台线程里。
       本函数**只负责起线程**（复用 `start()`，它本身就是后台 + JOB 单例），
       自己立刻返回；与 60 秒一轮的调度循环也互不干扰。
    3. **失败绝不能连累扫描** —— 入库是「锦上添花」，
       扫到了却没入库**必须被看见但不能抛**，
       否则整次扫描被判 failed（而扫描结果其实已落盘、界面正常）。

    ## 去重：`seen` 必须是「历史上已告知过」的 id，**绝不能含本轮目标**

    `run_pull(seen=…)` 的 seen 一路传到
    `skills/arxiv_daily.fetch_new_detailed`，那里是

        known = set(seen or [])          # :493
        if not aid or aid in known:      # :549
            continue                     # ⇒ **跳过**

    ⚠⚠⚠ 2026-10-17 审计实测（`.runtime/audit-collection.md` §2.1）：
    原实现把**本次扫到、正要入库**的 `arxiv_id` 当 seen 传进来
    ⇒ 自动路径**恰好跳过它要入库的那批**：

        seen=[]            → fetched=1 / 入库 1
        seen=["2601.00001"] → fetched=0 / ingest {} / ok=False
                              errors=["一条新论文都没拉到"]

    ⇒ 自动入库**空转**：扫到了也 0 篇入库，JOB 还会被判 error。
    「去重」这个意图是对的，错的是**拿目标当历史**。

    正确语义（本函数）：`seen` = 历史上**确实已告知过用户**的 id，
    由 `_seen_history_excluding()` 从订阅 seen 历史里取，并**减掉本轮目标**
    （`daily_papers.scan_once` 在返回前已把本轮 id 合并进历史 ⇒ 不减就是原 bug）。

    ⚠⚠ 上一版还踩过另一个坑：写成 `start(dict(sub, seen=seen))` —— 塞进
    subscription 里，而 `run_pull` 的 `seen` 是**独立关键字参数**，从头到尾
    没读那个键 ⇒ **去重是假的**。两个方向合起来的教训：
    **既要传对参数，也要传对内容。**
    """
    try:
        if not isinstance(result, dict):
            return {"status": "skipped", "reason": "扫描结果不是 dict"}
        papers = result.get("papers")
        if not isinstance(papers, list) or not papers:
            return {"status": "skipped", "reason": "本次扫描没有新论文"}

        from app.backend.daily_papers import load_subscriptions
        subs = load_subscriptions()
        enabled = [s for s in subs
                   if isinstance(s, dict) and s.get("enabled", True)]
        if not enabled:
            return {"status": "skipped", "reason": "没有启用的订阅"}

        ids = []
        for p in papers:
            if isinstance(p, dict) and p.get("id"):
                ids.append(str(p["id"]).removeprefix("arxiv:"))
        # ⚠⚠⚠ 2026-10-17：**绝不能把 ids 当 seen** —— 它们是本轮要入库的目标，
        #   而 seen 在 fetch_new_detailed 里是「跳过」语义。
        #   正确来源是订阅的 seen 历史（历史上已告知用户的那批），再减掉本轮目标。
        seen = _seen_history_excluding(ids)

        # ⚠⚠⚠ 2026-10-12：改成**一次**起线程、顺序跑完全部订阅。
        #
        # ⚠⚠⚠ 原来这里是 `for sub in enabled: start(sub, seen=seen)`，
        #   而 `start()` 开头 `if JOB.status == "running": return`
        #   （`JOB` 是模块级单例）⇒ **只有第一个订阅真的起了线程**。
        #   实测本机 3 个订阅只有 `steering` 入库，
        #   `controllability` / `agent_rl` **一次都轮不上**。
        #
        # ⚠⚠ 而且原报告把**已启动的那个**也写进了 `skipped`：
        #   `start()` 刚起线程就返回 `JOB.payload()`，那时 `status` 正是
        #   `"running"` ⇒ 「已启动」与「被单例挡住」被混成同一句话，
        #   实测报出 `started=[]` + 三条 skipped，而事实是起了 1 个。
        try:
            r = start_many(enabled, seen=seen)
        except Exception as e:                       # noqa: BLE001
            # ⚠ 起不来要说清楚是**哪个订阅**起不来，别让整批变成一句模糊的错。
            return {"status": "error", "n_papers": len(papers),
                    "started": [], "skipped": ["%s" % e],
                    "reason": "起入库失败 %s: %s" % (type(e).__name__, e)}
        return {"status": "ok" if r.get("started") else "busy",
                "started": r.get("started") or [],
                "skipped": r.get("skipped") or [],
                "n_papers": len(papers)}
    except Exception as e:                           # noqa: BLE001
        logger.warning("扫描后自动入库未能启动：%s: %s", type(e).__name__, e)
        return {"status": "error", "reason": "%s: %s" % (type(e).__name__, e)}


def start_many(subscriptions: Any, *, fulltext_limit: Optional[int] = None,
               embed: Optional[bool] = None, db_path: Optional[str] = None,
               seen: Optional[List[str]] = None) -> Dict[str, Any]:
    """起**一个**后台任务，把多个订阅**顺序**跑完（2026-10-12 新增）。

    ## ⚠⚠⚠ 为什么不能用「循环调 `start()`」

    `JOB` 是模块级**单例**，`start()` 开头就是
    `if JOB.status == "running": return {"status": "running"}`。
    ⇒ 循环里只有**第一个**订阅真的起了线程，其余每次都被自己刚起的那个挡住。

    实测（2026-10-12）本机 3 个启用订阅
    （`steering` / `controllability` / `agent_rl`）⇒ **只有 `steering` 入库**，
    另两个方向**一次都轮不上**。与 `queries_from_library` 那个
    「按篇数取前 N ⇒ 永久饿死」同族，区别是**这条是产品里每天真跑的那条**。

    ⚠ 顺序而不是并发：全文限速 3 秒/篇（实测一轮 19.5 分钟），
      并发只会互相拖慢并把限速打乱。

    返回 `{"status": "started", "started": [名字…], "skipped": []}`，
    **已启动的名字必须如实列出来** —— 原来「已启动」与「被单例挡住」
    被混进同一个 `skipped`，报告因此说「0 个启动、3 个跳过」而事实是 1 个启动。
    """
    subs = [s for s in (subscriptions or []) if isinstance(s, dict)]
    if not subs:
        return {"status": "skipped", "reason": "没有可跑的订阅",
                "started": [], "skipped": []}
    names = [str(s.get("name") or "?") for s in subs]
    with JOB.lock:
        if JOB.status == "running":
            return {"status": "running",
                    "reason": "已有一个拉取任务在跑（等它结束或先取消）",
                    "started": [], "skipped": names}
        # 可重入锁让检查、重置与线程启动成为同一个临界区。
        JOB.reset(" → ".join(names))
        try:
            threading.Thread(target=_run, kwargs={
                "subscriptions": subs,
                "fulltext_limit": fulltext_limit,
                "embed": embed,
                "db_path": db_path or _papers_db(),
                "seen": seen,
            }, daemon=True).start()
        except Exception as exc:
            JOB.status = "error"
            JOB.error = f"{type(exc).__name__}: {exc}"
            JOB.finished_at = time.time()
            JOB.current = ""
            return {"status": "error",
                    "reason": f"启动后台拉取线程失败：{type(exc).__name__}: {exc}",
                    "started": [], "skipped": names}
    return {"status": "started", "started": names, "skipped": []}


def start(subscription: Dict[str, Any], *, fulltext_limit: Optional[int] = None,
          embed: Optional[bool] = None, db_path: Optional[str] = None,
          seen: Optional[List[str]] = None) -> Dict[str, Any]:
    """起一个后台拉取任务。同一时刻只允许一个。

    ⚠ 单订阅就是 `start_many([sub])` 的特例 —— 契约保持不变：
      起成功返回 `JOB.payload()`（进度），被挡时返回带 `reason` 的字典
      （`tests/app/test_arxiv_pull_api_truth.py::test_同一个任务不允许并发`）。
    """
    out = start_many([subscription], fulltext_limit=fulltext_limit,
                     embed=embed, db_path=db_path, seen=seen)
    return JOB.payload() if out.get("status") == "started" else out


# ── HTTP ─────────────────────────────────────────────────────

def _validate_http_path(raw: Any, *, allowed_suffixes: Tuple[str, ...],
                        field_name: str) -> Tuple[Optional[str], Optional[str]]:
    """HTTP 路径必须落在应用数据目录内，解析符号链接后再检查边界。"""
    if (not isinstance(raw, str) or "\x00" in raw
            or ".." in raw.replace("\\", "/").split("/")):
        return None, f"{field_name} 路径无效"
    try:
        resolved = Path(raw).expanduser().resolve()
        roots = {Path(data_root()).resolve(), Path(_papers_db()).resolve().parent}
    except (OSError, RuntimeError, ValueError):
        return None, f"{field_name} 路径无效"
    if (resolved.suffix.lower() not in allowed_suffixes
            or resolved.is_dir()
            or not any(resolved != root and resolved.is_relative_to(root)
                       for root in roots)):
        return None, f"{field_name} 必须是应用数据目录内的合法文件路径"
    return str(resolved), None


def _resolve_http_path(raw: Any, *, allowed_suffixes: Tuple[str, ...],
                       field_name: str) -> str:
    resolved, err = _validate_http_path(raw, allowed_suffixes=allowed_suffixes, field_name=field_name)
    if err is not None or resolved is None:
        raise ValueError(err or f"{field_name} 路径无效")
    return resolved


def register_arxiv_pull_routes(app) -> None:
    """挂载「拉取 arXiv 论文进库」相关端点。"""

    from fastapi import Depends
    from app.backend.security import require_local_origin

    @app.get("/api/arxiv/pull/status")
    async def pull_status():
        """当前拉取任务的进度。

        ⚠ `status: idle` 与 `status: done + ingested 0` 在界面上必须不同：
        前者是「还没拉过」，后者是「拉过了但一篇都没入库」。

        ⚠⚠ **另带 `last_run`：上一次**已结束**的拉取（2026-10-21 补）。

        `JOB` 是模块级单例、状态只在**进程内存**里 ⇒ 应用一重启，
        上面那句 `idle` 就会把「明明昨天入库了 20 篇」说成「从来没有拉取过」。
        ⇒ 终态落进**既有的那个状态文件**（`arxiv_pull_state.json`，
        夜间任务也在写它 ⇒ 一个文件一个真相），这里把它读回来：

        | `last_run_state` | 含义 | 界面能说什么 |
        |---|---|---|
        | `ok` | 读到了 | 「上次拉取…」 |
        | `missing` | 文件不存在 | 「还没有拉取过」 |
        | `unreadable` | 有但读不出来 | 「读不出来」——**不能说「还没有拉取过」** |

        ⚠ `last_run` 是**附加**信息，不顶掉顶层字段的语义：
          顶层仍是**当前**这一次的进度（正在跑就是 running），
          `last_run` 永远是**上一次已结束**的那次（不把正在跑的这次当上次）。
        ⚠ `last_run` 里那套字段是**映射过**的（`_last_run_view`）
          —— 状态文件原样塞给前端的话，前端就得知道两套键名。
        """
        return await asyncio.to_thread(_collect_status_payload)

    def _collect_status_payload():
        out = JOB.payload()
        record, state, reason = load_state()
        # ⚠ 状态文件里那套键是**夜间任务的契约** ⇒ 这里**显式映射**，
        #   ⛔ 不把原始 dict 塞给前端（前端会知道两套键名，两套各自会漂）。
        # ⚠⚠ 传入**当前这个库**的路径 ⇒ `_last_run_view` 才能判断
        #   「这份记录说的是不是这个库」（共享状态文件 ⇒ 可能不是）。
        try:
            from app.backend.library import db_path as _papers_db_path
            _cur_db = str(_papers_db_path())
        except Exception as e:                          # noqa: BLE001
            _cur_db = ""
            # ⚠⚠ 2026-10-22 修：这里原来写的是 `_log.warning(...)`
            #   ⇒ 而**本文件从未定义 `_log`**（本文件的 logger 叫 `logger`，见 :55）
            #   ⇒ ⇒ **异常处理器自己会崩**（NameError）⇒ 真实原因被掩盖
            #   ⇒ ⇒ 这是「lint 从来没跑过」才留到今天的那一类。
            logger.warning("取当前论文库路径失败：%s: %s", type(e).__name__, e)
        out["last_run"] = (_last_run_view(record, _cur_db, _library_paper_count())
                           if record else None)
        out["last_run_state"] = state
        if reason:
            out["last_run_error"] = reason
        return out

    @app.post("/api/arxiv/pull/start", dependencies=[Depends(require_local_origin)])
    async def pull_start(body: dict):
        """按订阅名启动一次拉取。

        body: `{"name": "订阅名", "fulltext_limit": 5, "embed": true|false}`
        `embed` 缺省时按嵌入后端可达性自动决定；报告里会写明本轮是否算了向量。

        ⚠ 同步跑会超时（实测 23.3s/篇），所以一律后台线程 + `/status` 查进度。
        """
        from app.backend import daily_papers

        body = body or {}
        name = str(body.get("name") or "").strip()
        if not name:
            return {"status": "error", "reason": "缺少订阅名 name"}

        paths = {}
        for field, suffixes in (("db_path", (".db", ".sqlite", ".sqlite3")),
                                ("config_path", (".json",))):
            raw_path = body.get(field)
            if raw_path not in (None, ""):
                resolved, err = _validate_http_path(
                    raw_path, allowed_suffixes=suffixes, field_name=field)
                if err is not None or resolved is None:
                    return {"status": "error", "reason": err}
                paths[field] = resolved

        limit = body.get("fulltext_limit")
        if limit == "":
            limit = None
        if limit is not None and (isinstance(limit, bool)
                                  or not isinstance(limit, int) or limit < 0):
            return {"status": "error", "reason": "fulltext_limit 必须是非负整数"}

        subs = daily_papers.load_subscriptions(paths.get("config_path"))
        hit = next((s for s in subs if s.get("name") == name), None)
        if hit is None:
            # ⚠ 不静默造一个订阅：用户订的是什么就拉什么
            return {"status": "error",
                    "reason": "没有名为「%s」的订阅。当前订阅：%s" % (
                        name, "、".join(s.get("name", "?") for s in subs) or "（无）")}

        db_path = paths.get("db_path")

        # embed 缺省 = None ⇒ 按嵌入后端可达性自动决定（见 _embed_decision）；
        # 显式 true/false 仍尊重调用方。
        return start(hit, fulltext_limit=limit,
                     embed=(body or {}).get("embed"),
                     db_path=db_path)

    @app.post("/api/arxiv/pull/cancel", dependencies=[Depends(require_local_origin)])
    async def pull_cancel():
        """请求取消当前任务。

        ⚠ 取消**只在下一次下载之间生效**（arXiv 限速 3s/篇，
        单篇下载本身是阻塞的）。所以这里是「请求取消」而不是「已取消」。
        """
        ok = JOB.cancel()
        return {"status": "ok" if ok else "error",
                "reason": "" if ok else "当前没有在跑的任务"}
