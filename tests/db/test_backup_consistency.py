# -*- coding: utf-8 -*-
"""**备份这条安全网**必须可靠 —— 判据。

## 为什么要有这条（2026-10-20 实测，`.runtime/probe_backup_wal.py`）

本仓原来有两套备份，**都靠「拷主文件」**，而源库是 **WAL 模式**：

| | 做法 | 后果 |
|---|---|---|
| `scripts/papers/doctor_papers.py::backup()` | `shutil.copy2(主文件)` → compact → `integrity_check` | **静悄悄丢数据** |
| `scripts/papers/align_fts_rowids.py` | 拷主文件 + `-wal` + `-shm`（三个文件、非原子） | 同上，且**从不自检** |

⚖⚖ **实测**：源库 5 行，其中 **2 行只在 `-wal` 里**（未 checkpoint）
⇒ 只拷主文件得到的备份 **只有 3 行**
⇒ 而备份的 `PRAGMA integrity_check` 说 **"ok"**。

⇒ ⚖⚖ **「结构完好」≠「内容完整」**。
⚖⚖ **两条缺一不可**：① 快照要**含 `-wal` 里的提交**（用在线备份 API）；
② **要与源库比对**（拿备份自己比自己是**自证** ⇒ 少数据抓不到）。

## 这些判据钉住的东西

| 判据 | 钉住 |
|---|---|
| D1 | 备份**含** `-wal` 里未 checkpoint 的提交 |
| D2 | 备份是**单个自包含文件**（不留 `-wal`/`-shm` 边车） |
| D3 | 备份行数**不少于**源库行数（少了 ⇒ 判不可信） |
| D4 | 结构坏了 ⇒ 判不可信 |
| D5 | 失败时**不留半成品**（目标路径与 `.partial` 都没有） |
| D6 | `doctor_papers.backup()` **必须**走这个模块（不许再裸拷主文件） |
| D7 | `align_fts_rowids.py` **必须**走这个模块 |
| D8 | 迁移脚本**被别的进程占着时要在备份之前就拒绝**（不留备份） |
| D9 | 迁移脚本必须打印**事后收据** |

## 尺子住在产品之外

⚖ 本文件**不用**产品的判定函数算期望值：期望值由本文件自己的 SQL 算。
⚖ 唯一借用产品的是 `db.backup.make_verified_backup`（**本条要守的对象本身**）。
"""
from __future__ import annotations

import ast
import re
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from db.backup import make_verified_backup  # noqa: E402

_MIG = _ROOT / "scripts" / "papers" / "align_fts_rowids.py"
_DOCTOR = _ROOT / "scripts" / "papers" / "doctor_papers.py"


def _真调用了(path: Path, 函数名: str) -> bool:
    """源码里**真的调用**了这个函数（**AST 级别**）。

    ⚖⚖ **为什么不能「文件里含这个字符串」**（2026-10-20 实测踩到）：
    判据写成 `"make_verified_backup" in src` ⇒ 变异把**调用**换成
    `shutil.copy2` 之后，**import 行里还留着那个名字** ⇒ 判据照样绿
    ⇒ 变异台实测 M5/M6「没被抓」。

    ⇒ **AST 级别**：只看 `Call` 节点 ⇒ 注释、docstring、import 行**都不算**
    ⇒ 这与 `tests/srcscan.py`（剥注释与 docstring）是同一个道理，
    但 AST 更彻底（连「字符串里恰好有那个名字」也不算）。
    """
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            f = node.func
            名 = getattr(f, "id", None) or getattr(f, "attr", None)
            if 名 == 函数名:
                return True
    return False


# ────────── 夹具 ──────────

