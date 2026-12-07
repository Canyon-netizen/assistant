# -*- coding: utf-8 -*-
"""`scripts/papers/backfill_embeddings.py` 的**缺口口径**（第四十五轮加）。

## 为什么要有这个文件

⚖⚠⚖ **2026-10-23 实测（真库）**：这个脚本 dry-run 报的是

    块 1103834 · 已有 bge-m3 向量 982915 条 · 待补 120919 条

⇒ ⇒ **「待补 120,919 条」是假的** —— 它其实是
`n_chunks - have`（减法）⇒ ⇒ **全量缺口**，**不是本轮会做的活**。
⇒ ⇒ 脚本自己算过真的那个数（`select_missing_chunk_candidates`），
**但它在 `--apply` 分支里** ⇒ ⇒ **dry-run 永远走不到那一行**
⇒ ⇒ 于是 dry-run 留给人的唯一那个数，**恰好是错的那一个**。

⚖⚠⚖⚖ **真库实测，两个数差一个数量级**：

| 口径 | 真库实测（2026-10-23 11:14） |
|---|---:|
| `gap_all`（全量缺口 · 一条向量都没有的块） | **122,407** |
| `gap_todo`（本轮待补 · 策略排掉 References 等） | **11,767** |
| 差额（**按设计不向量化**的参考文献段） | **110,640** |

⇒ ⇒ **差 11 倍** ⇒ ⇒ 后果有两个，都是实的：
① **估工作量会高估一个数量级**（按 22 块/秒算：1.5 小时 vs **9 分钟**）；
② ⚠⚠ 更坏：那个数让人以为**参考文献段漏了向量** ⇒ ⇒ 于是想去补它们
⇒ ⇒ 而脚本自己的注释写着「否则它们会被向量化成**噪声向量**」
⇒ ⇒ 那是在给一个**假缺口**干活。

## 同款病，第二次

⚖⚠⚖ **同一年、同一轮（第四十五轮）**，`scripts/papers/backfill_fulltext.py`
报「已有正文 3749 篇（**100.0%**）· 待补 **0** 篇」
⇒ ⇒ 真值是 **2,512 篇待补**（那个文件已修，见 `test_backfill_fulltext_selection.py`）。
⚖⚠⚖ **两条腿、两个脚本、同一个病**：**报出来的数不是它要干的活**
⇒ ⇒ 所以这不是「某个脚本写错了」⇒ ⇒ 是**这一族工具**的通病
⇒ ⇒ ⇒ 所以判据要**两条腿都钉**。

## 四条判据

| 判据 | 钉的是 |
|---|---|
| **D1** | `gap_counts` 必须**分开报**两个数（`gap_all` / `gap_todo`），且两者之差 == 被排除的段数 |
| **D2** | **打印层**：dry-run 必须把两个数都印出来，且**「待补」那个必须是 `gap_todo`**（不许是 `gap_all`） |
| **D3** | **真库级**：脚本印出来的数 == receipt 里记的数；且 `gap_all == 块数 − 已有向量数`（对得上账） |
| **D4** | **真库级 · 两把尺子交叉核对**：`gap_all − gap_todo` 必须 == **权威口径**数出来的无语义段缺口（用 `non_semantic_chunk_ids` / `count_non_semantic_vectors` 独立数一遍）⇒ ⇒ 差必须是 **0** |

⚖ **D4 是本文件最硬的一条**：它用**另一条代码路径**（权威正则 + 分批 IN）
去核对脚本自己的口径 ⇒ ⇒ 两套判据漂了就会当场红。
⚖ **D3/D4 都读真库**（只读）⇒ ⇒ 口径以后改错当场红，不必等下一次有人手数才发现。
⚠ **真库判据不许跨进程比数**：判据读一次库、脚本再读一次
⇒ ⇒ 中间若有人提交了一批 ⇒ ⇒ 两个数**合法地不同** ⇒ ⇒ 那是**库在动**，不是口径错
⇒ ⇒ 所以 D3 比的是**同一个进程**印的数与它自己写的 receipt**。
"""
from __future__ import annotations

import importlib.util
import json
import re
import sqlite3
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "papers" / "backfill_embeddings.py"

#: ⚠ 装置**故意**不通的端点 ⇒ ⇒ dry-run 会在**打印完缺口数之后**才失败
#:   ⇒ ⇒ 判据照样能读到那两行数，而不必依赖本机有没有 ollama。
DEAD_ENDPOINT = "http://127.0.0.1:1"


def _load_script():
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    spec = importlib.util.spec_from_file_location("_be_gap", str(SCRIPT))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


BE = _load_script()


# ── 夹具 ────────────────────────────────────────────────────────────

