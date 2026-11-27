#!/usr/bin/env python3
# tests/indexer/test_zero_chunk_is_not_success.py
#
# 被测对象：**0 块不是一次成功**（`indexer/pipeline.index_pdf`）
#
# 背景（2026-10-03 读码 + 真库只读复现确认）
# --------------------------------------------
# `index_pdf` 在 `chunk_by_section(text)` 返回空时是
#
#     if not chunks:
#         conn.commit()
#         return pid, 0        # ← 不抛异常、不带任何原因
#
# 三个调用方于是各自把「这篇永远搜不到」当成成功：
#   · `app/backend/onboarding.py:_run_index` —— **返回值被整个忽略**，
#     随后 `JOB.done += 1` ⇒ 界面显示「✅ 索引完成 N/N」
#   · `indexer/pipeline.scan_and_index` —— 直接 `n_new += 1` ⇒ 打印「✓ …(0 chunks)」
#   · `skills/paper_indexer._index_one` —— 唯一一个自己补救的（`if not nchunks`）
#
# 扫描件 PDF（纯图片、无文本层）100% 落进这条路。用户在界面看到的是
# 「导入完成」，库里也确实多了一行 papers —— 但**提问永远检索不到它**，
# 而界面上没有任何地方说得出为什么。
#
# 这与本项目反复吃过亏的「载荷正确 ≠ 投递发生」同族，
# 这里的具体形态是：**入库成功 ≠ 能被检索到**。
#
# 本文件钉住四件事
#   1. 0 块必须抛（带原因），不许静默返回
#   2. 库里对「这篇搜不到」的表示必须是**真的**：旧块要清掉
#   3. 抛了之后**每个生产调用方**都得处理（结构判据，防新增调用点漏网）
#   4. 新导入的论文要进 `papers_fts`（标题/摘要那条腿）—— 原来只有
#      全量重建写那张表，于是「重建之后新导入的」标题一个都搜不到
"""0 块必须是失败而不是成功。"""

import ast
import json
import subprocess
import sys
import warnings
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

fitz = pytest.importorskip("fitz", reason="本机没装 PyMuPDF，造不了真 PDF")

from tests.indexer.test_papers_db_path import _layout_page  # noqa: E402


def _blank_pdf(path: Path) -> Path:
    """造一份**一个字符都抽不出来**的 PDF —— 扫描件的等效物。

    真扫描件是有图无文字层；这里直接造空白页（`get_text()` 返回 ""），
    走的是同一条代码路径（text 为空 → chunk_by_section → 0 块），
    且不依赖 OCR / 图片编解码，跨机器稳定。
    """
    doc = fitz.open()
    doc.new_page()
    doc.save(str(path))
    doc.close()
    return path


def _text_pdf(path: Path) -> Path:
    """造一份正常论文（够长，能切出多块）。"""
    doc = fitz.open()
    page = doc.new_page()
    _layout_page(page, [
        "Sparse Retrieval Under Distribution Shift",
        "A. Researcher, B. Scientist",
        "Abstract",
        "Sparse retrieval degrades sharply under corpus distribution shift. "
        "We analyse lexical mismatch, propose a bridging term table and "
        "measure the effect on fourteen standard retrieval benchmarks.",
        "1 Introduction",
        "Lexical matching remains the backbone of production retrieval "
        "pipelines because inverted indexes are cheap and auditable.",
        "2 Method",
        "Our bridging table maps a curated set of domain terms onto their "
        "canonical English counterparts before the query is expanded.",
    ])
    doc.save(str(path))
    doc.close()
    return path


@pytest.fixture
def conn(tmp_path):
    from db.indexer.paper_schema import create_connection
    c = create_connection(str(tmp_path / "t.db"))
    yield c
    c.close()


def _nchunks(c, pid):
    return int(c.execute("SELECT COUNT(*) FROM chunks WHERE paper_id=?", (pid,)).fetchone()[0])


# ─────────────────────────── 1. 0 块必须抛 ───────────────────────────