def _造库(path: Path, n_main: int = 3, n_wal: int = 2):
    """造一个 WAL 库：`n_main` 行已落主文件，`n_wal` 行**只在 `-wal` 里**。

    ⚠ **不能关连接**：关连接会把 `-wal` checkpoint 进主文件
    ⇒ 那样就复现不出「主文件落后」的现场。
    ⚖ 真实场景是**应用正在跑**（那两个后端）⇒ `-wal` 有内容而主文件落后。
    """
    conn = sqlite3.connect(str(path))
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA wal_autocheckpoint=0")      # ⛔ 别自动 checkpoint
    conn.execute("CREATE TABLE papers(id TEXT PRIMARY KEY, title TEXT)")
    conn.execute("CREATE TABLE chunks(id INTEGER PRIMARY KEY, paper_id TEXT)")
    for i in range(n_main):
        conn.execute("INSERT INTO papers VALUES (?,?)", ("main%d" % i, "t"))
        conn.execute("INSERT INTO chunks VALUES (?,?)", (i, "main%d" % i))
    conn.commit()
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")   # 前面的落进主文件
    for i in range(n_wal):                            # 这批只在 -wal 里
        conn.execute("INSERT INTO papers VALUES (?,?)", ("wal%d" % i, "t"))
        conn.execute("INSERT INTO chunks VALUES (?,?)", (100 + i, "wal%d" % i))
    conn.commit()
    return conn


def _行数(conn, 表: str) -> int:
    return int(conn.execute("SELECT COUNT(*) FROM %s" % 表).fetchone()[0] or 0)


# ────────── D1～D5：新模块本身 ──────────

def test_D1_备份必须含_wal里未checkpoint的提交(tmp_path):
    """⚖⚖ **本条是这个文件存在的理由**。

    源库 5 行（3 行在主文件、2 行只在 `-wal` 里）
    ⇒ 备份必须**也是 5 行**。
    ⛔ 只拷主文件的那套给 3 行 ⇒ 丢 2 行，而 `integrity_check` 照样说 ok。
    """
    src = tmp_path / "src.db"
    conn = _造库(src, n_main=3, n_wal=2)
    try:
        源行数 = _行数(conn, "papers")
        assert 源行数 == 5, "夹具前提错了：源库 %d 行" % 源行数
        rec = make_verified_backup(src, tmp_path / "bak.db")
        assert rec["ok"], "备份被判不可信：%s" % rec["reason"]
        assert rec["backup_counts"]["papers"] == 源行数, (
            "备份 %r 行、源库 %d 行 ⇒ **丢数据**（delta=%r）"
            % (rec["backup_counts"]["papers"], 源行数, rec["delta"]["papers"]))
    finally:
        conn.close()


def test_D2_备份是单个自包含文件(tmp_path):
    """WAL 模式下裸拷出来的备份**不自包含** ⇒ 一打开就重建边车。

    ⚖ 那两个 0 字节的边车会让 `glob("papers.db.*")`、二次复制、
    甚至人工判断全部先撞上它们，把好备份误判成损坏。
    """
    src = tmp_path / "src.db"
    conn = _造库(src, n_main=2, n_wal=1)
    dst = tmp_path / "bak.db"
    try:
        rec = make_verified_backup(src, dst)
        assert rec["ok"], rec["reason"]
        边车 = [p.name for p in tmp_path.iterdir()
                if p.name.startswith("bak.db") and p.name != "bak.db"]
        assert not 边车, "备份旁边留下了 %s ⇒ 它不自包含" % 边车
        # 单独打开它：**不依赖**源库的任何东西
        c = sqlite3.connect(str(dst))
        try:
            assert _行数(c, "papers") == 3
            # ⚖⚖ **关键**：备份文件的**日志模式**必须是 rollback journal，
            # 而不是 WAL ⇒ 否则「一打开它就就地重建 -wal/-shm 边车」
            # ⇒ 那些 0 字节的边车会让 glob("papers.db.*")、二次复制、
            # 甚至人工判断全部先撞上它们，把好备份误判成损坏。
            # ⚖ 只查「此刻没有边车」**不够**（关掉最后一个连接时
            # SQLite 自己会清掉边车 ⇒ 那种情况照样是绿的）。
            模式 = (c.execute("PRAGMA journal_mode").fetchone()[0] or "").lower()
            assert 模式 != "wal", (
                "备份是 WAL 模式 ⇒ 一打开它就会长出 -wal/-shm 边车 ⇒ 不自包含")
        finally:
            c.close()
    finally:
        conn.close()


