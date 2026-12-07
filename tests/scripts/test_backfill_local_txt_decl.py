r"""补 `local_txt` 声明的回填脚本判据（2026-10-07）。

## 要防的是什么

`ingest_arxiv` 从来不记 `local_txt`（`db/arxiv_source.py:390` 的注释
标注为「没做」），于是抓取下到磁盘的全文**没有任何论文行认领**。
实测后果：磁盘 929 个 .txt 里 **143 个是孤儿**，其中 **93 个被 doctor
判成「别删 —— 它们是各自论文唯一在库的全文」**。

⚠ 那 93 个不是真危险，是**元数据缺失**：论文行在、块也切了，
只是没人告诉系统「这个 .txt 是它的原文」。

补完声明后：本地源 786→**871**、孤儿 143→**58**、
「别删」93→**8**，而 `papers/chunks/embeddings` **一个没动**。

## 判据清单

| 判据 | 挡住的坏 | 变异 |
|---|---|---|
| B1 base id 去版本后缀 | 不去后缀 ⇒ arxiv 论文永远对不上（id 全带 `vN`，文件名不带） | 去掉 `v\d+$` |
| B2 只补「唯一对应」的 | 一个 id 对多个 .txt 时乱挑一个 ⇒ 张冠李戴 | 去掉歧义检查 |
| B3 不覆盖已有声明 | 覆盖 ⇒ 784 篇已有路径被改坏 | 去掉 `if meta.get("local_txt")` |
| B4 只在文件真存在时写 | 写一个指向不存在文件的声明 ⇒ 体检报「声明了但文件不在」 | 去掉 `isfile` |
| B5 写入带标记 | 无法事后区分「回填的」与「原本就有的」⇒ 无法回滚 | 去掉 `local_txt_backfilled` |
| B6 事务 + 备份 | 中途失败留下半写 ⇒ 库被改坏 | 去掉 `BEGIN`/`rollback` |

⚠⚠ **判据只用临时库**：真库是用户数据，判据碰它一次就是事故。
   （CLAUDE.md 记的那次：`doctor.check()` 体检真库导致整个
   `tests/scripts` 目录被污染。）
"""
from __future__ import annotations

