"""D-011-1: Retrieval R-01 Basic Retrieval 组件测试

测试 PaperRetriever 的基本检索功能（FTS 全文检索）。
不依赖真实 LLM，使用 mock/内存数据库。
"""

import pytest
import tempfile
import sqlite3
from pathlib import Path
from indexer.search import PaperRetriever, cjk_segment, _fts_query, _cosine


class TestBasicRetrieval:
    """基本检索功能测试套件"""

    @pytest.fixture
    def temp_db(self):
        """创建临时测试数据库"""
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
            ("p1", "Attention Is All You Need", "test"),
            ("p2", "深度学习中的注意力机制", "test"),
            ("p3", "Transformer 模型详解", "test"),
        ]
        for pid, title, src in test_papers:
            conn.execute(
                "INSERT INTO papers (id, title, source) VALUES (?, ?, ?)",
                (pid, title, src)
            )

        test_chunks = [
            (1, "p1", 0, "The Transformer is a model architecture", "abstract", 100),
            (2, "p2", 0, "注意力机制是深度学习中的重要技术", "摘要", 50),
            (3, "p3", 0, "Transformer模型使用自注意力机制进行编码", "介绍", 80),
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
        conn.commit()
        conn.close()
        yield db_path
        Path(db_path).unlink(missing_ok=True)

    def test_retrieve_empty_query(self, temp_db):
        """测试空查询返回空结果"""
        retriever = PaperRetriever(db_path=temp_db)
        results = retriever.retrieve("", top_k=5)
        assert results == []

    def test_retrieve_basic_match(self, temp_db):
        """测试基本关键词匹配"""
        retriever = PaperRetriever(db_path=temp_db)
        results = retriever.retrieve("Transformer", top_k=5, use_vector=False)
        assert len(results) >= 1
        assert any("Transformer" in r.get("text", "") for r in results)

    def test_retrieve_chinese_match(self, temp_db):
        """测试中文检索"""
        retriever = PaperRetriever(db_path=temp_db)
        results = retriever.retrieve("注意力", top_k=5, use_vector=False)
        assert len(results) >= 1

    def test_retrieve_top_k_limit(self, temp_db):
        """测试 top_k 限制"""
        retriever = PaperRetriever(db_path=temp_db)
        results = retriever.retrieve("模型", top_k=2, use_vector=False)
        assert len(results) <= 2

    def test_retrieve_no_match(self, temp_db):
        """测试无匹配时返回空列表"""
        retriever = PaperRetriever(db_path=temp_db)
        results = retriever.retrieve("完全不存在的查询词xyz123", top_k=5, use_vector=False)
        assert results == []

    def test_retrieve_score_present(self, temp_db):
        """测试返回结果包含分数"""
        retriever = PaperRetriever(db_path=temp_db)
        results = retriever.retrieve("Transformer", top_k=5, use_vector=False)
        assert len(results) > 0
        for r in results:
            assert "score" in r
            assert isinstance(r["score"], float)

    def test_retrieve_fields_present(self, temp_db):
        """测试返回结果包含必要字段"""
        retriever = PaperRetriever(db_path=temp_db)
        results = retriever.retrieve("深度学习", top_k=5, use_vector=False)
        if results:
            r = results[0]
            assert "chunk_id" in r
            assert "paper_id" in r
            assert "text" in r
            assert "title" in r


class TestCJKSegment:
    """CJK 分词功能测试"""

    def test_cjk_segment_chinese(self):
        """测试中文字符分词"""
        result = cjk_segment("深度学习")
        assert " 深 " in result or " 度 " in result or " 学 " in result or " 习 " in result

    def test_cjk_segment_mixed(self):
        """测试中英文混合分词"""
        result = cjk_segment("Attention注意力")
        assert "Attention" in result
        assert " 注 " in result or " 意 " in result


class TestFTSQuery:
    """FTS 查询构造测试"""

    def test_fts_query_chinese(self):
        """测试中文 FTS 查询构造"""
        result = _fts_query("深度学习")
        # 中文字符被按字切分并用空格分隔
        assert "深" in result or "度" in result

    def test_fts_query_english(self):
        """测试英文 FTS 查询构造"""
        result = _fts_query("Transformer")
        assert "Transformer" in result

    def test_fts_query_empty(self):
        """测试空查询"""
        result = _fts_query("")
        assert result == ""


class TestCosineSimilarity:
    """余弦相似度测试"""

    def test_cosine_identical(self):
        """测试相同向量相似度为 1"""
        vec = [1.0, 2.0, 3.0]
        assert _cosine(vec, vec) == pytest.approx(1.0)

    def test_cosine_orthogonal(self):
        """测试正交向量相似度为 0"""
        assert _cosine([1.0, 0.0], [0.0, 1.0]) == pytest.approx(0.0)

    def test_cosine_dimension_mismatch(self):
        """测试维度不同时返回 0"""
        assert _cosine([1.0, 2.0], [1.0]) == 0.0
