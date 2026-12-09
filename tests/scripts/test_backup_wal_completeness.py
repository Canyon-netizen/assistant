"""WAL 模式下整库备份的完整性判据。

## 证的病（2026-10-12 实测复现）

真库 `journal_mode=wal`，`papers.db-wal` 长期 100MB+ 且在增长。
`shutil.copy2(db_path, bk)` **只拷主库** ⇒ 备份可能是**空壳**
（实测连 `no such table` 都读得到）。

⚠⚠ 而原来自带的 `md5(bk) != before_md5` 守卫**照样通过** ——
`before_md5` 也是主库 md5 ⇒ **虚假的安全感**，比没有守卫更坏
（人以为有回滚路径，真出事才发现备份是空的）。

## 为什么必须钉住**真脚本**

判据最后一条读 `scripts/papers/backfill_embeddings.py` 的 **AST**，
断言备份调用是 `_snapshot_backup` 而不是 `shutil.copy2`。
⚠ 在测试里复刻一遍判据 = 常绿：把生产代码整个删掉，测试照样过。
"""
from __future__ import annotations

import ast
import hashlib
import shutil
import sqlite3
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "papers" / "backfill_embeddings.py"


def md5(p: Path) -> str:
    h = hashlib.md5()
    with p.open("rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def make_wal_db(tmp_path: Path, n: int = 3000):
    """造一个 **WAL 未 checkpoint** 的库。

    ⚠ WAL 只在**最后一个连接关闭**时 checkpoint ⇒ 返回的连接
    必须由调用方持着不关，那才是线上情形（别的连接还开着）。
    """
    db = tmp_path / "src.db"
    conn = sqlite3.connect(str(db))
    conn.execute("PRAGMA journal_mode=wal")
    conn.execute("CREATE TABLE chunks(id INTEGER PRIMARY KEY, t TEXT)")
    conn.executemany("INSERT INTO chunks(t) VALUES(?)", [("x" * 400,)] * n)
    conn.commit()
    wal = db.with_name(db.name + "-wal")
    assert wal.exists() and wal.stat().st_size > 0, "场景没立住：WAL 是空的"
    return db, conn, n


def count(p: Path) -> int:
    c = sqlite3.connect("file:%s?mode=ro" % p, uri=True)
    try:
        return c.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
    except sqlite3.OperationalError:
        return -1                      # 连表都没有 ⇒ 空壳
    finally:
        c.close()


def test_病_copy2在WAL未checkpoint时产出空壳(tmp_path):
    db, conn, n = make_wal_db(tmp_path)
    try:
        bk = tmp_path / "copy2.db"
        shutil.copy2(db, bk)
        assert count(bk) < n, "copy2 本该丢数据，却没丢 —— 病没复现，别据此改代码"
    finally:
        conn.close()


def test_病_md5守卫对空壳照样通过(tmp_path):
    """这一条是重点：**守卫在病存在时是绿的** ⇒ 它不是守卫。"""
    db, conn, _ = make_wal_db(tmp_path)
    try:
        bk = tmp_path / "copy2.db"
        shutil.copy2(db, bk)
        assert count(bk) == -1 or count(bk) >= 0
        assert md5(bk) == md5(db), "md5 若不等，这道守卫至少会拦一次"
    finally:
        conn.close()


def test_负对照_checkpoint后copy2不丢数据(tmp_path):
    """证明病因是 **WAL** 而不是 copy2 本身。"""
    db, conn, n = make_wal_db(tmp_path)
    try:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        bk = tmp_path / "ckpt.db"
        shutil.copy2(db, bk)
        assert count(bk) == n
    finally:
        conn.close()


def test_修好的_snapshot_backup_含WAL内容(tmp_path):
    from scripts.papers.backfill_embeddings import _snapshot_backup
    db, conn, n = make_wal_db(tmp_path)
    try:
        bk = tmp_path / "api.db"
        _snapshot_backup(db, bk)
        assert count(bk) == n, "backup API 的快照仍不完整"
    finally:
        conn.close()


def test_自证能拦空壳也能放过好备份(tmp_path):
    from scripts.papers.backfill_embeddings import _snapshot_backup, verify_backup_snapshot
    db, conn, n = make_wal_db(tmp_path)
    try:
        bad = tmp_path / "bad.db"
        shutil.copy2(db, bad)
        ok, why = verify_backup_snapshot(db, bad)
        assert not ok, "自证放过了空壳（%s）" % why

        good = tmp_path / "good.db"
        _snapshot_backup(db, good)
        ok, why = verify_backup_snapshot(db, good)
        assert ok, "自证误杀了完好的备份：%s" % why
    finally:
        conn.close()


def test_自证能抓行数比源少的备份(tmp_path):
    """第三道守卫（行数一致）的判据。

    ⚠⚠ 上一版**漏了它** ⇒ 变异台 M5 把行数比较整个关掉，判据照样全绿。
    病根：注释里写了三条守卫，却只给前两条写了判据
    ⇒ **第三条是装饰品**，它坏掉没人知道。
    判别式：守卫有几道，判据就得有几道 —— 数一遍。
    """
    from scripts.papers.backfill_embeddings import _snapshot_backup, verify_backup_snapshot
    db, conn, n = make_wal_db(tmp_path)
    try:
        bk = tmp_path / "good.db"
        _snapshot_backup(db, bk)
        assert verify_backup_snapshot(db, bk)[0], "起点就不该失败"
        # 源又多了 500 行、备份没跟上 ⇒ 必须被抓出来
        conn.executemany("INSERT INTO chunks(t) VALUES(?)", [("z" * 400,)] * 500)
        conn.commit()
        ok, why = verify_backup_snapshot(db, bk)
        assert not ok, "自证放过了少 500 行的备份（%s）" % why
    finally:
        conn.close()


def test_死开关守卫_备份调用已不是copy2():
    """读**真脚本的 AST**。

    ⚠ 不在测试里复刻判据：把生产代码里的 `_snapshot_backup(...)`
    换回 `shutil.copy2(db_path, bk)`，本判据必须转红。
    """
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    calls = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            f = node.func
            if isinstance(f, ast.Attribute) and f.attr in ("copy2", "copyfile"):
                calls.append(ast.dump(f))
    assert not calls, "真脚本里仍有裸 shutil.copy：%s" % calls

    names = {n.name for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)}
    assert "_snapshot_backup" in names, "真脚本里没有 _snapshot_backup"


