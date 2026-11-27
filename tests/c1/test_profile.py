"""tests/c1/test_profile.py — C-005 用户画像测试。

测试 UserProfile 和 ProfileExtractor 功能。
"""
import pytest
import time
from memory.profile import UserProfile, ProfileExtractor, ExtractedFact, FactExtractor


class TestUserProfile:
    """用户画像数据结构测试"""

    def test_default_values(self):
        """测试默认值"""
        profile = UserProfile(user_id="test_user")

        assert profile.user_id == "test_user"
        assert profile.preferences == {}
        assert profile.interaction_count == 0
        assert profile.avg_response_length == 0.0

    def test_custom_values(self):
        """测试自定义值"""
        profile = UserProfile(
            user_id="test",
            preferences={"theme": "dark"},
            interaction_count=10
        )

        assert profile.preferences["theme"] == "dark"
        assert profile.interaction_count == 10


class TestProfileExtractor:
    """画像提取器测试"""

    def test_extract_from_conversations(self):
        """测试从对话提取画像"""
        extractor = ProfileExtractor()
        conversations = [
            {
                "user_id": "alice",
                "messages": [
                    {"role": "user", "content": "I love machine learning"},
                    {"role": "assistant", "content": "Great!"},
                    {"role": "user", "content": "Tell me about transformers"},
                ]
            }
        ]

        profile = extractor.extract_from_conversations(conversations)

        assert profile.user_id == "alice"
        assert profile.interaction_count == 2
        assert profile.frequent_terms is not None

    def test_tokenize(self):
        """测试分词"""
        extractor = ProfileExtractor()
        words = extractor._tokenize("Hello World Python")

        assert "hello" in words
        assert "world" in words
        assert "python" in words

    def test_stop_words_filtering(self):
        """测试停用词过滤"""
        extractor = ProfileExtractor()
        words = extractor._tokenize("The is a test")

        assert "the" not in words
        assert "is" not in words
        assert "test" in words

    def test_update_profile(self):
        """测试增量更新"""
        extractor = ProfileExtractor()
        profile = UserProfile(user_id="test")

        extractor.update_profile(profile, {"preferences": {"lang": "en"}})
        assert profile.preferences["lang"] == "en"

        extractor.update_profile(profile, {"term": "python"})
        assert profile.frequent_terms["python"] == 1


class TestFactExtractor:
    """事实提取器测试"""

    def test_extract_facts(self):
        """测试事实提取"""
        extractor = FactExtractor()
        facts = extractor.extract("我叫 Alice，在 MIT 读博，研究机器学习")

        assert len(facts) > 0
        # 验证提取了某些事实 - ExtractedFact 使用 field/value/source
        fact_fields = [f.field for f in facts]
        fact_values = [f.value for f in facts]
        has_name = "name" in fact_fields and "Alice" in fact_values
        has_affiliation = "affiliation" in fact_fields and "MIT" in fact_values
        assert has_name or has_affiliation
