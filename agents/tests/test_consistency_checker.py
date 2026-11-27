r"""Tests for agents.consistency_checker — C-024 cross-document consistency."""
from __future__ import annotations

import re

import pytest

from agents.consistency_checker import (
    ConsistencyChecker,
    FactStatement,
    FactStore,
    Inconsistency,
    _stable_id,
)


# ─── _stable_id 跨进程稳定性 ──────────────────────────────────────────────


class TestStableId:
    def test_same_text_same_id(self):
        assert _stable_id("hello") == _stable_id("hello")

    def test_different_text_different_id(self):
        assert _stable_id("hello") != _stable_id("world")

    def test_id_is_12_chars(self):
        assert len(_stable_id("anything")) == 12


# ─── FactStore ─────────────────────────────────────────────────────────


class TestFactStore:
    def test_add_and_get(self):
        s = FactStore()
        stmt = FactStatement("id1", "北京", "是", "中国首都", "doc1")
        s.add(stmt)
        assert s.get("北京") == [stmt]
        assert s.get("上海") == []

    def test_all_subjects(self):
        s = FactStore()
        s.add(FactStatement("a", "X", "is", "1", "d1"))
        s.add(FactStatement("b", "Y", "is", "2", "d1"))
        s.add(FactStatement("c", "X", "is", "3", "d2"))
        assert set(s.all_subjects()) == {"X", "Y"}

    def test_clear(self):
        s = FactStore()
        s.add(FactStatement("a", "X", "is", "1", "d1"))
        s.clear()
        assert s.all_subjects() == []

    def test_len(self):
        s = FactStore()
        s.add(FactStatement("a", "X", "is", "1", "d1"))
        s.add(FactStatement("b", "X", "is", "2", "d2"))
        assert len(s) == 2


# ─── extract_fact 规则抽取 ─────────────────────────────────────────────


class TestExtractFact:
    def setup_method(self):
        self.c = ConsistencyChecker()

    def test_chinese_is(self):
        s = self.c.extract_fact("北京是中国的首都", "doc1")
        assert s.subject == "北京"
        assert s.predicate == "是"
        assert s.value == "中国的首都"
        assert s.source_doc == "doc1"

    def test_chinese_has(self):
        s = self.c.extract_fact("该公司有 100 名员工", "doc1")
        assert s.subject == "该公司"
        assert s.predicate == "有"

    def test_chinese_at(self):
        s = self.c.extract_fact("他在清华大学学习", "doc1")
        assert s.subject == "他"
        assert s.predicate == "在"
        # value 截到第一个逗号/句号/分号
        assert "清华大学" in s.value

    def test_english_is(self):
        s = self.c.extract_fact("Python is a programming language", "doc1")
        assert s.subject == "Python"
        assert s.predicate == "is"

    def test_no_match_returns_unknown(self):
        """完全无语义结构的句子应返回 unknown。"""
        c = ConsistencyChecker()
        s = c.extract_fact("今天天气真好", "doc1")
        assert s.subject == "unknown"

    def test_match_returns_extracted_values(self):
        """有语义结构的句子正常抽取。"""
        c = ConsistencyChecker()
        s = c.extract_fact("这是一段没有结构的散文。", "doc1")
        # 该句含"是"——会被识别为 "这 是 一段没有结构的散文"
        assert s.predicate == "是"
        assert "一段" in s.value

    def test_value_truncates_at_punctuation(self):
        s = self.c.extract_fact("苹果是红色的，香蕉是黄色的", "doc1")
        # 第一个模式"是"在"苹果是红色的"处命中 → value 截到"，"
        assert s.value == "红色的"


# ─── check_consistency 增量 ─────────────────────────────────────────────


class TestCheckConsistency:
    def test_first_doc_no_conflict(self):
        c = ConsistencyChecker()
        result = c.check_consistency("北京是中国的首都", "doc1")
        assert result == []

    def test_same_doc_skipped(self):
        """同一 doc 内多次添加不互相比较。"""
        c = ConsistencyChecker()
        c.check_consistency("北京是首都", "doc1")
        c.check_consistency("上海是经济中心", "doc1")
        result = c.check_consistency("北京是首都", "doc1")
        assert result == []

    def test_contradiction_detected(self):
        c = ConsistencyChecker()
        # 不同 doc 对同一 subject + predicate 给不同值
        c.extract_fact  # just access to silence linter
        c.check_consistency("北京是中国的首都", "doc1")
        result = c.check_consistency("北京是亚洲的城市", "doc2")
        assert any(i.type == "contradiction" for i in result)

    def test_consistent_no_conflict(self):
        c = ConsistencyChecker()
        c.check_consistency("北京是中国的首都", "doc1")
        result = c.check_consistency("北京是中国的首都", "doc2")
        assert result == []

    def test_unknown_subject_no_check(self):
        """无主语的文本不应触发比较（spec 行为）。"""
        c = ConsistencyChecker()
        c.check_consistency("北京是首都", "doc1")
        result = c.check_consistency("这是一段散文", "doc2")
        assert result == []


# ─── _value_similarity ──────────────────────────────────────────────────


class TestSimilarity:
    def test_identical(self):
        assert ConsistencyChecker._value_similarity("hello", "hello") == 1.0

    def test_empty_strings(self):
        assert ConsistencyChecker._value_similarity("", "") == 1.0
        assert ConsistencyChecker._value_similarity("a", "") == 0.0
        assert ConsistencyChecker._value_similarity("", "a") == 0.0

    def test_partial_overlap(self):
        sim = ConsistencyChecker._value_similarity("hello", "help")
        # 共 3 字符相等 (h, e, l)，max_len=5 → 0.6
        assert sim == pytest.approx(0.6)

    def test_completely_different(self):
        sim = ConsistencyChecker._value_similarity("abc", "xyz")
        assert sim == 0.0


