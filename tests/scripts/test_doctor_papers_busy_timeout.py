# -*- coding: utf-8 -*-
"""`doctor_papers.py` 的只读体检不许在长回填期间误报「库不可读」（2026-10-11）。

## 现象（实测，不是推理）

ACL 全量重跑跑着的时候，同一条判据的表现是：

    单跑 tests/scripts/test_doctor_papers.py            → 绿
    跟整个 tests/scripts/ 一起跑（90 秒）              → 红
    判据收到的 msg = '备份未执行：开发库不存在或不可读'

在真库上密集跑 `doctor.check()` 60 次抓现行：

    60 次里失败 5 次（8.3%）
    ×5  OperationalError: database is locked

⇒ 不是测试顺序依赖，是**体检工具在长任务期间间歇性误报库不可读**。

## 根因（三条实测拼起来，缺一条都解释不了）

1. ⚠⚠⚴ **2026-10-18 更正**：这条原来写的是
   「**真库不是 WAL**：`PRAGMA journal_mode` = **delete**
   ⇒ 写者拿的是排它锁，**真的挡读者**（WAL 下读者不受影响）」。
   **那句说错了** —— 当天实测 `PRAGMA journal_mode` 返回 **`wal`**
   ⇒ **读者被写者挡住这个机制在真库上不成立**。
   ⚖ 留 `busy_timeout` 的真实理由改成第 2/3 条说的那件事：
   **写 vs 写照样互斥**（WAL 只放开读 vs 写），
   而 `doctor_papers.check()` 与两个 backfill 脚本同库同写就是这一种。
   ⚗⚠ 下面那个夹具**仍显式设 `journal_mode=delete`** ⛔ 那是**刻意**的：
   它是唯一能复现「读者被写者挡住」的日志模式，
   而真库是 WAL ⇒ 不落回 delete 就复现不出，本判据会变成恒绿
   （文件里原来那句「必须显式回落 rollback-journal」**方向是对的，理由是错的**）。
   ⇒ **模式保留，理由改** —— 它是「造出被测条件」，不是「与真库一致」。
2. **Python 默认已经会等 5 秒**：`sqlite3.connect(timeout=5.0)` 默认值
   把 `busy_timeout` 设成 **5000 ms**。
   ⇒ 所以这不是「忘了加 pragma」—— 默认就在等，只是等得不够久。
   ⚠ 我前几次修 `score_papers.py` / `probe_vector_leg.py` /
     `rebuild_sections.py` 时把它说成「忘了加 busy_timeout」，
     那个说法**不准确**：pragma 早就有了，是**时长不够**。
3. **锁被持有 18 秒**：`scripts/papers/backfill_proceedings.py` 的 `COMMIT_EVERY = 20`，
   实测 0.9 秒/篇 ⇒ 每个写事务持锁约 `20 × 0.9 = 18s`，**远超 5 秒默认值**。

⇒ 这条链的另一头是**我自己的设计决定**（`COMMIT_EVERY=20`）。
那个值是为「中断最多丢 20 篇」定的，代价是**写锁跟着变长**，
于是所有用默认超时读库的进程都被扫到 —— 体检工具首当其冲。

## 为什么测试用 `BEGIN EXCLUSIVE` 而不是靠运气

`BEGIN IMMEDIATE`（写者拿 RESERVED）在 rollback-journal 下**仍允许读者**，
用它复现过一次，结论是「没有锁问题」—— **那个结论是错的**。
只有 `BEGIN EXCLUSIVE` 才真正挡住读者（实测确认）。
⇒ 判据必须踩在**确定会挡住**的那把锁上，否则它自己就是个恒绿。
"""
from __future__ import annotations

import ast
import importlib.util
import shutil
import sqlite3
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
DOCTOR = ROOT / "scripts" / "papers" / "doctor_papers.py"
# ⚠ 必须**长于 Python 默认的 5 秒**，否则这条判据自己就是个恒绿。
LOCK_HOLD_S = 7.0


def _load_doctor():
    spec = importlib.util.spec_from_file_location("doctor_bt", DOCTOR)
    m = importlib.util.module_from_spec(spec)
    sys.modules["doctor_bt"] = m
    spec.loader.exec_module(m)
    return m