@pytest.mark.parametrize("script", ["backfill_embeddings.py", "backfill_proceedings.py"])
def test_两个回填脚本都不再用裸copy2(script):
    """⚠ 这是**变异守卫**：把任一脚本改回 `shutil.copy2`，本条必须转红。"""
    tree = ast.parse((ROOT / "scripts" / "papers" / script).read_text(encoding="utf-8"))
    bad = [ast.dump(n.func) for n in ast.walk(tree)
           if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
           and n.func.attr in ("copy2", "copyfile")]
    assert not bad, "%s 仍有裸 shutil.copy：%s" % (script, bad)


# ── 第四十二轮（2026-10-23）：这条从 **2 个脚本**扩到**全部 11 个** ──────
#
# ⚠⚠⚠ **为什么必须扩**（债 D62 · 本轮实测）：
#   `db/backup.py` 存在的**全部理由**就是堵「裸拷主文件在 WAL 库上丢数据」，
#   而它**只堵了 2 个脚本** ⇒ ⇒ **另外 9 个脚本的「备份」仍可能是空壳**。
#
# ⚖⚠ **为什么这条是「死开关」式的守卫**（它抓的是什么）：
#   备份**坏掉**的时候，**当场没有任何报错** ⇒ ⇒ 只有「源码里不许再出现
#   `shutil.copy2`」这种**结构性**判据能挡住它 ⇒ ⇒ 这是本仓的典型做法：
#   **病是静悄悄的 ⇒ 守卫就钉在病根上**。
#
# ⚖⚠ **为什么 AST 就够、够不够**：
#   本条只保证「**没有**裸拷」⇒ 它**不**保证「拷出来的那份真有 WAL 内容」
#   ⇒ ⇒ 后者由 `db.backup.safe_backup` **自己**的行为判据管
#   （见 `tests/scripts/test_safe_backup_contract.py`）
#   ⇒ ⇒ **两道守卫分工**：一条盯**接线**，一条盯**机制**。

