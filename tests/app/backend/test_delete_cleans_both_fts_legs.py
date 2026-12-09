# -*- coding: utf-8 -*-
"""`delete_paper` 必须把**两条** FTS 腿都清干净。

## 缺陷

`delete_paper` 显式清 `chunks_fts` / `chunks` / `paper_authors` / `papers`，
**唯独漏了 2026-10-02 才加进来的 `papers_fts`**。那份清单是照着
`chunks_fts` 写的，加新腿时没人回来补。

实测（真库副本 + 真实 `library.delete_paper`）：

    删前 {"body": {"state":"ok","rows":51958}, "meta": {"state":"ok","rows":837}}
    删后 {"body": {"state":"ok","rows":51874}, "meta": {"state":"stale","rows":837}}
    孤儿行 papers_fts=1  chunks_fts=0

⇒ 删**任意一篇**论文，`meta` 腿就永久翻成 `stale`。

## 为什么这不只是「界面多一句警告」

用户看到的是「⚠ 标题/摘要索引未建 / 与库对不上」+ 一条
`python3 -m scripts.papers.rebuild_meta_fts`。照做之后孤儿被洗掉、警告消失 ——
**问题被掩盖而不是被报告**。而真相是「索引好好地建着，只是不该在的
那篇留下了行」。

更糟的是这条缺陷会**反过来污染另一道守卫**：
`test_library_api.py::_counts` 当年也没有 `papers_fts` 这一项，
于是 `test_delete_cascades_all_derived_tables` 在这个缺陷上**照样全绿**。
两边同一种漏法：加新腿时没人回头把旧清单补上。

## 判据为什么要自带夹具

`test_library_api.py` 的 `papers_db` 夹具**根本不建 `papers_fts` 表**
（实测 `meta_fts = 0`），所以在它上面测删除，那段代码是**空转**的。
判据写在没走过出错路径的夹具上，等于没有判据 —— 这一点已写进
那个文件的断言注释里。

本文件的夹具自己建表、自己灌行、自己走真实路由（TestClient）。

## 变异清单

1. 删掉 `DELETE FROM papers_fts` 那一行 → 全部判红
2. 把 `if "papers_fts" in tables` 去掉（表不存在时直接抛）→ 表缺失用例判红
"""
import os
import sqlite3
import sys

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, os.getcwd())

from app.backend import library  # noqa: E402

SEED = [
    ("2607.18955v2", "Attention Is All You Need", 3),
    ("2608.14856v1", "Graph Neural Networks for Recommendation", 2),
]


def _make_db(path):
    c = sqlite3.connect(str(path))
    c.executescript(
        """
        CREATE TABLE papers (id TEXT PRIMARY KEY, title TEXT, abstract TEXT,
                             year INTEGER, url TEXT, source TEXT,
                             meta_json TEXT, added_at REAL);
        CREATE TABLE chunks (id INTEGER PRIMARY KEY, paper_id TEXT, seq INTEGER,
                             text TEXT);
        CREATE VIRTUAL TABLE chunks_fts USING fts5(
            text, paper_id UNINDEXED, tokenize='unicode61');
        -- ⚠ papers_fts 2026-10-02 才加进来。夹具**必须**建它并灌行，
        --   否则被测的那段删除代码整段空转（本项目栽过三次）。
        CREATE VIRTUAL TABLE papers_fts USING fts5(
            title, abstract, paper_id UNINDEXED, tokenize='unicode61');
        CREATE TABLE embeddings (id INTEGER PRIMARY KEY, chunk_id INTEGER,
                                 vector BLOB);
        CREATE TABLE paper_authors (paper_id TEXT, name TEXT, ord INTEGER);
        """)
    for pid, title, n in SEED:
        c.execute("INSERT INTO papers VALUES (?,?,?,?,?,?,?,?)",
                  (pid, title, "摘要：" + title, 2026, "u", "arxiv", None, 0.0))
        for i in range(n):
            c.execute("INSERT INTO chunks (paper_id, seq, text) VALUES (?,?,?)",
                      (pid, i, "正文块 %s-%d" % (pid, i)))
            c.execute("INSERT INTO chunks_fts (text, paper_id) VALUES (?,?)",
                      ("正文块 %s-%d" % (pid, i), pid))
        c.execute("INSERT INTO papers_fts (title, abstract, paper_id) "
                  "VALUES (?,?,?)", (title, "摘要：" + title, pid))
    c.commit()
    c.close()


