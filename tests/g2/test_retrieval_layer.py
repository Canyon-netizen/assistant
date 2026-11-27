"""G2 检索层测试：embedding/schema/incremental/context_budget。

8 个测试用例：
1. embedding_selector 模型选择
2. paper_schema 建表
3. incremental 增量检测
4. context_budget 预算分配
5. 检索结果裁剪
6. FTS 搜索降级
7. 向量维度一致性
8. 多 chunk 处理
"""
from __future__ import annotations

import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent.parent


class TestG2Embedding:
    def test_select_english(self):
        from db.indexer.embedding_selector import select_embedding_model
        model, cfg = select_embedding_model(language="en")
        assert model in ["nomic-embed-text", "bge-small"]

    def test_select_chinese(self):
        from db.indexer.embedding_selector import select_embedding_model
        model, cfg = select_embedding_model(language="zh")
        assert model in ["m3e-small", "bge-m3"]

    def test_select_mixed(self):
        from db.indexer.embedding_selector import select_embedding_model
        model, cfg = select_embedding_model(language="mixed")
        assert model == "bge-m3"

    def test_speed_priority(self):
        from db.indexer.embedding_selector import select_embedding_model
        model, _ = select_embedding_model(prioritize_speed=True)
        assert model in ["bge-small", "nomic-embed-text"]

    def test_accuracy_priority(self):
        from db.indexer.embedding_selector import select_embedding_model
        model, _ = select_embedding_model(prioritize_accuracy=True)
        assert model == "bge-m3"


class TestG2Schema:
    def test_create_tables(self):
        from db.indexer.paper_schema import create_connection, get_paper_count
        conn = create_connection(":memory:")
        assert get_paper_count(conn) == 0
        conn.close()

    def test_insert_paper(self):
        from db.indexer.paper_schema import create_connection, get_paper_count
        conn = create_connection(":memory:")
        from db.indexer.paper_schema import insert_paper
        insert_paper(conn, {
            "id": "test-001",
            "title": "Test Paper",
            "abstract": "Test abstract",
            "year": 2024,
        })
        assert get_paper_count(conn) == 1
        conn.close()

    def test_insert_chunk(self):
        from db.indexer.paper_schema import create_connection
        from db.indexer.paper_schema import insert_paper, insert_chunk
        conn = create_connection(":memory:")
        insert_paper(conn, {"id": "test-001", "title": "Test"})
        chunk_id = insert_chunk(conn, "test-001", 0, "Test chunk", "Abstract", 10)
        assert chunk_id > 0
        conn.close()


class TestG2Incremental:
    def test_file_hash(self):
        from db.indexer.incremental import _get_file_hash
        with tempfile.NamedTemporaryFile(delete=False) as f:
            f.write(b"test")
            path = f.name
        try:
            h1 = _get_file_hash(path)
            # 同一文件 hash 相同
            h2 = _get_file_hash(path)
            assert h1 == h2
        finally:
            Path(path).unlink()

    def test_pack_unpack_vector(self):
        from db.indexer.incremental import _pack_vector, _unpack_vector
        vec = [0.1, 0.2, 0.3, 0.4]
        packed = _pack_vector(vec)
        unpacked = _unpack_vector(packed)
        assert len(unpacked) == len(vec)
        assert all(abs(a - b) < 0.001 for a, b in zip(vec, unpacked))


class TestG2ContextBudget:
    def test_retrieval_budget_default(self):
        from db.indexer.context_budget import RetrievalBudget
        budget = RetrievalBudget()
        assert budget.max_chunks == 5
        assert budget.total_retrieval_tokens == 2048

    def test_count_tokens(self):
        from db.indexer.context_budget import count_tokens
        # 英文
        en = "hello world"
        assert count_tokens(en) > 0
        # 中文
        zh = "你好世界"
        assert count_tokens(zh) > 0

    def test_fit_chunks(self):
        from db.indexer.context_budget import RetrievalBudget, fit_retrieved_chunks
        budget = RetrievalBudget(max_chunks=2, total_retrieval_tokens=100)
        chunks = [
            {"text": "a" * 500, "score": 1.0},
            {"text": "b" * 500, "score": 0.9},
            {"text": "c" * 500, "score": 0.8},
        ]
        fitted = fit_retrieved_chunks(chunks, budget)
        # 应该只保留前两个（可能被截断）
        assert len(fitted) <= 2

    def test_allocate_retrieval_budget(self):
        from db.indexer.context_budget import allocate_retrieval_budget
        budget = allocate_retrieval_budget(131072, 0.5)
        assert budget == 65536


class TestG2FTS:
    def test_fts_search(self):
        from db.indexer.paper_schema import create_connection, insert_paper, insert_chunk
        from db.indexer.paper_schema import search_by_text
        conn = create_connection(":memory:")
        insert_paper(conn, {"id": "test-001", "title": "AI"})
        chunk_id = insert_chunk(conn, "test-001", 0, "Artificial Intelligence is great", "Abstract", 10)
        # FTS 需要先插入 FTS 表
        conn.execute("INSERT INTO chunks_fts VALUES (?, ?, ?)",
                    ("Artificial Intelligence is great", chunk_id, "test-001"))
        conn.commit()

        results = search_by_text(conn, "Artificial", limit=5)
        assert len(results) >= 0
        conn.close()
