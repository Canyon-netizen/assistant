"""单篇正文与文献清单不能混用；已取到的短表格要完整投递。"""
import pytest

from app.backend import chat, config
from core.sections import is_reference_section
from db import connect
from indexer.search import PaperRetriever

PID = "2610.12345v1"
TAIL = "ReflectiVA InfoSeek All 33.7\nCLIMB InfoSeek All 39.1\n"


@pytest.fixture
def evidence_db(tmp_path, monkeypatch):
    path = tmp_path / "papers.db"
    conn = connect(str(path))
    conn.execute("INSERT INTO papers(id,title) VALUES (?,?)", (PID, "Evidence Delivery"))
    # 对比行位于 1200 字之后、2400 字之前；撤掉实际接线就会丢数据。
    body = "accuracy evidence body.\n" * 66 + TAIL
    assert 1200 < body.index("ReflectiVA") < len(body) < 2400
    chunks = []
    for seq, section, text in [
        (0, "4 Experiments", body),
        (1, "References", "evidence attention Smith 2020, Reference Work One"),
        (2, "References", "evidence attention Jones 2021, Reference Work Two"),
        (3, "2 Method", "attention evidence body algorithm details"),
    ]:
        cur = conn.execute("INSERT INTO chunks(paper_id,seq,text,section,tokens) VALUES (?,?,?,?,?)",
                           (PID, seq, text, section, len(text) // 4))
        chunks.append(cur.lastrowid)
        conn.execute("INSERT INTO chunks_fts(text,chunk_id,paper_id) VALUES (?,?,?)",
                     (text, cur.lastrowid, PID))
    conn.commit()
    conn.close()
    monkeypatch.setattr(chat, "_papers_db_path", lambda: path)
    monkeypatch.setattr(config.config.llm, "context_window", 32768)
    monkeypatch.setenv("PAPER_EMBED_URL", "http://127.0.0.1:9")
    return path, body, chunks


def test_scoped_ordinary_question_prefers_body_over_reference_noise(evidence_db):
    path, _, _ = evidence_db
    hits = PaperRetriever(str(path)).retrieve("evidence attention", paper_scope=PID, top_k=4)
    assert hits
    assert all(not is_reference_section(h["section"]) for h in hits)
    assert hits[0]["dropped_refs"] == 2


@pytest.mark.parametrize("query", ["这篇引用了哪些工作", "what works does it cite", "references", "evidence references"])
def test_explicit_bibliography_questions_keep_reference_evidence(evidence_db, query):
    path, _, _ = evidence_db
    hits = PaperRetriever(str(path)).retrieve(query, paper_scope=PID, top_k=4)
    assert any(is_reference_section(h["section"]) for h in hits)
    assert all(h["dropped_refs"] == 0 for h in hits)


def test_explicit_reference_section_is_readable_without_intent_words(evidence_db):
    path, _, _ = evidence_db
    hits = PaperRetriever(str(path)).retrieve("attention", paper_scope=PID, section="References")
    assert hits
    assert all(is_reference_section(h["section"]) for h in hits)
    assert all(h["dropped_refs"] == 0 for h in hits)


def test_bibliography_continuation_keeps_next_reference(evidence_db):
    path, _, chunks = evidence_db
    # 正文里也有 continue：删除保留清单分支后不能被「全是参考文献」兜底掩盖。
    conn = connect(str(path))
    conn.execute("UPDATE chunks SET text='continue evidence body' WHERE id=?", (chunks[3],))
    conn.execute("UPDATE chunks_fts SET text='continue evidence body' WHERE chunk_id=?", (chunks[3],))
    conn.commit()
    conn.close()
    hits = PaperRetriever(str(path)).retrieve("continue", paper_scope=PID,
                                             exclude_chunks=[chunks[1]], top_k=4)
    assert any(h["chunk_id"] == chunks[2] for h in hits)
    assert all(h["chunk_id"] != chunks[1] for h in hits)


def test_actual_sqlite_to_prompt_preserves_table_tail(evidence_db):
    _, body, _ = evidence_db
    sources, status = chat.retrieve_sources_detailed("accuracy", paper_id=PID)
    assert status["state"] == "ok" and sources
    assert sources[0]["snippet"] == body
    context = chat.build_context_text(sources, scoped=True)
    assert TAIL in context
    assert "当前片段不足以确定" in context
    assert "直接说这篇里没有写" not in context


def test_small_context_still_marks_clipped_evidence(evidence_db, monkeypatch):
    monkeypatch.setattr(config.config.llm, "context_window", 4096)
    sources, _ = chat.retrieve_sources_detailed("accuracy", paper_id=PID)
    assert TAIL not in sources[0]["snippet"]
    assert "省略" in sources[0]["snippet"]


def test_unscoped_search_keeps_existing_evidence_budget(evidence_db):
    sources, _ = chat.retrieve_sources_detailed("accuracy")
    assert TAIL not in sources[0]["snippet"]
    assert "省略" in sources[0]["snippet"]


def test_multi_paper_comparison_keeps_existing_evidence_budget(evidence_db):
    path, body, _ = evidence_db
    other = "2610.54321v1"
    conn = connect(str(path))
    conn.execute("INSERT INTO papers(id,title) VALUES (?,?)", (other, "Other Evidence"))
    cur = conn.execute("INSERT INTO chunks(paper_id,seq,text,section,tokens) VALUES (?,0,?,'4 Experiments',500)",
                       (other, body))
    conn.execute("INSERT INTO chunks_fts(text,chunk_id,paper_id) VALUES (?,?,?)", (body, cur.lastrowid, other))
    conn.commit()
    conn.close()
    sources, status = chat.retrieve_sources_detailed(f"对比 {PID} 和 {other} accuracy")
    assert set(status["scope_papers"]) == {PID, other}
    assert {s["paper_id"] for s in sources} == {PID, other}
    assert all(TAIL not in s["snippet"] and "省略" in s["snippet"] for s in sources)


@pytest.mark.parametrize("window", [None, "bad", float("inf"), 16384])
def test_unknown_or_small_context_falls_back_to_conservative_budget(monkeypatch, window):
    # 使用替代配置对象验证损坏输入；不规避正常设置的类型校验。
    from types import SimpleNamespace
    monkeypatch.setattr(config.config, "llm", SimpleNamespace(context_window=window))
    assert chat._rag_block_limit(True) == chat.RAG_BLOCK_CHARS
