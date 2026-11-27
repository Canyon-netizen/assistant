"""欠账面板的「向量缺口」必须**拆成两档**（D31 · 2026-10-22）。

## 为什么拆

⚠⚠ 回填完成后，毛缺口里**全是**「按策略不补」的参考文献段
⇒ ⇒ 面板报的那个数是**一笔永远还不上**的账
⇒ ⇒ 用户看到「还差十万多块」⇒ 而它**永远补不上** ⇒ **假红灯**。

⚖ 「能还的」与「不补的」必须**分开说**（既不藏也不虚），
而且两档之和必须**等于**毛缺口 ⇒ 不许有第三档漏在外面。
"""
import sqlite3

import pytest


@pytest.fixture
def lib(tmp_path, monkeypatch):
    from app.backend import library
    from db.indexer.paper_schema import init_db
    path = tmp_path / "papers.db"
    con = sqlite3.connect(path)
    init_db(con)          # ⚠ 用**真 schema** ⇒ 面板查的每一张表都在
    papers = ("p_ref", "p_body", "p_both")
    for pid in papers:
        con.execute("INSERT INTO papers(id,title) VALUES (?,?)", (pid, pid))
    seq = 0
    ids = {}
    for pid, section, text, vec in (
            ("p_ref", "References", "Smith, J. A paper about things. 2020.", None),
            ("p_body", "Introduction", "We introduce a method and evaluate it.", None),
            ("p_both", "Introduction", "We introduce another method here.", "v"),
            ("p_both", "References", "Doe, A. Another paper entirely. 2021.", None)):
        cur = con.execute(
            "INSERT INTO chunks(paper_id,seq,section,text,tokens) VALUES (?,?,?,?,?)",
            (pid, seq, section, text, len(text)))
        seq += 1
        ids[(pid, section)] = cur.lastrowid
        if vec:
            con.execute("INSERT INTO embeddings(chunk_id,dim,vector,model) "
                        "VALUES (?,?,?,?)", (cur.lastrowid, 2, b"\x00\x00\x00\x00", "bge-m3"))
    con.commit()
    con.close()
    # ⚠ 库路径走 `PAPERS_DB` 环境变量（`library.db_path()` 的优先级）
    monkeypatch.setenv("PAPERS_DB", str(path))
    library._reset_debt_cache()      # ⚠ 端点有 300 s 缓存 ⇒ 换库必须清
    yield path, ids
    library._reset_debt_cache()


def test_两档必须分开报(lib):
    from app.backend import library
    _path, ids = lib
    payload = library.debts()
    vec = payload["debts"]["vector_gap"]
    # 三个缺向量的块：p_ref 的参考文献块、p_body 的正文块、p_both 的参考文献块
    assert vec["blocks"] == 3, vec
    assert vec["fillable_blocks"] == 1, (
        "能还的欠账只有 p_body 那一个正文块：%r" % (vec,))
    assert vec["unfillable_blocks"] == 2, (
        "按策略不补的是两个参考文献块：%r" % (vec,))
    assert vec["fillable_papers"] == 1, vec
    assert vec["unfillable_papers"] == 2, vec
    assert vec["fillable_blocks"] + vec["unfillable_blocks"] == vec["blocks"], vec


def test_正文块的段名不是参考文献时必须算能还(lib):
    """⚖⚠ 负控：段名叫 'References' 才按策略不补 ⇒ 别的段名一律算能还。"""
    from app.backend import library
    _path, ids = lib
    vec = library.debts()["debts"]["vector_gap"]
    assert vec["fillable_blocks"] >= 1, vec


def test_文案不许把不补的说成欠账(lib):
    """⚖⚠ `what` 是给人看的那句话 ⇒ 它必须说清「哪部分不是欠账」。"""
    from app.backend import library
    _path, ids = lib
    vec = library.debts()["debts"]["vector_gap"]
    what = vec["what"]
    assert "能还" in what or "能补" in what, what
    assert "按策略不补" in what, what


def test_量不到时欠账整块是None而不是全0(lib, monkeypatch):
    """⚖⚠ 「量不到」≠「没有」⇒ 库读不到时**不许**报一堆 0。"""
    from app.backend import library
    monkeypatch.setenv("PAPERS_DB", "/nonexistent/definitely-not-here.db")
    payload = library.debts()
    assert payload.get("debts") is None, (
        "库读不到却报了一份欠账 ⇒ 那是编的：%r" % (payload,))
