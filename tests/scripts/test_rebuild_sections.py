# -*- coding: utf-8 -*-
"""`scripts/papers/rebuild_sections.py` 的判据。

## 为什么这个文件存在：一条**真的**事故（2026-10-05）

我写了重建脚本，第一次 `--apply` 的自检当场报红：

    [✗] chunks 与 FTS 数量一致（46881 vs 46095）

差 **786** —— 正好等于论文数。根因：

    DELETE FROM chunks_fts WHERE paper_id = ?      # 删掉该篇**全部** FTS 行
    # 下面只重插 seq>=1 的新块，seq=0 的中文摘要卡**没被插回来**

⇒ 786 张中文摘要卡变成「chunks 里有、FTS 里没有」的孤儿。
⇒ 后果是**中文检索整体归零，而英文查询照样能回**
（摘要卡是中文，arXiv 全文是英文，`cjk_segment()` 让中文查询去匹配汉字，
  全文里根本没有那些汉字）—— 只测英文根本发现不了。
`rechunk_fulltext.py` 的 docstring 记过同一次事故。

⚠ 所以这里断的不只是「数量相等」：
   **总数相等也可能对错抵消**（一篇多的另一篇少的）⇒ 必须逐篇核。
"""
from __future__ import annotations

import importlib.util
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

SCRIPT = ROOT / "scripts" / "papers" / "rebuild_sections.py"


def _load():
    spec = importlib.util.spec_from_file_location("rebuild_sections", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture()
def tiny(tmp_path):
    """造一个 2 篇的库 + 2 个 `.txt`，每篇一张中文摘要卡 + 几段英文全文。

    ⚠ 摘要卡刻意写成**含汉字**的 —— 这样「它还在不在 FTS 里」可以直接用
      CJK 查询验出来，而不是只看行数。
    """
    db = tmp_path / "papers.db"
    pdir = tmp_path / "papers"
    pdir.mkdir()
    con = sqlite3.connect(str(db))
    con.executescript("""
        CREATE TABLE papers (id TEXT PRIMARY KEY, title TEXT, abstract TEXT,
                             year INTEGER, venue TEXT, url TEXT, pdf_path TEXT,
                             citation_count INTEGER, source TEXT,
                             added_at TEXT, meta_json TEXT);
        CREATE TABLE chunks (id INTEGER PRIMARY KEY AUTOINCREMENT,
                             paper_id TEXT, seq INTEGER, text TEXT,
                             section TEXT, tokens INTEGER);
        CREATE VIRTUAL TABLE chunks_fts USING fts5(
            text, chunk_id UNINDEXED, paper_id UNINDEXED, tokenize='unicode61');
        CREATE TABLE embeddings (id INTEGER PRIMARY KEY AUTOINCREMENT,
                                 chunk_id INTEGER REFERENCES chunks(id)
                                     ON DELETE CASCADE,
                                 dim INTEGER, vector BLOB, model TEXT);
        CREATE TABLE paper_authors (paper_id TEXT, name TEXT, position INTEGER);
        CREATE VIRTUAL TABLE papers_fts USING fts5(
            title, abstract, paper_id UNINDEXED, tokenize='unicode61');
    """)
    from indexer.search import cjk_segment

    body = ("1 Introduction\nintro text here\n\n"
            "27.78%\ntable residue line\n\n"          # 脏标题
            "2 Related Work\nrelated body here\n\n"
            "73.91 ms\nlatency row\n\n"              # 脏标题
            "3 Conclusion\nconclusion body\n")
    for pid, cn_card in (("P1", "扩散模型的受控生成方法研究"), ("P2", "图神经网络训练")):
        con.execute("INSERT INTO papers (id, title) VALUES (?, ?)",
                    (pid, "Paper %s" % pid))
        cur = con.execute(
            "INSERT INTO chunks (paper_id, seq, text, section, tokens) "
            "VALUES (?, 0, ?, '', 0)", (pid, cn_card))
        con.execute("INSERT INTO chunks_fts (text, chunk_id, paper_id) "
                    "VALUES (?, ?, ?)", (cjk_segment(cn_card), cur.lastrowid, pid))
        (pdir / ("%s.txt" % pid)).write_text(
            "Title: Paper %s\nAuthor: X\n\n%s" % (pid, body), encoding="utf-8")
    con.commit()
    con.close()
    return db, pdir


def _run(db, pdir, *extra):
    cmd = [sys.executable, "-B", str(SCRIPT), "--db", str(db),
           "--papers-dir", str(pdir), *extra]
    p = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True,
                       timeout=300)
    return p.returncode, (p.stdout or "") + (p.stderr or "")