import importlib.util
import json
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _load():
    """按文件路径加载脚本（它不在包里，`import scripts.x` 不可靠）。"""
    spec = importlib.util.spec_from_file_location(
        "backfill_local_txt_decl", ROOT / "scripts" / "papers" / "backfill_local_txt_decl.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture()
def mod():
    return _load()


def _make_db(tmp_path: Path, rows) -> Path:
    """造一个只有 papers 表的最小库。`rows` = [(id, meta_dict), ...]

    ⚠⚠ 必须带 `source` 列：扫描只查 `WHERE source='arxiv'`。
      第一版夹具漏了它 ⇒ 5 条判据全红在
      `sqlite3.OperationalError: no such column: source` ——
      **症状在夹具，不在被测代码**。判据红 ≠ 代码错，先问它量的是什么。
    """
    db = tmp_path / "p.db"
    conn = sqlite3.connect(str(db))
    conn.execute("CREATE TABLE papers (id TEXT PRIMARY KEY, source TEXT, "
                 "meta_json TEXT)")
    for pid, meta in rows:
        conn.execute("INSERT INTO papers VALUES (?,?,?)",
                     (pid, "arxiv", json.dumps(meta, ensure_ascii=False)))
    conn.commit()
    conn.close()
    return db


# ── B1：base id 必须去掉版本后缀 ─────────────────────────────────
def test_B1_base_id_strips_version_suffix(mod):
    """⚠ 实测：库里 arxiv 的 id **3485/3485 全带 `vN`**，
    而磁盘文件名不带 ⇒ 不去后缀就永远配不上。"""
    assert mod._base_id("2610.01463v1") == "2610.01463"
    assert mod._base_id("2601.16399v6") == "2601.16399"
    # ⚠ 否定控制：不是 v 结尾的不能乱改
    assert mod._base_id("10.1101/2025.11.14.688412v3") == \
        "10.1101/2025.11.14.688412"
    assert mod._base_id("2305.16291v1") == "2305.16291"


def test_B1b_matches_file_without_version(tmp_path, mod):
    """端到端：id 带 v1、文件不带 ⇒ 必须能配上。"""
    papers = tmp_path / "papers"
    papers.mkdir()
    (papers / "2610.01463.txt").write_text("full text here", encoding="utf-8")
    db = _make_db(tmp_path, [("2610.01463v1", {})])
    rep = mod.scan(db, papers)
    assert len(rep["candidates"]) == 1, \
        "带 vN 的 id 配不上不带版本的文件 ⇒ 全都成了孤儿"
    assert rep["candidates"][0]["id"] == "2610.01463v1"


# ── B2：歧义不许猜 ───────────────────────────────────────────────
def test_B2_ambiguous_id_is_skipped_not_guessed(tmp_path, mod):
    """一个 base 对应多个 .txt ⇒ **不猜**，如实记下让人判断。

    ⚠ 猜错的后果不是「分不清」，是**把 A 论文的原文指给 B** ——
    之后「全文视图」会给错内容，而没有任何东西会说它错。
    """
    papers = tmp_path / "papers"
    papers.mkdir()
    (papers / "2601.00322.txt").write_text("version one", encoding="utf-8")
    (papers / "2601.00322v2.txt").write_text("version two", encoding="utf-8")
    db = _make_db(tmp_path, [("2601.00322v1", {})])
    rep = mod.scan(db, papers)
    assert rep["candidates"] == [], "有歧义还照样写 ⇒ 会张冠李戴"
    assert rep["skipped_ambiguous"], "歧义必须被记下来，不是静默丢掉"


# ── B3：不许覆盖已有声明 ─────────────────────────────────────────
def test_B3_never_overwrites_existing_declaration(tmp_path, mod):
    db = _make_db(tmp_path, [("2610.01463v1", {"local_txt": "/原/路径.txt"})])
    papers = tmp_path / "papers"
    papers.mkdir()
    (papers / "2610.01463.txt").write_text("new one", encoding="utf-8")
    res = mod.apply(db, [{"id": "2610.01463v1",
                          "path": str(papers / "2610.01463.txt")}],
                    tmp_path / "bak.db")
    assert res["written"] == 0, "覆盖了已有声明"
    conn = sqlite3.connect(str(db))
    meta = json.loads(conn.execute(
        "SELECT meta_json FROM papers WHERE id='2610.01463v1'").fetchone()[0])
    conn.close()
    assert meta["local_txt"] == "/原/路径.txt", meta


def test_B3b_already_declared_are_counted_not_written(tmp_path, mod):
    db = _make_db(tmp_path, [
        ("2601.00001v1", {"local_txt": "/a.txt"}),
        ("2601.00002v1", {}),
    ])
    papers = tmp_path / "papers"
    papers.mkdir()
    for n in ("2601.00001", "2601.00002"):
        (papers / (n + ".txt")).write_text("x", encoding="utf-8")
    rep = mod.scan(db, papers)
    assert rep["already_declared"] == 1
    assert len(rep["candidates"]) == 1
    assert rep["candidates"][0]["id"] == "2601.00002v1"


# ── B4：只写文件真存在的 ─────────────────────────────────────────
def test_B4_skips_when_file_missing(tmp_path, mod):
    """声明一个不存在的路径 ⇒ 体检立刻报「声明了但文件已不在」。

    ⚠ 那正是本脚本要消灭的病症 —— 自己不能去制造它。
    """
    db = _make_db(tmp_path, [("2610.01463v1", {})])
    res = mod.apply(db, [{"id": "2610.01463v1",
                          "path": str(tmp_path / "不存在.txt")}],
                    tmp_path / "bak.db")
    assert res["written"] == 0, "给不存在的文件写了声明"
    assert res["skipped_missing"] == 1


# ── B5：写入必须带标记，否则无法回滚 ─────────────────────────────
def test_B5_backfilled_entries_are_marked(tmp_path, mod):
    """⚠ 没有标记就无法事后区分「回填的」与「本来就有的」。

    而这个脚本是要往**用户真实库**里写的 —— 没有标记就没有干净的回滚路径。
    """
    papers = tmp_path / "papers"
    papers.mkdir()
    f = papers / "2610.01463.txt"
    f.write_text("text", encoding="utf-8")
    db = _make_db(tmp_path, [("2610.01463v1", {})])
    mod.apply(db, [{"id": "2610.01463v1", "path": str(f)}], tmp_path / "bak.db")
    conn = sqlite3.connect(str(db))
    meta = json.loads(conn.execute(
        "SELECT meta_json FROM papers WHERE id='2610.01463v1'").fetchone()[0])
    conn.close()
    assert meta.get("local_txt_backfilled"), \
        "没打标记 ⇒ 回滚时无法只撤这次写的"
    assert meta["local_txt"] == str(f)


# ── B6：事务 + 备份 ─────────────────────────────────────────────
def test_B6_writes_backup_before_touching_db(tmp_path, mod):
    papers = tmp_path / "papers"
    papers.mkdir()
    f = papers / "2610.01463.txt"
    f.write_text("text", encoding="utf-8")
    db = _make_db(tmp_path, [("2610.01463v1", {})])
    bak = tmp_path / "bak.db"
    mod.apply(db, [{"id": "2610.01463v1", "path": str(f)}], bak)
    assert bak.is_file(), "没备份就改了库"
    # 备份里必须是**改之前**的状态
    conn = sqlite3.connect(str(bak))
    meta = json.loads(conn.execute(
        "SELECT meta_json FROM papers WHERE id='2610.01463v1'").fetchone()[0])
    conn.close()
    assert not meta.get("local_txt"), "备份里已经是改过的状态 ⇒ 备份无意义"


def test_B6b_missing_paper_row_is_skipped(tmp_path, mod):
    """论文行不在了 ⇒ 跳过，不能凭空造一行。"""
    papers = tmp_path / "papers"
    papers.mkdir()
    f = papers / "x.txt"
    f.write_text("t", encoding="utf-8")
    db = _make_db(tmp_path, [])
    res = mod.apply(db, [{"id": "ghost", "path": str(f)}], tmp_path / "bak.db")
    assert res["written"] == 0
    assert res["skipped_missing"] == 1


def test_B6c_midway_failure_leaves_no_half_written_db(tmp_path, mod):
    """中途失败必须**全部回滚**，不能留下半写。

    ⚠ 这一条是被变异台架逼出来的：把 `BEGIN` 那行删掉，台架判**仍绿**
    —— 因为当时没有判据制造「中途失败」。而半写的后果很具体：
    前 N 篇已写、后 N 篇没写，**库处于一个谁都没设计过的中间态**，
    而脚本还报了错误。⇒ 「有事务」不等于「事务被验证过」。

    ⚠⚠ 手法换过两次，两次都是**夹具在骗我**，值得记下：
      1. monkeypatch `sqlite3.Connection.execute` ⇒ `AttributeError: read-only`
         （它是 C 扩展暴露的只读属性，python 层根本打不上去）；
      2. `set_authorizer` 数 SQLITE_UPDATE 次数 ⇒ 整个 apply 只触发 **1 个**
         事件（sqlite 按 `(action, arg2)` 去重合并）⇒ 数不出「第 N 条」。
    ⇒ 最后让 `apply` 暴露 `_connect` 注入点：**打桩打不进去就变成参数**，
      比任何间接手法都可靠。
    """
    papers = tmp_path / "papers"
    papers.mkdir()
    for n in ("2601.00001", "2601.00002"):
        (papers / (n + ".txt")).write_text(n, encoding="utf-8")
    db = _make_db(tmp_path, [("2601.00001v1", {}), ("2601.00002v1", {})])

    cands = [{"id": "2601.00001v1", "path": str(papers / "2601.00001.txt")},
             {"id": "2601.00002v1", "path": str(papers / "2601.00002.txt")}]

    state = {"n": 0}
    real_connect = sqlite3.connect

    def flaky_connect(path):
        """包一层：数到第 2 次 UPDATE 就真抛。"""
        conn = real_connect(path)
        real_update = conn.cursor()          # 占位，真正的拦截在下面

        class Proxy:
            def __init__(self, c):
                self._c = c

            def execute(self, sql, *a, **kw):
                if sql.strip().upper().startswith("UPDATE"):
                    state["n"] += 1
                    if state["n"] == 2:
                        raise sqlite3.OperationalError("no such table: papers")
                return self._c.execute(sql, *a, **kw)

            def commit(self):
                return self._c.commit()

            def rollback(self):
                return self._c.rollback()

            def close(self):
                return self._c.close()

        return Proxy(conn)

    res = mod.apply(db, cands, tmp_path / "bak.db", _connect=flaky_connect)

    assert state["n"] == 2, "夹具没造出中途失败（只触发了 %d 次）" % state["n"]
    assert res["errors"], "中途失败必须被报告，而不是静默"
    assert res["written"] == 0, \
        "报告写了 %d 条，但中途失败后不该有任何一条生效" % res["written"]

    conn = sqlite3.connect(str(db))
    left = [json.loads(r[0] or "{}").get("local_txt")
            for r in conn.execute("SELECT meta_json FROM papers")]
    conn.close()
    assert not any(left), \
        "中途失败后库里留下了半写的数据：%r" % left


# ── B7：损坏的 meta_json 不能让整个扫描崩掉 ─────────────────────
def test_B7_corrupt_meta_does_not_crash_scan(tmp_path, mod):
    """⚠ 真库是长期演进的产物，meta_json 坏了不该让体检工具整个炸掉。"""
    papers = tmp_path / "papers"
    papers.mkdir()
    (papers / "2610.00001.txt").write_text("x", encoding="utf-8")
    db = tmp_path / "p.db"
    conn = sqlite3.connect(str(db))
    conn.execute("CREATE TABLE papers (id TEXT PRIMARY KEY, source TEXT, "
                 "meta_json TEXT)")
    conn.execute("INSERT INTO papers VALUES (?,?,?)",
                 ("2610.00001v1", "arxiv", "{ 这不是 json"))
    conn.execute("INSERT INTO papers VALUES (?,?,?)",
                 ("2610.00002v1", "arxiv", "null"))
    conn.commit()
    conn.close()
    rep = mod.scan(db, papers)
    assert rep["papers_total"] == 2
    assert len(rep["candidates"]) >= 1, "坏 meta 的那篇也该被补上"


# ── B8：默认不许写 ───────────────────────────────────────────────
def test_B8_main_defaults_to_dry_run(tmp_path, monkeypatch, capsys):
    """⚠ 往真库写的脚本，**默认必须是只读** —— 要写必须显式 `--apply`。"""
    papers = tmp_path / "papers"
    papers.mkdir()
    (papers / "2610.01463.txt").write_text("x", encoding="utf-8")
    db = _make_db(tmp_path, [("2610.01463v1", {})])
    monkeypatch.setattr(sys, "argv",
                        ["x", "--db", str(db), "--papers-dir", str(papers)])
    mod = _load()
    rc = mod.main()
    assert rc == 0
    assert "dry-run" in capsys.readouterr().out
    conn = sqlite3.connect(str(db))
    meta = json.loads(conn.execute("SELECT meta_json FROM papers").fetchone()[0])
    conn.close()
    assert not meta.get("local_txt"), "没给 --apply 却真写了"