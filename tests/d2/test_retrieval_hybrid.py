"""D-013-1: Retrieval R-03 Hybrid Search 组件测试

测试 PaperRetriever 的混合检索功能（向量 + FTS RRF 融合）。
不依赖真实 LLM embedding 服务。
"""

import pytest
import tempfile
import sqlite3
import struct
from pathlib import Path
from indexer.search import PaperRetriever, rrf_fuse, cjk_segment


def _vec_blob(vec: list) -> bytes:
    """将向量转换为 blob（用于测试）"""
    return struct.pack("%df" % len(vec), *vec)


class TestHybridSearch:
    """混合检索功能测试套件"""

    @pytest.fixture
    def temp_db_hybrid(self):
        """创建支持混合检索的测试数据库"""
        with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
            db_path = f.name
        conn = sqlite3.connect(db_path)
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

        # 插入测试论文
        test_papers = [
            ("p1", "深度学习的注意力机制", "test"),
            ("p2", "Transformer Architecture", "test"),
            ("p3", "BERT Pre-training", "test"),
            ("p4", "GPT 语言模型", "test"),
        ]
        for pid, title, src in test_papers:
            conn.execute(
                "INSERT INTO papers (id, title, source) VALUES (?, ?, ?)",
                (pid, title, src)
            )

        # 测试数据：
        # - p1, p2 会在 FTS 中命中 "注意力" / "attention"
        # - p3 在向量上更接近
        test_chunks = [
            (1, "p1", 0, "本文介绍深度学习中的注意力机制", "摘要", 50),
            (2, "p2", 0, "Transformer uses self-attention mechanism", "abstract", 80),
            (3, "p3", 0, "BERT is pre-trained on large corpus", "abstract", 70),
            (4, "p4", 0, "GPT is a large language model", "abstract", 60),
        ]
        for cid, pid, seq, text, section, tokens in test_chunks:
            conn.execute(
                "INSERT INTO chunks (id, paper_id, seq, text, section, tokens) VALUES (?, ?, ?, ?, ?, ?)",
                (cid, pid, seq, text, section, tokens)
            )
            conn.execute(
                "INSERT INTO chunks_fts (text, chunk_id, paper_id) VALUES (?, ?, ?)",
                (cjk_segment(text), cid, pid)
            )

        # 插入 embeddings
        vec1 = [0.8, 0.2, 0.1]  # 接近 p1 中文
        vec2 = [0.2, 0.8, 0.1]  # 接近 p2 英文
        vec3 = [0.1, 0.2, 0.8]  # 接近 p3 BERT
        vec4 = [0.1, 0.1, 0.9]  # 接近 p4 GPT

        embeddings = [
            (1, 3, _vec_blob(vec1), "bge-m3"),
            (2, 3, _vec_blob(vec2), "bge-m3"),
            (3, 3, _vec_blob(vec3), "bge-m3"),
            (4, 3, _vec_blob(vec4), "bge-m3"),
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

    def test_hybrid_retrieve(self, temp_db_hybrid):
        """测试混合检索返回结果"""
        retriever = PaperRetriever(db_path=temp_db_hybrid)
        results = retriever.retrieve("注意力", top_k=3, use_vector=True)
        assert isinstance(results, list)

    def test_hybrid_source_labels(self, temp_db_hybrid):
        """测试混合检索结果标注来源"""
        retriever = PaperRetriever(db_path=temp_db_hybrid)
        results = retriever.retrieve("attention", top_k=3, use_vector=True)
        if results:
            for r in results:
                assert "source" in r
                # 应该有 vector 或 fts 标注
                assert "vector" in r["source"] or "fts" in r["source"]

    def test_hybrid_fts_only_fallback(self, temp_db_hybrid):
        """测试禁用向量时回退到纯 FTS"""
        retriever = PaperRetriever(db_path=temp_db_hybrid)
        results = retriever.retrieve("注意力", top_k=3, use_vector=False)
        assert isinstance(results, list)
        # 纯 FTS 模式下 source 应该只有 fts
        for r in results:
            assert r.get("source") == "fts"

    def test_hybrid_top_k_respects_limit(self, temp_db_hybrid):
        """测试混合检索尊重 top_k 限制"""
        retriever = PaperRetriever(db_path=temp_db_hybrid)
        results = retriever.retrieve("模型", top_k=2, use_vector=True)
        assert len(results) <= 2

    def test_hybrid_empty_query(self, temp_db_hybrid):
        """测试空查询处理"""
        retriever = PaperRetriever(db_path=temp_db_hybrid)
        results = retriever.retrieve("", top_k=5, use_vector=True)
        assert results == []

    def test_hybrid_no_match(self, temp_db_hybrid):
        """测试无任何匹配时返回空"""
        retriever = PaperRetriever(db_path=temp_db_hybrid)
        results = retriever.retrieve("完全不存在的查询xyz789", top_k=5, use_vector=True)
        assert results == []


class TestRRF:
    """RRF (Reciprocal Rank Fusion) 融合测试"""

    def test_rrf_empty_rankings(self):
        """测试空排名列表"""
        result = rrf_fuse([])
        assert result == {}

    def test_rrf_single_ranking(self):
        """测试单路排名"""
        result = rrf_fuse([[1, 2, 3]])
        assert 1 in result
        assert result[1] > result[2] > result[3]

    def test_rrf_fusion_order(self):
        """测试 RRF 融合后排序"""
        # 两路排名
        rankings = [
            [1, 2, 3],  # 排名1: item1, item2, item3
            [3, 1, 2],  # 排名2: item3, item1, item2
        ]
        result = rrf_fuse(rankings)
        # item1 和 item3 都在两路中出现，分数应该比 item2 高
        assert result[1] > result[2]
        assert result[3] > result[2]

    def test_rrf_k_parameter(self):
        """测试 RRF k 参数"""
        rankings = [[1, 2]]
        # k=1 时第一名分数更高
        result_k1 = rrf_fuse(rankings, k=1)
        # k=60 时分数更平滑（默认）
        result_k60 = rrf_fuse(rankings, k=60)
        assert result_k1[1] > result_k60[1]


class TestHybridFields:
    """混合检索结果字段完整性测试"""

    @pytest.fixture
    def temp_db(self):
        """创建测试数据库"""
        with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
            db_path = f.name
        conn = sqlite3.connect(db_path)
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
        conn.execute("INSERT INTO papers VALUES ('p1', 'Test', '', '', '')")
        conn.execute("INSERT INTO chunks VALUES (1, 'p1', 0, 'test text', 'test', 10)")
        conn.execute("INSERT INTO chunks_fts VALUES ('test text', 1, 'p1')")
        vec = [0.5, 0.5, 0.5]
        conn.execute("INSERT INTO embeddings VALUES (1, 3, ?, 'bge-m3')", (_vec_blob(vec),))
        conn.commit()
        conn.close()
        yield db_path
        Path(db_path).unlink(missing_ok=True)

    def test_required_fields_present(self, temp_db):
        """测试返回结果包含所有必需字段"""
        retriever = PaperRetriever(db_path=temp_db)
        results = retriever.retrieve("test", top_k=1, use_vector=True)
        if results:
            r = results[0]
            required_fields = ["chunk_id", "paper_id", "text", "title", "score", "source"]
            for field in required_fields:
                assert field in r, f"Missing field: {field}"
