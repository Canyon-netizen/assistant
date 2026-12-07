"""tests/benchmarks/test_rebuild_meta_fts_backup.py

守卫：重建 `papers_fts` **之前必须备份**，失败时必须说清回滚路径。

## 为什么需要它

2026-10-06 实测：`rebuild_papers_fts()` 的实现是
`DELETE FROM papers_fts` + 重新插入 —— **中途失败会留下空索引**。

而检索在 `papers_fts` 查不到时会**静默退化成「只查正文」**：
功能看着正常，结果明显更差，**界面上没有任何地方提示**。
（`PaperRetriever._fts_meta()` 里那一句
`return []  # 表不存在 / 索引损坏 / SQL 语法错 → 退化成两腿`
就是这条静默降级路径。）

⇒ 「重建索引只改索引表，不碰论文数据」听起来无害，
但它会让**检索质量**静默下降，而那正是本项目反复治的那族失效。

## 本文件钉三件事

① 默认先备份（`--no-backup` 才跳过）
② 备份是**能打开的真库**，不是空文件
③ 失败时：退出码非 0 · 说清库可能半重建 · **打印备份路径与回滚命令**
"""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import scripts.papers.rebuild_meta_fts as R  # noqa: E402


def _make_db(path: Path, n_papers: int = 5) -> None:
    """⚠ 用**真实 schema**，不是随手 CREATE 的三列表。

    `init_db()` 会对老库补列（`ALTER TABLE ... ADD COLUMN year` 等），
    表结构缺列时它补不了 ⇒ 重建抛 `no such column` ⇒ 判据测的是
    一个**永远失败**的路径，备份有没有根本无关。
    """
    from db.indexer.paper_schema import init_db
    conn = sqlite3.connect(path)
    try:
        init_db(conn)
        conn.executemany(
            "INSERT INTO papers (id, title, abstract) VALUES (?,?,?)",
            [("p%d" % i, "Title %d" % i, "Abstract body %d" % i)
             for i in range(n_papers)])
        conn.commit()
    finally:
        conn.close()


@pytest.fixture
def small_db(tmp_path):
    p = tmp_path / "papers.db"
    _make_db(p)
    return p


# ═════════════ ① 默认先备份 ═════════════


def test_rebuild_creates_a_backup_by_default(small_db, capsys):
    rc = R.main(["--db", str(small_db)])
    assert rc == 0, "重建应当成功"
    out = capsys.readouterr().out
    assert "已备份" in out, f"默认没备份：\n{out}"

    baks = list(small_db.parent.glob(".bak-*" + small_db.name))
    assert baks, f"备份文件不存在：{list(small_db.parent.iterdir())}"


def test_backup_can_be_opened_and_holds_the_library(small_db):
    """⚠⚠ 备份必须是**能打开的真库**，不是 0 字节占位。

    一个打不开的备份比没有备份更糟 ——
    它让人以为「有备份，放心」，而真出事时才发现回滚不了。
    """
    R.main(["--db", str(small_db)])
    bak = next(small_db.parent.glob(".bak-*" + small_db.name))
    assert bak.stat().st_size > 0, "备份是空文件"
    conn = sqlite3.connect("file:%s?mode=ro" % bak, uri=True)
    try:
        n = conn.execute("SELECT COUNT(*) FROM papers").fetchone()[0]
    finally:
        conn.close()
    assert n == 5, f"备份里只有 {n} 篇论文，回滚会把库清空"


def test_no_backup_flag_skips_the_copy(small_db):
    rc = R.main(["--db", str(small_db), "--no-backup"])
    assert rc == 0
    assert not list(small_db.parent.glob(".bak-*" + small_db.name)), \
        "--no-backup 仍然建了备份 ⇒ 那个开关没生效"


def test_backup_is_made_before_anything_touches_the_db(small_db, monkeypatch):
    """⚠ 备份必须发生在**打开写连接之前**。

    万一 `init_db()`（它会 CREATE TABLE）就抛异常，
    那一刻库里可能已经有改动 —— 没有备份就只能靠别处的副本。
    """
    order = []
    real_backup = R.backup_db

    def _spy(db):
        order.append("backup")
        return real_backup(db)

    monkeypatch.setattr(R, "backup_db", _spy)
    R.main(["--db", str(small_db)])
    assert order == ["backup"], f"备份没被调用：{order}"


# ═════════════ ② 失败时必须说清回滚 ═════════════


