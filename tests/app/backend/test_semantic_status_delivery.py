"""向量腿「剔了几个不可读的候选」必须**真的送到载荷里**（D27 · 2026-10-22）。

## 为什么钉这条

⚠⚠ `indexer/search.py` 的 `semantic_status` 早就有 `dropped_unreadable`
（剔了几条标题碎片/空块）与 `gate_relaxed`（剔空后放行了）
⇒ ⇒ 但 `app/backend/chat.py::retrieve_sources_detailed` 送出去时**只挑了两个键**
（`state` + `candidate_chunks`）⇒ ⇒ **字段在路上丢了**
⇒ ⇒ 界面一个字都看不到 ⇒ 「向量腿 ok」只说了**一半**
⇒ ⇒ 用户以为拿到的全是筛过的正文。

⚠ 这是本仓反复栽的那一族：「**载荷算对了但从没被投递**」。
⚖ 判据只钉**投递**这一段（算对了由 `tests/indexer/test_vector_leg_readable_gate.py` 钉），
两段**不许**用同一条判据 ⇒ 免得「算错」与「没送到」互相顶包。
"""
import sqlite3

import pytest

from db.indexer.paper_schema import init_db
from indexer.search import PaperRetriever


@pytest.fixture
def library(tmp_path, monkeypatch):
    from app.backend import chat
    path = tmp_path / "papers.db"
    with sqlite3.connect(path) as con:
        init_db(con)
        con.execute("INSERT INTO papers(id,title) VALUES (?,?)", ("target", "T"))
        # ⚠ 至少要有块 ⇒ 否则 `retrieve_sources_detailed` 会在「库是空的」那里
        #   **早退** ⇒ 根本走不到投递 `semantic` 的那段 ⇒ 判据会**假红**。
        for i in range(3):
            text = ("We introduce a controller and report its steady state error. " * 4)
            cur = con.execute(
                "INSERT INTO chunks(paper_id,seq,section,text) VALUES (?,?,?,?)",
                ("target", i, "Introduction", text))
            con.execute("INSERT INTO chunks_fts(rowid,text) VALUES (?,?)",
                        (cur.lastrowid, text))
    monkeypatch.setattr(chat, "_papers_db_path", lambda: path)
    return path


def _stub_retrieve(monkeypatch, status):
    def fake(self, *a, **kw):
        self.semantic_status = dict(status)
        return []
    monkeypatch.setattr(PaperRetriever, "retrieve", fake)


def test_剔除数与放行标记必须送到载荷里(library, monkeypatch):
    from app.backend import chat
    _stub_retrieve(monkeypatch, {
        "state": "used", "candidate_chunks": 7,
        "dropped_unreadable": 3, "gate_relaxed": True,
    })
    _sources, status = chat.retrieve_sources_detailed("问题", paper_id="target")
    sem = status.get("semantic")
    assert isinstance(sem, dict), status
    assert sem.get("dropped_unreadable") == 3, sem
    assert sem.get("gate_relaxed") is True, sem


def test_没剔过的时候不许凭空造数(library, monkeypatch):
    """⚠⚠ 载荷里的数**必须来自后端** ⇒ 后端没给就不许有。"""
    from app.backend import chat
    _stub_retrieve(monkeypatch, {"state": "used", "candidate_chunks": 7})
    _sources, status = chat.retrieve_sources_detailed("问题", paper_id="target")
    sem = status.get("semantic")
    assert isinstance(sem, dict), status
    assert "dropped_unreadable" not in sem, (
        "后端没给剔除数，载荷里却有一个 ⇒ 那是编的：%r" % (sem,))
    assert "gate_relaxed" not in sem, sem


def test_向量腿不可用时不许带剔除数(library, monkeypatch):
    """⚠ 降级场景下不该出现「剔了几个」—— 那会把降级说成筛选。"""
    from app.backend import chat
    _stub_retrieve(monkeypatch, {"state": "unavailable", "reason": "嵌入后端不可达"})
    _sources, status = chat.retrieve_sources_detailed("问题", paper_id="target")
    sem = status.get("semantic")
    assert isinstance(sem, dict), status
    assert sem.get("state") == "unavailable", sem
    assert "dropped_unreadable" not in sem, sem
