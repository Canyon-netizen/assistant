# -*- coding: utf-8 -*-
"""FTS 的 `rowid` 捷径：让 `chunks_fts` 的 rowid 与 `chunk_id` 对齐。

## 为什么要有这条（2026-10-20 实测，真库 6.09 GiB / 1,091,555 块）

⚠⚠ **`chunk_id` 是 UNINDEXED 列** ⇒ `AND chunk_id IN (...)` 只能当过滤器，
**过滤不掉任何 posting** ⇒ **每条候选都要全扫一遍 2.1 GB 的索引**。

真库实测（`.runtime/probe_fts_rowid.py`）：

| 口径 | 耗时（96 个候选） |
|---|---:|
| `AND chunk_id IN (96)`（现状） | **0.392 s** |
| 逐条 `AND chunk_id=?` × 96 | **47.007 s** |
| `AND rowid IN (96)`（rowid 对齐后） | **0.020 s** |

⇒ **批量口径 19.5×、逐条口径 2330×**。
⚖ 检索整程实测（`retrieve(top_k=48)`，向量腿关着）：
**1.452 s / 3.572 s** ⇒ 精确判定那一腿占 **27% / 11%**。
⚖⚠ **更关键的是它的增长形状**：现状这条腿的成本**随索引线性增长**
⇒ 对「同样磁盘装下更多论文」这个目标，它就是**增长瓶颈**；
对齐后它变成**索引查找** ⇒ 库再大 10 倍也不涨。

## 为什么以前「走不通」（本轮要修的正是这个前提）

`chunks_fts` 的 rowid 是 FTS 自己分配的 ⇒ 与 `chunk_id` **不相等**
（真库 1,091,555 行里只有 **80 行**相同）⇒ `WHERE rowid IN (...)`
实测 **20 个里只命中 7 个** ⇒ 静默漏判。

⇒ 修法不是「改查询」，是**让两边对齐**：
① 写入时显式 `rowid = chunks.id`；
② 存量库迁移一次（重建 FTS）。

## ⚠⚠ 对齐必须**全库**成立，否则快路会**给出错误结果**

`AND rowid IN (...)` 的语义是「取 rowid 等于这些值的行」。
若 rowid 与 chunk_id 不是恒等映射 ⇒ 取回的是**别的块** ⇒
「精确命中」标签会挂到不该挂的块上 ⇒ **比慢一点严重得多**。

⇒ 因此本轮有两条纪律：
① **写入路径 8 处全改**（半改 = 新块不对齐 ⇒ 映射随时会破）；
② **快路有门控**：`PRAGMA user_version >= 1` 才开
（未迁移的库 / 测试夹具 ⇒ 走老路，**不假设**）。

## 尺子住在产品之外

⚖ 本文件**不**调产品的判定函数算期望值；期望值由本文件自己的 SQL 算。
⚖ 唯一借用产品的是 `_fts_query`（表达式构造器）—— 本条要守的是
「对齐 + 门控 + 快慢一致」，不是表达式本身。
"""
from __future__ import annotations

import contextlib
import re
import sqlite3
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from indexer.search import PaperRetriever, _fts_query  # noqa: E402
from tests.srcscan import 代码正文  # noqa: E402

#: 「写进 `chunks_fts`」的那条 SQL —— 写路径清单（2026-10-20 全仓清点）。
#:
#: ⚖⚠ **8 处必须全改**：半改 = 新写入的块不对齐 ⇒ 快路给出错误结果。
#: ⚖ 其中 `db/arxiv_source.py` 与 `indexer/search.py` 是**共享文件**
#: （同事并行在改）⇒ 提交要走「从 HEAD 重建 + update-index」。
WRITE_PATHS = [
    "indexer/pipeline.py",
    "db/arxiv_source.py",
    "db/indexer/incremental.py",
    "db/dpr_source.py",
    "scripts/papers/rechunk_fulltext.py",
    "scripts/papers/rechunk_sections.py",
    "scripts/papers/rebuild_sections.py",
    "scripts/papers/import_zotero_pdfs.py",
]

#: 写进 FTS 的那条 INSERT（`rowid` 可省 ⇒ 这就是没对齐的原因）。
_INSERT_FTS = re.compile(
    r"INSERT\s+(?:OR\s+\w+\s+)?INTO\s+chunks_fts\s*\(([^)]*)\)", re.IGNORECASE)

#: 产品那条「精确判定」的两种形状：慢路（按 chunk_id）与快路（按 rowid）。
_SLOW_SHAPE = re.compile(r"\bAND\s+chunk_id\b", re.IGNORECASE)
_FAST_SHAPE = re.compile(r"\bAND\s+rowid\b", re.IGNORECASE)