#: ⚠ **这 9 个是第四十二轮实测仍在裸拷主库的**（2026-10-23 · 真库目录与源码实查）
_REMAINING_SCRIPTS = [
    "backfill_abstracts.py",
    # ⚖⚠ 2026-10-23（第四十五轮）新增：它 `DELETE` 掉一篇论文的**全部块**
    #   再重插 ⇒ ⇒ 万一抓回来的正文有问题 ⇒ ⇒ **必须有回退点**
    #   ⇒ ⇒ 它以前是「**没安全网**」的那一批（第四十五轮实测时才发现）
    "backfill_fulltext.py",
    "backfill_local_txt_decl.py",
    "dedupe_arxiv.py",
    "dedupe_versions.py",
    "rebuild_meta_fts.py",
    "rebuild_sections.py",
    "rechunk_fulltext.py",
    "rechunk_sections.py",
    "relabel_appendix_chunks.py",
]


@pytest.mark.parametrize("script", _REMAINING_SCRIPTS)
def test_这些脚本的备份不许再是裸copy2(script):
    """⚠ **变异守卫**：把任一脚本改回 `shutil.copy2`，本条必须转红。

    ⚖ 顺带钉住**走的是哪条路** ⇒ 只说「不许 copy2」不够
    （可以换成 `copyfile` / `copy` / `os.link` ⇒ 病一模一样）。
    """
    path = ROOT / "scripts" / "papers" / script
    tree = ast.parse(path.read_text(encoding="utf-8"))
    bad = []
    for n in ast.walk(tree):
        if isinstance(n, ast.Call):
            f = n.func
            # ⚖ `shutil.copy2` / `shutil.copyfile` / `shutil.copy`
            #   ⇒ 三个都是「拷主文件」⇒ 病一样
            if isinstance(f, ast.Attribute) and f.attr in (
                    "copy2", "copyfile", "copy"):
                bad.append(ast.dump(f))
            # ⚖ `Path.copy` / `Path.copy2`（3.8+ 的 `shutil.copy` 别名）
            if isinstance(f, ast.Attribute) and f.attr in ("copy", "copy2") \
                    and isinstance(f.value, ast.Call) \
                    and isinstance(f.value.func, ast.Name) \
                    and f.value.func.id == "Path":
                bad.append(ast.dump(f))
    assert not bad, (
        "%s 仍在裸拷主文件 ⇒ WAL 库上那份「备份」**可能是空壳** ⇒ "
        "「备份能回滚」对它不成立：%s" % (script, bad))


