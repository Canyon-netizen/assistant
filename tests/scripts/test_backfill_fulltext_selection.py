# -*- coding: utf-8 -*-
"""`scripts/papers/backfill_fulltext.py` 的**选篇口径**（第四十五轮加）。

## 为什么要有这个文件

⚖⚠⚖ **2026-10-23 实测**：这个脚本对着真库 dry-run，报的是

    arXiv 论文 3749 篇，其中已有正文 3749 篇（100.0%）
    待补 0 篇

⇒ ⇒ **这是假的**。真库里有 **2,512 篇** arXiv 论文**只有摘要**（`chunk_basis='api'`）
⇒ ⇒ 它们**每篇都有 1~3 个块**（摘要卡 / tldr 卡）
⇒ ⇒ 而脚本的选篇 SQL 是 `LEFT JOIN chunks ... WHERE c.id IS NULL`
⇒ ⇒ 「**一块都没有**」⇒ ⇒ 那 2,512 篇**一篇都选不出来**
⇒ ⇒ 而自检的「已有正文」也是按「**有块**」数 ⇒ ⇒ 于是它报「100% 完成」。

⚖⚠⚖ **这是本仓最典型的一族病**：**「有块」≠「有正文」**
⇒ ⇒ 一个数（覆盖率）用错了尺子 ⇒ ⇒ 报出来的是**假绿灯**
⇒ ⇒ 而 D8 那笔债（「2,999 篇只有摘要」）就藏在这个绿灯后面
⇒ ⇒ 工具对着 100% 说自己干完了 ⇒ ⇒ 没人去跑它。

## 口径（唯一一份）

⚖ **「这篇有正文」≡ `meta_json.chunk_basis == 'fulltext'`**
⇒ ⇒ 选篇与自检**都用这一把尺子**（与 `core/research_rank.py` 的证据档同一口径）
⇒ ⇒ 脚本**不许**再用「有没有块」当代理指标。

## 四条判据

| 判据 | 钉的是 |
|---|---|
| **D1** | `select_pending` 必须返回**有摘要块但没正文**的 arXiv 论文（现在返回 0 篇） |
| **D2** | `_current_stats` 的「已有正文」必须按 `chunk_basis='fulltext'` 数（现在按「有块」数） |
| **D3** | dry-run 的输出必须**说清口径**（`chunk_basis` 出现在输出里）⇒ ⇒ 防再次口径漂移 |
| **D4** | **真库级**：dry-run 报的「待补 N 篇」必须等于**按 `chunk_basis` 数的真库实况** ⇒ ⇒ 两个数必须对上 |

⚖ **D4 是真库守卫**：它读的是**真库**（只读打开）⇒ ⇒ 「改库脚本的选篇口径」
这件事以后**改错会当场红** ⇒ ⇒ 不必等下一次有人手数才发现。
⚠ **它不许**断言「待补 > 0」⇒ ⇒ 因为**补完之后**那 0 篇是**好事**
⇒ ⇒ 它断言的是「**脚本报的数 == 按口径算的真库实况**」⇒ ⇒ 恒成立。
"""
from __future__ import annotations

import importlib.util
import json
import sqlite3
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "papers" / "backfill_fulltext.py"


def _load_script():
    sys.path.insert(0, str(ROOT / "scripts"))
    spec = importlib.util.spec_from_file_location("_bft", str(SCRIPT))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


BFT = _load_script()


# ── 夹具 ────────────────────────────────────────────────────────────