def _tiny_db(path: Path) -> None:
    from db import connect
    c = connect(str(path))
    c.execute("INSERT INTO papers (id,title,source) VALUES ('x:y','T','official')")
    c.execute("INSERT INTO chunks (paper_id,seq,text) VALUES ('x:y',0,'正文')")
    c.commit()
    c.close()
    # ⚠ 必须显式回落 rollback-journal：WAL 下读者根本不会被写者挡，
    #   那这条判据就会变成恒绿（这正是它第一版复现失败的原因）。
    w = sqlite3.connect(str(path))
    w.execute("PRAGMA journal_mode=delete")
    w.commit()
    w.close()


def _hold_exclusive(path: Path, seconds: float) -> None:
    """在**独立连接**上持排他锁，`seconds` 后自动松开。

    ⚠⚠ 连接必须**在用它的那个线程里创建**。
      第一版用 `threading.Timer` 从另一个线程 `ROLLBACK` ⇒ 抛
      `ProgrammingError: SQLite objects created in a thread can only be
      used in that same thread` ⇒ **锁永远没释放** ⇒ 判据红，
      而红的其实是**夹具**不是被测代码。
      与「判据红的原因必须查清，不能默认被测代码坏了」同族。
    """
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

    t = threading.Thread(target=_run, daemon=True)
    t.start()
    assert ready.wait(10), "持锁线程没能拿到排他锁 —— 夹具本身坏了"


# ---------------------------------------------------------------- 行为


def test_库被写事务锁住时体检不许报不可读(tmp_path):
    """核心性质：锁 7 秒（> 默认 5 秒）时，`check()` 必须**等**而不是报错。"""
    doctor = _load_doctor()
    p = tmp_path / "t.db"
    _tiny_db(p)

    _hold_exclusive(p, LOCK_HOLD_S)

    r = doctor.check(str(p))
    dev = r["dev"]

    assert dev["ok"], (
        "库被写事务锁住 %ds 就报不可读（error=%r）—— 长回填期间体检会说假话"
        % (LOCK_HOLD_S, dev.get("error")))


def test_锁住时_backup不许说_未执行(tmp_path):
    """`vector_lost` 之外那类「用户看到的一句话」的同族：备份提示也不许说假话。"""
    doctor = _load_doctor()
    p = tmp_path / "t.db"
    _tiny_db(p)

    _hold_exclusive(p, LOCK_HOLD_S)

    r = doctor.check(str(p))
    msg = doctor.backup(r, str(tmp_path / "bk"))
    assert not msg.startswith("备份未执行"), msg


# ---------------------------------------------------------------- 覆盖面


def _bare_connect_nodes():
    """所有**绕过助手**的裸 `sqlite3.connect` 调用（按所在函数分组）。"""
    tree = ast.parse(DOCTOR.read_text(encoding="utf-8"))
    owner = {}
    for fn in ast.walk(tree):
        if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for sub in ast.walk(fn):
                owner[id(sub)] = fn.name
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                and node.func.attr == "connect" \
                and isinstance(node.func.value, ast.Name) \
                and node.func.value.id == "sqlite3":
            out.append((owner.get(id(node), "<module>"), node.lineno))
    return out


def test_不许绕过_统一助手():
    """覆盖面：**只修一处**也算红。

    ⚠ 本项目连续多次栽在「我修过的那条路有 ⇒ 我以为所有路都有」。
    ⇒ 这里钉的性质是「全文件的裸连接**只许出现在助手里**」，
    而不是「有多少个连接点」——
    后者在把 7 处合并成 1 个助手之后就失效了（第一版就是这么红的：
    `assert 1 >= 5`）。**判据钉性质不钉实现。**
    """
    bare = _bare_connect_nodes()
    assert len(bare) == 1 and bare[0][0] == "_connect", (
        "绕过助手的裸 sqlite3.connect：%r —— 只留助手里那一个" % (bare,))


def test_助手真的把等待时长设长了():
    """默认 5 秒不够：实测锁被持有 18 秒（`COMMIT_EVERY=20` × 0.9 秒/篇）。

    ⚠ 必须**读模块里那个连接的实际值**，而不是在源码里找字面量 ——
      第一版要求 `busy_timeout` 调用里内联一个 ≥30000 的整数常量，
      而实现写的是模块常量 `_BUSY_TIMEOUT_MS` ⇒ 判据恒红。
      同族：判据钉在实现形状上，而不是钉在它要保证的性质上。
    """
    doctor = _load_doctor()
    conn = doctor._connect(":memory:")
    try:
        got = conn.execute("PRAGMA busy_timeout").fetchone()[0]
    finally:
        conn.close()
    assert got >= 30000, (
        "_connect 设的 busy_timeout = %dms，扛不住实测 18 秒的写锁" % got)