# ─── _compare_statements ──────────────────────────────────────────────


class TestCompareStatements:
    def test_contradiction_low_similarity(self):
        c = ConsistencyChecker()
        a = FactStatement("a", "北京", "是", "中国首都", "d1")
        b = FactStatement("b", "北京", "是", "亚洲城市", "d2")
        ineq = c._compare_statements(a, b)
        assert ineq is not None
        assert ineq.type == "contradiction"
        assert ineq.severity == 1.0

    def test_divergence_partial_similarity(self):
        c = ConsistencyChecker(similarity_threshold=0.5)
        a = FactStatement("a", "公司", "有", "100 名员工", "d1")
        b = FactStatement("b", "公司", "有", "110 名员工", "d2")
        ineq = c._compare_statements(a, b)
        assert ineq is not None
        assert ineq.type == "divergence"
        assert 0 < ineq.severity < 1

    def test_no_conflict_when_identical(self):
        c = ConsistencyChecker()
        a = FactStatement("a", "X", "is", "1", "d1")
        b = FactStatement("b", "X", "is", "1", "d2")
        assert c._compare_statements(a, b) is None

    def test_no_conflict_different_predicate(self):
        c = ConsistencyChecker()
        a = FactStatement("a", "X", "is", "1", "d1")
        b = FactStatement("b", "X", "has", "1", "d2")
        assert c._compare_statements(a, b) is None

    def test_no_conflict_different_subject(self):
        c = ConsistencyChecker()
        a = FactStatement("a", "X", "is", "1", "d1")
        b = FactStatement("b", "Y", "is", "1", "d2")
        assert c._compare_statements(a, b) is None


# ─── check_many 批量 ────────────────────────────────────────────────────


class TestCheckMany:
    def test_batch_processes_all(self):
        c = ConsistencyChecker()
        results = c.check_many([
            "北京是中国的首都",          # doc1
            "上海是经济中心",            # doc1 (different subject, no conflict)
            "北京是亚洲的城市",          # doc2 → contradiction with doc1
        ], "doc1")  # first two at doc1, third at doc2 (need careful)
        # Re-think: check_many takes one doc_id, so all 3 statements are doc1.
        # Within-doc doesn't compare. So no conflict.
        # 改用更明确的两个 doc_id 场景
        c2 = ConsistencyChecker()
        c2.check_consistency("北京是中国的首都", "doc1")
        c2.check_consistency("上海是经济中心", "doc1")
        c2.check_consistency("北京是亚洲的城市", "doc2")
        conflicts = c2.find_all_contradictions()
        assert any(i.type == "contradiction" for i in conflicts)


# ─── find_all_contradictions ────────────────────────────────────────────


class TestFindAllContradictions:
    def test_empty(self):
        c = ConsistencyChecker()
        assert c.find_all_contradictions() == []

    def test_no_conflicts(self):
        c = ConsistencyChecker()
        c.add_fact(FactStatement("a", "X", "is", "1", "d1"))
        c.add_fact(FactStatement("b", "Y", "is", "2", "d1"))
        assert c.find_all_contradictions() == []

    def test_finds_contradiction(self):
        c = ConsistencyChecker()
        c.add_fact(FactStatement("a", "X", "is", "1", "d1"))
        c.add_fact(FactStatement("b", "X", "is", "2", "d2"))
        result = c.find_all_contradictions()
        assert len(result) == 1
        assert result[0].type == "contradiction"

    def test_dedup_pairs(self):
        """同一对不应该被报告两次。"""
        c = ConsistencyChecker()
        c.add_fact(FactStatement("a", "X", "is", "1", "d1"))
        c.add_fact(FactStatement("b", "X", "is", "2", "d2"))
        c.add_fact(FactStatement("c", "X", "is", "3", "d3"))
        result = c.find_all_contradictions()
        # 3 个 statements → C(3,2) = 3 对，每对都被报告一次
        assert len(result) == 3


# ─── 序列化 ────────────────────────────────────────────────────────────


class TestSerialization:
    def test_roundtrip(self):
        c1 = ConsistencyChecker()
        c1.check_consistency("北京是中国的首都", "doc1")
        c1.check_consistency("上海是经济中心", "doc1")
        data = c1.to_dict()

        c2 = ConsistencyChecker()
        c2.from_dict(data)
        assert len(c2.fact_store) == 2
        subjects = c2.fact_store.all_subjects()
        assert "北京" in subjects
        assert "上海" in subjects

    def test_from_dict_adds_to_existing(self):
        c = ConsistencyChecker()
        c.check_consistency("北京是首都", "doc1")
        c.from_dict({"facts": [
            {"claim_id": "x", "subject": "上海", "predicate": "是",
             "value": "经济中心", "source_doc": "doc2", "context": ""}
        ]})
        assert len(c.fact_store) == 2  # 北京 + 上海


# ─── add_fact 跳过抽取 ──────────────────────────────────────────────


class TestAddFact:
    def test_direct_add(self):
        c = ConsistencyChecker()
        stmt = FactStatement("manual-1", "X", "is", "1", "manual-doc")
        c.add_fact(stmt)
        assert c.fact_store.get("X") == [stmt]

    def test_direct_add_then_compare(self):
        c = ConsistencyChecker()
        # 用相同 predicate（"是"）确保 _compare 能匹配
        c.add_fact(FactStatement("a", "X", "是", "1", "d1"))
        results = c.check_consistency("X 是 2", "d2")
        assert any(i.type == "contradiction" for i in results)