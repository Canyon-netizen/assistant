"""tests/c1/test_index.py — C-004 全文索引测试。

测试 InvertedIndex 的索引和搜索功能。
"""
import pytest
from memory.index import InvertedIndex


class TestInvertedIndex:
    """倒排索引测试"""

    def test_add_document(self):
        """测试添加文档"""
        idx = InvertedIndex()
        idx.add_document(1, "hello world")

        assert 1 in idx.docid_to_terms
        assert "hello" in idx.term_to_docids
        assert "world" in idx.term_to_docids

    def test_search_basic(self):
        """测试基本搜索"""
        idx = InvertedIndex()
        idx.add_document(1, "hello world")
        idx.add_document(2, "hello python")
        idx.add_document(3, "machine learning")

        results = idx.search("hello")
        assert len(results) == 2
        doc_ids = [r[0] for r in results]
        assert 1 in doc_ids
        assert 2 in doc_ids

    def test_search_no_match(self):
        """测试无匹配"""
        idx = InvertedIndex()
        idx.add_document(1, "hello world")

        results = idx.search("python")
        assert len(results) == 0

    def test_search_top_k(self):
        """测试 top-k 限制"""
        idx = InvertedIndex()
        for i in range(20):
            idx.add_document(i, f"document {i} with content")

        results = idx.search("document", top_k=5)
        assert len(results) == 5

    def test_remove_document(self):
        """测试删除文档"""
        idx = InvertedIndex()
        idx.add_document(1, "hello world")
        idx.remove_document(1)

        assert 1 not in idx.docid_to_terms
        assert "hello" not in idx.term_to_docids or 1 not in idx.term_to_docids.get("hello", set())

    def test_tokenize(self):
        """测试分词"""
        idx = InvertedIndex()
        terms = idx._tokenize("Hello World! Python 3.9")

        assert "hello" in terms
        assert "world" in terms
        assert "python" in terms

    def test_get_document_terms(self):
        """测试获取文档词项"""
        idx = InvertedIndex()
        idx.add_document(1, "hello world python")

        terms = idx.get_document_terms(1)
        assert "hello" in terms
        assert "world" in terms
        assert "python" in terms

    def test_empty_query(self):
        """测试空查询"""
        idx = InvertedIndex()
        idx.add_document(1, "hello world")

        results = idx.search("")
        assert len(results) == 0