def test_0块抛异常而不是静默返回成功(conn, tmp_path):
    from indexer.pipeline import NoTextLayerError, index_pdf
    blank = _blank_pdf(tmp_path / "scanned.pdf")
    with pytest.raises(NoTextLayerError) as ei:
        index_pdf(conn, str(blank), embed=False)
    # 原因必须能直接给用户看（不是 "0 chunks" 这种要人自己翻译的内部说法）
    assert "文本层" in str(ei.value) or "抽不到" in str(ei.value)
    assert ei.value.n_chars == 0, "n_chars 应当是抽出来的字符数（0），不是块数"


def test_正常PDF不抛且真落了块(conn, tmp_path):
    """对照组：修这条不是把所有导入都弄坏。"""
    from indexer.pipeline import index_pdf
    good = _text_pdf(tmp_path / "good.pdf")
    pid, n = index_pdf(conn, str(good), embed=False)
    assert n > 0, "正常 PDF 必须切出块"
    assert _nchunks(conn, pid) == n
    assert int(conn.execute(
        "SELECT COUNT(*) FROM chunks_fts WHERE paper_id=?", (pid,)).fetchone()[0]) == n


def test_0块时papers行保留但标了index_state(conn, tmp_path):
    """0 块时那一行 papers 还在（用户导入了就得看得到），
    但必须带着「没有正文」这个事实，且块数真的是 0。"""
    from indexer.pipeline import NoTextLayerError, index_pdf
    blank = _blank_pdf(tmp_path / "scanned.pdf")
    with pytest.raises(NoTextLayerError):
        index_pdf(conn, str(blank), paper_id="pid-scanned", embed=False)
    row = conn.execute("SELECT meta_json FROM papers WHERE id=?", ("pid-scanned",)).fetchone()
    assert row is not None, "0 块也要留下 papers 行（用户确实导入了这篇）"
    assert json.loads(row[0]).get("index_state") == "no_text_layer"
    assert _nchunks(conn, "pid-scanned") == 0


# ─────────────────── 2. 「搜不到」在库里必须是真的 ───────────────────


def test_文件换成扫描件后旧正文块被清掉(conn, tmp_path):
    """同一路径的文件从「正常」变成「扫描件」⇒ 库里不能还留着旧版本的正文。

    不清的话：库里留着上一个版本的块，检索命中的是**已经不存在的文件内容**，
    而界面照样说这篇有正文 —— 库里在骗人，且比「0 块」更难发现。
    """
    from indexer.pipeline import NoTextLayerError, _pair_id, index_pdf, needs_index
    p = tmp_path / "paper.pdf"
    _text_pdf(p)
    pid_pair = _pair_id(str(p))
    pid, n = index_pdf(conn, str(p), paper_id=pid_pair, embed=False)
    assert n > 0 and _nchunks(conn, pid) > 0
    assert not needs_index(conn, pid_pair, str(p)), "内容没变时应当跳过重索引"

    _blank_pdf(p)                       # 同一个路径，内容换成扫描件
    assert needs_index(conn, pid_pair, str(p)), "前提：换了内容就该需要重新索引"
    with pytest.raises(NoTextLayerError):
        index_pdf(conn, str(p), paper_id=pid_pair, embed=False)

    assert _nchunks(conn, pid_pair) == 0, "旧正文块必须被清掉（否则库里在说谎）"
    assert int(conn.execute(
        "SELECT COUNT(*) FROM chunks_fts WHERE paper_id=?", (pid_pair,)).fetchone()[0]) == 0


# ─────────────────────── 3. 每个生产调用方都得处理 ───────────────────────


