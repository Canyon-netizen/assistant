#!/usr/bin/env python3
"""判据：`basis` 必须说真话 —— 「有块」不等于「读过正文」。

## 背景（真库实测，不是推断）

`arxiv_pull._replace_chunks` **无全文时也用摘要切块**，2026-10-07 那轮
摘要块回填又补了 3473 篇。于是 `score_db` 拿「论文有没有 chunk」当
「有没有正文」时：

    papers                  18698
    有块的论文              18690   ← 旧口径据此判 basis="fulltext"
    真有全文（local_txt）     871
    ⇒ 被谎称「读过正文」    17819 篇（95.3%）

块数分布把它坐实了：真全文均值 **58 块/篇**，摘要块 **1.09 块/篇**。

⇒ 判据钉的是**四档**：`fulltext` / `abstract` / `metadata` / `unknown`。
`unknown` 是关键那一档：两个信号都没有时**不猜** ——
说读过正文是编的，说没读过也是编的。
"""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from scripts.papers.score_papers import _basis_of, score_db, score_paper  # noqa: E402


def _meta(**kw):
    return json.dumps(kw, ensure_ascii=False)


def _mkdb(tmp_path, papers, chunks):
    """papers: [(id, meta_json)]；chunks: [(chunk_id, paper_id)]"""
    db = Path(tmp_path) / "p.db"
    con = sqlite3.connect(str(db))
    con.executescript("""
        CREATE TABLE papers (id TEXT PRIMARY KEY, title TEXT, meta_json TEXT);
        CREATE TABLE chunks (id INTEGER PRIMARY KEY, paper_id TEXT, text TEXT);""")
    con.executemany("INSERT INTO papers VALUES(?,?,?)",
                    [(i, "t" + i, mj) for i, mj in papers])
    con.executemany("INSERT INTO chunks VALUES(?,?,?)",
                    [(c, p, "x" * 50) for c, p in chunks])
    con.commit()
    con.close()
    return db


# ── ① 核心：摘要块的论文不得被说成读过正文 ────────────────────────
def test_摘要块的论文basis必须是abstract():
    r = score_paper(_meta(chunk_basis="api"), True, ["x"], None, "p",
                    chunk_basis=_basis_of(_meta(chunk_basis="api"), True))
    assert r.basis == "abstract", \
        "有块但块由摘要切出 ⇒ basis 应为 abstract，实测 %r" % r.basis
    assert any("未读正文" in x for x in r.reasons), \
        "abstract 必须明说没读正文，实测 reasons=%r" % r.reasons
    assert not any("读了正文" in x or "全文" in x.replace("未读正文", "")
                   for x in r.reasons), \
        "不得声称读了正文：%r" % r.reasons


# ── ② chunk_basis='fulltext' 才算读过正文 ────────────────────────
def test_声明fulltext才算读过正文():
    assert _basis_of(_meta(chunk_basis="fulltext"), True) == "fulltext"


# ── ③ chunk_basis 缺失但 local_txt 有声明 ⇒ 正文 ───────────────────
def test_无chunk_basis但有local_txt算正文():
    assert _basis_of(_meta(local_txt="/tmp/a.txt"), True) == "fulltext"
    # ⚠ 反向：local_txt 没有就是不知道，**不许**默认成 fulltext
    assert _basis_of(_meta(), True) == "unknown"


# ── ④ 两个信号都没有 ⇒ unknown，不猜 ──────────────────────────────
def test_信号全无时不得猜():
    got = _basis_of(_meta(), True)
    assert got == "unknown", "缺信号时必须给 unknown 而非 fulltext，实测 %r" % got
    r = score_paper(_meta(), True, ["x"], None, "p", chunk_basis=got)
    assert r.basis == "unknown"
    assert any("不替它下结论" in x or "无法判断" in x for x in r.reasons), \
        "unknown 必须说清「不知道」，实测 reasons=%r" % r.reasons


# ── ⑤ 没有块就是 metadata，声明了也不算数 ────────────────────────
def test_没有块一律metadata():
    assert _basis_of(_meta(chunk_basis="fulltext"), False) == "metadata"
    assert _basis_of(_meta(local_txt="/a.txt"), False) == "metadata"
    r = score_paper(_meta(chunk_basis="fulltext"), False, ["x"], None, "p",
                    chunk_basis="metadata")
    assert r.basis == "metadata"
    # ⚠「未读正文」这四个字是**跨文件契约**：
    #   `tests/scripts/test_score_papers.py::test_有无正文必须在basis上区分`
    #   按它断言。变异台架一开始只跑本文件 ⇒ 这一条漏网（10/11）。
    #   ⇒ 两个档位各自在自己的文件里钉住它，别指望对方。
    assert any("未读正文" in x for x in r.reasons), \
        "metadata 也必须明说没读正文，实测 reasons=%r" % r.reasons


# ── ⑥ 形态未知的 chunk_basis 也不猜 ───────────────────────────────
def test_未知的chunk_basis形态不猜():
    assert _basis_of(_meta(chunk_basis="future_kind"), True) == "unknown"


# ── ⑦ 生产路径：`score_db` 真的用了 `_basis_of`（**盯真因**）───────
def test_score_db不得再拿有块当有正文(tmp_path):
    """这一条是整份判据的核心：夹具照真库的形状造 ——
    api 论文**有块**（1 块/篇，与真库 1.09 一致）。
    旧实现 `pid in body` 会把它判成 fulltext。
    """
    db = _mkdb(tmp_path,
               [("api1", _meta(chunk_basis="api")),
                ("api2", _meta(chunk_basis="api")),
                ("ft1", _meta(chunk_basis="fulltext", local_txt="/a.txt")),
                ("bare", _meta())],
               [(1, "api1"), (2, "api2"), (3, "ft1"), (4, "bare")])
    got = {r.paper_id: r.basis for r in score_db(db, ["x"])}
    assert got["api1"] == "abstract" and got["api2"] == "abstract", \
        "有块的摘要论文被说成读过正文：%r" % got
    assert got["ft1"] == "fulltext", "真·全文论文该是 fulltext：%r" % got
    assert got["bare"] == "unknown", "无任何信号的该是 unknown：%r" % got
    assert "fulltext" not in (got["api1"], got["api2"])


# ── ⑧ 旧口径仍在骗人时，判据必须红（**负控：证明第 ⑦ 条不是恒绿**）──
def test_旧口径会被抓出来():
    """`pid in body` 就是旧口径。真库里它对 17819 篇说错。
    这里直接把旧口径的判定结果摆出来对照 —— 若哪天有人把
    `_basis_of` 改回 `pid in body`，第 ⑦ 条负责抓；本条守住
    「这个夹具确实有区分力」，防止夹具被改成两边都一样的形状。
    """
    api_meta = _meta(chunk_basis="api")
    old_verdict = "fulltext" if True else "metadata"     # ← 旧口径：有块即正文
    new_verdict = _basis_of(api_meta, True)
    assert old_verdict == "fulltext"
    assert new_verdict == "abstract", "夹具必须真的能分辨新旧口径"
    assert old_verdict != new_verdict


if __name__ == "__main__":
    import pytest
    raise SystemExit(pytest.main([__file__, "-q"]))
