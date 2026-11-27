r"""Tests for memory.index — C-004 inverted index + TF-IDF."""
from __future__ import annotations

import math

import pytest

from memory.index import InvertedIndex


# ─── 分词 ──────────────────────────────────────────────────────────────────


class TestTokenize:
    def test_english_split(self):
        idx = InvertedIndex()
        assert idx._tokenize("Hello world hello") == ["hello", "world", "hello"]

    def test_chinese_split_as_phrase(self):
        """连续中文作为一个 token，避免拆成单字。"""
        idx = InvertedIndex()
        toks = idx._tokenize("检索 算法")
        assert "检索" in toks and "算法" in toks

    def test_punctuation_stripped(self):
        idx = InvertedIndex()
        toks = idx._tokenize("hello, world!")
        assert toks == ["hello", "world"]

    def test_empty_text(self):
        idx = InvertedIndex()
        assert idx._tokenize("") == []


# ─── 增删改 ────────────────────────────────────────────────────────────────


class TestAddRemove:
    def test_add_basic(self):
        idx = InvertedIndex()
        idx.add_document(1, "hello world")
        assert idx.docid_to_terms[1] == {"hello", "world"}
        assert 1 in idx.term_to_docids["hello"]
        assert idx.doc_count == 2  # max(doc_id+1)

    def test_add_records_tf(self):
        idx = InvertedIndex()
        idx.add_document(1, "hello hello world")
        tf = idx.get_document_tf(1)
        assert tf["hello"] == 2
        assert tf["world"] == 1

    def test_remove_document(self):
        idx = InvertedIndex()
        idx.add_document(1, "hello world")
        idx.remove_document(1)
        assert idx.get_document_terms(1) == set()
        assert "hello" not in idx.term_to_docids

    def test_remove_missing_is_safe(self):
        idx = InvertedIndex()
        idx.remove_document(999)  # 不存在

    def test_clear(self):
        idx = InvertedIndex()
        idx.add_document(1, "hello")
        idx.add_document(2, "world")
        idx.clear()
        assert idx.doc_count == 0
        assert idx.get_document_terms(1) == set()


# ─── 检索 + TF-IDF ─────────────────────────────────────────────────────────


class TestSearch:
    def test_basic_search(self):
        idx = InvertedIndex()
        idx.add_document(1, "hello world")
        idx.add_document(2, "hello python")
        results = idx.search("hello")
        # 两个文档都含 hello，应都返回
        doc_ids = {d for d, _ in results}
        assert doc_ids == {1, 2}

    def test_tf_idf_ranks_repeated_term_higher(self):
        """同一 doc 中 term 重复出现应比单次出现得分高。"""
        idx = InvertedIndex()
        idx.add_document(1, "hello")
        idx.add_document(2, "hello hello hello")
        results = idx.search("hello")
        scores = dict(results)
        # doc2 多次 hello → tf=3，应高于 doc1 的 tf=1
        assert scores[2] > scores[1]

    def test_idf_rare_term_scores_higher(self):
        """罕见 term 应有更高 IDF。"""
        idx = InvertedIndex()
        for i in range(10):
            idx.add_document(i, "common")
        idx.add_document(11, "rare common")

        results = idx.search("rare")
        # 只有 doc11 含 rare → IDF 最高
        assert results[0][0] == 11

    def test_no_match_returns_empty(self):
        idx = InvertedIndex()
        idx.add_document(1, "hello")
        assert idx.search("python") == []

    def test_empty_query_returns_empty(self):
        idx = InvertedIndex()
        idx.add_document(1, "hello")
        assert idx.search("") == []
        assert idx.search("!!!") == []  # 全是标点

    def test_top_k_limits_results(self):
        idx = InvertedIndex()
        for i in range(20):
            idx.add_document(i, "common")
        results = idx.search("common", top_k=5)
        assert len(results) == 5

    def test_search_in_empty_index(self):
        idx = InvertedIndex()
        assert idx.search("hello") == []

    def test_multiterm_query_sums_scores(self):
        """多 term 查询：doc 同时含两个 term 时分数相加。"""
        idx = InvertedIndex()
        idx.add_document(1, "alpha beta")
        idx.add_document(2, "alpha only")
        idx.add_document(3, "beta only")

        results = idx.search("alpha beta")
        scores = dict(results)
        # doc1 同时含 alpha + beta，应是最高分
        assert results[0][0] == 1
        assert scores[1] > scores[2]
        assert scores[1] > scores[3]


# ─── doc_count_containing ──────────────────────────────────────────────────


class TestDocCountContaining:
    def test_df(self):
        idx = InvertedIndex()
        idx.add_document(1, "hello")
        idx.add_document(2, "hello world")
        idx.add_document(3, "world")
        assert idx.doc_count_containing("hello") == 2
        assert idx.doc_count_containing("world") == 2
        assert idx.doc_count_containing("ghost") == 0


# ─── 序列化 ────────────────────────────────────────────────────────────────


class TestSerialization:
    def test_to_from_dict_roundtrip(self):
        idx = InvertedIndex()
        idx.add_document(1, "hello world")
        idx.add_document(2, "hello python")
        idx.add_document(3, "unique")
        data = idx.to_dict()

        idx2 = InvertedIndex.from_dict(data)
        assert idx2.doc_count == idx.doc_count
        assert idx2.get_document_terms(1) == idx.get_document_terms(1)
        assert idx2.get_document_tf(2) == idx.get_document_tf(2)
        # 检索结果应一致
        r1 = dict(idx.search("hello"))
        r2 = dict(idx2.search("hello"))
        assert r1.keys() == r2.keys()
        for k in r1:
            assert r1[k] == pytest.approx(r2[k], abs=1e-9)

    def test_from_empty_dict(self):
        idx = InvertedIndex.from_dict({})
        assert idx.doc_count == 0
        assert idx.search("anything") == []


# ─── 独立实例不共享 defaultdict ─────────────────────────────────────────────


class TestInstanceIsolation:
    """dataclass + defaultdict 的经典陷阱：默认字段会被实例共享。"""

    def test_two_instances_have_separate_state(self):
        a = InvertedIndex()
        b = InvertedIndex()
        a.add_document(1, "alpha")
        b.add_document(2, "beta")
        # a 不应有 beta 的索引
        assert "beta" not in a.term_to_docids
        assert "alpha" not in b.term_to_docids
        # doc_count 互不影响
        assert a.doc_count == 2
        assert b.doc_count == 3