def test_每个生产调用方都处理了NoTextLayerError():
    """**结构判据**：生产代码里每个 `index_pdf(...)` 调用点，
    它所在函数必须显式提到 `NoTextLayerError`（或至少 `except Exception`）。

    为什么需要这条：`index_pdf` 改成抛异常之后，任何**新加**的调用方
    只要照抄老写法（`pid, n = index_pdf(...)` 然后当成功），
    「0 块是失败」这件事就会从那个新出口漏出去，而所有行为级用例照样全绿
    （它们只打了我写的那几个调用点）。

    这与 `tests/e1/test_split_blocks_no_dangling.py` 里
    「函数里不许有从不执行的行」是同一类判据：钉结构，而不是钉我想到的路径。
    """
    targets, bad = [], []
    for path in ROOT.rglob("*.py"):
        rel = path.relative_to(ROOT)
        parts = rel.parts
        if any(p in ("tests", ".git", "dist", "packaging", ".cache", ".runtime",
                     "node_modules", "__pycache__", "plans") for p in parts):
            continue
        try:
            with warnings.catch_warnings():   # 仓库里有些文件含非法转义，别刷警告
                warnings.simplefilter("ignore")
                source = path.read_text(encoding="utf-8")
                tree = ast.parse(source)
        except (OSError, SyntaxError, UnicodeDecodeError):
            continue
        for fn in ast.walk(tree):
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            called = any(
                isinstance(n, ast.Call)
                and ((isinstance(n.func, ast.Name) and n.func.id == "index_pdf")
                     or (isinstance(n.func, ast.Attribute) and n.func.attr == "index_pdf"))
                for n in ast.walk(fn))
            if not called:
                continue
            targets.append("%s:%s" % (rel, fn.name))
            src = ast.get_source_segment(source, fn) or ""
            handlers = [h for h in ast.walk(fn) if isinstance(h, ast.ExceptHandler)]
            names = set()
            for h in handlers:
                if h.type is None:
                    names.add("*")
                elif isinstance(h.type, ast.Name):
                    names.add(h.type.id)
                elif isinstance(h.type, ast.Tuple):
                    names.update(e.id for e in h.type.elts if isinstance(e, ast.Name))
            if "NoTextLayerError" not in src and not (names & {"*", "Exception", "BaseException"}):
                bad.append("%s:%s（调用了 index_pdf 但没有任何 except）" % (rel, fn.name))
    assert len(targets) >= 3, \
        "只找到 %d 个调用点（%s）：是不是解析方式变了，判据在空转？" % (len(targets), targets)
    assert not bad, "以下调用点没处理 index_pdf 的失败：\n  " + "\n  ".join(bad)


# ──────────────── 4. 新导入的论文要进标题/摘要那条腿 ────────────────


def test_两份schema的表必须一致(tmp_path):
    """**本轮踩到的一个真 bug 就是这条漏了**。

    仓库有**两份 schema**：`db/schema.sql`（`db.connect` 用的，CLI /
    onboarding / 大部分生产路径都走它）与 `db/indexer/paper_schema.py:
    SCHEMA_SQL`（`init_db` / `create_connection` 用的）。
    `papers_fts`（2026-10-02 加的第三条腿）当时**只加进了 Python 那份** ——
    于是 `db.connect` 建出来的库根本没有这张表，而 `index_pdf` 一导入就
    `sqlite3.OperationalError: no such table: papers_fts` 崩掉。

    「两份都改一遍」这种约定，**必然漂移**。所以把它变成判据：
    任一份里多出的表名，另一份里没有 ⇒ 直接红。
    """
    import re
    from db.indexer.paper_schema import SCHEMA_SQL
    pat = re.compile(r"CREATE\s+(?:VIRTUAL\s+)?TABLE\s+IF\s+NOT\s+EXISTS\s+(\w+)",
                     re.I)
    a = {m.lower() for m in pat.findall(SCHEMA_SQL)}
    b = {m.lower() for m in pat.findall(
        (ROOT / "db" / "schema.sql").read_text(encoding="utf-8"))}
    assert a and b, "正则没匹配到表名（判据在空转）：python=%d sql=%d" % (len(a), len(b))
    assert not (a - b), "只在 db/indexer/paper_schema.py 里建的表：%s（db/schema.sql 也要加）" % sorted(a - b)
    assert not (b - a), "只在 db/schema.sql 里建的表：%s（paper_schema.SCHEMA_SQL 也要加）" % sorted(b - a)