def _小库(tmp_path: Path) -> Path:
    """3 篇 arXiv（1 篇有正文 · 2 篇只有摘要）＋ 1 篇非 arXiv。

    ⚖⚠ **每篇都有块** —— 正是真库那 2,512 篇的样子
    ⇒ ⇒ 「有块」当代理指标时，它们会被算成「已有正文」。
    """
    from db import connect

    p = tmp_path / "p.db"
    conn = connect(str(p))
    rows = [
        # (id, source, chunk_basis, 块数, 块文本)
        ("2301.00001v1", "arxiv", "fulltext", 2, "1 Introduction\nReal body text here."),
        ("2301.00002v1", "arxiv", "api", 1, "TLDR\n一句话摘要。"),
        ("2301.00003v1", "arxiv", "api", 2, "Abstract\nShort abstract.\n\nTLDR\n一句话。"),
        ("2301.00004v1", "arxiv", None, 1, "摘要卡，没有 chunk_basis 键。"),
        ("2301.00005v1", "official_proceedings", "api", 1, "摘要卡。"),
    ]
    for pid, source, basis, nchunks, text in rows:
        meta = {"categories": ["cs.LG"]}
        if basis is not None:
            meta["chunk_basis"] = basis
        conn.execute(
            "INSERT INTO papers (id, title, abstract, url, pdf_path, source, meta_json)"
            " VALUES (?,?,?,?,?,?,?)",
            (pid, "T " + pid, "摘要", "https://arxiv.org/abs/" + pid, "", source,
             json.dumps(meta, ensure_ascii=False)))
        for i in range(nchunks):
            conn.execute(
                "INSERT INTO chunks (paper_id, seq, text, section, tokens)"
                " VALUES (?,?,?,?,?)", (pid, i, text, "", len(text) // 4))
    conn.commit()
    conn.close()
    return p


# ── 判据 ────────────────────────────────────────────────────────────

def test_D1_选篇必须包含只有摘要的论文() -> None:
    """⚖⚠ **本文件的核心一条**：有摘要块但没正文的，**必须**被选出来。

    ⚖ 现在选篇是 `WHERE c.id IS NULL`（「一块都没有」）⇒ ⇒ 这类论文一篇都选不到。

    ⚖⚠ **只选 `api` 那一档**（`2301.00004v1` 缺 `chunk_basis` ⇒ **不该选**）：
    那类论文是**读过正文但没打标记**的 legacy DPR 论文（真库 762 篇）
    ⇒ ⇒ 把它们卷进来 = 用 PDF 文本替换 DPR 卡 = **D7 的治本重切**
    ⇒ ⇒ 而 D5/D7 **要先拍板** ⇒ ⇒ ⛔ **拍板前不许跑**。
    """
    import tempfile

    with tempfile.TemporaryDirectory() as td:
        p = _小库(Path(td))
        conn = sqlite3.connect(str(p))
        try:
            pending = BFT.select_pending(conn)
        finally:
            conn.close()
    got = {pid for pid, _title, _meta in pending}
    assert got == {"2301.00002v1", "2301.00003v1"}, (
        "选篇结果不对：%r ⇒ ⇒ 期望那两篇（`chunk_basis='api'`）"
        "⇒ ⇒ **有摘要块的不该被当成有正文**；"
        "而**缺标记**的那篇（legacy DPR）**不该被卷进来**（那是 D5/D7 的治本）"
        % sorted(got))


def test_D2_自检的已有正文必须按chunk_basis数() -> None:
    """⚖⚠ 自检报「100% 已有正文」的那个数，**口径必须和选篇一致**。

    ⚖ 夹具里有 4 篇 arXiv：1 篇 `chunk_basis='fulltext'` ⇒ ⇒ 「已有正文」应是 1 篇。
    ⚖ 现在报 4 篇（按「有块」数）⇒ ⇒ 那是**假绿灯**。
    """
    import tempfile

    with tempfile.TemporaryDirectory() as td:
        p = _小库(Path(td))
        conn = sqlite3.connect(str(p))
        try:
            total, done = BFT._current_stats(conn)
        finally:
            conn.close()
    assert total == 4, "arXiv 总数应是 4 篇（第五篇是 proceedings，不归它管）：%r" % total
    assert done == 1, (
        "「已有正文」应是 1 篇（只有 `chunk_basis='fulltext'` 那篇）⇒ ⇒ "
        "现在报 %d 篇 ⇒ ⇒ **它把摘要块当正文块了**" % done)


def test_D3_dry_run必须说清口径(tmp_path) -> None:
    """⚖ 口径必须**写在脸上** ⇒ ⇒ 否则下一个人又会按「有没有块」理解它。"""
    p = _小库(tmp_path)
    out = subprocess.run(
        [sys.executable, str(SCRIPT), "--db", str(p), "--dry-run", "--limit", "0"],
        capture_output=True, text=True, timeout=180, cwd=str(ROOT))
    assert out.returncode == 0, out.stderr
    assert "chunk_basis" in out.stdout, (
        "dry-run 的输出没有说清口径（`chunk_basis`）⇒ ⇒ 下一个人会重犯这个错：\n%s"
        % out.stdout[:600])
    assert "待补 2 篇" in out.stdout, (
        "dry-run 报的待补数不对（应是 2 篇）⇒ ⇒ 选篇口径还没改：\n%s" % out.stdout[:600])
    # ⚖ 三档必须**一起报**：只报两个会误导（第三档是「读过正文但没标记」）
    for word in ("fulltext", "api", "未标档"):
        assert word in out.stdout, (
            "dry-run 的输出没有报出 `%s` 那一档 ⇒ ⇒ 三个数必须一起报：\n%s"
            % (word, out.stdout[:600]))


def test_D4_真库上脚本报的待补数必须与实况相符() -> None:
    """⚖⚠ **真库级守卫**（只读）：选篇的篇数必须等于按 `chunk_basis` 数的真库实况。

    ⚖⚠⚖ **两个数必须从**同一个连接**上取** —— 否则会**假红**：
    判据读一次库、脚本再读一次 ⇒ ⇒ 中间若有人提交了一批
    ⇒ ⇒ 两个数**合法地不同** ⇒ ⇒ 判据会红 ⇒ ⇒ 而那不是口径错，是**库在动**。
    ⚖ 第四十五轮全量回填跑着的时候，这个坑是真的会踩。

    ⚖⚠ **它不许**断言「待补 > 0」⇒ ⇒ 因为**补完之后** 0 篇是**好事**
    ⇒ ⇒ 它断言的是「**选篇数 == 按口径数的实况**」⇒ ⇒ 恒成立。
    """
    db = ROOT / "memory_store" / "papers.db"
    if not db.is_file():
        return
    uri = "file:%s?mode=ro" % db.resolve().as_uri().replace("file://", "")
    conn = sqlite3.connect(uri, uri=True)
    try:
        # ⚖⚠⚖ **必须显式开事务**：autocommit 下每个 SELECT 都是**自己的快照**
        #   ⇒ ⇒ 两次读之间若有人提交了一批 ⇒ ⇒ 两个数**合法地不同**
        #   ⇒ ⇒ 那不是口径错，是**库在动** ⇒ ⇒ 判据不该为它判红。
        #   ⇒ ⇒ 事务里的两次读 ⇒ ⇒ **同一个快照** ⇒ ⇒ 恒可比。
        conn.execute("BEGIN")
        want = conn.execute(
            "SELECT COUNT(*) FROM papers p WHERE p.source='arxiv' AND "
            "(CASE WHEN json_valid(p.meta_json)=1 "
            " THEN json_extract(p.meta_json,'$.chunk_basis') END) = 'api'"
        ).fetchone()[0]
        got = len(BFT.select_pending(conn))
        conn.rollback()
    finally:
        conn.close()
    assert got == want, (
        "选篇取出 %d 篇，而按 `chunk_basis='api'` 数的真库实况是 **%d** 篇 ⇒ ⇒ "
        "**两个数必须对上** ⇒ ⇒ 这就是「有块 ≠ 有正文」那个病" % (got, want))


def test_fulltext_dry_run_does_not_migrate_a_legacy_database(tmp_path):
    from contextlib import closing

    db_path = _小库(tmp_path)
    with closing(sqlite3.connect(db_path)) as conn:
        for suffix in ("insert", "update", "delete"):
            conn.execute("DROP TRIGGER paper_index_content_chunks_" + suffix)
        conn.execute("DROP TABLE paper_index_content")
        conn.commit()
    before = db_path.read_bytes()
    result = subprocess.run(
        [sys.executable, "-B", str(SCRIPT), "--db", str(db_path), "--dry-run"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10,
    )
    assert result.returncode == 0, result.stderr.decode()
    assert db_path.read_bytes() == before
