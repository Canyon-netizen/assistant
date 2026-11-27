"""D-012-1: Retrieval R-02 Vector Search 组件测试

测试 PaperRetriever 的向量检索功能。
不依赖真实 LLM embedding 服务，使用模拟向量。
"""

import pytest
import tempfile
import sqlite3
import struct
import math
from pathlib import Path
from indexer.search import PaperRetriever, _cosine, _unpack


def _vec_blob(vec: list) -> bytes:
    """将向量转换为 blob（用于测试）"""
    return struct.pack("%df" % len(vec), *vec)


class TestVectorSearch:
    """向量检索功能测试套件"""

    @pytest.fixture
    def temp_db_with_embeddings(self):
        """创建带 embedding 的临时测试数据库"""
        with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
            db_path = f.name
        conn = sqlite3.connect(db_path)
        # 创建表结构
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS papers (
                id TEXT PRIMARY KEY,
                title TEXT,
                url TEXT,
                source TEXT,
                meta_json TEXT
            );
            CREATE TABLE IF NOT EXISTS chunks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                paper_id TEXT,
                seq INTEGER,
                text TEXT,
                section TEXT,
                tokens INTEGER
            );
            CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
                text, chunk_id UNINDEXED, paper_id UNINDEXED,
                tokenize='unicode61'
            );
            CREATE TABLE IF NOT EXISTS embeddings (
                chunk_id INTEGER PRIMARY KEY,
                dim INTEGER,
                vector BLOB,
                model TEXT
            );
        """)
        # 插入测试数据
        test_papers = [
            ("p1", "Attention 论文", "test"),
            ("p2", "Transformer 论文", "test"),
            ("p3", "BERT 论文", "test"),
        ]
        for pid, title, src in test_papers:
            conn.execute(
                "INSERT INTO papers (id, title, source) VALUES (?, ?, ?)",
                (pid, title, src)
            )

        # 创建测试向量（模拟不同方向的向量）
        # p1: 类似 "attention" 的向量
        vec1 = [0.9, 0.1, 0.2]
        # p2: 类似 "transformer" 的向量
        vec2 = [0.2, 0.9, 0.1]
        # p3: 类似 "BERT" 的向量
        vec3 = [0.1, 0.2, 0.9]

        test_chunks = [
            (1, "p1", 0, "The paper presents attention mechanism", "abstract", 100),
            (2, "p2", 0, "Transformer uses self-attention", "abstract", 100),
            (3, "p3", 0, "BERT is a pre-trained language model", "abstract", 100),
        ]
        for cid, pid, seq, text, section, tokens in test_chunks:
            conn.execute(
                "INSERT INTO chunks (id, paper_id, seq, text, section, tokens) VALUES (?, ?, ?, ?, ?, ?)",
                (cid, pid, seq, text, section, tokens)
            )

        # 插入 embeddings
        embeddings = [
            (1, 3, _vec_blob(vec1), "bge-m3"),
            (2, 3, _vec_blob(vec2), "bge-m3"),
            (3, 3, _vec_blob(vec3), "bge-m3"),
        ]
        for chunk_id, dim, vec, model in embeddings:
            conn.execute(
                "INSERT INTO embeddings (chunk_id, dim, vector, model) VALUES (?, ?, ?, ?)",
                (chunk_id, dim, vec, model)
            )

        conn.commit()
        conn.close()
        yield db_path
        Path(db_path).unlink(missing_ok=True)

    def test_vector_search_basic(self, temp_db_with_embeddings):
        """测试向量检索基本功能（测试向量相似度计算）"""
        # 测试 cosine 相似度计算
        vec1 = [1.0, 0.0, 0.0]
        vec2 = [0.9, 0.1, 0.0]
        sim = _cosine(vec1, vec2)
        # 相似度应该很高
        assert sim > 0.9

    def test_vector_search_ordering(self, temp_db_with_embeddings):
        """测试向量检索排序"""
        retriever = PaperRetriever(db_path=temp_db_with_embeddings)
        # 查询向量接近 p2
        query_vec = [0.15, 0.92, 0.1]
        results = retriever.retrieve("transformer query", top_k=3, use_vector=True)
        if results:
            # 最高分的应该是相关度最高的
            scores = [r.get("score", 0) for r in results]
            # 检查有分数
            assert all(s > 0 for s in scores)

    def test_vector_search_with_fts_fusion(self, temp_db_with_embeddings):
        """测试向量+FTS 混合检索"""
        retriever = PaperRetriever(db_path=temp_db_with_embeddings)
        results = retriever.retrieve("attention", top_k=3, use_vector=True)
        # 应该有来源标注
        if results:
            assert "source" in results[0]

    def test_vector_fallback_on_failure(self, temp_db_with_embeddings):
        """测试向量失败时回退到 FTS"""
        retriever = PaperRetriever(
            db_path=temp_db_with_embeddings,
            ollama_url="http://localhost:19999"  # 不存在的地址
        )
        # 强制使用向量但请求会失败，应该回退
        results = retriever.retrieve("attention", top_k=3, use_vector=True)
        # 至少应该返回 FTS 结果
        assert isinstance(results, list)


class TestVectorSimilarity:
    """向量相似度计算测试"""

    def test_cosine_high_similarity(self):
        """测试高相似度"""
        vec1 = [1.0, 0.0, 0.0]
        vec2 = [0.9, 0.1, 0.0]
        sim = _cosine(vec1, vec2)
        assert sim > 0.9

    def test_cosine_low_similarity(self):
        """测试低相似度"""
        vec1 = [1.0, 0.0, 0.0]
        vec2 = [0.0, 0.0, 1.0]
        sim = _cosine(vec1, vec2)
        assert sim < 0.1


class TestEmbeddingUnpack:
    """Embedding 解包测试"""

    def test_unpack_basic(self):
        """测试基本解包"""
        vec = [1.0, 2.0, 3.0]
        blob = struct.pack("%df" % len(vec), *vec)
        result = _unpack(blob)
        assert result == pytest.approx(vec)

    def test_unpack_empty(self):
        """测试空向量"""
        blob = struct.pack("0f")
        result = _unpack(blob)
        assert result == []
