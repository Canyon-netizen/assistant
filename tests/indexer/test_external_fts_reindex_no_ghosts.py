"""覆盖正文全文索引的重导、重建和论文元数据更新。"""

import re
from contextlib import closing
from pathlib import Path

import pytest

from db import connect
from db.fts_shape import fts_index_count, fts_indexed_ids, fts_insert_chunk, fts_is_external
from db.indexer import paper_schema
from indexer import pipeline
from tests.indexer.test_papers_db_path import _layout_page

OLD_TOKEN = "zephyrine_alpha_v1"
NEW_TOKEN = "solstice_beta_v2"


def _write_pdf(path, token=None):
    fitz = pytest.importorskip("fitz")
    with fitz.open() as doc:
        page = doc.new_page()
        if token is not None:
            _layout_page(page, [
                "Full Text Index Regression",
                "1 Introduction",
                f"The marker {token} identifies this version of the document. "
                "This paragraph contains enough text to form a searchable chunk.",
            ])
        doc.save(str(path))


def _assert_external(conn):
    assert fts_is_external(conn)
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1


def _chunk_ids(conn):
    return {row[0] for row in conn.execute("SELECT id FROM chunks")}


def _match_count(conn, token):
    return conn.execute(
        "SELECT COUNT(*) FROM chunks_fts WHERE chunks_fts MATCH ?", (f'"{token}"',)
    ).fetchone()[0]


def test_reindex_existing_pdf_on_external_fts_leaves_no_ghosts(tmp_path):
    pdf = tmp_path / "paper.pdf"
    _write_pdf(pdf, OLD_TOKEN)
    with closing(connect(str(tmp_path / "p.db"))) as conn:
        _assert_external(conn)
        pipeline.index_pdf(conn, str(pdf), paper_id="p1", embed=False)
        chunk_ids = _chunk_ids(conn)
        assert fts_index_count(conn) == len(chunk_ids) > 0
        assert fts_indexed_ids(conn) == chunk_ids
        assert _match_count(conn, OLD_TOKEN) >= 1

        _write_pdf(pdf, NEW_TOKEN)
        pipeline.index_pdf(conn, str(pdf), paper_id="p1", embed=False)
        new_chunk_ids = _chunk_ids(conn)
        assert fts_index_count(conn) == len(new_chunk_ids) > 0
        assert fts_indexed_ids(conn) == new_chunk_ids
        assert _match_count(conn, OLD_TOKEN) == 0
        assert _match_count(conn, NEW_TOKEN) >= 1
        conn.execute("INSERT INTO chunks_fts(chunks_fts) VALUES('integrity-check')")


def test_replace_pdf_with_blank_on_external_fts_clears_docsize(tmp_path):
    pdf = tmp_path / "paper.pdf"
    _write_pdf(pdf, OLD_TOKEN)
    with closing(connect(str(tmp_path / "p.db"))) as conn:
        _assert_external(conn)
        pipeline.index_pdf(conn, str(pdf), paper_id="p1", embed=False)
        assert fts_index_count(conn) > 0
        assert _match_count(conn, OLD_TOKEN) >= 1

        _write_pdf(pdf)
        with pytest.raises(pipeline.NoTextLayerError):
            pipeline.index_pdf(conn, str(pdf), paper_id="p1", embed=False)
        assert _chunk_ids(conn) == set()
        assert fts_index_count(conn) == 0
        assert fts_indexed_ids(conn) == set()
        assert _match_count(conn, OLD_TOKEN) == 0


def test_rebuild_on_external_fts_clears_ghosts_and_rebuilds(tmp_path, monkeypatch):
    db_path = tmp_path / "p.db"
    papers_dir = tmp_path / "papers"
    papers_dir.mkdir()
    pdf = papers_dir / "paper.pdf"
    _write_pdf(pdf, OLD_TOKEN)
    ghost_token = "orphaned_indigo"
    pipeline.scan_and_index(str(papers_dir), str(db_path), embed=False)
    with closing(connect(str(db_path))) as conn:
        _assert_external(conn)
        paper_id = conn.execute("SELECT id FROM papers").fetchone()[0]
        conn.execute(
            "UPDATE papers SET year=2020, venue='Fixture venue', "
            "meta_json=json_set(meta_json, '$.catalog_tag', 'kept') WHERE id=?", (paper_id,),
        )
        author = conn.execute("INSERT INTO authors(name) VALUES ('Fixture author')").lastrowid
        conn.execute("INSERT INTO paper_authors(paper_id, author_id) VALUES (?,?)", (paper_id, author))
        ghost_id = paper_schema.insert_chunk(conn, paper_id, 100, ghost_token)
        fts_insert_chunk(conn, ghost_id, ghost_token, paper_id)
        conn.commit()
        conn.execute("PRAGMA foreign_keys = OFF")
        conn.execute("DELETE FROM chunks WHERE id = ?", (ghost_id,))
        conn.commit()
        assert fts_index_count(conn) == len(_chunk_ids(conn)) + 1
        assert ghost_id in fts_indexed_ids(conn)

    monkeypatch.setattr(pipeline, "_embed", lambda texts: [[0.1] * 4 for _ in texts])
    pipeline.rebuild(db_path=str(db_path), papers_dir=str(papers_dir))

    with closing(connect(str(db_path))) as conn:
        chunk_ids = _chunk_ids(conn)
        assert fts_index_count(conn) == len(chunk_ids) > 0
        assert fts_indexed_ids(conn) == chunk_ids
        assert _match_count(conn, ghost_token) == 0
        assert _match_count(conn, OLD_TOKEN) >= 1
        assert conn.execute(
            "SELECT year, venue, json_extract(meta_json, '$.catalog_tag') FROM papers WHERE id=?", (paper_id,),
        ).fetchone() == (2020, "Fixture venue", "kept")
        assert conn.execute(
            "SELECT author_id FROM paper_authors WHERE paper_id=?", (paper_id,),
        ).fetchone() == (author,)
        assert conn.execute("SELECT COUNT(*) FROM embeddings").fetchone()[0] > 0
        conn.execute("INSERT INTO chunks_fts(chunks_fts) VALUES('integrity-check')")


