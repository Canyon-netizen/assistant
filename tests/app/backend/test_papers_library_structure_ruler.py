# -*- coding: utf-8 -*-
"""「库的结构」那把尺子（`scripts/release/structure_snapshot.py`）的**合成库**判据。

## 为什么要有这一条（2026-10-21 实测，第十六轮）

⚖ 真库守卫
（[`test_papers_library_structure_real_library.py`](test_papers_library_structure_real_library.py)）
**只在本机跑**（需要真库）⇒ ⇒ **CI 上它永远跳过** ⇒ ⇒ 尺子本身有没有牙齿，
**CI 一条都验不到**。

⚖⇒ 所以这一条用**合成库**（tmp 目录里现造一个 SQLite 库）来验尺子
⇒ ⇒ **任何机器上都能跑** ⇒ ⇒ 尺子改坏了当场红。

## 合成库要复现的三种形状

| 形状 | 造法 | 尺子该说出什么 |
|---|---|---|
| `external` | `content='chunks', content_rowid='id'` | 形状 = `external` · 对齐率 100% |
| `regular` | 普通 FTS5（自带正文副本） | 形状 = `regular` |
| **索引与内容表脱节** | 造完 external 之后**只删内容行** | 对齐率 < 100%（指纹对不上 ⇒ 进精确核对） |

⚖⚠ **第三种才是这条判据的主体** ——
它复现的是 `db/fts_shape.py`（2026-10-20）记的那个坑：
external 形状下 `SELECT rowid FROM chunks_fts` 返回的是**内容表**的 rowid
⇒ 拿它算孤儿会**恒返回 0** ⇒ ⇒ 尺子必须改用 `chunks_fts_docsize` 才量得到。
"""
from __future__ import annotations

import os
import sqlite3
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[3]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from scripts.release import update_structure_snapshot as refresh  # noqa: E402
from scripts.release.structure_snapshot import (  # noqa: E402
    measure, read_snapshot, shape_from_ddl, snapshot_key,
)

#: 合成库的最小内容（⚠ **照抄真库的 `chunks` 形状** ——
#:  `chunk_id INTEGER GENERATED ALWAYS AS (id) VIRTUAL` 是 2026-10-20 迁移加的
#:  虚拟生成列，**漏了它整条判据测的就不是真库那个形状**：
#:  FTS5 要求 external content 的**所有列**都能在内容表里按名字找到
#:  ⇒ 少一列 ⇒ `SELECT ... FROM chunks_fts` 直接报 `no such column: T.chunk_id`
#:  ⇒ 而真库上这条查询是**能跑的**（2026-10-21 在服务器副本实测）。
#:  来源：`db/indexer/paper_schema.py`（产品的 schema 定义，本仓第一手）。
_SCHEMA = [
    "CREATE TABLE papers (id TEXT PRIMARY KEY, meta_json TEXT)",
    "CREATE TABLE chunks ("
    " id INTEGER PRIMARY KEY AUTOINCREMENT,"
    " paper_id TEXT REFERENCES papers(id) ON DELETE CASCADE,"
    " seq INTEGER, text TEXT NOT NULL, section TEXT, tokens INTEGER,"
    " chunk_id INTEGER GENERATED ALWAYS AS (id) VIRTUAL)",
]

_EXTERNAL_DDL = ("CREATE VIRTUAL TABLE chunks_fts USING fts5(text, chunk_id UNINDEXED,"
                 " paper_id UNINDEXED, content='chunks', content_rowid='id',"
                 " tokenize = 'unicode61')")
_REGULAR_DDL = ("CREATE VIRTUAL TABLE chunks_fts USING fts5(text, chunk_id UNINDEXED,"
                " paper_id UNINDEXED, tokenize = 'unicode61')")


