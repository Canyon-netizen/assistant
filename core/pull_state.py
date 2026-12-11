# -*- coding: utf-8 -*-
"""拉取状态文件（`arxiv_pull_state.json`）的**判据唯一一份**。

## 为什么要有这个模块（2026-10-21 实测）

⚠⚠ **同一个状态文件有三个消费方，而它们对「这份记录说的是哪个库」的处理
   三样都不一样**：

| 消费方 | 位置 | 库对不上时怎么办 |
|---|---|---|
| **调度**（该不该跑） | `scripts/papers/arxiv_pull.py::_due_verdict` | ✅ **当该跑**（`other_db`） |
| **面板 ③**（上次拉取） | `app/backend/arxiv_pull_api.py::_last_run_view` | ❌ **照报**（把别的库的运行说成这个库的） |
| **体检**（日更跑没跑） | `scripts/papers/doctor_papers.py::_pull_state` | ❌ **不查** |

⇒ 2026-10-07 那次已经踩死过一回（`scripts/papers/arxiv_pull.py` 的 `_due` docstring
   记着）：拿一个一次性副本库跑试跑，状态落到了**默认的**状态文件里
⇒ **只修了调度那一侧**（`_due_verdict` 开始只认 `db` 相符的记录）
⇒ **展示层与体检层没跟上** ⇒ 同一个坑还在那儿。

### 实测到的活证据（2026-10-21）

生产状态文件 `memory_store/arxiv_pull_state.json` 记着：

    last_new: 59 · db: /Users/zr/assistant/memory_store/papers.db
    last_run: 2026-10-21 17:30:37 · last_result: ok
    last_fulltext: {attempted: 59, downloaded: 0, cached: 0, failed: 59}
    last_errors: 10 条全是「缺 PyMuPDF」

而那 59 篇（`2610.28628v1` / `2610.28610v1` / …）的 `added_at`
**全部是 2026-10-21 17:30:37**（与状态写的同一刻），
它们现在在 `.cache/fake-db-bak/papers.db`（59 篇 / 77 块），
而**状态记的那个路径 `/Users/zr/assistant/memory_store/papers.db` 现在根本不存在**
（`memory_store/` 里只剩状态文件 + 空目录）。

⇒ 时间线（三个独立的时刻互相咬合）：

    17:17:10  那个库被创建（`.cache/fake-db-bak/papers.db` 的诞生时间）
    17:18:11  `memory_store/papers/` 诞生 ⇒ 那是那轮的**全文根**
              （`_fulltext_root` = `db_path.parent / "papers"`）
              ⇒ ⇒ **那轮的 `db_path` 就在 `memory_store/`**
    17:30:37  59 行入库 + 状态写入（`added_at` 与 `last_run` 同一刻）

⇒ ⇒ **跑的时候库在 `memory_store/papers.db`，跑完之后它被搬走了**
（诞生时间 17:17:10 早于入库时刻 ⇒ 是同一批数据被搬，不是两批）。

⇒ ⇒ **面板 ③ 当时说「上次拉取：入库 59 篇」**，
    而那 59 篇**现在不在它说的那个库里**，且**它说的那个库现在压根不存在**。

⚠⚠ **这正是「路径对得上也会说谎」的那一档**：
   只比路径（`same_db`）⇒ `state.db` 与 `current_db_path()` **完全一致** ⇒ 判绿
   ⇒ ⇒ **光比路径抓不到这一次** ⇒ 必须再加一维：**那个库现在还在不在**。

## 本模块的四条判据

1. `same_db(a, b)` —— 两个路径是不是**同一个库**（`realpath` 比较 ⇒
   软链接算同一个；`a`/`b` 任一为空 ⇒ **不算同一个**）
2. `binding(st, current_db)` —— 这份状态说的是不是 `current_db` 这个库、
   **且那个库现在还在不在**（四种判决，见下）
3. `body_split(st)` —— 「有全文的篇数 / 只有摘要的篇数」
4. `current_db_path()` —— **当前这个库**是哪个（全仓唯一一份口径）

⚠⚠ **第 3 条为什么要有两种来源**（这是 2026-10-21 第十五轮留下的一个洞）：

    两个拉取入口都按入库回执写 `last_body_split`。
    旧夜间状态可能只有 `last_fulltext`，记录下载而非成功索引。

⇒ 面板回落读夜间任务写的那份状态时，**只有 `last_fulltext`** ⇒
   原来**直接不给拆分** ⇒ 界面只能说「入库 59 篇」，**说不出其中几篇有正文**
⇒ ⇒ 而「有全文 / 只有摘要」正是界面四件事第 ① 件要的那一档。

⚖ 兜底口径：`有全文 = downloaded + cached`（新下的 + 命中本地缓存的）；
      `只有摘要 = 入库篇数 − 有全文`。
⚠ `last_fulltext` 为**空 dict 或缺失** ⇒ **这条腿压根没跑**
  （`--no-fulltext` / 一篇都没拉到）⇒ ⇒ 返回 `None`，
  ⛔ **不许折成 0**（「没跑」与「跑了但全失败」是两件事）。
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

#: 状态文件名（数据根下）
STATE_NAME = "arxiv_pull_state.json"

#: 全文腿那四个数（`last_fulltext` 的形状）
FULLTEXT_KEYS = ("attempted", "downloaded", "cached", "failed")


def current_db_path() -> str:
    """**当前这个库**是哪个 —— 与产品面板同一套口径。

    ⚖ 口径：`PAPERS_DB` 环境变量 > 数据根下的 `papers.db`
    （= `app/backend/library.py::db_path()` 原来的规则）。
    ⚠⚠ **这条规则全仓只有这一份**（2026-10-21 第十七轮）：
    原本 `app/backend/library.py` 自己写了一份、`scripts/papers/doctor_papers.py`
    又按 `core.paths` 推了一份 ⇒ **面板看的库与体检看的库可能不是同一个**
    ⇒ ⇒ 现在两边都走这里。
    """
    env = os.environ.get("PAPERS_DB")
    if env:
        return str(Path(env).expanduser().absolute())
    from core.paths import data_path
    return str(data_path("papers.db").absolute())


def same_db(a: str, b: str) -> bool:
    """两个库路径说的是不是**同一个库**。

    ⚖ 用 `realpath` 比较 ⇒ **软链接算同一个**（`/data/...` 与 `/home/...`
    指向同一个库时不算「另一个库」）。
    ⚠ 任一为空 ⇒ **不算同一个** —— 「不知道是哪个库」与「是同一个库」
    是两件事（`_due_verdict` 2026-10-07 踩死过：把「不知道」当成「同一个」
    ⇒ 真夜间任务被静默跳过 20 小时）。
    """
    if not a or not b:
        return False
    try:
        return os.path.realpath(str(a)) == os.path.realpath(str(b))
    except OSError:                                  # pragma: no cover - 极端路径
        return str(a) == str(b)


def state_db(st: Optional[Dict[str, Any]]) -> str:
    """这份状态记的「那次拉取写的是哪个库」。"""
    return str((st or {}).get("db") or "")


def matches_db(st: Optional[Dict[str, Any]], db_path: str) -> Optional[bool]:
    """这份状态描述的是不是 `db_path` 这个库 —— **三态**，不是布尔。

    | 状态里的 `db` | 含义 | 返回 |
    |---|---|---|
    | 缺 / 空 | **不知道**那次是哪个库 | `None` |
    | 与目标同一个 | 同一个库 | `True` |
    | 与目标不同 | **另一个库** | `False` |

    ⚠⚠ **「不知道」⛔ 不许报成 `False`**（「另一个库」是一个**关于事实的断言**）：
      报成 `False` ⇒ 体检会把「从来没成功过」说成「说的是另一个库」
      ⇒ ⇒ 那是**编造**了一个事实（既有判据
      `tests/scripts/test_parse_coverage_report.py::test_从没成功过必须说从没成功过`
      当场变红）。

    ⚠⚠ **只判「是不是同一个」，不判「那个库还在不在」** ——
      只判这一维会**漏掉实测那一次**（状态记的路径与当前路径完全一致，
      但那个库已经被搬走 ⇒ 那 59 篇现在不在库里）。
      ⇒ 要完整判决请用 `binding()`。
    """
    rec = state_db(st)
    if not rec or not str(db_path or ""):
        return None
    return same_db(rec, str(db_path))


# ── 状态与「当前这个库」的绑定：四种判决 ───────────────────────────
#: 状态记的就是当前这个库，且那个库**还在**
BINDING_OK = "ok"
#: 状态记的是**另一个库**
BINDING_OTHER = "other_db"
#: 状态记的是当前这个库，但那个路径**现在不存在**
BINDING_MISSING = "missing_db"
#: 状态**没记**是哪个库（「不知道」≠「是另一个」）
BINDING_UNKNOWN = "unknown_db"


def db_exists(path: str) -> bool:
    """那个库还在不在（磁盘上有没有这个东西）。"""
    if not path:
        return False
    try:
        return os.path.exists(str(path))
    except OSError:                                      # pragma: no cover - 极端路径
        return False


def binding(st: Optional[Dict[str, Any]], current_db: str) -> Dict[str, Any]:
    """**这份状态说的是不是当前这个库，而且那个库现在还在不在。**

    ⚖ 四种判决（`verdict`）：

    | 判决 | 含义 | 界面该怎么说 |
    |---|---|---|
    | `ok` | 记的就是当前这个库，且它还在 | 正常，不用多嘴 |
    | `other_db` | 记的是**另一个库** | 「这条记录说的是另一个库」 |
    | `missing_db` | 记的是当前这个库，但**那个路径现在不存在** | 「它说的那个库现在不在了」 |
    | `unknown_db` | **没记**是哪个库 | 「这条记录没说是哪个库」 |

    ⚠⚠ **为什么 `missing_db` 必须是单独一档**（2026-10-21 实测）：
      只比路径时，实测那次的状态是**判绿**的
      （`state.db` 与 `current_db_path()` 逐字相同）
      ⇒ 但那个库**已经被搬走** ⇒ 面板当时说「入库 59 篇」，
      而那 59 篇现在不在任何库里。
      ⇒ **路径对得上 ≠ 那条记录还在说这个库的真话。**

    ⚠ `same` / `exists` 都可能是 `None`（「不知道」）⇒
      ⛔ **不许把「不知道」折成 `False`**（「没记」与「另一个」是两件事）。
    """
    rec = state_db(st)
    cur = str(current_db or "")
    out: Dict[str, Any] = {
        "recorded": rec,
        "current": cur,
        "same": None,
        "exists": None,
        "verdict": BINDING_UNKNOWN,
        "reason": "",
    }
    if not rec:
        out["reason"] = "状态里没记是哪个库 ⇒ 那次入库在当前库里无法核实"
        return out
    out["same"] = same_db(rec, cur)
    out["exists"] = db_exists(rec)
    if not out["same"]:
        out["verdict"] = BINDING_OTHER
        out["reason"] = "这条记录说的是另一个库（%s）⇒ 它说的不是当前这个库的入库" % rec
    elif not out["exists"]:
        out["verdict"] = BINDING_MISSING
        out["reason"] = ("这条记录指向的库现在不存在（%s）⇒ 那次入库的论文"
                         "无法在当前库里核实" % rec)
    else:
        out["verdict"] = BINDING_OK
        out["reason"] = "这条记录说的就是当前这个库（%s）" % rec
    return out


#: 内容核对：状态说入库 N 篇，库里却**一篇都没有**
CONTENT_CONTRADICTION = "contradiction"
#: 内容核对：一致（库里篇数 ≥ 状态说的篇数）
CONTENT_CONSISTENT = "consistent"


def content_check(st: Optional[Dict[str, Any]],
                  paper_count: Optional[int]) -> Optional[Dict[str, Any]]:
    """状态说入库 N 篇 ⇒ **当前这个库里真的有吗**？

    ## ⚠⚠ 为什么需要这一维（存在性检查**不够**，实测撞出来的）

    `binding` 的 `missing_db` 那一档依赖「那个路径现在在不在」
    ⇒ 但**体检自己会把它建出来**：`sqlite3.connect(path)` 对不存在的路径
    会**新建一个空库** ⇒ 体检跑一次 ⇒ 路径就「存在」了
    ⇒ ⇒ **存在性会被自己的副作用洗白**（实测：体检跑之前
    `memory_store/papers.db` 压根不存在，跑完就多了一个 0.1 MB 的空库）。

    ⇒ ⇒ 「那个库不在了」这件事**不能靠存在性判** ⇒ 改成问一个**不会被副作用改掉**的问题：
    **「状态说入库 N 篇，这个库里到底有几篇？」**

    ## ⚖ 只在**能证伪**的情形下给结论

    | 状态说的 | 库里实际 | 结论 |
    |---|---|---|
    | N > 0 | **0 篇** | ⚠ `contradiction`（**这次入库不在这个库里**） |
    | N > 0 | ≥ N 篇 | `consistent`（不排除有更早/更晚的库） |
    | N > 0 | 0 < 篇数 < N | ⛔ **给不出结论**（`None`）—— 那个库可能是重建过的，\n      说「不一致」是**过度断言** |
    | N = 0 / 没说 | 任意 | ⛔ **给不出结论**（`None`） |
    | 读不出篇数 | — | ⛔ **给不出结论**（`None`，「不知道」⛔ 不许折成 0） |

    ⚠⚠ **「读不出来」⛔ 不许折成「0 篇」** —— 那是本仓反复治的那族病
      （把「不知道」写成「好/零」）。
    """
    if paper_count is None:
        return None
    claimed = (st or {}).get("last_new")
    try:
        claimed = int(claimed)
    except (TypeError, ValueError):
        return None
    if claimed <= 0:
        return None
    actual = int(paper_count)
    if actual == 0:
        return {
            "verdict": CONTENT_CONTRADICTION,
            "claimed": claimed,
            "actual": actual,
            "reason": ("state 说入库 %d 篇，但当前这个库里**一篇都没有** ⇒ "
                       "那次入库的论文不在这个库里" % claimed),
        }
    if actual >= claimed:
        return {"verdict": CONTENT_CONSISTENT, "claimed": claimed, "actual": actual}
    return None


def fulltext_leg(st: Optional[Dict[str, Any]]) -> Optional[Dict[str, int]]:
    """全文腿的观测（`attempted` / `downloaded` / `cached` / `failed`）。

    ⚠ 返回 `None` = **这条腿压根没跑** ⇒ ⛔ 不许折成 0
    （「没跑」与「跑了但全失败」是两件事，折成 0 就把「没跑」说成「跑了但全失败」）。
    """
    ft = (st or {}).get("last_fulltext")
    if not isinstance(ft, dict) or not ft:
        return None
    return {k: int(ft.get(k) or 0) for k in FULLTEXT_KEYS}


def record_ingest_content(content: Dict[str, str], ingest: Dict[str, Any]) -> None:
    """按写入回执记录新增论文，后续订阅可更新这些论文的正文档。"""
    indexed = ingest.get("indexed_content") or {}
    added = set(ingest.get("added_ids") or [])
    for paper_id, kind in indexed.items():
        if paper_id in added or paper_id in content:
            content[paper_id] = kind


def summarize_ingest_content(content: Dict[str, str], total: int) -> Optional[Dict[str, int]]:
    """统计新增论文的已索引内容。缺少回执时不推测。"""
    if len(content) != total:
        return None
    split = {"with_fulltext": 0, "abstract_only": 0, "metadata_only": 0}
    for kind in content.values():
        key = "with_fulltext" if kind == "fulltext" else kind
        if key not in split:
            return None
        split[key] += 1
    if not split["metadata_only"]:
        del split["metadata_only"]
    return split


def body_split(st: Optional[Dict[str, Any]]) -> Optional[Tuple[int, int]]:
    """读取已记录的正文与摘要篇数，并兼容早期的下载统计。"""
    st = st or {}
    total = st.get("last_new")
    if "last_body_split" in st:
        split = st["last_body_split"]
        if not isinstance(split, dict):
            return None
        full, abstract = split.get("with_fulltext"), split.get("abstract_only")
        metadata = split.get("metadata_only", 0)
        counts = (full, abstract, metadata)
        if any(type(count) is not int or count < 0 for count in counts):
            return None
        if total is not None and (type(total) is not int or sum(counts) != total):
            return None
        return full, abstract

    ft = fulltext_leg(st)
    if ft is None or type(total) is not int or total < 0:
        return None
    full = ft["downloaded"] + ft["cached"]
    return (full, total - full) if 0 <= full <= total else None