def test_默认是dry_run且不改库(tiny):
    db, pdir = tiny
    before = db.read_bytes()
    rc, out = _run(db, pdir)
    assert rc == 0, out
    assert "dry-run" in out
    assert db.read_bytes() == before, "dry-run 竟然动了库"


def test_apply必须配备份(tiny):
    db, pdir = tiny
    rc, out = _run(db, pdir, "--apply")
    assert rc == 3, out
    assert "--backup" in out
    assert "拒绝执行" in out


def test_备份已存在就拒绝覆盖(tiny):
    db, pdir = tiny
    bk = tmp_path = db.parent / "x.bak.db"
    bk.write_bytes(b"not a real backup")
    rc, out = _run(db, pdir, "--apply", "--backup", str(bk))
    assert rc == 3, out
    assert bk.read_bytes() == b"not a real backup", "备份被覆盖了"


def test_中文摘要卡必须还在FTS里(tiny, tmp_path):
    """⚠ 本轮真踩的 bug：摘要卡留在 chunks、却从 FTS 消失 ⇒ 中文检索归零。

    ⚠ 查询必须走**产品自己的**表达式构造，不能手写 `"扩散模型"`：
      `cjk_segment()` 把汉字逐字拆开（`扩散模型` → `扩 散 模 型`），
      而 `_fts_query()` 生成的短语也是拆开过的 ——
      手写原词是 FTS5 里的 phrase query，匹配不上。
    """
    import re

    from indexer.search import _fts_query

    def cjk_expr(q):
        parts = re.findall(r'"((?:[一-鿿]+ )*[一-鿿]+)"', _fts_query(q))
        return parts[0] if parts else ""

    db, pdir = tiny
    rc, out = _run(db, pdir, "--apply", "--backup", str(tmp_path / "b.db"))
    assert rc == 0, out
    con = sqlite3.connect(str(db))
    try:
        # ⚠ 先自证夹具：这个查询在**重建前**就该命中，否则下面的断言在测空形状
        con0 = sqlite3.connect(str(tmp_path / "b.db"))
        try:
            pre = con0.execute(
                "SELECT COUNT(*) FROM chunks_fts WHERE chunks_fts MATCH ?",
                (cjk_expr("扩散模型"),)).fetchone()[0]
        finally:
            con0.close()
        assert pre == 1, (
            "夹具自证失败：重建前只有 P1 的摘要卡含「扩散模型」，应命中 1，实得 %d"
            "（=0 说明表达式构造错了，=2 说明 FTS 里混进了全文块）" % pre)

        for pid, kw in (("P1", "扩散模型"), ("P2", "图神经网络")):
            n = con.execute(
                "SELECT COUNT(*) FROM chunks_fts WHERE chunks_fts MATCH ? "
                "AND paper_id = ?", (cjk_expr(kw), pid)).fetchone()[0]
            assert n > 0, (
                "第 %s 篇的中文摘要卡不在 FTS 里（搜 %r 命中 0）—— "
                "中文检索会归零而英文照样能回\n%s" % (pid, kw, out))
        # 逐篇核对，不能只看总数
        cards = con.execute(
            "SELECT COUNT(*) FROM chunks c JOIN chunks_fts f "
            "ON f.chunk_id = c.id WHERE c.seq = 0").fetchone()[0]
        total_cards = con.execute(
            "SELECT COUNT(*) FROM chunks WHERE seq = 0").fetchone()[0]
        assert cards == total_cards == 2, (
            "摘要卡 %d 张，FTS 里只有 %d 张" % (total_cards, cards))
    finally:
        con.close()