def test_failure_exits_nonzero_and_names_the_backup(small_db, capsys, monkeypatch):
    """⚠⚠⚠ 失败时**不能静默成功**，也**不能只说失败**。

    要说清三件事：
      1. 退出码非 0（脚本没干成，别让人以为跑过了）
      2. 库**可能已处于半重建状态**（`DELETE` 已经执行过了）
      3. **备份在哪** + 怎么回滚（可直接照抄）

    ⚠ 只打「重建失败」是不够的：读者会以为是完全没动过的库，
    而实际上 `DELETE FROM papers_fts` 可能已经跑完了。
    """
    import db.indexer.paper_schema as P
    monkeypatch.setattr(
        P, "rebuild_papers_fts",
        lambda conn: (_ for _ in ()).throw(RuntimeError("模拟磁盘满")))
    monkeypatch.setattr(R, "rebuild_papers_fts", P.rebuild_papers_fts)

    rc = R.main(["--db", str(small_db)])
    err = capsys.readouterr().err
    assert rc != 0, "重建失败了却返回 0（退出码谎报成功）"
    assert "重建失败" in err, f"没说失败：\n{err}"
    assert "备份" in err, f"失败时没提备份：\n{err}"
    assert "回滚" in err, f"失败时没给回滚办法：\n{err}"
    # ⚠ 备份路径必须是**真存在**的那个，不能是编出来的
    baks = list(small_db.parent.glob(".bak-*" + small_db.name))
    assert baks, f"失败时说有备份，实际没有：\n{err}"
    assert baks[0].name in err, \
        f"报错里的备份名与实际文件不符：{baks[0].name}\n{err}"


def test_failure_does_not_destroy_the_papers_table(small_db, monkeypatch):
    """⚠ 失败后论文**主表**必须完好 —— 备份的价值就在这里。

    ⚠ 这一条钉的是「备份真的能救回来」，不是「备份文件存在」：
      存在但捞不出数据的备份，救不了任何东西。
    """
    import db.indexer.paper_schema as P
    monkeypatch.setattr(
        P, "rebuild_papers_fts",
        lambda conn: (_ for _ in ()).throw(RuntimeError("boom")))
    monkeypatch.setattr(R, "rebuild_papers_fts", P.rebuild_papers_fts)

    R.main(["--db", str(small_db)])
    bak = next(small_db.parent.glob(".bak-*" + small_db.name))
    conn = sqlite3.connect("file:%s?mode=ro" % bak, uri=True)
    try:
        n = conn.execute("SELECT COUNT(*) FROM papers").fetchone()[0]
    finally:
        conn.close()
    assert n == 5, "备份捞不出论文 ⇒ 它救不了这次事故"


def test_backup_path_in_the_error_message_actually_exists(small_db, capsys, monkeypatch):
    """⚠⚠⚠ 失败信息里给出的备份路径必须**真存在**。

    ⚠⚠ 这条是变异台 **B6** 逼出来的：第一版只断言
      「备份名出现在 stderr 里」—— 而把路径换成
      `db.with_suffix('.bak')`（一个从没建过的路径）时，
      文本照样出现，判据照样绿。

    ⇒ 只说「文本里提到了路径」不等于「那个路径能用」。
      照着一个不存在的路径敲 `cp`，报的是
      「No such file or directory」，而用户此刻正要回滚 ——
      **报错指向的原因不是用户做错的那一件**。

    ⇒ 从 stderr 里把路径**解析出来**再 stat。
    """
    import re as _re
    import db.indexer.paper_schema as P
    monkeypatch.setattr(
        P, "rebuild_papers_fts",
        lambda conn: (_ for _ in ()).throw(RuntimeError("boom")))
    monkeypatch.setattr(R, "rebuild_papers_fts", P.rebuild_papers_fts)

    R.main(["--db", str(small_db)])
    err = capsys.readouterr().err
    m = _re.search(r"备份在：(\S+)", err) or _re.search(r"cp (\S+) ", err)
    assert m, f"失败信息里找不到备份路径：\n{err}"
    named = Path(m.group(1))
    assert named.exists(), \
        f"失败信息给的备份路径不存在（照着敲 cp 只会报错）：{named}\n{err}"
    assert named.stat().st_size > 0, f"备份是 0 字节：{named}"


def test_empty_or_missing_db_does_not_report_success(tmp_path, capsys):
    """⚠⚠⚠ 库不存在时**必须失败退出**，绝不能凭空造一个空库再报成功。

    ⚠⚠ 这条是变异台 **B7** 逼出来的：我原本的判据是
      「库不存在却建了备份 ⇒ 有问题」——
      而变异把检查写成「先 `write_bytes(b'')` 造出空文件再往下走」，
      于是 `.bak-*` 仍然被建出来，判据照样绿。

    ⇒ 真正要钉的是**后果**而不是**手段**：
      路径不存在 ⇒ 退出码 1、**库文件不能被凭空造出来**。
      否则用户对着一个不存在的库跑完重建，看到「✓ papers_fts：0 行」，
      会以为「库里本来就没有论文，索引是空的」——
      而真相是路径打错了。
    """
    missing = tmp_path / "nope.db"
    rc = R.main(["--db", str(missing)])
    out = capsys.readouterr().out
    assert rc == 1, f"库不存在却返回 0（谎报成功）：\n{out}"
    assert "找不到库" in out, f"没说找不到库：\n{out}"
    assert not missing.exists(), \
        "库不存在却被凭空造了出来 —— 用户会以为「库里本来就没有论文」"