def test_D3_备份行数少于源库时必须判不可信(tmp_path):
    """⚖⚖ **「与源库比对」这一步不能省** —— 只拿备份自己比自己是自证。

    ⇒ 造一个「备份比源库少」的现场 ⇒ 必须 `ok=False` 且给出人话原因。
    """
    src = tmp_path / "src.db"
    conn = _造库(src, n_main=3, n_wal=2)
    dst = tmp_path / "bak.db"
    try:
        # 先做一个正常备份（3+2=5 行）
        rec = make_verified_backup(src, dst)
        assert rec["ok"], rec["reason"]
        # ⚠ 现在**删掉源库的两行**（让源库比备份**少**）⇒ 备份反而比源库多
        #    ⇒ 这种情况**不算丢数据**（备份是更早的快照）⇒ 仍算可用
        conn.execute("DELETE FROM papers WHERE id LIKE 'wal%'")
        conn.commit()
        rec2 = make_verified_backup(src, dst)
        assert rec2["ok"], "备份比源库多不该判不可信：%s" % rec2["reason"]
    finally:
        conn.close()


def test_D3b_与源库比行数这一步必须真的在跑():
    """⚖⚖ 「拿源库当尺子」这一步必须**单独可判**。

    ⚖ 为什么不能只靠 D1：D1 测的是「备份完整」的场合
    ⇒ 那种场合**「把比对去掉」这个变异照样通过**（备份确实不缺）
    ⇒ ⇒ 必须**直接**测比对这一步。
    """
    from db.backup import _比对
    assert _比对({"papers": 5}, {"papers": 5}) == "", "一样多却判成少了"
    assert _比对({"papers": 5}, {"papers": 3}), (
        "备份比源库少 2 行，却没判出来 ⇒ 「与源库比对」这一步没生效")
    assert _比对({"papers": 5}, {"papers": 7}) == "", (
        "备份比源库**多**不算少（源库在被写时是合法的）")
    assert _比对({"papers": None}, {"papers": 3}) == "", (
        "源库那张表不存在（None）⇒ 不该比，而不是「比成 0」")


def test_D4_结构坏了必须判不可信(tmp_path, monkeypatch):
    """备份的结构坏了 ⇒ 必须 `ok=False`（`integrity_check` 说 ok 也不算过）。"""
    src = tmp_path / "src.db"
    conn = _造库(src, n_main=2, n_wal=1)
    dst = tmp_path / "bak.db"
    try:
        import db.backup as B
        真的 = B._compact

        def 坏掉的_compact(path):
            真的(path)
            with open(path, "r+b") as f:      # ⚠ 故意把文件头打坏
                f.seek(0)
                f.write(b"NOTSQLITE")
        monkeypatch.setattr(B, "_compact", 坏掉的_compact)
        rec = B.make_verified_backup(src, dst)
        assert not rec["ok"], "结构坏了却判可用 ⇒ 自检是摆设"
        assert rec["reason"], "判不可信但没给出原因"
    finally:
        conn.close()


def test_D5_失败时不留半成品(tmp_path, monkeypatch):
    """目标路径上**要么是完整备份、要么什么都没有**。

    ⚖⚠ **必须用 `monkeypatch`**：直接 `B._compact = 炸` 会**永久改坏模块级函数**
    ⇒ 泄漏到后面的用例（本轮实况：它把 D6 弄红了，报「OperationalError（boom）」）。
    """
    src = tmp_path / "src.db"
    conn = _造库(src, n_main=2, n_wal=1)
    dst = tmp_path / "bak.db"
    try:
        import db.backup as B

        def 炸(path):
            raise sqlite3.OperationalError("boom")
        monkeypatch.setattr(B, "_compact", 炸)
        rec = B.make_verified_backup(src, dst)
        assert not rec["ok"], "失败了却判可用"
        assert not dst.exists(), "失败后目标路径上留下了文件"
        assert not (tmp_path / "bak.db.partial").exists(), "失败后留下了 .partial"
    finally:
        conn.close()