def _build(tmp_path: Path, external: bool, n: int = 40) -> Path:
    """造一个合成库（`chunks` + `chunks_fts` + `papers`）。"""
    db = tmp_path / "synth.db"
    con = sqlite3.connect(str(db))
    try:
        for stmt in _SCHEMA:
            con.execute(stmt)
        con.execute("INSERT INTO papers (id, meta_json) VALUES ('p1', '{}')")
        for i in range(1, n + 1):
            con.execute(
                "INSERT INTO chunks (paper_id, seq, text, section, tokens)"
                " VALUES (?,?,?,?,?)",
                ("p1", i, "这是第 %d 块正文，用来让索引真的有东西。" % i, "S", i))
        con.execute(_EXTERNAL_DDL if external else _REGULAR_DDL)
        for i in range(1, n + 1):
            con.execute(
                "INSERT INTO chunks_fts (rowid, text, chunk_id, paper_id)"
                " VALUES (?,?,?,?)",
                (i, "这是第 %d 块正文，用来让索引真的有东西。" % i, i, "p1"))
        con.commit()
    finally:
        con.close()
    return db


# ── ① 形状判据 ────────────────────────────────────────────────────

def test_external形状被判成external(tmp_path: Path) -> None:
    """⚖ 判形状**看 DDL**（⛔ 不看 `user_version`）。"""
    db = _build(tmp_path, external=True)
    m = measure(db)
    assert m["fts_shape"] == "external", (
        "external 形状被判成 %r ⇒ 判据坏了" % m["fts_shape"])


def test_regular形状被判成regular(tmp_path: Path) -> None:
    """⚖ 两种形状都要分得开（分不开 ⇒ 空间那一笔账就没法算）。"""
    db = _build(tmp_path, external=False)
    m = measure(db)
    assert m["fts_shape"] == "regular", (
        "regular 形状被判成 %r ⇒ 判据坏了" % m["fts_shape"])


def test_形状只看DDL_不看user_version(tmp_path: Path) -> None:
    """⚖⚖ `user_version` 是**迁移脚本的账本**，形状是**schema 的事实**
    ⇒ 两者对不上时**以 DDL 为准**（否则走错分支）。"""
    db = _build(tmp_path, external=True)
    con = sqlite3.connect(str(db))
    try:
        con.execute("PRAGMA user_version = 7")
        con.commit()
    finally:
        con.close()
    m = measure(db)
    assert m["user_version"] == 7
    assert m["fts_shape"] == "external", "user_version 变了就把形状也变了 ⇒ 判据坏了"


# ── ② 对齐率 ──────────────────────────────────────────────────────

def test_同步时对齐率是100(tmp_path: Path) -> None:
    """⚖ 索引与内容表一致 ⇒ 对齐率 **100.0%**。"""
    db = _build(tmp_path, external=True)
    m = measure(db)
    assert m["_fingerprints_match"] is True, (
        "同步的库两侧指纹应当相同：%s / %s" % (m["_fts_docs"], m["_chunks"]))
    assert m["rowid_align_pct"] == 100.0, (
        "同步的库对齐率是 %r ⇒ 尺子坏了" % m["rowid_align_pct"])


def test_索引里指着已被删掉的内容行_量得出来(tmp_path: Path) -> None:
    """★★ 这条是本文件的主体。

    ⚖ 复现 `db/fts_shape.py`（2026-10-20）记的那个坑：
    external 形状下 `SELECT rowid FROM chunks_fts` 返回的是**内容表**的 rowid
    ⇒ ⇒ 用它算孤儿**恒返回 0** ⇒ ⇒ 尺子必须改用 `chunks_fts_docsize`。

    ⇒ 这里：**只删内容行，索引不动** ⇒ 索引里多出一条指着空处的 rowid
    ⇒ ⇒ 尺子必须**量得到**（指纹对不上 ⇒ 进精确的孤儿核对 ⇒ 报真实的对齐率）。
    """
    db = _build(tmp_path, external=True)
    con = sqlite3.connect(str(db))
    try:
        con.execute("DELETE FROM chunks WHERE id = 7")
        con.commit()
    finally:
        con.close()

    m = measure(db)
    assert m["_fingerprints_match"] is False, (
        "内容表少了一行、指纹竟然还相同 ⇒ 尺子**量不到**那个坑 ⇒ 判据变摆设")
    assert m["_orphan_rows"] == 1, (
        "孤儿行数应是 1，实际 %r" % m["_orphan_rows"])
    assert m["rowid_align_pct"] < 100.0, (
        "有孤儿行时对齐率仍报 100.0%% ⇒ **尺子在说谎**")


