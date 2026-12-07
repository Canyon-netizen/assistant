# -*- coding: utf-8 -*-
"""`db.connect()` 必须**会等锁** —— 它是全项目共用的入口（2026-10-11）。

## 为什么这一处比前面修的五处都靠上

前面修的都是**脚本各自的连接**（`doctor_papers.py` / `score_papers.py` /
`probe_vector_leg.py` / `rebuild_sections.py` / `backfill_embeddings.py`）。
而 `db.connect()` 是**中心连接函数**：

    from db import connect   ← 夜间任务 arxiv_pull.py
                            ← db/arxiv_source.py（arXiv 入库那条）
                            ← db/indexer/incremental.py（增量入库那条）
                            ← 全部测试夹具
                            ← 几乎所有别处

⚠⚠ 它原来**只有 Python 默认的 `timeout=5.0`（= busy_timeout 5000ms）**，
而已实测的三条里正好有一条把它打穿：

1. ⚠⚠⚴ **2026-10-18 更正**：这条原来写的是
   「真库 `PRAGMA journal_mode` = **delete，不是 WAL** ⇒ 写者拿排他锁，
   **真的挡读者**」。**那句说错了** —— 当天实测返回 **`wal`**
   （`db/__init__.py` / `scripts/papers/doctor_papers.py` 的同类说法已先后订正，
   **本文件漏了**）⇒ **读者被写者挡住这个机制在 WAL 下不成立**。
   ⚖ 留 `busy_timeout` 的理由随之改成：**写 vs 写照样互斥**（WAL 只放开读 vs 写），
   ⚖ 而第 2 条那个 ~18 秒的写事务正是写者 ⇒ 默认 5 秒照样等不住。
   ⚗⚠ **本文件下面那个夹具仍显式设 `journal_mode=delete`**，⛔ 那是**刻意**的：
   ⚖ 它是唯一能复现「读者被写者挡住」的日志模式，
   ⚖ 而真库是 WAL ⇒ 不落回 delete 就**复现不出这个现象**（本判据会变恒绿）。
   ⚗⇒ **模式要保留，理由要改**：它是「造出被测条件」，**不是「与真库一致」**。
2. `scripts/papers/backfill_proceedings.py` 的 `COMMIT_EVERY = 20` + 0.9 秒/篇
   ⇒ 每个写事务持锁 **~18 秒**。
3. 默认 5 秒 < 18 秒 ⇒ **间歇性 `database is locked`**，不是每次都犯
   （实测 `doctor.check()` 60 次里失败 5 次 = 8.3%）。

⇒ 与「我修过的那条路有 ⇒ 我以为所有路都有」同族：
**修脚本的连接，不等于修到了那条路** —— 真正的入口在 `db/`。

## 判定性质，不钉实现

「等锁」这个性质的可观测形式是：连接上 `PRAGMA busy_timeout` 的**实际值**
足够大。判据读的是**值的量纲**（≥ 30000ms），不是源码里有哪个字面量。
"""
from __future__ import annotations

import sqlite3
import threading
import time

import pytest

# 必须长于 Python 默认的 5 秒，否则判据自己就是恒绿。
LOCK_HOLD_S = 7.0


def _build(path):
    from db import connect
    c = connect(str(path))
    c.execute("INSERT INTO papers (id,title,source) VALUES ('x:y','T','official')")
    c.execute("INSERT INTO chunks (paper_id,seq,text) VALUES ('x:y',0,'正文')")
    c.commit()
    c.close()
    w = sqlite3.connect(str(path))
    w.execute("PRAGMA journal_mode=delete")      # ⚠ 刻意造被测条件，真库其实是 wal
    w.commit()
    w.close()


def _hold_exclusive(path, seconds):
    """⚠ 连接必须**在用它的那个线程里创建** —— 否则 `ROLLBACK` 抛
    `ProgrammingError: SQLite objects created in a thread can only be used in
    that same thread` ⇒ **锁永不释放** ⇒ 判据红，**红的是夹具**。"""
    ready = threading.Event()

    def _run():
        h = sqlite3.connect(str(path), isolation_level=None)
        try:
            h.execute("BEGIN EXCLUSIVE")
            h.execute("UPDATE chunks SET text=text "
                      "WHERE rowid=(SELECT min(rowid) FROM chunks)")
            ready.set()
            time.sleep(seconds)
        finally:
            try:
                h.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            h.close()

    threading.Thread(target=_run, daemon=True).start()
    assert ready.wait(10), "持锁线程没拿到排他锁 —— 夹具坏了"


def test_连接上实际设的等待时长够长(tmp_path):
    from db import connect
    c = connect(str(tmp_path / "t.db"))
    try:
        got = c.execute("PRAGMA busy_timeout").fetchone()[0]
    finally:
        c.close()
    assert got >= 30000, (
        "db.connect() 的 busy_timeout = %dms；实测写锁会持到 ~18 秒，"
        "Python 默认的 5000ms 扛不住" % got)


def test_库被写事务锁住时读不许崩(tmp_path):
    """核心性质：锁 7 秒（> 默认 5 秒）时，新开的连接必须**等**而不是报错。"""
    p = tmp_path / "t.db"
    _build(p)

    _hold_exclusive(p, LOCK_HOLD_S)

    from db import connect
    c = connect(str(p))
    try:
        n = c.execute("SELECT count(*) FROM papers").fetchone()[0]
    except sqlite3.OperationalError as e:
        pytest.fail("库被写事务锁住 %ds 就抛异常：%s —— "
                    "长回填期间所有走 db.connect() 的读都会这样失败" % (LOCK_HOLD_S, e))
    finally:
        c.close()
    assert n == 1