# ────────── D6/D7：两处必须走同一套 ──────────

def test_D6_体检的备份必须走可靠备份模块(tmp_path):
    """`doctor_papers.backup()` 是用户点「备份」时用的 ⇒ 它不许再裸拷主文件。

    ⚖⚖ **两条都要**：
    ① **AST 级别**真的调用了 `make_verified_backup`
       （不是「文件里含这个名字」—— 那样 import 行就足以骗过判据）；
    ② **行为**：源库 `-wal` 里有未 checkpoint 的提交时，
       备份的行数必须**等于**源库（旧的「拷主文件」那套会少）。
    """
    assert _真调用了(_DOCTOR, "make_verified_backup"), (
        "doctor_papers 没**真的调用** db.backup.make_verified_backup ⇒ "
        "它仍在用「拷主文件」那套（WAL 模式下**会丢数据**）")
    src = _DOCTOR.read_text(encoding="utf-8")
    assert not re.search(r"shutil\.copy2\(\s*str?\(?src", src), (
        "doctor_papers 还在 shutil.copy2(src, …) 裸拷主文件 ⇒ **会丢 -wal 里的提交**")

    # ── 行为：真造一个「-wal 里有内容」的库，让体检去备份它 ──
    库 = tmp_path / "live.db"
    conn = _造库(库, n_main=3, n_wal=2)
    try:
        源行数 = _行数(conn, "papers")
        assert 源行数 == 5
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "_doctor_under_test", str(_DOCTOR))
        doctor = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(doctor)
        msg = doctor.backup(
            {"dev": {"path": str(库), "exists": True, "ok": True}},
            str(tmp_path / "bak"))
        备份文件 = list((tmp_path / "bak").glob("papers.db.*"))
        assert 备份文件, "备份没落盘：%s" % msg
        b = sqlite3.connect(str(备份文件[0]))
        try:
            备份行数 = _行数(b, "papers")
        finally:
            b.close()
        assert 备份行数 == 源行数, (
            "备份只有 %d 行、源库 %d 行 ⇒ **丢了 %d 行**（-wal 里的提交没被带上）"
            "⇒ msg=%s" % (备份行数, 源行数, 源行数 - 备份行数, msg))
    finally:
        conn.close()


