# -*- coding: utf-8 -*-
"""回归守卫：search.py 连接收敛、WAL 无 -shm 可读性闸门、分批语义打分与 db/incremental 治理。"""
from __future__ import annotations

import ast
import shutil
import sqlite3
from pathlib import Path

import pytest

import db as db_mod
from core.embed_codec import pack
from core.embed_limits import Backend
from indexer import search as search_mod
from indexer.search import PaperRetriever, _fts_rowid_aligned

_ROOT = Path(__file__).resolve().parents[2]


# ── 1. indexer/search.py 连接收敛守卫 ────────────────────────────────


def test_search_has_only_one_sqlite3_connect_in_helper():
    """indexer/search.py 全文只允许在 PaperRetriever._connect 里调用 sqlite3.connect。"""
    src = (_ROOT / "indexer" / "search.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    found = []

    class _Visitor(ast.NodeVisitor):
        def __init__(self):
            self.stack = []

        def visit_ClassDef(self, node):
            self.stack.append(node.name)
            self.generic_visit(node)
            self.stack.pop()

        def visit_FunctionDef(self, node):
            self.stack.append(node.name)
            self.generic_visit(node)
            self.stack.pop()

        def visit_Call(self, node):
            if (
                isinstance(node.func, ast.Attribute)
                and node.func.attr == "connect"
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "sqlite3"
            ):
                found.append((".".join(self.stack), node.lineno))
            self.generic_visit(node)

    _Visitor().visit(tree)
    assert found and all(scope == "PaperRetriever._connect" for scope, _ in found), (
        f"发现裸 sqlite3.connect 调用（未收敛到 PaperRetriever._connect）：{found}"
    )
    assert len(found) == 1


def test_retriever_connect_sets_busy_timeout(tmp_path):
    """PaperRetriever._connect 必须设置 >= 60000ms busy_timeout。"""
    db_file = tmp_path / "papers.db"
    conn = db_mod.connect(str(db_file))
    conn.close()
    r = PaperRetriever(db_path=str(db_file))
    c = r._connect()
    try:
        timeout_ms = int(c.execute("PRAGMA busy_timeout").fetchone()[0])
    finally:
        c.close()
    assert timeout_ms >= 60_000


# ── 2. WAL 无 -shm 场景下可读性闸门不静默跳过 ───────────────────────


def test_drop_unreadable_candidates_works_on_wal_db_without_shm(tmp_path):
    """只拷 WAL 主库 .db（无 -shm/-wal）时，_drop_unreadable_candidates 仍正常剔除标题碎片。"""
    src_db = tmp_path / "src.db"
    conn = db_mod.connect(str(src_db))
    conn.execute("INSERT INTO papers (id, title) VALUES ('p1', 'T1')")
    conn.execute(
        "INSERT INTO chunks (id, paper_id, seq, text, section, tokens) VALUES "
        "(1, 'p1', 0, '3. Method', '3. Method', 2),"
        "(2, 'p1', 1, 'We evaluate our retrieval algorithm across four benchmarks and observe consistent gains.', '3. Method', 15)"
    )
    for cid in (1, 2):
        conn.execute(
            "INSERT INTO embeddings (chunk_id, dim, vector, model) VALUES (?, ?, ?, ?)",
            (cid, 4, pack([0.5, 0.5, 0.5, 0.5], "fp32"), "bge-m3"),
        )
    conn.commit()
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    conn.close()

    copied = tmp_path / "wal_no_shm.db"
    shutil.copy2(src_db, copied)
    assert not Path(str(copied) + "-shm").exists()
    assert not Path(str(copied) + "-wal").exists()

    r = PaperRetriever(db_path=str(copied), embed_model="bge-m3")
    got = r._vector_search([0.5, 0.5, 0.5, 0.5], limit=5)
    assert got == [2], f"WAL 无 -shm 场景下标题碎片漏过了可读性闸门：{got}"
    assert r._vector_dropped_unreadable == 1


def test_drop_unreadable_candidates_missing_db_does_not_create_file(tmp_path):
    """库文件不存在时 _drop_unreadable_candidates 不在磁盘上偷偷创建空文件。"""
    missing = tmp_path / "does_not_exist.db"
    r = PaperRetriever(db_path=str(missing), embed_model="bge-m3")
    got = r._drop_unreadable_candidates([1, 2, 3], limit=2)
    assert got == [1, 2]
    assert not missing.exists()


# ── 3. semantic_paper_scores 分批流式打分与全量/降级路径等价 ──────────


def test_semantic_paper_scores_batched_matches_single_batch_and_fallback(tmp_path, monkeypatch):
    """分批加载（每批 2 行）与整批加载及无 numpy 降级路径的每篇最高分必须一致。"""
    db_file = tmp_path / "sem.db"
    conn = db_mod.connect(str(db_file))
    rows = [
        ("p1", 1, [1.0, 0.0, 0.0, 0.0], "fp32", 4),
        ("p1", 2, [0.2, 0.98, 0.0, 0.0], "fp16", 4),
        ("p2", 3, [0.6, 0.8, 0.0, 0.0], "fp16", 4),
        ("p2", 4, [0.9, 0.43, 0.0, 0.0], "fp32", 4),
        ("p3", 5, [0.0, 0.0, 1.0, 0.0], "fp32", 4),
        # 维度不符的行必须跳过
        ("p_bad", 6, [1.0, 0.0], "fp32", 2),
    ]
    for pid in {r[0] for r in rows}:
        conn.execute("INSERT INTO papers (id, title) VALUES (?, ?)", (pid, pid))
    for pid, cid, vec, dtype, dim in rows:
        conn.execute(
            "INSERT INTO chunks (id, paper_id, seq, text, section, tokens) VALUES (?, ?, ?, ?, 'Intro', 5)",
            (cid, pid, cid, f"chunk {cid}"),
        )
        conn.execute(
            "INSERT INTO embeddings (chunk_id, dim, vector, model) VALUES (?, ?, ?, ?)",
            (cid, dim, pack(vec, dtype), "bge-m3"),
        )
    conn.commit()
    conn.close()

    qvec = [1.0, 0.0, 0.0, 0.0]
    r = PaperRetriever(db_path=str(db_file), embed_model="bge-m3")
    monkeypatch.setattr(r, "_embed_query", lambda q: qvec)

    monkeypatch.setattr(r, "_SEMANTIC_BATCH_ROWS", 10_000)
    full_scores, full_status = r.semantic_paper_scores("test")

    monkeypatch.setattr(r, "_SEMANTIC_BATCH_ROWS", 2)
    batched_scores, batched_status = r.semantic_paper_scores("test")

    monkeypatch.setattr(r, "_numpy_or_none", lambda: None)
    slow_scores, slow_status = r.semantic_paper_scores("test")

    assert full_status["state"] == batched_status["state"] == slow_status["state"] == "ok"
    assert set(full_scores) == set(batched_scores) == set(slow_scores) == {"p1", "p2", "p3"}
    assert "p_bad" not in batched_scores
    for pid in ("p1", "p2", "p3"):
        assert abs(full_scores[pid] - batched_scores[pid]) < 1e-6
        assert abs(full_scores[pid] - slow_scores[pid]) < 1e-3
    assert batched_scores["p1"] > batched_scores["p2"] > batched_scores["p3"]


def test_semantic_paper_scores_all_dim_mismatch_reports_no_vectors(tmp_path, monkeypatch):
    db_file = tmp_path / "dim.db"
    conn = db_mod.connect(str(db_file))
    conn.execute("INSERT INTO papers (id, title) VALUES ('p1', 'T1')")
    conn.execute("INSERT INTO chunks (id, paper_id, seq, text) VALUES (1, 'p1', 0, 'hello')")
    conn.execute(
        "INSERT INTO embeddings (chunk_id, dim, vector, model) VALUES (1, 2, ?, 'bge-m3')",
        (pack([1.0, 0.0], "fp32"),),
    )
    conn.commit()
    conn.close()

    r = PaperRetriever(db_path=str(db_file), embed_model="bge-m3")
    monkeypatch.setattr(r, "_embed_query", lambda q: [1.0, 0.0, 0.0, 0.0])
    scores, status = r.semantic_paper_scores("test")
    assert scores == {} and status["state"] == "no_vectors"

    monkeypatch.setattr(r, "_numpy_or_none", lambda: None)
    scores_slow, status_slow = r.semantic_paper_scores("test")
    assert scores_slow == {} and status_slow["state"] == "no_vectors"


# ── 4. db/__init__.py 动态解析与初始化缓存 ───────────────────────────


def test_db_connect_resolves_env_at_runtime_and_caches_schema_init(tmp_path, monkeypatch):
    """connect() 运行期动态读 PAPERS_DB，且同库重复建连不重复读/执行 schema.sql。"""
    db_mod._reset_init_cache()
    db_a = tmp_path / "a.db"
    db_b = tmp_path / "b.db"

    monkeypatch.setenv("PAPERS_DB", str(db_a))
    c1 = db_mod.connect()
    try:
        assert _fts_rowid_aligned(c1) is True
        c1.execute("INSERT INTO papers (id, title) VALUES ('a1', 'A1')")
        c1.commit()
    finally:
        c1.close()

    # 第二次连 db_a 应命中初始化缓存，不再读 schema.sql
    schema_reads = {"n": 0}
    real_schema_path = db_mod._SCHEMA

    class _SpySchemaPath:
        def stat(self):
            return real_schema_path.stat()

        def read_text(self, *args, **kwargs):
            schema_reads["n"] += 1
            return real_schema_path.read_text(*args, **kwargs)

    monkeypatch.setattr(db_mod, "_SCHEMA", _SpySchemaPath())
    c2 = db_mod.connect()
    try:
        assert c2.execute("SELECT COUNT(*) FROM papers").fetchone()[0] == 1
    finally:
        c2.close()
    assert schema_reads["n"] == 0, "已初始化库再次 connect() 仍重复读取执行 schema.sql"

    # 切换 PAPERS_DB 到 db_b：运行期立即生效并初始化新库
    monkeypatch.setenv("PAPERS_DB", str(db_b))
    c3 = db_mod.connect()
    try:
        assert c3.execute("SELECT COUNT(*) FROM papers").fetchone()[0] == 0
    finally:
        c3.close()
    assert schema_reads["n"] == 1
    assert db_b.is_file()


# ── 5. db/indexer/incremental.py D24 治理 ────────────────────────────


def test_incremental_has_no_bare_ollama_import_and_uses_embed_limits(monkeypatch):
    """db/indexer/incremental.py 不再含裸 import ollama，走 core.embed_limits + resolve_embed_url。"""
    import core.embed_limits as el
    from db.indexer import incremental as inc

    src = (_ROOT / "db" / "indexer" / "incremental.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            assert all(alias.name != "ollama" for alias in node.names), "仍存在裸 import ollama"
        if isinstance(node, ast.ImportFrom):
            assert node.module != "ollama", "仍存在 from ollama import"

    seen = {}
    monkeypatch.setenv("PAPER_EMBED_URL", "http://127.0.0.1:19999")
    el.clear_backend_failures()
    monkeypatch.setattr(
        el, "detect_backend",
        lambda base, timeout=8: Backend("llama-server", "/v1/embeddings", True, ["m"], "paths"),
    )

    def fake_embed_one(url, model, text, timeout=120, oai=False, base=None):
        seen["url"] = url
        seen["model"] = model
        seen["oai"] = oai
        seen["base"] = base
        return [0.25, 0.75], 0, ""

    monkeypatch.setattr(el, "embed_one", fake_embed_one)
    vec = inc.get_embedding("hello", model="bge-m3")
    assert vec == [0.25, 0.75]
    assert seen == {
        "url": "http://127.0.0.1:19999/v1/embeddings",
        "model": "bge-m3",
        "oai": True,
        "base": "http://127.0.0.1:19999",
    }

    # 后端不可达时返回 None（绝不返回随机向量）
    el.clear_backend_failures()
    monkeypatch.setattr(
        el, "detect_backend",
        lambda base, timeout=8: Backend("unavailable", error="Connection refused"),
    )
    assert inc.get_embedding("hello", model="bge-m3") is None
    el.clear_backend_failures()


def test_incremental_preserves_paper_authors_and_updates_papers_fts(tmp_path, monkeypatch):
    """重索引不得抹掉 paper_authors，且必须同步写入 papers_fts。"""
    fitz = pytest.importorskip("fitz")
    from db.indexer import incremental as inc

    pdf = tmp_path / "demo.pdf"
    with fitz.open() as doc:
        page = doc.new_page()
        page.insert_text((72, 100), "Sparse Attention Scaling Study", fontsize=16)
        page.insert_text((72, 140), "Abstract\nWe analyze sparse attention scaling laws in detail.", fontsize=12)
        page.insert_text((72, 180), "1 Introduction\nSparse attention reduces quadratic memory cost.", fontsize=12)
        doc.save(str(pdf))

    monkeypatch.setattr(inc, "get_embedding", lambda text, model="bge-m3": None)
    db_file = tmp_path / "inc.db"
    conn = db_mod.connect(str(db_file))
    try:
        pid = "paper-fixed-id"
        conn.execute("INSERT INTO papers (id, title, year, source) VALUES (?, 'Old Title', 2024, 'arxiv')", (pid,))
        conn.execute("INSERT INTO authors (id, name) VALUES (1, 'Alice Smith')")
        conn.execute("INSERT INTO paper_authors (paper_id, author_id, position) VALUES (?, 1, 0)", (pid,))
        conn.commit()

        _, n_chunks = inc.index_single_pdf(conn, str(pdf), paper_id=pid)
        assert n_chunks > 0

        # paper_authors 与既有 year/source 列必须完好保留
        authors = conn.execute(
            "SELECT a.name FROM paper_authors pa JOIN authors a ON a.id = pa.author_id WHERE pa.paper_id=?",
            (pid,),
        ).fetchall()
        assert [a[0] for a in authors] == ["Alice Smith"], "重索引抹掉了 paper_authors！"
        year, source = conn.execute("SELECT year, source FROM papers WHERE id=?", (pid,)).fetchone()
        assert year == 2024 and source == "arxiv"

        # papers_fts 必须已更新
        fts_hits = conn.execute(
            "SELECT paper_id FROM papers_fts WHERE papers_fts MATCH ?",
            ('"Sparse" AND "Attention"',),
        ).fetchall()
        assert [h[0] for h in fts_hits] == [pid], "index_single_pdf 漏更新 papers_fts"
    finally:
        conn.close()


def test_incremental_index_missing_dir_returns_error_and_does_not_create_db(tmp_path):
    from db.indexer import incremental as inc

    db_file = tmp_path / "unused.db"
    res = inc.incremental_index(str(tmp_path / "missing_dir"), str(db_file))
    assert res["new"] == 0 and "error" in res
    assert not db_file.exists()


def test_search_mod_export_sanity():
    assert hasattr(search_mod, "PaperRetriever")