def test_内容表多出没进索引的行_量得出来(tmp_path: Path) -> None:
    """⚖ 另一个方向：**内容表里有、索引里没有** ⇒ 指纹也必须对不上。

    ⚖ 这一条正是账本 §1.2.1 ③ 原来那条复核命令**量不到**的方向
    （它的分母是 JOIN 出来的行数 ⇒ 这类行根本不进分母）。
    """
    db = _build(tmp_path, external=True)
    con = sqlite3.connect(str(db))
    try:
        con.execute(
            "INSERT INTO chunks (id, paper_id, seq, text, section, tokens)"
            " VALUES (999, 'p1', 999, '没进索引的一块。', 'S', 1)")
        con.commit()
    finally:
        con.close()

    m = measure(db)
    assert m["_fingerprints_match"] is False, (
        "内容表多了一行、指纹竟然还相同 ⇒ 尺子**量不到**覆盖缺口 ⇒ 判据变摆设")
    assert m["_chunks"] == m["_fts_docs"] + 1, (
        "内容侧 %d / 索引侧 %d ⇒ 差值不对" % (m["_chunks"], m["_fts_docs"]))


# ── ③ 老式 regular 库：rowid ≠ chunk_id ──────────────────────────

def test_老式regular库_rowid不等于chunk_id时对齐率仍是100(tmp_path: Path) -> None:
    """⚖⚖⚖ **本轮自审抓到的真问题**：尺子原本**只在 external 形状下量得对**。

    ⚖ 背景（`db/fts_shape.py` 2026-10-20 的原话）：
      「regular 形状取 `chunk_id` 列（**不能**取 rowid：**老库里两者不等**）」
    ⇒ 迁移之前写入路径**没有显式给 rowid** ⇒ FTS 自分配的 rowid 与 `chunks.id`
    ⇒ ⇒ **真库（regular、未迁）就是这个形状**。

    ⚖⚠ 尺子若拿 `chunks_fts_docsize.id`（= FTS 的 rowid 空间）去比
    `chunks.id` ⇒ 两个**根本不是同一个 id 空间**的东西被拿来比
    ⇒ ⇒ 「孤儿行」会被**凭空造出来** ⇒ 对齐率被报成假的
    ⇒ ⇒ 而真库那份还没量过（账本 D19）⇒ 一旦去量就会**把假数写进账本**。

    ⇒ 这里造一个**老式** regular 库（FTS 的 rowid 与 `chunks.id` 故意错开）
    ⇒ ⇒ 尺子必须仍然报 **100.0%**（索引覆盖的块 id 与内容表的 id 是对得上的）。
    """
    db = _build(tmp_path, external=False)
    con = sqlite3.connect(str(db))
    try:
        # ⚖ 把 FTS 的 rowid 挪到「另一段」上（模拟老库：FTS 自分配 rowid）
        con.execute("UPDATE chunks_fts SET rowid = rowid + 100000")
        con.commit()
        r = con.execute("SELECT rowid, chunk_id FROM chunks_fts LIMIT 1").fetchone()
    finally:
        con.close()
    assert r[0] != r[1], "前提不成立：rowid 与 chunk_id 竟然相同 ⇒ 这条测不到东西"

    m = measure(db)
    assert m["fts_shape"] == "regular", m["fts_shape"]
    assert m["_fingerprints_match"] is True, (
        "索引覆盖的块 id 与内容表对不上（指纹 %s / %s）⇒ 尺子在**比两个不同的 id 空间**"
        % (m["_fts_docs"], m["_chunks"]))
    assert m["_orphan_rows"] == 0, (
        "老式 regular 库里那些「孤儿」是**假孤儿**（只是 rowid 与 chunk_id 不同）"
        " ⇒ 实测报出 %r 个 ⇒ 尺子在编数" % m["_orphan_rows"])
    assert m["rowid_align_pct"] == 100.0, (
        "对齐率应是 100.0%%，实测 %r" % m["rowid_align_pct"])