# ────────── 尺子 ──────────

def _逐条SQL判定(db_path: str, expr: str, ids) -> set:
    """本文件自己的判定：一个 id 一条 SQL。"""
    out = set()
    conn = sqlite3.connect(db_path)
    try:
        for cid in ids:
            row = conn.execute(
                "SELECT 1 FROM chunks_fts WHERE chunks_fts MATCH ? AND chunk_id=?",
                (expr, cid)).fetchone()
            if row is not None:
                out.add(cid)
    finally:
        conn.close()
    return out


def _建库(path, rows, aligned: bool = True):
    """rows: [(paper_id, section, text)]

    ⚖ `aligned=False` ⇒ 故意制造 rowid ≠ chunk_id（模拟**未迁移**的库）。

    ⚠⚠ **这里有个必须踩两次的坑**：
    ① `chunks.id` 是自增的（1,2,3…），而 FTS 自分配的 rowid 也是 1,2,3…
    ⇒ **两者恰好相等** ⇒ 「不给 rowid」根本造不出不对齐的库。
    ② 「先占位再删」也造不出来：FTS 的自动 rowid = `max(rowid) + 1`
    ⇒ 删掉唯一一行后 max 归零 ⇒ 下一个块又拿回 1 ⇒ 还是相等。
    ⚖ 真正的库为什么不对齐？因为历史上有大量**删除**（换正文、重切）
    ⇒ FTS 的 rowid 计数器**只增不减** ⇒ 与 `chunks.id` 越错越开。
    ⇒ 这里用「**先插占位行 → 再插正文块 → 最后删占位行**」复现那个计数器。
    """
    from db import connect
    conn = connect(str(path))
    # ⚠⚠ 2026-10-20：这里**换成普通（自带内容副本）形状**。
    # 起因：第八轮起 `db.connect` 建的新库是 **external content** 形状
    # ⇒ 它的 rowid **必须**等于 `chunks.id` ⇒ **造不出不对齐的库**
    # ⇒ 「不对齐」这个状态如今只存在于**老库**（普通形状）
    # ⇒ 判据的装置就必须用老库的样子造，**不是**用新库的样子。
    # ⚖ 判据量的东西没变：「不对齐的库上不许走快路 / 迁移能不能把它修好」。
    conn.execute("DROP TABLE IF EXISTS chunks_fts")
    conn.execute("CREATE VIRTUAL TABLE chunks_fts USING fts5("
                 "text, chunk_id UNINDEXED, paper_id UNINDEXED, "
                 "tokenize = 'unicode61')")
    if not aligned:
        # 占位行 ⇒ 它拿走 rowid 1 ⇒ 后面的正文块拿 2,3,4…（chunk_id 是 1,2,3…）
        conn.execute("INSERT INTO chunks_fts (text, chunk_id, paper_id) "
                     "VALUES (?,?,?)", ("placeholder", 999999, "pghost"))
    for pid, sec, text in rows:
        conn.execute("INSERT OR IGNORE INTO papers (id, title) VALUES (?,?)",
                     (pid, pid))
        cur = conn.execute(
            "INSERT INTO chunks (paper_id, seq, text, section, tokens) "
            "VALUES (?,0,?,?,?)", (pid, text, sec, len(text) // 4))
        cid = cur.lastrowid
        if aligned:
            conn.execute(
                "INSERT INTO chunks_fts (rowid, text, chunk_id, paper_id) "
                "VALUES (?,?,?,?)", (cid, text, cid, pid))
        else:
            # ⛔ 不给 rowid ⇒ FTS 自己分配 ⇒ 与 chunk_id 不相等
            conn.execute("INSERT INTO chunks_fts (text, chunk_id, paper_id) "
                         "VALUES (?,?,?)", (text, cid, pid))
    if not aligned:
        # 最后才删占位行 ⇒ rowid 计数器**停在高位** ⇒ 留下真实的「洞」
        conn.execute("DELETE FROM chunks_fts WHERE paper_id=?", ("pghost",))
    conn.commit()
    conn.close()
    return str(path)


@pytest.fixture()
def 对齐库(tmp_path):
    rows = []
    for i in range(6):
        for j in range(3):
            tag = "delta%02d%02d" % (i, j)
            if j == 0:
                text = "attention transformer %s body %d" % (tag, i * 3 + j)
            elif j == 1:
                text = "attention %s body %d" % (tag, i * 3 + j)
            else:
                text = "transformer %s body %d" % (tag, i * 3 + j)
            rows.append(("p%dv1" % i, "1 Intro", text))
    return _建库(tmp_path / "aligned.db", rows, aligned=True)


@pytest.fixture()
def 未对齐库(tmp_path):
    rows = []
    for i in range(6):
        for j in range(3):
            tag = "epsilon%02d%02d" % (i, j)
            text = ("attention transformer %s body %d" if j == 0
                    else "attention %s body %d") % (tag, i * 3 + j)
            rows.append(("q%dv1" % i, "1 Intro", text))
    return _建库(tmp_path / "unaligned.db", rows, aligned=False)


def _候选id(db_path: str, every: int = 2) -> list:
    conn = sqlite3.connect(db_path)
    try:
        ids = [r[0] for r in conn.execute(
            "SELECT id FROM chunks ORDER BY id").fetchall()]
    finally:
        conn.close()
    return ids[::every]


def _user_version(db_path: str) -> int:
    conn = sqlite3.connect(db_path)
    try:
        return int(conn.execute("PRAGMA user_version").fetchone()[0])
    finally:
        conn.close()


@contextlib.contextmanager
def _看SQL():
    """在旁边**看着**所有经 `sqlite3.connect` 打开的连接上发了什么 SQL。

    ⚖ 尺子住在产品之外：只挂 `set_trace_callback`，**不改写任何语句**。
    ⚠ 打补丁 `sqlite3.Connection.execute` 是**行不通**的（C 类型不可改）
    ⇒ 只能用 trace 回调。
    """
    log = []
    real_connect = sqlite3.connect

    def patched(*a, **k):
        conn = real_connect(*a, **k)
        conn.set_trace_callback(log.append)
        return conn

    sqlite3.connect = patched
    try:
        yield log
    finally:
        sqlite3.connect = real_connect


# ────────── 1. 写入路径：8 处全要显式给 rowid ──────────

@pytest.mark.parametrize("rel", WRITE_PATHS)
def test_写进FTS的INSERT显式给rowid(rel: str):
    """★ 写入路径必须显式 `rowid` ⇒ 新写入的块**天生对齐**。

    ⚖ 半改 = 有一部分新块不对齐 ⇒ 快路在它们身上取回**别的块**
    ⇒ 「精确命中」标签挂错 ⇒ **比慢严重得多**。

    ⚠⚠ 2026-10-20：**这条判据的锚点挪了**。
    第八轮把那条 INSERT 收进 `db/fts_shape.fts_insert_chunk()`
    （因为 `chunks_fts` 有了**两种形状**，语句要按形状选）
    ⇒ 判据改成两段：
      ① **8 处写入路径都调那个助手**（不许再有裸的 INSERT）
      ② **助手里那条 INSERT 显式给 rowid**
    ⚖ 锚点跟着改，**但「锚点失效就报错」那条纪律不变** ——
    上面这句「找不到 INSERT」就是它的牙齿（当初正是它喊出了「源码结构变了」）。
    """
    src = (_ROOT / rel).read_text(encoding="utf-8")
    hits = _INSERT_FTS.findall(src)
    assert not hits, (
        "%s 里还有裸的 INSERT INTO chunks_fts ⇒ 它的形状没被助手管到：(%s)"
        % (rel, hits))
    assert "fts_insert_chunk(" in src, (
        "%s 没走 fts_insert_chunk ⇒ 它的写入没被助手管到" % rel)


def test_助手里那条INSERT显式给rowid():
    """★ 助手（`db/fts_shape.fts_insert_chunk`）里那条 INSERT 必须显式给 rowid。

    ⚖ 收进助手之后，**这条**才是「显式给 rowid」的唯一落点
    ⇒ 它的锚点失效就得有人改 ⇒ 改的时候本判据会喊。
    """
    # ⚠ 只看**真代码**：助手自己的 docstring 里也写了 `INSERT INTO chunks_fts(...)`
    #   （那是**说明**，不是语句）⇒ 不剥注释就会对着说明判红（假警报）。
    src = 代码正文((_ROOT / "db" / "fts_shape.py").read_text(encoding="utf-8"))
    hits = _INSERT_FTS.findall(src)
    assert hits, "助手（db/fts_shape.py）里找不到写进 chunks_fts 的 INSERT"
    for cols in hits:
        assert "rowid" in cols.lower(), (
            "助手写进 chunks_fts 时没给 rowid ⇒ 新块与 chunk_id 不对齐：(%s)"
            % (cols,))


# ────────── 2. 门控：没迁移过的库不许走快路 ──────────

def test_未标记的库走慢路(未对齐库):
    """★ 门控：`user_version` 没到位 ⇒ **不许**发 `AND rowid` 查询。

    ⚖ 未对齐的库上发快路 ⇒ 取回的是**别的块** ⇒ 判定结果错。
    """
    assert _user_version(未对齐库) == 0, "装置不成立：新库不该带标记"
    r = PaperRetriever(db_path=未对齐库)
    ids = _候选id(未对齐库)
    with _看SQL() as log:
        r._matched_exactly_bulk("attention transformer", ids)
    assert not any(_FAST_SHAPE.search(s or "") for s in log), (
        "未标记的库上发了 `AND rowid` 查询 ⇒ 未对齐的库里它会取回别的块")


def test_未标记的库里判定结果仍然正确(未对齐库):
    """★ 门控不只是「不发快路」，还得**判得对**。"""
    r = PaperRetriever(db_path=未对齐库)
    ids = _候选id(未对齐库)
    got = r._matched_exactly_bulk("attention transformer", ids)
    want = _逐条SQL判定(未对齐库, _fts_query("attention transformer"), ids)
    assert got == want, (
        "未对齐的库里判定错了：多判 %s / 漏判 %s"
        % (sorted(got - want)[:5], sorted(want - got)[:5]))


# ────────── 3. 对齐库：快路与慢路结果必须一致 ──────────

def test_对齐库上快路与慢路结果一致(对齐库):
    """★ 开了快路之后，**判定结果不许变**。

    ⚖ 期望值由本文件自己的逐条 SQL 算 ⇒ 尺子不自证。
    """
    db = 对齐库
    conn = sqlite3.connect(db)
    conn.execute("PRAGMA user_version = 1")
    conn.commit()
    conn.close()
    ids = _候选id(db)
    want = _逐条SQL判定(db, _fts_query("attention transformer"), ids)
    r = PaperRetriever(db_path=db)
    got = r._matched_exactly_bulk("attention transformer", ids)
    assert got == want, (
        "开了快路之后判定变了：多判 %s / 漏判 %s"
        % (sorted(got - want)[:5], sorted(want - got)[:5]))


def test_对齐库上确实走了快路(对齐库):
    """★ 接线判据：开了快路就必须真的发 `AND rowid` 查询。

    ⚠ 否则「快路」只是一段没人走的代码 ⇒ 数字好看、行为没变。
    """
    db = 对齐库
    conn = sqlite3.connect(db)
    conn.execute("PRAGMA user_version = 1")
    conn.commit()
    conn.close()
    r = PaperRetriever(db_path=db)
    ids = _候选id(db)
    with _看SQL() as log:
        r._matched_exactly_bulk("attention transformer", ids)
    fast = [s for s in log if _FAST_SHAPE.search(s or "")]
    assert fast, "标记为已对齐的库上**没有**发 `AND rowid` 查询 ⇒ 快路没接上"
    assert not any(_SLOW_SHAPE.search(s or "") for s in log), (
        "快慢两路同时发了 ⇒ 慢路还在扫全索引")


# ────────── 4. 迁移脚本 ──────────

def test_迁移脚本存在():
    """迁移脚本必须在 `scripts/` 下、且**不被 gitignore 挡掉**。

    ⚖⚠ **这里不查「已被 git 跟踪」**：那是**这一笔提交**的属性，
    而本判据会在任何 checkout 上跑（sparse worktree 里还停在上一笔 HEAD
    ⇒ 新文件当然还没进 HEAD ⇒ 查「已跟踪」会**假红**）。
    ⚖ 「进了提交」由提交后的 `git show --name-only HEAD` 回读来验。
    """
    import subprocess
    p = _ROOT / "scripts" / "papers" / "align_fts_rowids.py"
    assert p.exists(), "迁移脚本不在 scripts/papers/align_fts_rowids.py"
    r = subprocess.run(["git", "check-ignore", "-v",
                        "scripts/papers/align_fts_rowids.py"],
                       cwd=str(_ROOT), capture_output=True, text=True)
    assert r.returncode != 0, (
        "迁移脚本被 .gitignore 挡掉了 ⇒ 提交不了 ⇒ 用户拿不到：%s"
        % r.stdout.strip())


def test_迁移后对齐率百分之百(未对齐库):
    """★ 迁移脚本跑完 ⇒ rowid == chunk_id **100%**。

    ⚖ 99.9% 也不行：不对齐的那 0.1% 会被快路取成**别的块**。
    """
    import subprocess
    # ⚠⚠ **起点必须是不对齐的库** —— 否则脚本走「已经对齐 ⇒ 不用动」的
    #   早退分支 ⇒ 这条判据**空转**（变异台抓到过这个坑：M13/M15 当时抓不到）。
    conn = sqlite3.connect(未对齐库)
    try:
        bad0 = conn.execute(
            "SELECT count(*) FROM chunks_fts WHERE rowid != chunk_id").fetchone()[0]
    finally:
        conn.close()
    assert bad0 > 0, "装置不成立：这个库本来就对齐了 ⇒ 测不到迁移"
    r = subprocess.run(
        [sys.executable, str(_ROOT / "scripts" / "papers" / "align_fts_rowids.py"),
         "--db", 未对齐库, "--no-backup"],
        cwd=str(_ROOT), capture_output=True, text=True)
    assert r.returncode == 0, "迁移脚本失败：%s%s" % (r.stdout[-2000:], r.stderr[-2000:])
    conn = sqlite3.connect(未对齐库)
    try:
        n = conn.execute("SELECT count(*) FROM chunks_fts").fetchone()[0]
        bad = conn.execute(
            "SELECT count(*) FROM chunks_fts WHERE rowid != chunk_id").fetchone()[0]
    finally:
        conn.close()
    assert n > 0, "迁移后 FTS 空了"
    assert bad == 0, "迁移后还有 %d/%d 行不对齐" % (bad, n)


def test_迁移后命中集合不变(未对齐库):
    """★ 迁移不许改变检索结果。"""
    import subprocess
    # ⚠⚠ 同上：起点必须**不对齐** ⇒ 脚本真的会迁移 ⇒ 这条判据不是空转。
    conn = sqlite3.connect(未对齐库)
    try:
        bad0 = conn.execute(
            "SELECT count(*) FROM chunks_fts WHERE rowid != chunk_id").fetchone()[0]
    finally:
        conn.close()
    assert bad0 > 0, "装置不成立：这个库本来就对齐了 ⇒ 测不到迁移"
    before = _全部命中(未对齐库, "attention")
    r = subprocess.run(
        [sys.executable, str(_ROOT / "scripts" / "papers" / "align_fts_rowids.py"),
         "--db", 未对齐库, "--no-backup"],
        cwd=str(_ROOT), capture_output=True, text=True)
    assert r.returncode == 0, r.stderr[-2000:]
    after = _全部命中(未对齐库, "attention")
    assert before == after, (
        "迁移改了命中集合：少了 %s / 多了 %s"
        % (sorted(before - after)[:5], sorted(after - before)[:5]))


def test_迁移后标记被写入(未对齐库):
    """迁移完必须写标记 ⇒ 产品才敢走快路。"""
    import subprocess
    conn = sqlite3.connect(未对齐库)
    try:
        bad0 = conn.execute(
            "SELECT count(*) FROM chunks_fts WHERE rowid != chunk_id").fetchone()[0]
    finally:
        conn.close()
    assert bad0 > 0, "装置不成立：这个库本来就对齐了 ⇒ 测不到迁移"
    r = subprocess.run(
        [sys.executable, str(_ROOT / "scripts" / "papers" / "align_fts_rowids.py"),
         "--db", 未对齐库, "--no-backup"],
        cwd=str(_ROOT), capture_output=True, text=True)
    assert r.returncode == 0, r.stderr[-2000:]
    assert _user_version(未对齐库) >= 1, (
        "迁移完没写 `PRAGMA user_version` ⇒ 产品不会走快路（这次迁移白做）")


def test_迁移脚本的dry_run不改库(未对齐库):
    """★ `--dry-run` 必须是**只读**的。"""
    import subprocess
    conn = sqlite3.connect(未对齐库)
    try:
        before = conn.execute(
            "SELECT count(*) FROM chunks_fts WHERE rowid != chunk_id").fetchone()[0]
    finally:
        conn.close()
    assert before > 0, "装置不成立：这个库本来就不对齐"
    r = subprocess.run(
        [sys.executable, str(_ROOT / "scripts" / "papers" / "align_fts_rowids.py"),
         "--db", 未对齐库, "--dry-run"],
        cwd=str(_ROOT), capture_output=True, text=True)
    assert r.returncode == 0, r.stderr[-2000:]
    conn = sqlite3.connect(未对齐库)
    try:
        after = conn.execute(
            "SELECT count(*) FROM chunks_fts WHERE rowid != chunk_id").fetchone()[0]
    finally:
        conn.close()
    assert after == before, "dry-run 改了库（不对齐行数 %d → %d）" % (before, after)


def _全部命中(db_path: str, q: str) -> set:
    conn = sqlite3.connect(db_path)
    try:
        rows = conn.execute(
            "SELECT chunk_id FROM chunks_fts WHERE chunks_fts MATCH ?",
            (_fts_query(q),)).fetchall()
    finally:
        conn.close()
    return {int(r[0]) for r in rows}
