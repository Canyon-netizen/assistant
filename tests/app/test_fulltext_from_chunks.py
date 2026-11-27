#!/usr/bin/env python3
# tests/app/test_fulltext_from_chunks.py
#
# 被测对象：GET /api/papers/{id}/fulltext 必须对**用户自己导入的 PDF** 可用
#
# 为什么钉：2026-10-01 真机跑通 G-016 闭环时发现
# 「导入 PDF → /search 检索得到 → 出处能显示」，但点「看全文」404：
#
#     GET /api/papers/29d23f427168fb88/fulltext
#     → 404 {"status":"error","error":"这篇论文没有全文"}
#
# 根因：get_fulltext 只认 meta_json 里的 **.txt 文件路径**（DPR 导入才有的东西），
# 从不去看 chunks 表 —— 而 paper_indexer 把全文切块后**存在 chunks 里**。
# 全文就在库里，只是这个函数没去看。
#
# 这条修完之后，那句「这篇论文没有全文」才真的是「没有全文」，
# 而不是「有全文但这个函数没找到」。
"""全文端点必须覆盖用户导入的 PDF（chunks 重建路径）。"""

import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

fitz = pytest.importorskip("fitz", reason="本机没装 PyMuPDF，造不了真 PDF")

from app.backend.library import _fulltext_from_chunks  # noqa: E402


# ────────── 重建逻辑（手工构造块，不依赖切块器行为） ──────────

def _chunks_db(tmp_path, name, rows):
    conn = sqlite3.connect(str(tmp_path / name))
    conn.execute("CREATE TABLE chunks (id INTEGER PRIMARY KEY, paper_id TEXT,"
                 " seq INTEGER, text TEXT, section TEXT)")
    for i, t in enumerate(rows):
        conn.execute("INSERT INTO chunks (paper_id, seq, text) VALUES (?,?,?)",
                     ("P1", i, t))
    conn.commit()
    return conn


def test_重叠只保留一份(tmp_path):
    """切块带 512 字 overlap，朴素拼接会让每两个相邻块之间重复一段。"""
    mid = "OVERLAPPING_MIDDLE_SECTION_"
    conn = _chunks_db(tmp_path, "a.db", [
        "AAAA part one. " + mid,
        mid + " BBBB part two.",
        "CCCC part three.",
    ])
    r = _fulltext_from_chunks(conn, "P1")
    assert r is not None
    assert r["overlap_trimmed"] is True
    assert r["text"].count(mid) == 1, "重叠段出现了 %d 次：%r" % (
        r["text"].count(mid), r["text"][:200])
    for keep in ("AAAA", "BBBB", "CCCC"):
        assert keep in r["text"], "消重叠时把内容删掉了：%s" % keep


def test_无重叠时一个字都不能删(tmp_path):
    """找不到重叠就原样追加 —— 宁可重复也不丢内容。"""
    conn = _chunks_db(tmp_path, "b.db",
                      ["first chunk here", "second chunk here", "third chunk here"])
    r = _fulltext_from_chunks(conn, "P1")
    assert r["overlap_trimmed"] is False
    for keep in ("first chunk here", "second chunk here", "third chunk here"):
        assert keep in r["text"]


def test_没有块时返回None(tmp_path):
    """别把「没抽到」说成「空全文」。"""
    conn = _chunks_db(tmp_path, "c.db", [])
    assert _fulltext_from_chunks(conn, "P1") is None


def test_空块跳过(tmp_path):
    conn = _chunks_db(tmp_path, "d.db", ["real text", "   ", "", None])
    r = _fulltext_from_chunks(conn, "P1")
    assert r["text"] == "real text"


# ────────── ?section= 在回退路径上必须同样生效 ──────────

def test_section过滤在chunks路径上生效(tmp_path):
    """调用方点名要某一节，拿到的不该是整篇。

    第一版回退路径在 section 过滤**之前**就 return 了 ——
    传 ?section=Results 拿到的是全文，而且 section_missing 还是 False，
    看起来就像「这一节就是全文」。静默给错的东西比报错更糟。
    """
    conn = _chunks_db(tmp_path, "e.db", [
        "# Methods\nWe describe the cross-encoder scoring function here.",
        "# Results\nThe main results table reports nDCG at ten for each system.",
    ])
    conn.execute("UPDATE chunks SET section='' WHERE paper_id='P1'")

    r = _fulltext_from_chunks(conn, "P1", "Results")
    assert r is not None
    assert r["section_missing"] is False
    assert "nDCG" in r["text"], "没切到 Results 那一节：%r" % r["text"]
    assert "scoring function" not in r["text"], "把 Methods 也带上了：%r" % r["text"]
    assert r["section"] == "Results"


def test_section不存在时如实说找不到(tmp_path):
    """拿不到就说拿不到 —— 绝不能静默返回整篇。"""
    conn = _chunks_db(tmp_path, "f.db", ["# Methods\nBody text here."])
    r = _fulltext_from_chunks(conn, "P1", "根本不存在的小节")
    assert r["section_missing"] is True, "没找到小节却没说：%r" % r
    assert r["chars"] == 0, "没找到小节却返回了内容：%r" % r["text"][:120]