def test_脏标题不再是小节名(tiny, tmp_path):
    db, pdir = tiny
    rc, out = _run(db, pdir, "--apply", "--backup", str(tmp_path / "b.db"))
    assert rc == 0, out
    con = sqlite3.connect(str(db))
    try:
        names = {r[0] for r in con.execute(
            "SELECT DISTINCT section FROM chunks WHERE section IS NOT NULL "
            "AND TRIM(section)<>''")}
    finally:
        con.close()
    assert "27.78%" not in names
    assert "73.91 ms" not in names
    assert "1 Introduction" in names


def test_脏标题下面的正文一块都不能丢(tiny, tmp_path):
    """丢的是**切界**，不是内容。静默丢内容的话检索不报错、只是答不出来。"""
    db, pdir = tiny
    rc, out = _run(db, pdir, "--apply", "--backup", str(tmp_path / "b.db"))
    assert rc == 0, out
    con = sqlite3.connect(str(db))
    try:
        blob = "".join(r[0] for r in con.execute(
            "SELECT text FROM chunks WHERE paper_id='P1' AND seq>=1"))
        card = con.execute(
            "SELECT text FROM chunks WHERE paper_id='P1' AND seq=0").fetchone()
    finally:
        con.close()
    assert "table residue line" in blob
    assert "latency row" in blob
    assert "conclusion body" in blob
    # 摘要卡也还在
    assert card and "扩散模型" in card[0]


def test_脚本自带自检要能报出摘要卡丢失(tiny, tmp_path):
    """负控：把「插回摘要卡 FTS 行」那两行去掉，脚本**自己**必须报红。

    ⚠ 抓这个 bug 的是脚本内的自检，不是本文件。
    ⇒ 所以本条要验的是「那个自检真的会因为这个 bug 变红」，
      否则脚本里那条自检就只是一句好看的 print。
    """
    src = SCRIPT.read_text(encoding="utf-8")
    # ⚖⚠ 2026-10-20 第七轮：写入语句加了 `rowid` 列 ⇒ **锚点跟着改**
    #   （锚点不唯一/找不到时本条会当场报「变异台会失效」⇒ 这次是真被它抓到的）。
    # ⚖⚠ 2026-10-20 第八轮：写入改走 `db.fts_shape.fts_insert_chunk`
    #   （口径只有一处 + 两种 FTS 形状通用）⇒ **锚点再跟着改一次**。
    #   ⚗ 这条纪律就是「改了被守卫引用的源码 ⇒ 锚点会失效 ⇒ 锚点跟着改，
    #   **并保留「锚点失效就报错」那条**」—— 不保留的话，锚点烂掉是**静默**的。
    anchor = ("        if card is not None:\n"
              "            fts_insert_chunk(conn, card[0], card[1], pid)\n"
              "            n_cards_restored += 1")
    assert src.count(anchor) == 1, "锚点不唯一，变异台会失效"

    mut = SCRIPT.parent / ("_mut_no_card_%s" % SCRIPT.name)
    try:
        mut.write_text(src.replace(anchor, "        if False:\n            pass"),
                       encoding="utf-8")
        db, pdir = tiny
        cmd = [sys.executable, "-B", str(mut), "--db", str(db),
               "--papers-dir", str(pdir), "--apply",
               "--backup", str(tmp_path / "mutbak.db")]
        p = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True,
                           timeout=300)
        out = (p.stdout or "") + (p.stderr or "")
        assert p.returncode != 0, (
            "去掉「插回摘要卡 FTS 行」之后脚本居然报成功 —— "
            "它内部的自检是摆设\n%s" % out)
        assert "摘要卡在 FTS 里逐篇对得上" in out, (
            "自检没点名这条，说明它抓的是别的东西\n%s" % out)
    finally:
        if mut.exists():
            mut.unlink()
