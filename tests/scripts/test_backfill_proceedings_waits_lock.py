# -*- coding: utf-8 -*-
"""写库的那个脚本自己也必须**会等锁**（2026-10-11）。

## 为什么专门盯它

已实测的三条里，第 3 条的**源头就是它**：

    `scripts/papers/backfill_proceedings.py` 的 `COMMIT_EVERY = 20` + 0.9 秒/篇
    ⇒ 每个写事务持锁 ~18 秒
    ⇒ **写 vs 写互斥**（⚠⚠ 2026-10-18 更正：原来这里接着写的是
      「而真库 `journal_mode=delete` ⇒ 写者拿排他锁，真的挡读者（WAL 不会）」——
      **那句说错了**，真库实测是 **`wal`**；留 `busy_timeout` 的理由因此改成
      **写 vs 写照样互斥**，WAL 只放开读 vs 写）

⚗⚠ 下面那个夹具**仍显式设 `journal_mode=delete`** 且注释写着「与真库一致」——
⛔ 那句注释现在也是错的。真库是 WAL ⇒ **模式不能改成 wal**：
⚖ 它是唯一能复现「读者被写者挡住」的日志模式，不落回 delete 就复现不出，
⚖ 本判据会变成恒绿。⇒ **模式保留，注释的理由必须改**：
它是「造出被测条件」，**不是「与真库一致」**。

今天已经让**所有读方**都等锁了（`db.connect()` / `doctor_papers._connect()` /
`score_papers` / `probe_vector_leg` / `rebuild_sections` …）。
⚠ 但**它自己**是裸 `sqlite3.connect(str(db_path))`，没有 `busy_timeout`：

    - 启动那一刻若有人在写（夜间任务 / 另一次回填 / 阶段2 的前一轮），
      它会**立刻** `database is locked` 退出，而不是等。
    - 本轮 ACL 全量重跑能跑完，是因为**恰好没有别人在写** ——
      「这次没撞上」不等于「撞不上时能扛」。

⇒ **让写者也有耐心，等于从源头消除饥饿**，而不是只让受害者忍着。

## 判据钉的性质

- 连接上的 `PRAGMA busy_timeout` **实际值**够大（不是源码里有哪个字面量）
- 库被写事务持**排他锁 7 秒**（> Python 默认的 5 秒）时**不许抛异常**
- `main()` 里**不许再有裸 `sqlite3.connect`**（死代码守卫的反面：
  保证没有第二条绕过助手的路径）
"""
from __future__ import annotations

import ast
import sqlite3
import threading
import time
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "papers" / "backfill_proceedings.py"
LOCK_HOLD_S = 7.0


def _module():
    import importlib.util
    spec = importlib.util.spec_from_file_location("bp_lock_under_test", SCRIPT)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _build(path: Path):
    from db import connect
    c = connect(str(path))
    c.execute("INSERT INTO papers (id,title,source) VALUES ('x:y','T','official')")
    c.execute("INSERT INTO chunks (paper_id,seq,text) VALUES ('x:y',0,'正文')")
    c.commit()
    c.close()
    w = sqlite3.connect(str(path))
    w.execute("PRAGMA journal_mode=delete")     # ⚠ 刻意，不是「与真库一致」（真库是 wal）
    w.commit()
    w.close()


def _hold_exclusive(path: Path, seconds: float):
    """⚠ 连接必须在**用它的那个线程里创建**，否则 ROLLBACK 抛 ProgrammingError
    ⇒ 锁永不释放 ⇒ 判据红，而红的是夹具。"""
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
    conn = _module()._connect_db(str(tmp_path / "t.db"))
    try:
        got = conn.execute("PRAGMA busy_timeout").fetchone()[0]
    finally:
        conn.close()
    assert got >= 30000, "busy_timeout=%dms；扛不住实测 18 秒的写锁" % got


def test_库被写事务锁住时写脚本不许崩(tmp_path):
    p = tmp_path / "t.db"
    _build(p)

    _hold_exclusive(p, LOCK_HOLD_S)

    conn = _module()._connect_db(str(p))
    try:
        conn.execute("SELECT count(*) FROM papers").fetchone()
    except sqlite3.OperationalError as e:
        raise AssertionError(
            "写库脚本被写事务挡住 %ds 就抛异常：%s —— "
            "它正是那个持锁 ~18 秒的脚本，自己却不等" % (LOCK_HOLD_S, e))
    finally:
        conn.close()


def test_main_里不许再有裸_connect():
    """守卫的反面：保证**没有第二条绕过助手的路径**。

    ⚠ 今天修 `doctor_papers.py` 时就栽过「只修了一处、其余 6 处还裸着」，
    所以这里钉的是「一处都不许有」，不是「至少有一处」。
    """
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    bare = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                and node.func.attr == "connect" \
                and isinstance(node.func.value, ast.Name) \
                and node.func.value.id == "sqlite3":
            bare.append(node.lineno)
    assert len(bare) == 1, (
        "脚本里有 %d 处裸 `sqlite3.connect`（行 %s）"
        " —— 只应剩 `_connect_db` 助手内那一处" % (len(bare), bare))
