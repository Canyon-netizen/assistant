# -*- coding: utf-8 -*-
"""`scripts/papers/backfill_proceedings.py` 的**选篇口径**（第四十六轮加）。

## 为什么要有这个文件

⚖⚠⚖ **2026-10-23 实测（真库）**：这个脚本 dry-run 报的是

    [2026-10-23 11:39:25] 候选 2 篇（acl，块数 < 2 的）

⇒ ⇒ **那是假的** —— 真库里**只有摘要**的 proceedings 是 **486 篇**。

⚖⚠⚖⚖ **根因与前两条腿**同款（**「有几块」≠「有没有正文」**）：
选篇按「**块数 < min_chunks**」（默认 2）⇒ ⇒ 而那 486 篇
**每篇都有 2 个摘要卡**（摘要卡 + tldr 卡）⇒ ⇒ **「块数 < 2」把它们全筛掉了**
⇒ ⇒ 真库实测：老口径只认出 **2** 篇，真值 **486** 篇 ⇒ ⇒ **差 243 倍**。

⚖⚠⚖ **后果不是「少跑点」，是「几乎什么都没跑」**：
脚本跑完会说「完成」，而 484 篇论文**一篇没补**。

⚖⚠⚖ **这是同款病的第三条腿**：
· 正文腿（`backfill_fulltext.py`）：报「**100.0% 完成**」⇒ ⇒ 真值 2,512 篇待补
· 向量腿（`backfill_embeddings.py`）：报「待补 **120,919** 条」⇒ ⇒ 真值 9,227 条
· ⚖ **本文件这条腿**：报「候选 **2** 篇」⇒ ⇒ 真值 **486** 篇

⇒ ⇒ 三条腿、三个脚本、**同一个病**：**报出来的数不是它要干的活**
⇒ ⇒ 所以这一族工具**必须**按同一把尺子量（见账本 **D68**）。

## 口径（唯一一份）

⚖ **「这篇只有摘要」≡ `meta_json.chunk_basis == 'api'`**
⇒ ⇒ 与另外两条腿**同一把尺子**（`core/research_rank.py` 的证据档同源）
⇒ ⇒ **「未标档」单列**（真库这一片实测 **0** 篇）⇒ ⇒ 不与前两者合并。

## 四条判据

| 判据 | 钉的是 |
|---|---|
| **D1**（选篇） | 「有 2 个摘要卡但只有摘要」的论文**必须**被选中（老口径会漏掉它） |
| **D2**（选篇） | **已有正文**的、以及**未标档**的，**不许**被选中 |
| **D3**（报数） | dry-run 必须**说清口径**，且「候选 N 篇」== `api_only`；**老代理指标那个数也要报出来** |
| **D4**（真库级） | 真库上「候选 N 篇」必须等于按 `chunk_basis='api'` 数的真库实况 |

⚖ **D4 是真库守卫**（只读）⇒ ⇒ 口径以后改错当场红。
⚠⚠ **它不许**断言「候选 > 0」⇒ ⇒ 因为**补完之后** 0 篇是**好事**
⇒ ⇒ 它断言的是「**脚本说的 == 按口径算的真库实况**」⇒ ⇒ 恒成立。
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
SCRIPT = ROOT / "scripts" / "papers" / "backfill_proceedings.py"


def _load_script():
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    spec = importlib.util.spec_from_file_location("_bp_sel", str(SCRIPT))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


BP = _load_script()


# ── 夹具 ────────────────────────────────────────────────────────────

def _小库(tmp_path: Path) -> Path:
    """6 篇 acl 论文 —— **每篇都有块**，正是真库那 486 篇的样子。

    ⚖⚠ **每篇都有块** ⇒ ⇒ 「块数 < 2」这个代理指标**会把它们全筛掉**
    ⇒ ⇒ 而「只有摘要」那个口径能把它们选出来。
    """
    db = tmp_path / "papers.db"
    conn = sqlite3.connect(str(db))
    conn.executescript("""
        CREATE TABLE papers (id TEXT PRIMARY KEY, title TEXT, abstract TEXT,
                             url TEXT, meta_json TEXT);
        CREATE TABLE chunks (id INTEGER PRIMARY KEY AUTOINCREMENT,
                             paper_id TEXT, seq INTEGER, text TEXT,
                             section TEXT, tokens INTEGER);
    """)
    rows = [
        # (id, chunk_basis, 块数, url)
        ("acl:1", "api", 2, "https://aclanthology.org/1/"),      # ⚠ 老口径漏掉它
        ("acl:2", "api", 1, "https://aclanthology.org/2/"),      # 老口径能选中
        ("acl:3", "fulltext", 5, "https://aclanthology.org/3/"),  # 已有正文
        ("acl:4", None, 2, "https://aclanthology.org/4/"),       # 未标档（D15 那一族）
        ("acl:5", "api", 2, ""),                                  # 没 URL ⇒ 抓不了
        ("other:1", "api", 2, "https://aclanthology.org/6/"),     # 前缀不对
    ]
    for pid, basis, nchunks, url in rows:
        meta = {"venue": "acl"}
        if basis is not None:
            meta["chunk_basis"] = basis
        conn.execute(
            "INSERT INTO papers (id, title, abstract, url, meta_json) "
            "VALUES (?,?,?,?,?)",
            (pid, "T " + pid, "摘要", url, json.dumps(meta, ensure_ascii=False)))
        for i in range(nchunks):
            conn.execute(
                "INSERT INTO chunks (paper_id, seq, text, section, tokens) "
                "VALUES (?,?,?,?,?)", (pid, i, "卡片 %d" % i, "", 3))
    conn.commit()
    conn.close()
    return db


# ── 判据 ────────────────────────────────────────────────────────────

def test_D1_只有摘要的论文必须被选中() -> None:
    """⚖⚠ **本文件的核心一条**：有 2 个摘要卡、只有摘要的，**必须**被选中。

    ⚖ 真库那 486 篇**每篇都有 2 个摘要卡** ⇒ ⇒ 「块数 < 2」把它们全筛掉
    ⇒ ⇒ 而它们**恰恰是**这条腿要补的那批。
    """
    import tempfile

    with tempfile.TemporaryDirectory() as td:
        p = _小库(Path(td))
        conn = sqlite3.connect(str(p))
        try:
            got = BP.select_candidates(conn, ["acl"], 0, 0)
        finally:
            conn.close()
    assert got == ["acl:1", "acl:2"], (
        "选篇结果 = %r ⇒ ⇒ 期望那两篇（`chunk_basis='api'` 且有 URL）"
        "⇒ ⇒ **「有 2 个摘要卡」不等于「有正文」**" % (got,))


def test_D2_已有正文与未标档的不许被选中() -> None:
    """⚖⚠ 两个不许：
    ① **已有正文**的（`chunk_basis='fulltext'`）—— 再抓一遍是浪费；
    ② **未标档**的 —— 那不是「只有摘要」（真库 762 篇 legacy DPR 那一族）
       ⇒ ⇒ 卷进来 = **D7 的治本重切** ⇒ ⇒ D5/D7 要先拍板 ⇒ ⇒ ⛔ **不许**动。
    """
    import tempfile

    with tempfile.TemporaryDirectory() as td:
        p = _小库(Path(td))
        conn = sqlite3.connect(str(p))
        try:
            got = set(BP.select_candidates(conn, ["acl"], 0, 0))
            counts = BP.count_candidates(conn, ["acl"], min_chunks=2)
        finally:
            conn.close()
    assert "acl:3" not in got, "已有正文的论文被选中了 ⇒ ⇒ 那是白抓一遍"
    assert "acl:4" not in got, (
        "**未标档**的论文被选中了 ⇒ ⇒ 它不是「只有摘要」⇒ ⇒ 卷进来就是 D7 的治本重切")
    assert counts["api_only"] == 2, "「只有摘要」应是 2 篇（acl:1 + acl:2）：%r" % counts
    assert counts["unmarked"] == 1, "「未标档」必须**单列**（1 篇）：%r" % counts
    assert counts["fulltext"] == 1, "「已有正文」应是 1 篇：%r" % counts
    # ⚠ 老代理指标只认出 1 篇（块数 < 2）⇒ ⇒ **比真值少 1 篇**
    assert counts["legacy_proxy"] == 1, "老代理指标应是 1 篇：%r" % counts


def test_D3_dry_run必须说清口径且两个数都报(tmp_path) -> None:
    """⚖⚠ 口径必须**写在脸上**，且**两个数**都要报。

    ⚖ 老输出是「候选 N 篇（…，块数 < 2 的）」⇒ ⇒ 那个 N 是**代理指标**的数
    ⇒ ⇒ 改完必须报「**只有摘要**」那个数，并把老指标**作为对照**也报出来。
    """
    p = _小库(tmp_path)
    out = subprocess.run(
        [sys.executable, "-B", str(SCRIPT), "--db", str(p), "--no-preflight"],
        capture_output=True, text=True, timeout=300, cwd=str(ROOT))
    text = (out.stdout or "") + (out.stderr or "")
    assert out.returncode == 0, text
    assert "chunk_basis" in text, (
        "dry-run 的输出没有说清口径（`chunk_basis`）⇒ ⇒ 下一个人会重犯这个错：\n%s"
        % text[:800])
    m = re.search(r"候选\s*(\d+)\s*篇", text)
    assert m, "dry-run 没有报「候选 N 篇」：\n%s" % text[:800]
    assert int(m.group(1)) == 2, (
        "「候选」应是 **2** 篇（只有摘要的那两篇）⇒ ⇒ 现在报 %s ⇒ ⇒ 口径没改：\n%s"
        % (m.group(1), text[:800]))
    assert "老代理指标" in text, (
        "dry-run **没有把老代理指标那个数报出来**⇒ ⇒ 读者看不到两个口径差多远：\n%s"
        % text[:800])


def test_D4_真库上候选数必须与实况相符() -> None:
    """⚖⚠ **真库级守卫**（只读）：**脚本选出来的**必须等于**按口径数的**。

    ⚖⚠⚖ **两把尺子**：
    · A = `select_candidates(...)` 的条数（**脚本自己那条路**）
    · B = **判据自己写的 SQL**数出来的条数（`chunk_basis='api'` + 前缀 + 有 URL）
    ⇒ ⇒ A 必须 == B ⇒ ⇒ 口径漂了当场红。

    ⚖⚠⚖ **为什么必须有这一条**（它抓的是夹具看不见的东西）：
    **多前缀**（`acl` + `pmlr` + `cvf`）⇒ ⇒ 夹具只有一个前缀 ⇒ ⇒
    「前缀只取第一个」那种错，**夹具永远看不见**
    ⇒ ⇒ 只有在真库上、三个前缀一起给，才会露出来。

    ⚖⚠⚖ **两个数必须从同一个快照取** —— 否则库在动的时候会**假红**：
    第四十六轮全量正文回填正在跑 ⇒ ⇒ 中途库会变。
    ⇒ ⇒ 判据用**一次读**算 ⇒ ⇒ 恒可比。
    """
    db = ROOT / "memory_store" / "papers.db"
    if not db.is_file():
        return
    uri = "file:%s?mode=ro" % db.resolve().as_uri().replace("file://", "")
    conn = sqlite3.connect(uri, uri=True)
    try:
        conn.execute("BEGIN")
        prefixes = ["acl", "pmlr", "cvf"]
        got = BP.select_candidates(conn, prefixes, 0, 0)
        # ⚖ **判据自己写的 SQL** —— 不调脚本的任何函数 ⇒ ⇒ 两把尺子
        where = " OR ".join("id LIKE ?" for _ in prefixes)
        want = conn.execute(
            "SELECT COUNT(*) FROM papers WHERE (%s) AND url IS NOT NULL AND url<>'' "
            "AND (CASE WHEN json_valid(meta_json)=1 "
            " THEN json_extract(meta_json,'$.chunk_basis') END) = 'api'"
            % where, tuple(p + ":%" for p in prefixes)).fetchone()[0]
        counts = BP.count_candidates(conn, prefixes, min_chunks=2)
        conn.rollback()
    finally:
        conn.close()

    assert len(got) == want, (
        "脚本选出 **%d** 篇，而按 `chunk_basis='api'` 数的真库实况是 **%d** 篇"
        " ⇒ ⇒ **两个数必须对上** ⇒ ⇒ 这就是「有几块 ≠ 有正文」那个病"
        % (len(got), want))
    assert counts["api_only"] == want, (
        "`count_candidates` 报的「只有摘要」是 **%r**，而按口径数是 **%d** 篇"
        " ⇒ ⇒ 两个函数**必须同一口径**" % (counts, want))
    assert counts["legacy_proxy"] != counts["api_only"], (
        "老代理指标与「只有摘要」的口径**居然相等**（%r）⇒ ⇒ "
        "对照场景没了（要么库里变了，要么口径又漂了）" % counts)
