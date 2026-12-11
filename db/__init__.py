"""db — 论文库 SQLite 层。

用法：
    from db import connect
    conn = connect()
"""
from __future__ import annotations

import os
import sqlite3
import threading
from pathlib import Path
from typing import Optional, Set, Tuple

# ⚠ 2026-10-01 修：原来只认 PAPERS_DB，且默认值 `memory_store/papers.db`
# 是**当前工作目录**下的相对路径。设了 ASSISTANT_DATA_DIR 时，
# connect() 无参调用照样读写 <cwd>/memory_store/papers.db ——
# 而 paper_indexer / core.app 走 data_path()，两边分家。
# 现在的优先级：显式传入 > PAPERS_DB > core.paths.data_path("papers.db")
from core.paths import data_path  # noqa: E402  (core.paths 只依赖标准库，无循环)

# ⚠⚠ 2026-10-20：`chunks_fts` 现在有两种**形状**（普通 / external content），
# 取列的方式不一样（external content 没有 `chunk_id` 列）⇒ 统一走这个助手。
# ⚠⚠ **external content 形状下「索引里有哪几条」只能问 `chunks_fts_docsize`** ——
# `SELECT rowid FROM chunks_fts` 在那种形状下返回的是**内容表**的 rowid
# ⇒ 拿它算孤儿/幽灵会**双双恒返回 0**（守卫变摆设，2026-10-20 实测复现）。
# ⚠ `db.fts_shape` 只依赖标准库（`indexer.search` 是**函数内**延迟导入）
# ⇒ 这里顶层导入不会成环。
from db.fts_shape import fts_index_count, fts_indexed_ids  # noqa: E402
_DEFAULT_DB = os.environ.get("PAPERS_DB") or str(data_path("papers.db"))
_SCHEMA = Path(__file__).parent / "schema.sql"


# ⚠⚠⚠ 等锁时长（毫秒）。**改这一个数就够了**（2026-11 实测后补记）。
#
# ## 为什么必须有
#
# 本函数是**全项目共用的中心连接入口**：
#   夜间任务 `scripts/papers/arxiv_pull.py` · `db/arxiv_source.py`（arXiv 入库）
#   · `db/indexer/incremental.py`（增量入库）· 全部测试夹具 · 几乎所有别处。
#
# ⚠ 它原来**只有 Python 默认的 `timeout=5.0`（= busy_timeout 5000ms）**，
# 而已实测的三条正好把它打穿：
#   ① ⚠⚠⚴ **2026-10-18 更正**：这一条原来写的是
#      「真库 `PRAGMA journal_mode` = **delete，不是 WAL**
#        ⇒ 写者拿**排他锁**，真的挡读者（WAL 下读者不受影响，这是分水岭）」。
#      **那句说错了。** 当天实测 `PRAGMA journal_mode` 返回 **`wal`**
#      （2026-10-12 在 `scripts/papers/backfill_proceedings.py` 与
#      `scripts/papers/backfill_embeddings.py` 已订正过同样一句，**本文件漏了**）。
#      ⇒ **「读者被写者挡住」这个机制在 WAL 下不成立**；
#      ⚖ 但 `busy_timeout` **仍然要留** —— WAL 只放开「读 vs 写」，
#      ⚖ **写 vs 写照样互斥**（本项目与两个 backfill 脚本同库同写就是这一种）。
#   ② `scripts/papers/backfill_proceedings.py` 的 `COMMIT_EVERY = 20` + 0.9 秒/篇
#      ⇒ 每个写事务持锁 **~18 秒**。
#   ③ 默认 5 秒 < 18 秒 ⇒ **间歇性** `database is locked`
#      （实测 `doctor.check()` 60 次失败 5 次 = 8.3% —— 不是每次都犯，
#      所以它在测试里表现为「单跑绿、跟整目录跑红」）。
#
# ## 为什么是 60 秒而不是实测的 18 秒
#
# 持锁时长 = `COMMIT_EVERY × 每篇耗时`，而每篇耗时**随网络抖动**。
# 按实测值设阈值 = 把阈值钉在一个会漂的量上。
#
# ⚠⚠ **代价**：两个写者相撞时，现在会**等最多 60 秒**才报错，
# 而不是立刻报错。对夜间无人值守任务，这是想要的
# （宁可多等，也不要整轮任务崩掉）；但**别把它调得更大**。
_BUSY_TIMEOUT_MS = 60_000
_INIT_LOCK = threading.Lock()
_INITIALIZED_DBS: Set[Tuple[str, int, int]] = set()


def _schema_ver() -> int:
    try:
        return int(_SCHEMA.stat().st_mtime_ns)
    except OSError:
        return 0


def _reset_init_cache() -> None:
    """测试钩子：清空进程级 schema 初始化缓存。"""
    with _INIT_LOCK:
        _INITIALIZED_DBS.clear()


def _resolve_default_db() -> str:
    """运行期动态解析默认论文库路径：`PAPERS_DB` > `data_path("papers.db")`。"""
    return os.environ.get("PAPERS_DB") or str(data_path("papers.db"))


def existing_database_uri(path: str | Path) -> str:
    """以读写模式打开已有文件。SQLite 可以打开 WAL，但不会创建缺失的主库。"""
    return Path(path).resolve().as_uri() + "?mode=rw"