def test_优先用chunks自带的section列(tmp_path):
    """chunks.section 就是为这个存在的，应该先用它。

    PDF 抽出来的正文**没有 # 号**，`^#{1,6}` 那种匹配对 PDF 一节都命中不了 ——
    只靠 markdown 标题切分的话，导入的论文永远 section_missing。
    """
    conn = _chunks_db(tmp_path, "g.db", [
        "chunk one: nothing special here",
        "chunk two: the actual methods body",
    ])
    conn.execute("UPDATE chunks SET section='Methods' WHERE seq=1")
    r = _fulltext_from_chunks(conn, "P1", "Methods")
    assert r["section_missing"] is False, r
    assert "actual methods body" in r["text"], r["text"]
    assert "nothing special" not in r["text"], "把不属于该节的块也带上了：%r" % r["text"]


def test_section参数名不被循环变量遮蔽(tmp_path):
    """回归：修复时我一度写了 `for _seq, text, section in rows`，
    循环变量遮蔽了函数参数 —— 循环结束后 section 变成「最后一个块的 section」，
    过滤静默失效。实测传 '4 Results' 仍返回整篇 3284 字且 section_missing=False。
    """
    conn = _chunks_db(tmp_path, "h.db", [
        "# Results\nThe nDCG numbers are reported in Table one.",
    ])
    r = _fulltext_from_chunks(conn, "P1", "Results")
    assert r["section_missing"] is False, "section 被遮蔽了，过滤没生效：%r" % r
    assert r["chars"] < 200, "返回了整篇而不是那一节：%r" % r["text"][:200]


def test_字段形状与txt路径一致(tmp_path):
    """两条路径的响应字段必须同构，前端才不用分支。"""
    conn = _chunks_db(tmp_path, "i.db", ["body"])
    r = _fulltext_from_chunks(conn, "P1")
    for k in ("status", "paper_id", "text", "chars", "total_chars",
              "source", "source_path", "section", "section_missing", "truncated"):
        assert k in r, "chunks 路径缺字段 %s" % k
    assert r["status"] == "ok"
    assert r["source"] == "chunks", "必须标明是重建的，调用方要知道"


# ────────── 端到端：真 PDF 导入后全文端点必须 200 ──────────

def _make_pdf(tmp_path, name="2301.12345.pdf"):
    p = tmp_path / name
    doc = fitz.open()
    page = doc.new_page()
    y = 60.0
    for line in ("A Very Long Title About Retrieval Evaluation",
                 "A. Researcher, B. Scientist",
                 "Abstract",
                 "Dense retrieval improves recall but costs latency in production systems.",
                 "1 Introduction",
                 "Bi-encoders and cross-encoders differ in how they model interactions."):
        page.insert_text((50, y), line, fontsize=11)
        y += 16.0
    doc.save(str(p))
    doc.close()
    return p


def test_导入PDF后全文端点不再404(tmp_path, monkeypatch):
    """修复前：GET .../fulltext → 404「这篇论文没有全文」。"""
    from fastapi.testclient import TestClient

    from db.indexer.paper_schema import create_connection
    from indexer.pipeline import index_pdf

    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path / "data"))
    (tmp_path / "data").mkdir()

    pdf = _make_pdf(tmp_path)
    conn = create_connection(str(tmp_path / "data" / "papers.db"))
    pid, n = index_pdf(conn, str(pdf), embed=False)
    conn.commit()
    conn.close()
    assert n > 0, "这篇 PDF 根本没切出块，测试前提不成立"

    from app.backend import library
    import app.backend.server as server

    # 端点用的是 library 的模块级 db_path，这里让它跟着 tmp 走
    # library.db_path 是**函数**返回 Path，不是模块常量 ——
    # 写成 lambda: str(...) 会让下游 .is_file() 直接 AttributeError
    monkeypatch.setattr(library, "db_path",
                        lambda: tmp_path / "data" / "papers.db", raising=False)
    client = TestClient(server.create_app())
    r = client.get("/api/papers/%s/fulltext" % pid)
    assert r.status_code == 200, "全文端点仍然 404：%s" % r.body[:200]
    j = r.json()
    assert j.get("source") == "chunks", j
    assert "cross-encoders" in j.get("text", ""), "重建出来的全文不对：%r" % j.get("text", "")[:120]


def test_真没有全文时仍然404(tmp_path, monkeypatch):
    """回退路径也不能把「没有」说成「有」。"""
    from fastapi.testclient import TestClient

    from db.indexer.paper_schema import create_connection

    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path / "data2"))
    (tmp_path / "data2").mkdir()
    db = tmp_path / "data2" / "papers.db"
    conn = create_connection(str(db))
    conn.execute("INSERT INTO papers (id, title, pdf_path, source, meta_json)"
                 " VALUES ('GHOST','只有占位没有块','/x.pdf','manual','{}')")
    conn.commit()
    conn.close()

    from app.backend import library
    import app.backend.server as server
    monkeypatch.setattr(library, "db_path", lambda: db, raising=False)
    client = TestClient(server.create_app())
    r = client.get("/api/papers/GHOST/fulltext")
    assert r.status_code == 404, "没有全文的论文不该返回 200：%s" % r.body[:200]
    assert "没有全文" in r.json().get("error", "")