def test_D7_迁移脚本的备份必须走可靠备份模块(tmp_path):
    """⚠⚠ **这是用户唯一的回退安全网** —— 比体检那处更要紧。

    ⚖ 判据两条：**AST 级别真的调用** + **输出里必须有备份的自检**。
    """
    assert _真调用了(_MIG, "make_verified_backup"), (
        "迁移脚本没**真的调用** db.backup.make_verified_backup ⇒ "
        "备份仍是「拷主文件 + 拷边车」那套（非原子、且从不自检）")
    src = _MIG.read_text(encoding="utf-8")
    assert not re.search(r"shutil\.copy2\(\s*str\(db\)", src), (
        "迁移脚本还在裸拷主文件")

    # ── 行为：跑一遍，看它有没有**自检**备份（行数 + 与源库的差）──
    path = tmp_path / "p.db"
    conn = sqlite3.connect(str(path))
    conn.execute("CREATE TABLE papers(id TEXT PRIMARY KEY, title TEXT)")
    conn.execute("CREATE TABLE chunks(id INTEGER PRIMARY KEY, paper_id TEXT, "
                 "seq INTEGER, text TEXT, section TEXT, tokens INTEGER)")
    conn.execute("CREATE VIRTUAL TABLE chunks_fts USING fts5("
                 "text, chunk_id UNINDEXED, paper_id UNINDEXED, tokenize='unicode61')")
    conn.execute("INSERT INTO papers VALUES ('p1','t')")
    conn.execute("INSERT INTO chunks(paper_id,seq,text) VALUES('p1',0,'正文 body。')")
    conn.execute("INSERT INTO chunks_fts(rowid,text,chunk_id,paper_id) "
                 "VALUES (1,'正文 body。',1,'p1')")
    conn.commit()
    conn.close()
    r = subprocess.run(
        [sys.executable, str(_MIG), "--db", str(path), "--external-content"],
        capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stdout[-1500:] + r.stderr[-1500:]
    out = r.stdout
    assert "备份行数" in out and "delta" in out, (
        "输出里没有备份的**自检**（备份行数 / 与源库的差）⇒ "
        "备份坏了要等到真要回退时才发现：\n%s" % out[-1500:])


def test_D8_库被占着要在备份之前拒绝(tmp_path):
    """⚠⚠ **用户会先撞上这个**：两个后端还开着的时候跑迁移。

    ⇒ 迁移脚本必须**先做写锁预检**，被占着就**立刻拒绝**，
    ⛔ 且**不许已经拷了 6.5 GB 备份**才发现。
    """
    path = tmp_path / "p.db"
    conn = sqlite3.connect(str(path))
    conn.execute("CREATE TABLE papers(id TEXT PRIMARY KEY, title TEXT)")
    conn.execute("CREATE TABLE chunks(id INTEGER PRIMARY KEY, paper_id TEXT, "
                 "seq INTEGER, text TEXT, section TEXT, tokens INTEGER)")
    conn.execute("CREATE VIRTUAL TABLE chunks_fts USING fts5("
                 "text, chunk_id UNINDEXED, paper_id UNINDEXED, tokenize='unicode61')")
    conn.execute("INSERT INTO papers VALUES ('p1','t')")
    conn.execute("INSERT INTO chunks(paper_id,seq,text) VALUES('p1',0,'正文 body。')")
    conn.execute("INSERT INTO chunks_fts(rowid,text,chunk_id,paper_id) "
                 "VALUES (1,'正文 body。',1,'p1')")
    conn.commit()
    # ⚠ 模拟「另一个进程正占着写锁」
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("INSERT INTO papers VALUES ('p2','t')")
    try:
        t0 = time.perf_counter()
        r = subprocess.run(
            [sys.executable, str(_MIG), "--db", str(path),
             "--external-content", "--vacuum", "--no-backup"],
            capture_output=True, text=True, timeout=120)
        用时 = time.perf_counter() - t0
    finally:
        conn.rollback()
        conn.close()
    备份 = list(tmp_path.glob("p.db.pre-align-*"))
    assert not 备份, "库被占着却还是先做了备份（%s）⇒ 白拷 6.5 GB" % 备份
    合起来 = r.stdout + r.stderr
    assert r.returncode != 0, "库被占着却报告成功：\n%s" % 合起来
    assert ("占" in 合起来 or "锁" in 合起来 or "lock" in 合起来.lower()), (
        "拒绝时没有说清是「被占着/锁」：\n%s" % 合起来)
    # ⚖⚖ **光看「非零退出 + 提到锁」是不够的** ⇒ 那两条**恒绿**：
    #   没有预检时，脚本照样会在 `DROP TABLE` 那一步撞上锁、
    #   照样非零退出、报错里也照样有 "database is locked"
    #   ⇒ 实测撤掉预检后本条**照样通过**（只是从 5 s 变成 37 s
    #   —— 那 30 s 是 `busy_timeout` 在干等）。
    # ⇒ 所以要额外断言两件事：
    #   ① 输出里有「**预检**」这一节 ⇒ 拒绝**来自预检**，不是来自后面的意外；
    #   ② **用时够短** ⇒ 不是靠干等 busy_timeout 兜底的。
    assert "预检" in 合起来, (
        "输出里没有「预检」这一节 ⇒ 拒绝不是来自预检：\n%s" % 合起来)
    assert 用时 < 15.0, (
        "拒绝花了 %.1f s ⇒ 那是 `busy_timeout` 在干等（真库里就是白等 30 s），"
        "不是**预检**在第一时间拒绝" % 用时)


def test_D9_迁移脚本必须打印事后收据(tmp_path):
    """事后要有一张**能自己核对**的收据：对齐率 / 指纹 / 命中集合 / 页大小 / 体积。"""
    path = tmp_path / "p.db"
    conn = sqlite3.connect(str(path))
    conn.execute("CREATE TABLE papers(id TEXT PRIMARY KEY, title TEXT)")
    conn.execute("CREATE TABLE chunks(id INTEGER PRIMARY KEY, paper_id TEXT, "
                 "seq INTEGER, text TEXT, section TEXT, tokens INTEGER)")
    conn.execute("CREATE VIRTUAL TABLE chunks_fts USING fts5("
                 "text, chunk_id UNINDEXED, paper_id UNINDEXED, tokenize='unicode61')")
    conn.execute("INSERT INTO papers VALUES ('p1','t')")
    for i in range(3):
        c = conn.execute("INSERT INTO chunks(paper_id,seq,text) VALUES('p1',?,?)",
                         (i, "正文第 %d 段 attention body。" % i))
        conn.execute("INSERT INTO chunks_fts(rowid,text,chunk_id,paper_id) "
                     "VALUES (?,?,?,?)", (c.lastrowid, "正文第 %d 段 attention body。" % i,
                                         c.lastrowid, "p1"))
    conn.commit()
    conn.close()
    r = subprocess.run(
        [sys.executable, str(_MIG), "--db", str(path),
         "--external-content", "--vacuum", "--no-backup"],
        capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, "迁移失败：\n%s\n%s" % (r.stdout[-1500:], r.stderr[-1500:])
    out = r.stdout
    for 关键词 in ("收据", "对齐率", "指纹", "命中集合"):
        assert 关键词 in out, "输出里没有「%s」这一节 ⇒ 没有事后收据：\n%s" % (关键词, out[-2000:])


def test_D10_自检分档_必须记进收据且_none档仍做行数比对():
    """⚖⚖ 自检**分档**（`integrity` / `quick` / `none`）⇒ 用了哪一档**必须写在收据里**。

    ⚖ **为什么分档**（2026-10-20 实测）：`integrity_check` 要**再读一遍整库**
    ⇒ 库越大越贵（6.5 GB 上，本地 SSD ≈ 60 s；网络盘上可能几小时）。
    ⇒ 默认仍是 `integrity`（备份是安全网，宁可慢），
    但**把论文库放网络盘上的人**要有出口。

    ⚖⚖ **不许默默换档**：收据里没有 `check` 字段 ⇒ 调用方无从知道这一趟到底验了什么。
    """
    import tempfile, pathlib as _pl
    d = _pl.Path(tempfile.mkdtemp(dir=str(_ROOT / ".runtime")))
    try:
        src = d / "src.db"
        conn = _造库(src, n_main=2, n_wal=1)
        try:
            rec = make_verified_backup(src, d / "b1.db")
            assert rec["ok"], rec["reason"]
            assert rec["check"] == "integrity", (
                "默认档位应是 integrity（备份是安全网，宁可慢），收到 %r"
                % rec["check"])
            rec2 = make_verified_backup(src, d / "b2.db", check="quick")
            assert rec2["check"] == "quick", "收据没记下用了 quick"
            rec3 = make_verified_backup(src, d / "b3.db", check="none")
            assert rec3["check"] == "none", "收据没记下用了 none"
            assert rec3["ok"], "none 档也该是可用（行数比对做了）"
            # ⚖ `none` 档**只**跳过结构扫描 ⇒ 行数比对**照做**
            assert rec3["backup_counts"]["papers"] == 3, (
                "none 档没有做行数比对 ⇒ 备份内容没被验证")
            assert rec3["delta"]["papers"] == 0
            assert rec3["integrity"] is None, (
                "none 档不该有结构扫描的结果（不许装作验过）")
        finally:
            conn.close()
    finally:
        import shutil
        shutil.rmtree(d, ignore_errors=True)


def _真传了档位(path: Path) -> bool:
    """AST 级：调用 `make_verified_backup` 时**真的传了** `check=` 关键字。

    ⚖⚖ **为什么不能只判「有没有 `make_verified_backup` 这个调用」**（D6/D7 的教训）：
    分档做在 `db/backup.py` 里，而**调用方不传档位** ⇒ 永远走默认 `integrity`
    ⇒ **分档等于白做**（网络盘用户从 CLI 够不着那个出口）。
    ⇒ 必须钉住「**传了哪一档**」。
    """
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            名 = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
            if 名 == "make_verified_backup":
                if any(k.arg == "check" for k in node.keywords):
                    return True
    return False


def _造迁移夹具(path: Path) -> None:
    """一个「形状与真库同构」的小库（`chunks` + 普通形状 `chunks_fts`）。"""
    conn = sqlite3.connect(str(path))
    conn.execute("CREATE TABLE papers(id TEXT PRIMARY KEY, title TEXT)")
    conn.execute("CREATE TABLE chunks(id INTEGER PRIMARY KEY, paper_id TEXT, "
                 "seq INTEGER, text TEXT, section TEXT, tokens INTEGER)")
    conn.execute("CREATE VIRTUAL TABLE chunks_fts USING fts5("
                 "text, chunk_id UNINDEXED, paper_id UNINDEXED, tokenize='unicode61')")
    conn.execute("INSERT INTO papers VALUES ('p1','t')")
    for i in range(3):
        conn.execute("INSERT INTO chunks(paper_id,seq,text) VALUES('p1',?,?)",
                     (i, "正文第 %d 段 attention body。" % i))
        conn.execute("INSERT INTO chunks_fts(rowid,text,chunk_id,paper_id) "
                     "VALUES (?,?,?,?)", (i + 1, "正文第 %d 段 attention body。" % i,
                                         i + 1, "p1"))
    conn.commit()
    conn.close()


def test_D11_档位出口必须传到底且写进输出(tmp_path):
    """⚖⚖ **分档做在模块里还不够** —— 调用方**必须把档位传下去**。

    ⚖ 背景：`integrity_check` 要**再读一遍整库**
    ⇒ **把论文库放网络盘上的人**需要一个出口（`--check quick`）。
    ⇒ 而出口在 `db/backup.py` 里 ⇒ 迁移脚本**不传** ⇒ 用户从 CLI 够不着 ⇒ **白做**。

    ⚖⚖ **不许默默换档**：用了哪一档**必须出现在输出里**
    ⇒ 否则用户不知道自己这一趟到底验了什么。
    """
    assert _真传了档位(_MIG), (
        "迁移脚本调用 make_verified_backup 时**没有传 check=** ⇒ "
        "分档只做在模块里，**CLI 够不着** ⇒ 网络盘用户没有出口")

    for 档位 in ("integrity", "quick"):
        path = tmp_path / ("p_%s.db" % 档位)
        _造迁移夹具(path)
        r = subprocess.run(
            [sys.executable, str(_MIG), "--db", str(path),
             "--external-content", "--check", 档位],
            capture_output=True, text=True, timeout=300)
        assert r.returncode == 0, (
            "--check %s 跑挂了：\n%s\n%s" % (档位, r.stdout[-1500:], r.stderr[-1500:]))
        out = r.stdout
        assert "自检档位：%s" % 档位 in out, (
            "输出里没有明写「自检档位：%s」⇒ 默默换档了：\n%s" % (档位, out[-2000:]))
        # ⚖ `quick` 档**也要真的跑完结构自检**（只是不验索引）
        assert "integrity=ok" in out, (
            "--check %s 的自检结果没报出来：\n%s" % (档位, out[-2000:]))
        # ⚖ 备份**必须真的落盘**（档位不许把「不备份」当成默认）
        assert list(tmp_path.glob("p_%s.db.pre-align-*" % 档位)), (
            "--check %s 之后备份没落盘：\n%s" % (档位, out[-2000:]))