def connect(db_path: Optional[str] = None, ensure_schema: bool = True, *,
            require_existing: bool = False) -> sqlite3.Connection:
    """连接论文库。require_existing=True 时禁止创建新库文件。

    ⚠ 一定带 `PRAGMA busy_timeout`：真库实测是 **WAL**（`journal_mode=wal`），
    ⚖ 所以**读者不会被写者挡住**；但**写 vs 写照样互斥**，
    而长回填的写事务能持锁 ~18 秒 ——
    靠 Python 默认的 5 秒等不住，见上面 `_BUSY_TIMEOUT_MS` 的说明。

    `db_path=None` 时在调用期动态解析 `PAPERS_DB` / `data_path("papers.db")`，
    不再把默认参数固化在模块 import 时刻；对同一进程内已初始化过的库文件
    用 `(realpath, st_ino, schema_ver)` 缓存跳过重复 `executescript(schema.sql)`。
    """
    resolved = _resolve_default_db() if db_path is None else str(db_path)
    is_special = resolved == ":memory:" or resolved.startswith("file:")
    if is_special and require_existing:
        raise ValueError("require_existing 需要本地数据库文件路径")
    pre_key: Optional[Tuple[str, int, int]] = None
    schema_ver = _schema_ver() if ensure_schema else 0
    if not is_special:
        if not require_existing:
            Path(resolved).parent.mkdir(parents=True, exist_ok=True)
        if ensure_schema:
            try:
                st = os.stat(resolved)
                if st.st_size > 0:
                    pre_key = (os.path.realpath(resolved), int(st.st_ino), schema_ver)
            except OSError:
                pre_key = None

    target = existing_database_uri(resolved) if require_existing else resolved
    conn = sqlite3.connect(target, timeout=_BUSY_TIMEOUT_MS / 1000.0, uri=require_existing)
    try:
        conn.execute("PRAGMA busy_timeout = %d" % _BUSY_TIMEOUT_MS)
        conn.execute("PRAGMA foreign_keys = ON")
        if ensure_schema:
            already_init = False
            if pre_key is not None:
                with _INIT_LOCK:
                    already_init = pre_key in _INITIALIZED_DBS
            if not already_init:
                conn.executescript(_SCHEMA.read_text(encoding="utf-8"))
                if not is_special:
                    try:
                        st_after = os.stat(resolved)
                        if st_after.st_size > 0:
                            key = (os.path.realpath(resolved), int(st_after.st_ino), schema_ver)
                            with _INIT_LOCK:
                                _INITIALIZED_DBS.add(key)
                    except OSError:
                        pass
    except Exception:
        conn.close()
        raise
    return conn


def fts_orphan_count(conn: sqlite3.Connection) -> int:
    """有多少个 chunk 在 `chunks_fts` 里**没有**对应的行（应为 0）。

    ## 为什么不能写成一条 SQL

    ⚠ 2026-10-02 实测踩死过一次。直觉写法是：

        SELECT COUNT(*) FROM chunks c
        LEFT JOIN chunks_fts f ON f.chunk_id = c.id
        WHERE f.chunk_id IS NULL

    `chunks_fts` 是 FTS5 **虚表**，而 `chunk_id` 那一列声明成 `UNINDEXED` ——
    虚表没有可供索引查找的 B 树，于是这个 JOIN 对 `chunks` 的**每一行**
    都要把整个 FTS 索引扫一遍 ⇒ O(n²)。

    实测（全文回填后的真实库，51124 块）：这条 SQL 跑 280 秒没出来，
    命令被超时杀掉。**当时误判成「写入卡住了」，实际写入早已提交完成**
    —— 挂住的是紧随其后的自检。差一步就把一次成功的回填当成失败。

    换过的写法也都不行（同样在 51124 行上实测）：

        ... WHERE id NOT IN (SELECT chunk_id FROM chunks_fts)     # 同样挂
        ... WHERE NOT EXISTS (SELECT 1 FROM chunks_fts f
                              WHERE f.chunk_id = c.id)              # 同样挂

    SQLite 对虚表选择了逐行重扫，而不是把子查询物化一次。

    ## 实际做法：两列各读一次，在 Python 里比对

    实测耗时（同一份 51124 块的库）：

        SELECT COUNT(*) FROM chunks_fts        0.00s
        SELECT chunk_id FROM chunks_fts        0.04s
        SELECT id FROM chunks                  0.01s
        集合比对                                ~0.00s
        ─────────────────────────────────────────────
        原来那条 LEFT JOIN                     >280s（未完成）

    O(n) 且秒级。代价是要把两列读进内存（5 万个 int 约几 MB，
    比虚拟库大到不合适的规模时该另说）。

    ⚠⚠ 2026-10-20：取列的**方式**要按 `chunks_fts` 的**形状**走
    —— external content 形状下**没有 `chunk_id` 列**
    （正文与列值都从 `chunks` 取）⇒ 走 `fts_indexed_ids()`。

    ⚖⚖ 而 `fts_indexed_ids()` 在 external 形状下问的是
    **`chunks_fts_docsize`**（索引自己的账本），**不是** `SELECT rowid FROM
    chunks_fts`（那是内容表）⇒ 这个函数在两种形状下都真的在数「漏索引的块」。
    """
    fts_ids = fts_indexed_ids(conn)
    return sum(1 for (cid,) in conn.execute("SELECT id FROM chunks")
               if cid not in fts_ids)


def fts_ghost_count(conn: sqlite3.Connection) -> int:
    """有多少条 FTS 行指向**不存在**的 chunk（反向孤儿，应为 0）。

    与 `fts_orphan_count` 是两个方向，不能互相替代：
    前者漏索引（块搜不到），后者是脏行（搜到但取不回正文）。

    ⚠⚠ 2026-10-20：同 `fts_orphan_count`，取列按形状走
    （external content 形状下没有 `chunk_id` 列），
    且在 external 形状下问 `chunks_fts_docsize` ⇒ 索引残骸**看得见**。
    """
    chunk_ids = {int(row[0]) for row in conn.execute("SELECT id FROM chunks")}
    return sum(1 for cid in fts_indexed_ids(conn) if cid not in chunk_ids)
