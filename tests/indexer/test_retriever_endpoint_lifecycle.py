"""本地查询不查服务；真正查询向量时仍发现后端并尊重配置。"""
import sqlite3
import struct
import threading

import pytest

from core import embed_limits as E
from indexer import search as S


def paper_db(path):
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE papers(id TEXT,title TEXT)")
        conn.execute("CREATE TABLE chunks(id INTEGER,paper_id TEXT,text TEXT,section TEXT,seq INTEGER)")
        conn.execute("CREATE VIRTUAL TABLE chunks_fts USING fts5(text,chunk_id UNINDEXED,paper_id UNINDEXED)")
        conn.execute("CREATE TABLE embeddings(chunk_id,dim,vector,model)")
        conn.execute("INSERT INTO papers VALUES('p1','Attention evidence')")
        conn.execute("INSERT INTO chunks VALUES(1,'p1','attention evidence','Abstract',0)")
        conn.execute("INSERT INTO chunks_fts VALUES('attention evidence',1,'p1')")
        conn.execute("INSERT INTO embeddings VALUES(1,2,?,'bge-m3')", (struct.pack("2f", 1, 0),))
    return str(path)


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    monkeypatch.delenv(S.EMBED_URL_ENV, raising=False)
    monkeypatch.setattr(S, "_embed_url_resolved_cache", None)


def test_constructor_and_local_vector_query_do_not_discover_service(tmp_path, monkeypatch):
    monkeypatch.setattr(S, "_embed_endpoint_alive", lambda *a, **kw: pytest.fail("本地查询不应联网找服务"))
    db = tmp_path / "papers.db"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE embeddings(chunk_id,dim,vector,model)")
        conn.execute("INSERT INTO embeddings VALUES(1,2,?,'bge-m3')", (struct.pack("2f", 1, 0),))
    retriever = S.PaperRetriever(db_path=str(db))
    assert retriever.ollama_url == S._DEFAULT_EMBED_URL
    assert retriever._vector_search([1, 0]) == [1]


def test_fts_only_request_does_not_discover_service(tmp_path, monkeypatch):
    monkeypatch.setattr(S, "_embed_endpoint_alive", lambda *a, **kw: pytest.fail("关键词查询不应联网找服务"))
    retriever = S.PaperRetriever(db_path=paper_db(tmp_path / "papers.db"))
    hits = retriever.retrieve("attention", use_vector=False, legs={"fts"})
    assert [hit["paper_id"] for hit in hits] == ["p1"]
    assert retriever._vector_attempted is False


def test_first_query_vector_uses_discovered_backend(monkeypatch):
    seen, used = [], []

    def alive(url, **kw):
        seen.append(url)
        return url.endswith(":11450")

    monkeypatch.setattr(S, "_embed_endpoint_alive", alive)
    monkeypatch.setattr(E, "detect_backend", lambda url: E.Backend("llama-server", "/v1/embeddings", True))
    monkeypatch.setattr(E, "embed_one", lambda url, *a, **kw: (used.append((url, kw["oai"])), ([1, 0], False, ""))[1])
    retriever = S.PaperRetriever()
    assert seen == []
    assert retriever._embed_query("attention") == [1, 0]
    assert seen == [S._DEFAULT_EMBED_URL, "http://127.0.0.1:11450"]
    assert used == [("http://127.0.0.1:11450/v1/embeddings", True)]
    assert retriever.ollama_url == "http://127.0.0.1:11450"
    assert retriever._vector_error == ""


def test_discovered_service_produces_vector_only_retrieval_hit(tmp_path, monkeypatch):
    monkeypatch.setattr(S, "_embed_endpoint_alive", lambda url, **kw: url.endswith(":11450"))
    monkeypatch.setattr(E, "detect_backend", lambda url: E.Backend("ollama", "/api/embeddings"))
    used = []
    monkeypatch.setattr(E, "embed_one", lambda url, *a, **kw: (used.append(url), ([1, 0], False, ""))[1])
    retriever = S.PaperRetriever(db_path=paper_db(tmp_path / "papers.db"))
    hits = retriever.retrieve("unrelated spelling", legs={"vector"})
    assert [hit["paper_id"] for hit in hits] == ["p1"]
    assert hits[0]["source"] == "vector"
    assert used == ["http://127.0.0.1:11450/api/embeddings"]
    assert retriever.index_status()["vector"]["backend"] == "http://127.0.0.1:11450"


@pytest.mark.parametrize("explicit,environment,expected", [
    ("http://explicit:9", "http://env:8", "http://explicit:9"),
    (None, "http://env:8", "http://env:8"),
])
def test_configured_url_does_not_trigger_discovery(monkeypatch, explicit, environment, expected):
    monkeypatch.setenv(S.EMBED_URL_ENV, environment)
    monkeypatch.setattr(S, "_embed_endpoint_alive", lambda *a, **kw: pytest.fail("不可覆盖已配置地址"))
    used = []
    monkeypatch.setattr(E, "detect_backend", lambda url: E.Backend("ollama", "/api/embeddings"))
    monkeypatch.setattr(E, "embed_one", lambda url, *a, **kw: (used.append(url), ([1], False, ""))[1])
    retriever = S.PaperRetriever(ollama_url=explicit)
    assert retriever._embed_query("attention") == [1]
    assert used == [expected + "/api/embeddings"]


def test_service_started_later_can_be_discovered_by_same_retriever(monkeypatch):
    live = set()
    monkeypatch.setattr(S, "_embed_endpoint_alive", lambda url, **kw: url in live)
    monkeypatch.setattr(E, "detect_backend", lambda url: E.Backend("ollama", "/api/embeddings") if url in live else E.Backend("unavailable"))
    monkeypatch.setattr(E, "embed_one", lambda *a, **kw: ([1], False, ""))
    retriever = S.PaperRetriever()
    assert retriever._embed_query("first") is None
    assert S._embed_url_resolved_cache is None
    live.add("http://127.0.0.1:11450")
    retriever._backend_at = 0  # 已有后端识别缓存过期，仍须重新发现
    assert retriever._embed_query("later") == [1]
    assert retriever.ollama_url in live


def test_cancelled_discovery_never_caches_late_success(monkeypatch):
    stop = threading.Event()
    seen = []

    def alive(url, **kw):
        seen.append(url)
        if len(seen) == 2:
            stop.set()
            return True
        return False

    monkeypatch.setattr(S, "_embed_endpoint_alive", alive)
    assert S.resolve_embed_url(stop_event=stop) == S._DEFAULT_EMBED_URL
    assert len(seen) == 2
    assert S._embed_url_resolved_cache is None