@pytest.fixture()
def env(tmp_path, monkeypatch):
    db = tmp_path / "papers.db"
    _make_db(db)
    monkeypatch.setenv("PAPERS_DB", str(db))
    app = FastAPI()
    library.register_library_routes(app)
    return TestClient(app), db


def _rows(db, table, pid):
    c = sqlite3.connect(str(db))
    try:
        return c.execute("SELECT COUNT(*) FROM %s WHERE paper_id=?" % table,
                         (pid,)).fetchone()[0]
    finally:
        c.close()


def _orphans(db):
    c = sqlite3.connect(str(db))
    try:
        return (
            c.execute("SELECT COUNT(*) FROM papers_fts WHERE paper_id NOT IN "
                      "(SELECT id FROM papers)").fetchone()[0],
            c.execute("SELECT COUNT(*) FROM chunks_fts WHERE paper_id NOT IN "
                      "(SELECT id FROM papers)").fetchone()[0],
        )
    finally:
        c.close()


def _legs(cli):
    return cli.get("/api/papers/stats").json()["index_legs"]


# ── ① 删一篇之后两条腿都不能留下孤儿 ───────────────────────────────

def test_删论文后两条fts腿都不留孤儿(env):
    cli, db = env
    pid = SEED[0][0]
    assert _rows(db, "papers_fts", pid) == 1, "夹具前提：删之前该篇在 papers_fts 里"

    r = cli.delete("/api/papers/" + pid)
    assert r.status_code == 200 and r.json()["deleted"] is True

    assert _rows(db, "papers_fts", pid) == 0, \
        "papers_fts 留下了孤儿行 ⇒ 标题那条腿从此一直报 stale"
    assert _rows(db, "chunks_fts", pid) == 0
    meta_orph, body_orph = _orphans(db)
    assert (meta_orph, body_orph) == (0, 0), "有孤儿：%r" % ((meta_orph, body_orph),)


def test_本文件核心_删一篇之后标题腿必须仍然是ok(env):
    """这一条是缺陷的**用户可见后果**，比「没有孤儿行」更贴近问题。

    真实库实测（修前）：
      删前 meta = {"state":"ok","rows":837}
      删后 meta = {"state":"stale","rows":837}   ← 行数没掉，但状态翻了
    ⇒ 界面上「⚠ 标题/摘要索引」从此一直报警，而真相是「多了一行不该在的」。
    """
    cli, db = env
    before = _legs(cli)
    assert before["meta"]["state"] == "ok", "夹具前提：删之前标题腿是 ok：%r" % before
    assert before["body"]["state"] == "ok"

    cli.delete("/api/papers/" + SEED[0][0])
    after = _legs(cli)
    assert after["meta"]["state"] == "ok", (
        "删一篇就把标题腿打成 %r ⇒ 界面开始报警，而索引其实好好的"
        % after["meta"])
    assert after["meta"]["rows"] == 1, "行数应当跟着 papers 一起少 1"
    assert after["body"]["state"] == "ok", "正文腿不该受影响：%r" % after


# ── ② 别的论文不受影响（别为了修一条而误伤） ───────────────────────

def test_只删指定那篇_别的论文数据不动(env):
    cli, db = env
    other = SEED[1][0]
    before_meta = _rows(db, "papers_fts", other)
    before_body = _rows(db, "chunks_fts", other)
    cli.delete("/api/papers/" + SEED[0][0])
    assert _rows(db, "papers_fts", other) == before_meta > 0
    assert _rows(db, "chunks_fts", other) == before_body > 0


# ── ③ 老库没有 papers_fts 表时不能崩 ──────────────────────────────

def test_老库没有papers_fts表时删除照常(env, tmp_path):
    """`papers_fts` 是 2026-10-02 才加的，所有老库都没有这张表。

    ⇒ 清理必须像 `chunks_fts` 那样先 `if ... in tables` 判断。
      无条件 DELETE 会在老库上抛 `no such table`，
      而结果是**删除失败** —— 用户点删除，论文还在。
    """
    cli, db = env
    c = sqlite3.connect(str(db))
    c.execute("DROP TABLE papers_fts")
    c.commit()
    c.close()

    r = cli.delete("/api/papers/" + SEED[0][0])
    assert r.status_code == 200, r.text
    assert r.json().get("deleted") is True, \
        "老库（无 papers_fts）上删除必须照常成功，实测：%s" % r.text
    legs = _legs(cli)
    assert legs["meta"]["state"] == "missing", \
        "表真的不在了 ⇒ 这一腿必须是 missing：%r" % legs["meta"]
