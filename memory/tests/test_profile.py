r"""Tests for memory.profile — C-005 user profile + fact extraction."""
from __future__ import annotations

import time

import pytest

from memory.profile import (
    ExtractedFact,
    FactExtractor,
    ProfileExtractor,
    UserProfile,
)


# ─── UserProfile ─────────────────────────────────────────────────────────────


class TestUserProfile:
    def test_defaults(self):
        p = UserProfile(user_id="u1")
        assert p.user_id == "u1"
        assert p.preferences == {}
        assert p.interaction_count == 0
        assert p.avg_response_length == 0.0

    def test_to_dict_round_trip(self):
        p = UserProfile(user_id="u1")
        p.frequent_terms["foo"] = 3
        d = p.to_dict()
        assert d["user_id"] == "u1"
        assert d["frequent_terms"]["foo"] == 3


# ─── ProfileExtractor：分词与统计 ────────────────────────────────────────────


class TestTokenize:
    def test_english_split_lowercase(self):
        ex = ProfileExtractor()
        assert "hello" in ex._tokenize("Hello World")

    def test_chinese_split_as_phrase(self):
        ex = ProfileExtractor()
        toks = ex._tokenize("我在清华大学读书")
        assert "清华大学" in toks or any("清华" in t for t in toks)

    def test_stop_words_filtered(self):
        ex = ProfileExtractor()
        toks = ex._tokenize("the cat is on the table")
        # the/is/on 都被过滤
        assert "the" not in toks
        assert "is" not in toks

    def test_short_tokens_filtered(self):
        ex = ProfileExtractor(stop_words=frozenset())
        # 全部 ≤2 字符，全部被过滤掉
        toks = ex._tokenize("a an is ok go")
        assert toks == []


class TestExtractFromConversations:
    def test_empty_conversations(self):
        ex = ProfileExtractor()
        p = ex.extract_from_conversations([])
        assert p.user_id == "default"
        assert p.interaction_count == 0
        assert p.avg_response_length == 0.0

    def test_counts_user_messages(self):
        ex = ProfileExtractor()
        convs = [{"user_id": "u1", "messages": [
            {"role": "user", "content": "hello"},
            {"role": "assistant", "content": "hi"},
            {"role": "user", "content": "world"},
        ]}]
        p = ex.extract_from_conversations(convs)
        assert p.user_id == "u1"
        assert p.interaction_count == 2
        assert p.avg_response_length == pytest.approx((5 + 5) / 2)

    def test_frequent_terms(self):
        ex = ProfileExtractor(stop_words=frozenset())
        convs = [{"messages": [
            {"role": "user", "content": "python python python"},
            {"role": "user", "content": "python is great"},
        ]}]
        p = ex.extract_from_conversations(convs)
        assert p.frequent_terms["python"] == 4
        assert p.frequent_terms["great"] == 1

    def test_active_hours_from_timestamps(self):
        ex = ProfileExtractor()
        # 14:30 UTC
        ts = time.mktime(time.strptime("2024-01-01 14:30:00", "%Y-%m-%d %H:%M:%S"))
        convs = [{"messages": [{"role": "user", "content": "x", "timestamp": ts}]}]
        p = ex.extract_from_conversations(convs)
        assert 14 in p.active_hours

    def test_invalid_timestamp_skipped(self):
        ex = ProfileExtractor()
        convs = [{"messages": [
            {"role": "user", "content": "x", "timestamp": "not a number"},
        ]}]
        p = ex.extract_from_conversations(convs)
        assert p.active_hours == []