def _小库(tmp_path: Path) -> Path:
    """6 个块：1 个已有向量 · 2 个语义块缺向量 · 3 个参考文献段缺向量。

    ⚖⚠ **三个参考文献段用了三种形态**（精确名 / 带编号 / 另一个别名）
    ⇒ ⇒ 钉住的是**权威口径**（`core.sections.is_reference_section`），
    不是某一张等值表。
    """
    db = tmp_path / "papers.db"
    conn = sqlite3.connect(str(db))
    conn.executescript("""
        CREATE TABLE chunks (id INTEGER PRIMARY KEY AUTOINCREMENT,
                             paper_id TEXT, seq INTEGER, text TEXT,
                             section TEXT, tokens INTEGER);
        CREATE TABLE embeddings (chunk_id INTEGER PRIMARY KEY,
                                 dim INTEGER NOT NULL, vector BLOB NOT NULL,
                                 model TEXT NOT NULL);
    """)
    rows = [
        ("", "语义块 · 空段名"),
        ("1 Introduction", "语义块 · 有编号的正常小节"),
        ("2 Method", "语义块 · 已有向量"),
        ("References", "参考文献段 · 精确名"),
        ("3 References", "参考文献段 · 带编号"),
        ("Bibliography", "参考文献段 · 另一个别名"),
    ]
    for i, (sec, txt) in enumerate(rows):
        conn.execute(
            "INSERT INTO chunks (paper_id, seq, text, section, tokens) "
            "VALUES (?,?,?,?,?)", ("P0", i, txt, sec, len(txt) // 4))
    # ⚠ 只有第 3 个块（"2 Method"）有向量
    conn.execute("INSERT INTO embeddings (chunk_id, dim, vector, model) "
                 "VALUES (?,?,?,?)", (3, 4, b"\x00\x00\x00\x00", "bge-m3"))
    conn.commit()
    conn.close()
    return db


def _收据数(out: str) -> tuple:
    """从输出里抠出两个数。**抠不到就是 None** ⇒ ⇒ 不许拿 0 顶替。"""
    m_all = re.search(r"全量缺口\s*(\d+)\s*条", out)
    m_todo = re.search(r"本轮待补\s*(\d+)\s*条", out)
    return (int(m_all.group(1)) if m_all else None,
            int(m_todo.group(1)) if m_todo else None)


# ── 判据 ────────────────────────────────────────────────────────────

def test_D1_缺口必须分成两个数() -> None:
    """⚖⚠ **本文件的核心**：缺口**不是**一个数。

    ⚖ 夹具：6 个块，1 个已有向量 ⇒ ⇒ `gap_all` = **5**（一条向量都没有的块）
    ⇒ ⇒ 其中 3 个落在参考文献段 ⇒ ⇒ `gap_todo` = **2**
    ⇒ ⇒ 「全量缺口」与「本轮待补」**必须**是两个数。
    """
    import tempfile

    fn = getattr(BE, "gap_counts", None)
    assert fn is not None, (
        "脚本里没有 `gap_counts` ⇒ ⇒ 「缺口」还是**一个**数 ⇒ ⇒ "
        "于是它把全量缺口当成本轮待补报出去（真库实测差 11 倍）")

    with tempfile.TemporaryDirectory() as td:
        p = _小库(Path(td))
        conn = sqlite3.connect(str(p))
        try:
            g = fn(conn, "bge-m3")
        finally:
            conn.close()

    assert g["chunks"] == 6, "块数不对：%r" % g
    assert g["have"] == 1, "已有向量数不对：%r" % g
    assert g["gap_all"] == 5, (
        "全量缺口应是 5（6 个块里 1 个已有向量）⇒ ⇒ 现在报 %r" % g)
    assert g["gap_todo"] == 2, (
        "本轮待补应是 2（5 个缺口里 3 个是参考文献段，按设计不向量化）"
        "⇒ ⇒ 现在报 %r" % g)
    assert g["non_semantic_skipped"] == 3, (
        "差额应是 3（References / 3 References / Bibliography）⇒ ⇒ 现在报 %r" % g)
    assert g["gap_all"] - g["gap_todo"] == g["non_semantic_skipped"], (
        "两个数必须能对账：gap_all − gap_todo == non_semantic_skipped ⇒ ⇒ %r" % g)


def test_D2_dry_run必须把两个数都印出来且待补是本轮那个(tmp_path) -> None:
    """⚖⚠ **打印层**：人看到的那一行，**不许**是全量缺口。

    ⚖ 旧版那行是「待补 5 条」⇒ ⇒ 而它真正会做的是 2 条
    ⇒ ⇒ 现在必须印出「全量缺口 5 条 · 本轮待补 2 条」。
    """
    p = _小库(tmp_path)
    out = subprocess.run(
        [sys.executable, "-B", str(SCRIPT), "--db", str(p),
         "--ollama", DEAD_ENDPOINT],
        capture_output=True, text=True, timeout=300, cwd=str(ROOT))
    text = (out.stdout or "") + (out.stderr or "")
    got_all, got_todo = _收据数(text)
    assert got_all is not None, (
        "dry-run 的输出里**没有「全量缺口」**⇒ ⇒ 人只看到一个数 ⇒ ⇒ "
        "那个数是错的：\n%s" % text[:800])
    assert got_todo is not None, (
        "dry-run 的输出里**没有「本轮待补」**⇒ ⇒ 人看到的不是「会干的活」：\n%s"
        % text[:800])
    assert got_all == 5, "全量缺口印错了（应是 5）：\n%s" % text[:800]
    assert got_todo == 2, (
        "「本轮待补」印的是 %r ⇒ ⇒ 那是**全量缺口**（5）⇒ ⇒ "
        "**它把参考文献段算成了要干的活** ⇒ ⇒ 差 3 条噪声向量的活：\n%s"
        % (got_todo, text[:800]))


def test_D3_真库上印的数必须与收据对得上且减法对得上账(tmp_path) -> None:
    """⚖⚠ **真库级**：脚本印出来的数 == 它自己写的 receipt 里的数。

    ⚖⚠ **不许跨进程比数**：判据读一次库、脚本再读一次 ⇒ ⇒ 中间若有人提交
    一批 ⇒ ⇒ 两个数**合法地不同** ⇒ ⇒ 那是**库在动**，不是口径错。
    ⇒ ⇒ 所以这里比的是**同一个进程**印的数与它自己写的 receipt。

    ⚖ 顺带对账：`gap_all` 必须 == 块数 − 已有向量数（减法）⇒ ⇒ 差 0。
    """
    db = ROOT / "memory_store" / "papers.db"
    if not db.is_file():
        return
    rcp = tmp_path / "rcp.json"
    out = subprocess.run(
        [sys.executable, "-B", str(SCRIPT), "--db", str(db),
         "--ollama", DEAD_ENDPOINT, "--receipt", str(rcp)],
        capture_output=True, text=True, timeout=900, cwd=str(ROOT))
    text = (out.stdout or "") + (out.stderr or "")
    assert rcp.is_file(), "receipt 没写出来 ⇒ ⇒ 判不了：\n%s" % text[:800]
    r = json.loads(rcp.read_text(encoding="utf-8"))
    got_all, got_todo = _收据数(text)
    assert got_todo is not None, (
        "真库 dry-run 的输出里没有「本轮待补」⇒ ⇒ 口径没改：\n%s" % text[:800])
    assert r.get("gap_todo") == got_todo, (
        "receipt 记的 gap_todo=%r，而输出印的是 %r ⇒ ⇒ 两者必须同一个数：\n%s"
        % (r.get("gap_todo"), got_todo, text[:800]))
    assert r.get("gap_all") == r.get("chunks", 0) - r.get("have", 0), (
        "全量缺口 %r = 块数 %r − 已有向量 %r ⇒ ⇒ 对不上账"
        % (r.get("gap_all"), r.get("chunks"), r.get("have")))


def test_D4_真库上两个缺口必须能用另一把尺子对账() -> None:
    """⚖⚠⚖ **本文件最硬的一条**：用**另一条代码路径**核对脚本自己的口径。

    ⚖ `gap_all − gap_todo` = 「按设计不向量化、且还没有向量」的块数
    ⇒ ⇒ 另一把尺子独立数一遍：
    `non_semantic_chunk_ids`（权威正则）数出**全部**无语义段块，
    `count_non_semantic_vectors` 数出其中**已有向量**的
    ⇒ ⇒ 两者之差必须 == `gap_all − gap_todo` ⇒ ⇒ **差必须是 0**。

    ⚖⚠ **这条的价值在于「两把尺子」**：
    脚本自己的口径走的是「SQL 等值粗筛 + Python 正则精判」，
    这条判据走的是「LIKE 粗筛 + 权威正则精判 + 分批 IN」
    ⇒ ⇒ 两套判据漂了就会当场红。
    """
    db = ROOT / "memory_store" / "papers.db"
    if not db.is_file():
        return
    uri = "file:%s?mode=ro" % db.resolve().as_uri().replace("file://", "")
    conn = sqlite3.connect(uri, uri=True)
    try:
        # ⚠⚠ **必须显式开事务**：autocommit 下每个 SELECT 都是自己的快照
        #   ⇒ ⇒ 两次读之间若有人提交了一批 ⇒ ⇒ 两个数**合法地不同**
        #   ⇒ ⇒ 第四十五轮全量回填跑着的时候，这个坑是真的会踩。
        conn.execute("BEGIN")
        fn = getattr(BE, "gap_counts", None)
        assert fn is not None, "脚本里没有 `gap_counts` ⇒ ⇒ 判不了"
        g = fn(conn, "bge-m3")
        auth_total = len(BE.non_semantic_chunk_ids(conn))
        auth_with_vec = BE.count_non_semantic_vectors(conn, "bge-m3")
        conn.rollback()
    finally:
        conn.close()

    assert g["gap_all"] - g["gap_todo"] == auth_total - auth_with_vec, (
        "两个口径对不上账：脚本口径 %r vs 权威口径 %r（差 %d）⇒ ⇒ "
        "**两把尺子漂了** ⇒ ⇒ 缺口那个数就不可信了"
        % (g["gap_all"] - g["gap_todo"], auth_total - auth_with_vec,
           (g["gap_all"] - g["gap_todo"]) - (auth_total - auth_with_vec)))
    assert auth_total - auth_with_vec > 0, (
        "真库上「按设计不向量化且缺向量」的块数是 0 ⇒ ⇒ 那说明库里已经"
        "没有参考文献段了 ⇒ ⇒ 判据的对照场景没了（而不是口径对了）")