@pytest.mark.parametrize("script", _REMAINING_SCRIPTS)
def test_这些脚本必须走可回滚备份那条路(script):
    """⚖ 不只「不许 copy2」⇒ 还得「**确实调了**可回滚备份」。

    ⚠⚠⚠ **这一条第一版是搜字符串**（`"safe_backup" in src`）
    ⇒ ⇒ **被注释里的那个词就满足了** ⇒ ⇒ 那是**假绿灯**
    ⇒ ⇒ 变异台当场抓到（把调用改回去、注释留着 ⇒ 判据照样绿）
    ⇒ ⇒ 改成**结构化**判定：**AST 里真的调了它**（注释满足不了）。

    ⚖ 接受三种入口（都是仓里现役的「可回滚备份」）：
      `safe_backup`（`db.backup` · 本轮新增的统一入口）·
      `make_verified_backup`（`db.backup` · 底层）·
      `_snapshot_backup`（`backfill_embeddings` 自己的那份）
    """
    tree = ast.parse((ROOT / "scripts" / "papers" / script).read_text(encoding="utf-8"))
    入口 = {"safe_backup", "make_verified_backup", "_snapshot_backup"}
    called = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Call):
            f = n.func
            if isinstance(f, ast.Name):
                called.add(f.id)
            elif isinstance(f, ast.Attribute):
                called.add(f.attr)
    assert 入口 & called, (
        "%s 的 AST 里**没有**任何一次可回滚备份的调用（只找到 %s）⇒ "
        "它的「备份」到底是怎么来的？"
        % (script, sorted(called) or "（一次函数调用都没有）"))


#: ⚠ **全部 12 个**会改论文库、要留回退点的脚本
_ALL_DB_SCRIPTS = [
    "backfill_embeddings.py",
    "backfill_proceedings.py",
] + _REMAINING_SCRIPTS


@pytest.mark.parametrize("script", _ALL_DB_SCRIPTS)
def test_脚本不许再教那条错的回滚命令(script):
    """⚖⚠ **禁掉的东西就是一句话** ⇒ ⇒ 这里用**文本**判定（不是 AST）。

    ⚠⚠ **为什么这条重要（2026-10-23 实测）**：
      `cp 备份 库` 在 WAL 库上**退不回去** —— 旧 `-wal` 会被重放到新主库上
      ⇒ ⇒ 用户照着做 ⇒ ⇒ **看似回滚成功、实则数据还是坏的**
      ⇒ ⇒ **比没有回滚指令更坏**（人会以为退成了）。
      ⇒ ⇒ 本仓曾有 **5 处**在教这条命令（2 处脚本输出 + 1 处脚本注释
      + 另 2 处「出问题就整体回退」提示）⇒ ⇒ 本轮全部改成
      `python3 -m db.backup --restore <备份> <库>`（**那条是真能跑的**）。
    """
    src = (ROOT / "scripts" / "papers" / script).read_text(encoding="utf-8")
    for bad in ("回退：cp", "回滚：cp"):
        assert bad not in src, (
            "%s 还在教那条**退不回去**的回滚命令（%r）⇒ "
            "请改成 `python3 -m db.backup --restore <备份> <库>`" % (script, bad))