def test_db_connect建出来的库必须有标题索引(tmp_path):
    """行为级：走**生产用的** `db.connect`（不是 create_connection）建库，
    `papers_fts` 必须在场 —— 上一条是结构，这条是行为，两条都要。"""
    from db import connect
    c = connect(str(tmp_path / "prod.db"))
    try:
        names = {r[0] for r in c.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        assert "papers_fts" in names, \
            "db.connect 建库缺 papers_fts（CLI / onboarding 走的就是它）：%s" % sorted(names)
    finally:
        c.close()


def test_导入的论文进了papers_fts且重导不重复(conn, tmp_path):
    """原来写 `papers_fts` 的出口**只有全量重建**一个 ⇒ 用户跑过一次重建后，
    之后每导入一篇新论文，标题/摘要这条腿就又缺一篇，且没有任何东西会报它。"""
    from indexer.pipeline import index_pdf
    good = _text_pdf(tmp_path / "good.pdf")
    pid, _ = index_pdf(conn, str(good), paper_id="pid-a", embed=False)
    n1 = int(conn.execute("SELECT COUNT(*) FROM papers_fts WHERE paper_id=?", ("pid-a",)).fetchone()[0])
    assert n1 == 1, "导入的论文必须已经在标题/摘要索引里"
    # 按标题里的词能 MATCH 到（真库实测这条腿能把
    # "attention mechanism" 的 top1 从 RING 换成 Attention Is All You Need）
    hit = int(conn.execute(
        "SELECT COUNT(*) FROM papers_fts WHERE papers_fts MATCH ?", ("Sparse",)).fetchone()[0])
    assert hit == 1, "papers_fts 里按标题词必须查得到"

    # 幂等：同一篇重导不能变成两行（否则 rebuild 之前表就开始漂）
    index_pdf(conn, str(good), paper_id="pid-a", embed=False)
    n2 = int(conn.execute("SELECT COUNT(*) FROM papers_fts WHERE paper_id=?", ("pid-a",)).fetchone()[0])
    assert n2 == 1, "重导后 papers_fts 里同一篇只能有一行，实测 %d" % n2


def test_中文标题按字分段后能搜到(conn, tmp_path):
    """写入侧与查询侧必须同一套分段（unicode61 把连续汉字当**一个** token）。

    不分段时「注意力机制」在标题里就是一个 5 字长 token，
    而查询侧发的是逐字加引号的短语 ⇒ 中文一条都搜不到（静默命中 0）。
    """
    from indexer.pipeline import upsert_paper_meta_fts
    upsert_paper_meta_fts(conn, "pid-zh", "注意力机制在长上下文中的有效性", "本文研究注意力机制")
    raw = conn.execute(
        "SELECT title FROM papers_fts WHERE paper_id=?", ("pid-zh",)).fetchone()[0]
    assert "注 意 力" in raw, "写入侧没做中文按字分段：%r" % raw[:40]
    n = int(conn.execute(
        "SELECT COUNT(*) FROM papers_fts WHERE papers_fts MATCH ?",
        ('"注 意 力"',)).fetchone()[0])
    assert n == 1, "按字短语必须能命中（实测 %d）" % n


# ─────────────────────────── 5. 命令行 ───────────────────────────


def test_命令行0块给人话不给traceback(tmp_path):
    """`--file` 原来会让异常裸奔成 traceback。命令行是给人看的。"""
    blank = _blank_pdf(tmp_path / "scanned.pdf")
    db = tmp_path / "cli.db"
    r = subprocess.run(
        [sys.executable, "-m", "indexer.pipeline", "--file", str(blank), "--db", str(db)],
        cwd=str(ROOT), capture_output=True, text=True, timeout=180,
    )
    assert r.returncode == 1, "0 块要非零退出（实测 %d）\n%s" % (r.returncode, r.stderr[-800:])
    assert "Traceback" not in r.stderr, "不该给裸 traceback：\n%s" % r.stderr[-800:]
    assert "抽不到任何正文" in r.stderr, "要说清为什么：\n%s" % r.stderr[-800:]