# ── ④ 那个坑本身（external 形状下 `chunks_fts` 数的是内容表）────────

def test_external形状下数chunks_fts得到的其实是内容表行数(tmp_path: Path) -> None:
    """⚖⚖ **那个坑本体**（`db/fts_shape.py` 2026-10-20 记的，2026-10-21 合成库复现）。

    ⚖ 实测：删掉 1 行内容行后 ——
      * 内容表 `chunks`           = **39** 行
      * 索引账本 `chunks_fts_docsize` = **40** 行（索引还指着那条被删的）
      * `SELECT COUNT(*) FROM chunks_fts` = **39** ⇒ **它数的是内容表**

    ⇒ ⇒ 索引侧若问 `chunks_fts`，两侧都是 39 ⇒ **缺口隐形** ⇒
    ⇒ ⇒ 尺子必须问 `chunks_fts_docsize`（FTS5 恒为每个被索引的文档建一行）。
    """
    db = _build(tmp_path, external=True)
    con = sqlite3.connect(str(db))
    try:
        con.execute("DELETE FROM chunks WHERE id = 7")
        con.commit()
        n_chunks = con.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        n_docsize = con.execute("SELECT COUNT(*) FROM chunks_fts_docsize").fetchone()[0]
        n_fts = con.execute("SELECT COUNT(*) FROM chunks_fts").fetchone()[0]
    finally:
        con.close()

    assert n_chunks == 39 and n_docsize == 40, (
        "前提不成立：内容表 %d / 索引账本 %d" % (n_chunks, n_docsize))
    assert n_fts == n_chunks, (
        "`COUNT(*) FROM chunks_fts` 是 %d，内容表是 %d ⇒ "
        "**它数的是内容表**（那个坑）" % (n_fts, n_chunks))


# ── ④ 变异自证 ────────────────────────────────────────────────────