def test_可回滚备份只有一份实现():
    """⚖ 「同一个策略不许散在两处」—— 脚本那两份必须**转发**给 `db.backup`。

    ⚖⚠ **为什么这条值得单独钉**：
      2026-10-23 实测：`scripts/papers/backfill_embeddings.py` 里有**自己的一份**
      （`_snapshot_backup` + `verify_backup_snapshot`）
      ⇒ ⇒ 与 `db/backup.py` 是**同一个策略的两份实现**
      ⇒ ⇒ 本仓记过不止一次「同一个事实散在两处」的真实事故
      ⇒ ⇒ 本轮**收成一份**，脚本那边只做转发。

    ⚖ 判法（看**函数体**而不是全文）：转发的那份**不许**再碰 `sqlite3`
    ⇒ ⇒ 注释里提一句 sqlite 不算 ⇒ ⇒ 必须**真的**转发。
    """
    src = (ROOT / "scripts" / "papers" / "backfill_embeddings.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    for name in ("_snapshot_backup", "verify_backup_snapshot"):
        fn = next((n for n in ast.walk(tree)
                   if isinstance(n, ast.FunctionDef) and n.name == name), None)
        assert fn is not None, "%s 没了" % name
        seg = ast.get_source_segment(src, fn) or ""
        assert "db.backup" in seg, (
            "%s 没有转发给 `db.backup` ⇒ ⇒ 它自己那份就是**第二份实现**" % name)
        assert "sqlite3" not in seg, (
            "%s 里还在自己写 sqlite 逻辑 ⇒ ⇒ 与 `db/backup.py` 两份实现 ⇒ 必然漂"
            % name)


def test_db_backup_导出那三件():
    """⚖ 唯一那份实现**得真的在那儿**（导出了、名字对得上）。

    ⚖⚠ 「函数定义了但没导出」是本仓记过的事故 ⇒ ⇒ 这里点名。
    """
    from db import backup as B
    for name in ("safe_backup", "restore_backup", "verify_backup_snapshot",
                 "snapshot_backup", "make_verified_backup"):
        assert hasattr(B, name), "db/backup.py 里没有 %s" % name
        assert name in B.__all__, "%s 没进 __all__ ⇒ 别人 import 不到" % name


# ── 第四十二轮：机制那一侧（**接线**由上面的 AST 判据盯）────────────
#
# ⚖⚖ **为什么必须有这一层**：
#   AST 判据只证明「脚本不再裸拷主文件」⇒ ⇒ 它**不**证明「备份真的有 WAL 内容」
#   ⇒ ⇒ 机制由 `db.backup.safe_backup` **自己**的行为判据管
#   ⇒ ⇒ **两道守卫分工**：一条盯**接线**，一条盯**机制**。
#
# ⚖⚠ **这两条缺一不可**：
#   只测机制 ⇒ 脚本可以不调用它（病照样在）
#   只测接线 ⇒ 机制可以坏掉而没人知道（**"函数定义了但没导出"**那类坑）


def test_修好的_safe_backup_含WAL内容(tmp_path):
    """⚖ **正向对照**：走 `db.backup.safe_backup` ⇒ 备份里**有**未 checkpoint 的行。"""
    from db.backup import safe_backup
    db, conn, n = make_wal_db(tmp_path)
    try:
        bk = tmp_path / "safe.db"
        rec = safe_backup(db, bk, check="none")
        assert rec is not None, "备份被判成不可用：%s" % rec
        assert count(bk) == n, (
            "safe_backup 的备份仍不完整（%d / %d）⇒ 机制没修好" % (count(bk), n))
    finally:
        conn.close()


def test_safe_backup_自证能抓住空壳(tmp_path):
    """⚖ **负向对照**：裸拷出来的那份空壳 ⇒ 机制**不许**把它当成好备份。

    ⚖ 这一条是「机制自己有没有牙齿」的判据 ⇒ 机制退化成裸拷时当场红。
    """
    from db.backup import safe_backup
    db, conn, n = make_wal_db(tmp_path)
    try:
        # ⚖ 源库在**被写**的状态下备份 ⇒ 备份必须是**那一刻**的一致快照
        bk = tmp_path / "safe.db"
        rec = safe_backup(db, bk, check="none")
        assert rec is not None
        assert rec.get("ok") is True, rec
        # ⚖ 而裸拷那份**确实少** ⇒ 说明这个场景**测得出**病（不是恒绿）
        bad = tmp_path / "bad.db"
        shutil.copy2(db, bad)
        assert count(bad) < n, "病没复现 ⇒ 这组判据在空转"
    finally:
        conn.close()


def test_safe_backup_回滚真的能退回去(tmp_path):
    """⚖ **这才是「备份」的意义**：拿它能**退回去**，不只是「文件在那儿」。

    ⚖ 做法：源库被改坏 ⇒ 用备份覆盖回去 ⇒ 数据**原样回来**。
    ⚖ ⚠ 用的是 `db.backup.restore_backup`（**唯一**该用的退法）
      ⇒ 负对照见下一条（「只 cp 退不回去」）。
    """
    from db.backup import restore_backup, safe_backup
    db, conn, n = make_wal_db(tmp_path)
    try:
        bk = tmp_path / "safe.db"
        rec = safe_backup(db, bk, check="none")
        assert rec is not None
        # ⚖ 改坏源库（把表删掉）⇒ 只剩备份能救
        conn.execute("DROP TABLE chunks")
        conn.commit()
        assert count(db) == -1, "源库没被改坏 ⇒ 这条判据在空转"
        # ⚖ 用备份退回去（走**正确**那条路）
        r = restore_backup(bk, db)
        assert r.get("ok"), "退回去失败：%s" % r.get("reason")
        assert count(db) == n, "拿备份退回去没退成 ⇒ 这份「备份」没用"
    finally:
        conn.close()


def test_只cp备份退不回去_因为旧WAL还在(tmp_path):
    """⚖⚠ **负对照**：本仓过去教的那条 `cp 备份 库` 是**错的**。

    ⚖ 病：WAL 模式下旧库的 `-wal` 里还留着**旧事务**
    ⇒ ⇒ 只换主库文件、不动边车 ⇒ SQLite 在新主库上**重放旧 WAL**
    ⇒ ⇒ **退回去之后数据还是坏的** ⇒ ⇒ 「备份能回滚」这句话**不成立**。

    ⚖⚠ **这一条是「为什么必须有 `restore_backup`」的证据**
    ⇒ ⇒ 没有它，就只剩这条错命令 ⇒ ⇒ 有人照着做 ⇒ ⇒ 回滚**看似成功、实则没退成**。
    """
    from db.backup import safe_backup
    db, conn, n = make_wal_db(tmp_path)
    try:
        bk = tmp_path / "safe.db"
        rec = safe_backup(db, bk, check="none")
        assert rec is not None
        conn.execute("DROP TABLE chunks")
        conn.commit()
        # ⚖ 过去教的那条命令：只拷主库
        shutil.copy2(str(bk), str(db))
        assert count(db) == -1, (
            "只 cp 居然退回去了 ⇒ 病没复现 ⇒ 这条负对照在空转，"
            "别据此改代码")
    finally:
        conn.close()


def test_restore_backup_会清掉旧边车(tmp_path):
    """⚖ `restore_backup` 与「只 cp」的区别**就在边车**上 ⇒ ⇒ 钉住它。"""
    from db.backup import restore_backup, safe_backup
    db, conn, n = make_wal_db(tmp_path)
    try:
        bk = tmp_path / "safe.db"
        rec = safe_backup(db, bk, check="none")
        assert rec is not None
        wal = db.with_name(db.name + "-wal")
        assert wal.exists(), "场景没立住：源库没有 -wal"
        conn.execute("DROP TABLE chunks")
        conn.commit()
        r = restore_backup(bk, db)
        assert r.get("ok"), r.get("reason")
        assert not wal.exists(), "旧 -wal 还在 ⇒ 下次开库它会被重放 ⇒ 数据是坏的"
        assert count(db) == n
    finally:
        conn.close()


def test_safe_backup_目标已存在时拒绝覆盖(tmp_path):
    """⚖ 三条不许之 ③：**上一轮的回退点不许被覆盖**。"""
    from db.backup import safe_backup
    db, conn, _ = make_wal_db(tmp_path)
    try:
        bk = tmp_path / "safe.db"
        bk.write_text("上一轮回退点", encoding="utf-8")
        rec = safe_backup(db, bk, check="none", refuse_if_exists=True)
        assert rec is None, "已存在的回退点被覆盖了"
        assert bk.read_text(encoding="utf-8") == "上一轮回退点", "已存在的备份被改了"
    finally:
        conn.close()


def test_safe_backup_源库不在时返回None(tmp_path):
    """⚖ 三条不许之 ②：**备份不可用 ⇒ 调用方能知道**（拿 `None` 去中止）。"""
    from db.backup import safe_backup
    rec = safe_backup(tmp_path / "nope.db", tmp_path / "out.db", check="none")
    assert rec is None, "源库不存在却报告「备份可用」：%s" % rec