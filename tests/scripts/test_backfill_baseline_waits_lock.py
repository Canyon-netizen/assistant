# -*- coding: utf-8 -*-
"""`backfill_embeddings.py` 的只读基线必须**会等锁**（2026-10-11）。

## 为什么这条卡住下一步

阶段2（向量回填，30.5 万块 / ~5.9 小时）就是跑这个脚本，
而它在**做任何别的事之前**先开一个只读连接量基线：

    n_chunks / 已有多少条向量 / 指纹 / md5

那个连接原来**没有 busy_timeout** ⇒ 库里正被写时
（夜间任务、抓取、另一次回填……）**默认 5 秒等不住**
`scripts/papers/backfill_proceedings.py` 的 `COMMIT_EVERY=20` 造成的 ~18 秒写锁
⇒ 直接 `sqlite3.OperationalError: database is locked` 抛出去，
**连「装置自证」都到不了，更不会给一行有用的提示**。

## 这与 `doctor_papers.py` 是同一个病（当天同一轮）

- ⚠⚠⚴ **2026-10-18 更正**：原来第一条写的是
  「真库 `PRAGMA journal_mode = delete`（**不是 WAL**）⇒ 写者拿排他锁，真的挡读者」。
  **那句说错了** —— 当天实测 `PRAGMA journal_mode` 返回 **`wal`**
  ⇒ **读者被写者挡住这个机制不成立**；留 `busy_timeout` 的真实理由是
  **写 vs 写照样互斥**（WAL 只放开读 vs 写），而本脚本正是个写者。
  ⚗⚠ 下面那个夹具**仍显式设 `journal_mode=delete`** ⛔ 那是**刻意**的：
  它是唯一能复现「读者被写者挡住」的日志模式，
  而真库是 WAL ⇒ 不落回 delete 就复现不出，本判据会变成恒绿。
  ⇒ **模式保留，理由改** —— 它是「造出被测条件」，不是「与真库一致」。
- Python 的 `connect(timeout=5.0)` 默认值**已经**等于 `busy_timeout=5000ms`
  ⇒ 不是「忘了加 pragma」，是**默认的 5 秒不够长**
- 修法统一走 `CLAUDE.md` 那条新增的说明

## 为什么判据用子进程端到端，而不是 grep 源码

判据要钉的性质是「**脚本在库被写时不会崩**」。
grep `busy_timeout` 钉的是实现形状 —— 把那句挪到别处、换个写法就绿了。
⇒ 这里真的造一把锁、真的起子进程、真的看它是不是活着走到下一步。
"""
from __future__ import annotations

import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "papers" / "backfill_embeddings.py"
# 必须长于 Python 默认的 5 秒，否则判据自己就是恒绿。
LOCK_HOLD_S = 7.0


def _build_db(path: Path) -> None:
    from db import connect
    c = connect(str(path))
    c.execute("INSERT INTO papers (id,title,source) VALUES ('x:y','T','official')")
    c.execute("INSERT INTO chunks (paper_id,seq,text) VALUES ('x:y',0,'正文')")
    c.commit()
    c.close()
    w = sqlite3.connect(str(path))
    w.execute("PRAGMA journal_mode=delete")   # ⚠ 刻意造被测条件，真库其实是 wal
    w.commit()
    w.close()


def _hold_exclusive(path: Path, seconds: float) -> None:
    """⚠ 连接必须**在用它的那个线程里创建** ——
    否则 `ROLLBACK` 抛 `ProgrammingError: SQLite objects created in a thread…`
    ⇒ 锁永远不释放 ⇒ 判据红，红的是夹具。"""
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


def test_库被写事务锁住时基线读取不许崩(tmp_path):
    p = tmp_path / "t.db"
    _build_db(p)

    _hold_exclusive(p, LOCK_HOLD_S)

    r = subprocess.run(
        [sys.executable, str(SCRIPT),
         "--db", str(p),
         # 一个必然连不上的端点：脚本会在「装置自证」那步正常退出 2，
         # **前提是它已经走过了只读基线** ⇒ 这正是本判据要看的分界线。
         "--ollama", "http://127.0.0.1:9", "--timeout", "3"],
        cwd=ROOT, capture_output=True, text=True, timeout=180)

    out = r.stdout + r.stderr
    assert "database is locked" not in out, (
        "只读基线连接等不住 %ds 的写锁，直接崩了 —— 阶段2 会这样起步失败\n%s"
        % (LOCK_HOLD_S, out[-800:]))
    # 它应该**活着走到了装置自证**（那里因为端点连不上而正常退出）
    assert "装置自证" in out, (
        "没走到装置自证就退出了，说明在更早的地方失败了\n%s" % out[-800:])
