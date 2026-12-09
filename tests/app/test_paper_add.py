"""找到并入库：假 Atom、假 S2、临时库；只读查找与写入边界分开验证。"""
import json
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import db
from app.backend import paper_add, paper_import
from tests.paper_add_fakes import install_lookup, paper


def test_paper_add_imports_before_skills(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    proc = subprocess.run(
        [sys.executable, "-c", "import app.backend.paper_add"],
        cwd=Path(__file__).resolve().parents[2],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert proc.returncode == 0, proc.stderr


@pytest.fixture
def setup_add(tmp_path, monkeypatch):
    path = tmp_path / "papers.db"
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("PAPERS_DB", str(path))
    db.connect(str(path)).close()
    fake = install_lookup(monkeypatch)
    app = FastAPI()
    paper_add.register_paper_add_routes(app)
    with TestClient(app) as client:
        yield client, path, fake


def post_commit(client, arxiv_id="2610.26994v2", **extra):
    return client.post("/api/paper-add/commit", json={
        "request_id": "a" * 32, "source": "arxiv", "arxiv_id": arxiv_id, **extra})


def insert_library(path, paper_id="2610.26994v1", title="A Research Paper", source="arxiv"):
    with closing(db.connect(str(path), ensure_schema=False)) as conn:
        conn.execute("INSERT INTO papers(id,title,source) VALUES (?,?,?)", (paper_id, title, source))
        conn.commit()


def count_papers(path):
    with closing(sqlite3.connect(path)) as conn:
        return conn.execute("SELECT count(*) FROM papers").fetchone()[0]


@pytest.mark.parametrize("text,kind", [("2610.26994v2", "arxiv"),
                                      ("https://arxiv.org/pdf/2610.26994v2.pdf", "arxiv"),
                                      ("A Research Paper", "title")])
def test_resolve_three_inputs_is_read_only(setup_add, text, kind):
    client, path, fake = setup_add
    before = path.read_bytes()
    response = client.post("/api/paper-add/resolve", json={"input": text})
    assert response.status_code == 200
    result = response.json()
    assert result["kind"] == kind and len(result["candidates"]) == 1
    candidate = result["candidates"][0]
    assert set(candidate) == {"source", "arxiv_id", "title", "authors", "published", "year", "url",
                              "in_library", "paper_id", "addable"}
    assert candidate["addable"] is True and candidate["in_library"] is False
    assert len(candidate["authors"]) == 4 and candidate["published"] == "2026-10-20"
    assert candidate["arxiv_id"] == "2610.26994v2"
    assert "selected" not in result and count_papers(path) == 0
    assert path.read_bytes() == before


def test_library_priority_and_multiple_candidates_without_selection(setup_add):
    client, path, fake = setup_add
    insert_library(path)
    fake.title_papers.append(paper("2610.00002v1", "A Research Paper Followup"))
    fake.semantic_papers = [dict(paper(), arxiv_id=None, title="Semantic only"),
                            dict(paper(), title="A Research Paper Followup")]
    result = client.post("/api/paper-add/resolve", json={"input": " a research   paper "}).json()
    assert len(result["candidates"]) == 3
    assert result["candidates"][0]["source"] == "library"
    assert result["candidates"][0]["paper_id"] == "2610.26994v1"
    assert result["candidates"][0]["in_library"] is True
    assert result["candidates"][0]["addable"] is False
    assert result["candidates"][-1]["addable"] is False
    assert "selected" not in result and count_papers(path) == 1


def test_existing_version_is_flagged_on_id_resolve(setup_add):
    client, path, fake = setup_add
    insert_library(path)
    result = client.post("/api/paper-add/resolve", json={"input": "2610.26994v2"}).json()
    assert result["candidates"][0]["paper_id"] == "2610.26994v1"
    assert result["candidates"][0]["in_library"] and not result["candidates"][0]["addable"]


def test_candidate_limit_and_rewritten_query(setup_add):
    client, path, fake = setup_add
    fake.title_papers = [dict(paper(f"2610.{index:05d}v1", f"Title {index}"),
                              query_used="ti:rewritten", query_rewritten_from='ti:"中文题目"')
                         for index in range(15)]
    result = client.post("/api/paper-add/resolve", json={"input": "中文题目"}).json()
    assert len(result["candidates"]) == 12
    assert result["query_used"] == "ti:rewritten" and result["query_rewritten_from"] == 'ti:"中文题目"'
    assert count_papers(path) == 0


def test_two_ids_are_treated_as_title(setup_add):
    client, path, fake = setup_add
    response = client.post("/api/paper-add/resolve", json={"input": "2610.26994 2610.26995"})
    assert response.json()["kind"] == "title" and fake.requests == []


def test_missing_id(setup_add):
    client, path, fake = setup_add
    result = client.post("/api/paper-add/resolve", json={"input": "2610.11111"}).json()
    assert result["candidates"] == [] and "arXiv 上没有这个编号" in result["notes"]


@pytest.mark.parametrize("text", ["2610.26994", "Some title"])
def test_all_network_failure_does_not_return_500(setup_add, text):
    client, path, fake = setup_add
    fake.network_error = True
    response = client.post("/api/paper-add/resolve", json={"input": text})
    assert response.status_code == 200 and response.json()["candidates"] == []
    assert "没连上 arXiv" in " ".join(response.json()["notes"])
    assert count_papers(path) == 0


def test_library_survives_network_failure_and_missing_library_is_not_created(setup_add):
    client, path, fake = setup_add
    insert_library(path)
    fake.network_error = True
    result = client.post("/api/paper-add/resolve", json={"input": "A Research Paper"}).json()
    assert result["candidates"][0]["source"] == "library"
    path.unlink()
    response = client.post("/api/paper-add/resolve", json={"input": "Some title"})
    assert response.status_code == 200 and not path.exists()


def test_semantic_failure_does_not_hide_arxiv(setup_add):
    client, path, fake = setup_add
    fake.semantic_error = True
    result = client.post("/api/paper-add/resolve", json={"input": "A Research Paper"}).json()
    assert len(result["candidates"]) == 1 and "Semantic Scholar 不可用" in result["notes"]


def test_commit_uses_server_metadata_and_replay_is_duplicate(setup_add):
    client, path, fake = setup_add
    response = post_commit(client, title="伪造题目", abstract="伪造摘要", authors=["伪造作者"])
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "result": "added", "paper_id": "2610.26994v2",
                                "title": "A Research Paper", "fulltext": "unavailable", "tags": "ok"}
    with closing(sqlite3.connect(path)) as conn:
        row = conn.execute("SELECT title,abstract FROM papers").fetchone()
        assert row == ("A Research Paper", fake.papers[0]["abstract"].strip())
        assert conn.execute("SELECT count(*) FROM chunks").fetchone()[0] > 0
    replay = post_commit(client).json()
    assert replay["result"] == "duplicate" and replay["library_version"] == "v2"
    assert count_papers(path) == 1 and len(fake.requests) == 1
    paper_add.arxiv_pull_api._embed_decision.assert_called_once_with(None)
    paper_add.arxiv_pull_api._auto_tag_after_ingest.assert_called_once()


@pytest.mark.parametrize("stored,requested,version", [("2610.26994v1", "2610.26994v2", "v1"),
                                                       ("arxiv:2610.26994v2", "2610.26994v1", "v2"),
                                                       ("cs/0501001v1", "cs/0501001v2", "v1"),
                                                       ("2610.26994", "2610.26994v2", None)])
def test_version_duplicate_does_not_fetch_or_update(setup_add, stored, requested, version):
    client, path, fake = setup_add
    insert_library(path, stored, "库内标题")
    result = post_commit(client, requested).json()
    assert result == {"status": "ok", "result": "duplicate", "paper_id": stored,
                      "title": "库内标题", "via": "arxiv_id", "library_version": version}
    assert fake.requests == [] and count_papers(path) == 1


def test_fulltext_success_is_available_in_chunks(setup_add, tmp_path, monkeypatch):
    client, path, fake = setup_add
    text_path = tmp_path / "downloaded.txt"
    text_path.write_text("Introduction\nActual full text evidence. " * 80, encoding="utf-8")
    fetcher = Mock(return_value={"ok": True, "path": str(text_path)})
    monkeypatch.setattr(paper_add, "fetch_fulltext", fetcher)
    result = post_commit(client).json()
    assert result["result"] == "added" and result["fulltext"] == "ok"
    fetcher.assert_called_once_with("2610.26994v2", dest_root=path.parent / "papers")
    with closing(sqlite3.connect(path)) as conn:
        assert json.loads(conn.execute("SELECT meta_json FROM papers").fetchone()[0])["chunk_basis"] == "fulltext"
        assert "Actual full text evidence" in " ".join(row[0] for row in conn.execute("SELECT text FROM chunks"))


def test_fulltext_exception_and_tag_exception_still_add(setup_add, monkeypatch):
    client, path, fake = setup_add
    monkeypatch.setattr(paper_add, "fetch_fulltext", Mock(side_effect=OSError("download failed")))
    monkeypatch.setattr(paper_add.arxiv_pull_api, "_auto_tag_after_ingest", Mock(side_effect=RuntimeError("tags failed")))
    result = post_commit(client).json()
    assert result["result"] == "added" and result["fulltext"] == "unavailable" and result["tags"] == "error"
    assert count_papers(path) == 1


@pytest.mark.parametrize("state", ["ok", "error", "unavailable"])
def test_tag_states_do_not_change_ingest_success(setup_add, monkeypatch, state):
    client, path, fake = setup_add
    monkeypatch.setattr(paper_add.arxiv_pull_api, "_auto_tag_after_ingest", Mock(return_value={"state": state}))
    result = post_commit(client).json()
    assert result["result"] == "added" and result["tags"] == state and count_papers(path) == 1


def test_pdf_then_arxiv_duplicate_by_normalized_title(setup_add):
    client, path, fake = setup_add
    insert_library(path, "0123456789abcdef", "  A RESEARCH\nPAPER ", "manual_upload")
    result = post_commit(client).json()
    assert result["result"] == "duplicate" and result["via"] == "title"
    assert result["paper_id"] == "0123456789abcdef" and result["library_version"] is None
    assert count_papers(path) == 1


def test_arxiv_then_pdf_uses_same_title_normalization(setup_add):
    client, path, fake = setup_add
    assert post_commit(client).json()["result"] == "added"
    with closing(db.connect(str(path), ensure_schema=False)) as conn:
        duplicate = paper_add.find_existing(conn, title=" A RESEARCH\n PAPER ")
    assert duplicate["via"] == "title" and duplicate["paper_id"] == "2610.26994v2"
    assert paper_import._title_index()[paper_import._norm_title(" A RESEARCH\n PAPER ")][0]["paper_id"] == duplicate["paper_id"]


@pytest.mark.parametrize("body", [{}, {"input": ""}, {"input": "  "}, {"input": "x" * 501},
                                   {"input": None}, {"input": 123}])
def test_resolve_validation(setup_add, body):
    client, path, fake = setup_add
    assert client.post("/api/paper-add/resolve", json=body).status_code == 422
    assert fake.requests == [] and count_papers(path) == 0


@pytest.mark.parametrize("extra", [{"request_id": "bad"}, {"request_id": None},
                                    {"source": "semantic_scholar"}, {"arxiv_id": "Two ids 2610.26994"},
                                    {"arxiv_id": None}, {"arxiv_id": 123}])
def test_commit_validation(setup_add, extra):
    client, path, fake = setup_add
    assert post_commit(client, **extra).status_code == 422
    assert fake.requests == [] and count_papers(path) == 0


def test_commit_upstream_failure_is_502(setup_add):
    client, path, fake = setup_add
    fake.network_error = True
    response = post_commit(client)
    assert response.status_code == 502 and "没连上 arXiv" in response.json()["detail"]
    assert count_papers(path) == 0


def test_commit_nonexistent_id_is_502(setup_add):
    client, path, fake = setup_add
    response = post_commit(client, "2610.00000")
    assert response.status_code == 502 and "没有这个编号" in response.json()["detail"]


@pytest.mark.parametrize("endpoint,body", [("resolve", {"input": "Title"}),
                                           ("commit", {"request_id": "a" * 32, "source": "arxiv",
                                                       "arxiv_id": "2610.26994"})])
def test_bad_storage_is_503(setup_add, endpoint, body):
    client, path, fake = setup_add
    path.write_bytes(b"not a sqlite database")
    response = client.post("/api/paper-add/" + endpoint, json=body)
    assert response.status_code == 503 and "存储不可用" in response.json()["detail"]