class TestUpdateProfile:
    def test_preferences_merged(self):
        ex = ProfileExtractor()
        p = UserProfile(user_id="u1")
        ex.update_profile(p, {"preferences": {"lang": "zh"}})
        ex.update_profile(p, {"preferences": {"theme": "dark"}})
        assert p.preferences == {"lang": "zh", "theme": "dark"}

    def test_term_increments_counter(self):
        ex = ProfileExtractor(stop_words=frozenset())
        p = UserProfile(user_id="u1")
        ex.update_profile(p, {"term": "python"})
        ex.update_profile(p, {"term": "python"})
        assert p.frequent_terms["python"] == 2

    def test_topic_increments(self):
        ex = ProfileExtractor()
        p = UserProfile(user_id="u1")
        ex.update_profile(p, {"topic": "ML"})
        ex.update_profile(p, {"topic": "ML"})
        ex.update_profile(p, {"topic": "NLP"})
        assert p.topics["ML"] == 2
        assert p.topics["NLP"] == 1


# ─── FactExtractor：正则抽取 ────────────────────────────────────────────────


class TestFactExtractorChinese:
    """中文身份陈述的正则抽取。"""

    def test_name_basic(self):
        ex = FactExtractor()
        facts = ex.extract("我叫张三")
        assert any(f.field == "name" and f.value == "张三" for f in facts)

    def test_name_with_colon(self):
        ex = FactExtractor()
        facts = ex.extract("我的名字是 Alice")
        assert any(f.field == "name" and "Alice" in f.value for f in facts)

    def test_research_field(self):
        ex = FactExtractor()
        facts = ex.extract("我研究的方向是 RLHF")
        assert any(f.field == "research_field" for f in facts)

    def test_affiliation_cn(self):
        ex = FactExtractor()
        facts = ex.extract("我在清华大学读博")
        aff = [f for f in facts if f.field == "affiliation"]
        assert aff, "should extract affiliation"
        assert "清华大学" in aff[0].value

    def test_no_facts_in_unrelated_text(self):
        ex = FactExtractor()
        facts = ex.extract("今天天气真好")
        assert facts == []

    def test_empty_text(self):
        ex = FactExtractor()
        assert ex.extract("") == []


class TestFactExtractorEnglish:
    """英文抽取。"""

    def test_my_name_is(self):
        ex = FactExtractor()
        facts = ex.extract("My name is Alice Smith")
        names = [f for f in facts if f.field == "name"]
        assert names and "Alice" in names[0].value

    def test_i_work_at(self):
        ex = FactExtractor()
        facts = ex.extract("I work at Google DeepMind")
        aff = [f for f in facts if f.field == "affiliation"]
        assert aff and "Google" in aff[0].value

    def test_my_research_is(self):
        ex = FactExtractor()
        facts = ex.extract("My research is reinforcement learning from human feedback")
        rf = [f for f in facts if f.field == "research_field"]
        assert rf


class TestFactExtractorDedupe:
    """同字段只取首次。"""

    def test_first_wins(self):
        ex = FactExtractor()
        facts = ex.extract("我叫张三，又叫李四")
        names = [f for f in facts if f.field == "name"]
        assert len(names) == 1
        assert names[0].value == "张三"

    def test_extract_many_merges(self):
        ex = FactExtractor()
        facts = ex.extract_many([
            "我叫 Alice",
            "我在 MIT 读博",
            "My research is ML",
        ])
        fields = {f.field for f in facts}
        assert {"name", "affiliation", "research_field"} <= fields


class TestFactExtractorEdges:
    def test_value_trimmed(self):
        ex = FactExtractor()
        facts = ex.extract("我  叫   Alice   ")
        names = [f for f in facts if f.field == "name"]
        if names:
            assert names[0].value == names[0].value.strip()

    def test_source_passed_through(self):
        ex = FactExtractor()
        facts = ex.extract("我叫 Bob", source="chat#42")
        names = [f for f in facts if f.field == "name"]
        assert names[0].source == "chat#42"

    def test_low_confidence_for_english(self):
        ex = FactExtractor()
        cn_facts = ex.extract("我叫张三")
        en_facts = ex.extract("My name is Alice")
        cn = next(f for f in cn_facts if f.field == "name")
        en = next(f for f in en_facts if f.field == "name")
        # 中文显式置信度更高
        assert cn.confidence >= en.confidence