def test_变异_把尺子的索引侧换成chunks_fts就量不到孤儿(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """⚗「有一条守卫」与「它有牙齿」是两件事 ⇒ 下面证一次牙齿。

    ⚖ 变异：把尺子的**索引侧**从 `chunks_fts_docsize` 换成 `chunks_fts`
    （这正是 `db/fts_shape.py` 2026-10-20 记的那个错法）
    ⇒ ⇒ 那个坑就**量不到了**（上面那条已实测：`chunks_fts` 数的是内容表）
    ⇒ ⇒ 上面那条判据（`test_索引里指着已被删掉的内容行_量得出来`）必须因此变红。
    """
    import scripts.release.structure_snapshot as ss

    db = _build(tmp_path, external=True)
    con = sqlite3.connect(str(db))
    try:
        con.execute("DELETE FROM chunks WHERE id = 7")
        con.commit()
    finally:
        con.close()

    # ⚖ 正确口径（尺子用的）
    m = measure(db)
    assert m["_orphan_rows"] == 1, "前提不成立：尺子本来就量不到 ⇒ 这条判据没意义"
    assert m["rowid_align_pct"] < 100.0

    # ⚗ 变异：索引侧换成 `chunks_fts`（⚠ 虚表上只能问 `rowid`，问 `id` 报
    #    `no such column: id` —— 这一点也是实测出来的）
    orig = ss._fingerprint

    def _mutant(conn, table, col="id"):
        if table == "chunks_fts_docsize":
            row = conn.execute(
                "SELECT COUNT(*), MIN(rowid), MAX(rowid) FROM chunks_fts").fetchone()
            return (int(row[0]), row[1], row[2])
        return orig(conn, table, col)

    monkeypatch.setattr(ss, "_fingerprint", _mutant)
    mm = measure(db)

    assert mm["_orphan_rows"] == 0 and mm["rowid_align_pct"] == 100.0, (
        "变异后尺子仍量到孤儿（%r / %r%%）⇒ 上面的判据区分不出对错 ⇒ **没有牙齿**"
        % (mm["_orphan_rows"], mm["rowid_align_pct"]))


@pytest.fixture
def snapshot_documents(tmp_path, monkeypatch):
    authority = tmp_path / "CLAUDE.md"
    ledger = tmp_path / "ledger.md"
    for source, target in ((refresh.CLAUDE, authority), (refresh.LEDGER, ledger)):
        target.write_bytes(source.read_bytes())
    monkeypatch.setattr(refresh, "ROOT", tmp_path)
    monkeypatch.setattr(refresh, "CLAUDE", authority)
    monkeypatch.setattr(refresh, "LEDGER", ledger)
    return authority, ledger


def test_refresh_preserves_other_libraries_and_updates_table(tmp_path, snapshot_documents, capsys):
    authority, ledger = snapshot_documents
    before = read_snapshot(authority.read_text(encoding="utf-8"))["libraries"]
    assert len(before) >= 2
    db = _build(tmp_path, external=True).rename(tmp_path / "Chapter #1 audit.db")
    key = snapshot_key(db)
    original_db = db.read_bytes()
    documents = authority.read_bytes(), ledger.read_bytes()
    assert refresh.main(["--db", str(db), "--print"]) == 0
    assert (authority.read_bytes(), ledger.read_bytes()) == documents
    assert not (tmp_path / ".runtime").exists()
    assert refresh.main(["--db", str(db)]) == 0
    recorded = read_snapshot(authority.read_text(encoding="utf-8"))["libraries"]
    ledger_text = ledger.read_text(encoding="utf-8")
    assert read_snapshot(ledger_text)["libraries"] == recorded
    assert recorded.keys() == before.keys() | {key}
    assert all(recorded[other] == value for other, value in before.items())
    assert recorded[key]["fts_shape"] == "external"
    assert recorded[key]["rowid_align_pct"] == 100.0
    row = next(line for line in ledger_text.splitlines() if "Chapter #1 audit.db</code>" in line)
    assert "`external`" in row and "**100.0%**" in row
    assert db.read_bytes() == original_db

    refreshed = authority.read_bytes(), ledger.read_bytes()
    capsys.readouterr()
    assert refresh.main(["--db", str(db)]) == 0
    assert "已是最新" in capsys.readouterr().out
    assert (authority.read_bytes(), ledger.read_bytes()) == refreshed


@pytest.mark.parametrize("problem", ["missing_table", "write_error"])
def test_refresh_leaves_both_documents_unchanged_on_error(
    tmp_path, monkeypatch, snapshot_documents, problem,
):
    authority, ledger = snapshot_documents
    if problem == "missing_table":
        text = ledger.read_text(encoding="utf-8").replace(refresh.TABLE_END, "")
        ledger.write_text(text, encoding="utf-8")
        error = SystemExit
    else:
        write = refresh.atomic_text_write

        def fail_ledger_write(path, text, **kwargs):
            if path == ledger:
                raise OSError("fixture ledger write failed")
            write(path, text, **kwargs)

        monkeypatch.setattr(refresh, "atomic_text_write", fail_ledger_write)
        error = OSError
    before = authority.read_bytes(), ledger.read_bytes()
    db = _build(tmp_path, external=True)
    with pytest.raises(error):
        refresh.main(["--db", str(db)])
    assert (authority.read_bytes(), ledger.read_bytes()) == before


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