def test_rebuild_on_regular_fts_still_works(tmp_path, monkeypatch):
    db_path = tmp_path / "regular.db"
    papers_dir = tmp_path / "papers"
    papers_dir.mkdir()
    _write_pdf(papers_dir / "new.pdf", NEW_TOKEN)
    monkeypatch.setattr(pipeline, "_embed", lambda texts: [[0.1] * 4 for _ in texts])
    with closing(connect(str(db_path))) as conn:
        conn.execute("DROP TABLE chunks_fts")
        conn.execute(
            "CREATE VIRTUAL TABLE chunks_fts USING fts5(text, chunk_id UNINDEXED, "
            "paper_id UNINDEXED)"
        )
        assert not fts_is_external(conn)
        paper_schema.insert_paper(conn, {"id": "p1", "title": "Regular FTS"})
        chunk_id = paper_schema.insert_chunk(conn, "p1", 0, OLD_TOKEN)
        fts_insert_chunk(conn, chunk_id, OLD_TOKEN, "p1")
        paper_schema.insert_embedding(conn, chunk_id, b"\x00" * 16, 4, "test")
        assert _match_count(conn, OLD_TOKEN) == 1

    pipeline.rebuild(db_path=str(db_path), papers_dir=str(papers_dir))

    with closing(connect(str(db_path))) as conn:
        assert not fts_is_external(conn)
        assert _match_count(conn, OLD_TOKEN) == 0
        assert _match_count(conn, NEW_TOKEN) > 0
        assert conn.execute("SELECT COUNT(*) FROM embeddings").fetchone()[0] > 0


@pytest.mark.parametrize("problem", ["empty", "corrupt", "scan"])
def test_rebuild_failure_preserves_existing_search(tmp_path, monkeypatch, problem):
    db = str(tmp_path / "library.db")
    original = tmp_path / "original.pdf"
    _write_pdf(original, OLD_TOKEN)
    with closing(connect(db)) as conn:
        pipeline.index_pdf(conn, str(original), paper_id="original", embed=False)
        old_count = _match_count(conn, OLD_TOKEN)
        assert old_count > 0

    papers_dir = tmp_path / "replacement"
    papers_dir.mkdir()
    monkeypatch.setattr(pipeline, "_embed", lambda texts: [[0.1] * 4 for _ in texts])
    if problem == "empty":
        with pytest.raises(ValueError, match="没有 PDF"):
            pipeline.rebuild(db, str(papers_dir))
    else:
        _write_pdf(papers_dir / "01-valid.pdf", NEW_TOKEN)
        blocked = papers_dir / "02-blocked.pdf"
        if problem == "corrupt":
            blocked.write_bytes(b"invalid PDF")
        else:
            _write_pdf(blocked)
        with pytest.raises(RuntimeError, match="02-blocked"):
            pipeline.rebuild(db, str(papers_dir))

    with closing(connect(db)) as conn:
        assert _match_count(conn, OLD_TOKEN) == old_count
        assert not _match_count(conn, NEW_TOKEN)
        assert conn.execute("SELECT id FROM papers").fetchall() == [("original",)]


def test_paper_schema_has_idx_embeddings_model_and_matches_schema_sql(tmp_path):
    with closing(paper_schema.create_connection(str(tmp_path / "s.db"))) as conn:
        assert conn.execute(
            "SELECT 1 FROM sqlite_master "
            "WHERE type = 'index' AND name = 'idx_embeddings_model'"
        ).fetchone() == (1,)

    schema_path = Path(__file__).resolve().parents[2] / "db" / "schema.sql"
    index_names = re.compile(r"\bCREATE\s+INDEX\s+IF\s+NOT\s+EXISTS\s+(\w+)", re.I)
    assert set(index_names.findall(schema_path.read_text(encoding="utf-8"))) == set(
        index_names.findall(paper_schema.SCHEMA_SQL)
    )


def test_insert_paper_upsert_preserves_chunks_and_embeddings(tmp_path):
    with closing(paper_schema.create_connection(str(tmp_path / "u.db"))) as conn:
        _assert_external(conn)
        paper_schema.insert_paper(conn, {"id": "p1", "title": "Old", "year": 2024})
        meta_json = '{"origin": "fixture"}'
        conn.execute("UPDATE papers SET meta_json = ? WHERE id = 'p1'", (meta_json,))
        chunk_id = paper_schema.insert_chunk(conn, "p1", 0, OLD_TOKEN)
        fts_insert_chunk(conn, chunk_id, OLD_TOKEN, "p1")
        paper_schema.insert_embedding(conn, chunk_id, b"\x00" * 16, 4, "test")

        paper_schema.insert_paper(conn, {"id": "p1", "title": "New", "year": 2025})

        assert conn.execute(
            "SELECT title, year, meta_json FROM papers WHERE id = 'p1'"
        ).fetchone() == ("New", 2025, meta_json)
        assert _chunk_ids(conn) == {chunk_id}
        assert conn.execute("SELECT chunk_id FROM embeddings").fetchall() == [(chunk_id,)]
        assert fts_index_count(conn) == 1
        assert _match_count(conn, OLD_TOKEN) == 1
