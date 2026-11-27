"""
Tests for Skill Market module

F2 Skill 市场模块测试用例
"""

import pytest
from skills.skill_market.local_io import SkillImporter, SkillExporter
from skills.skill_market.team_market import TeamMarket, TeamSkill
from skills.skill_market.public_market import PublicMarket, PublicSkill
from skills.skill_market.ratings import RatingService, Rating
from skills.skill_market.security_audit import SecurityAuditor, SecurityLevel
from skills.skill_market.stats import AnalyticsService, SkillStats
from skills.skill_market.browse import CategoryService
from skills.skill_market.recommend import RecommendationService
from skills.skill_market.payment import PaymentService, PaymentStatus
from skills.skill_market.privacy import PrivacyService, PrivacyLevel


class TestSkillImporter:
    """Skill Importer 测试"""

    def test_import_valid_yaml(self):
        importer = SkillImporter()
        yaml_content = """name: test-skill
version: 1.0.0
description: Test
trigger:
  type: keyword
  pattern: hello
response:
  type: text
  template: Hi
"""
        result = importer.import_from_string(yaml_content, "yaml")
        assert result.success
        assert result.skill_id == "test-skill"

    def test_import_invalid_yaml(self):
        importer = SkillImporter()
        yaml_content = "invalid: yaml: content"
        result = importer.import_from_string(yaml_content, "yaml")
        assert not result.success

    def test_import_missing_fields(self):
        importer = SkillImporter()
        yaml_content = """name: test-skill
"""
        result = importer.import_from_string(yaml_content, "yaml")
        assert not result.success


class TestSkillExporter:
    """Skill Exporter 测试"""

    def test_export_to_yaml(self):
        exporter = SkillExporter()
        skill_data = {
            "name": "test-skill",
            "version": "1.0.0",
            "trigger": {"type": "keyword", "pattern": "hello"},
            "response": {"type": "text", "template": "Hi"}
        }
        result = exporter.export_to_string(skill_data, "yaml")
        assert "test-skill" in result

    def test_export_to_json(self):
        exporter = SkillExporter()
        skill_data = {"name": "test-skill"}
        result = exporter.export_to_string(skill_data, "json")
        assert "test-skill" in result


class TestTeamMarket:
    """Team Market 测试"""

    def test_publish_skill(self):
        market = TeamMarket()
        skill_data = {
            "name": "test-skill",
            "description": "Test skill",
            "yaml_content": "name: test",
            "category": "utility"
        }
        skill = market.publish(skill_data, "user1", "team1")
        assert skill.name == "test-skill"

    def test_get_team_skills(self):
        market = TeamMarket()
        skill_data = {"name": "test", "description": "Test", "yaml_content": "", "category": "utility"}
        market.publish(skill_data, "user1", "team1")
        skills = market.get_team_skills("team1")
        assert len(skills) >= 1

    def test_search(self):
        market = TeamMarket()
        skill_data = {"name": "weather-query", "description": "天气查询", "yaml_content": "", "category": "utility"}
        market.publish(skill_data, "user1", "team1")
        results = market.search("team1", "天气")
        assert len(results) >= 1


class TestPublicMarket:
    """Public Market 测试"""

    def test_browse(self):
        market = PublicMarket()
        skills = market.browse()
        assert len(skills) >= 2

    def test_browse_by_category(self):
        market = PublicMarket()
        skills = market.browse(category="utility")
        assert all(s.category == "utility" for s in skills)

    def test_search(self):
        market = PublicMarket()
        results = market.search("天气")
        assert len(results) >= 1


class TestRatingService:
    """Rating Service 测试"""

    def test_add_rating(self):
        service = RatingService()
        rating = service.add_rating("skill1", "user1", 5, "Great!")
        assert rating.score == 5
        assert rating.comment == "Great!"

    def test_get_average_rating(self):
        service = RatingService()
        service.add_rating("skill1", "user1", 5)
        service.add_rating("skill1", "user2", 3)
        avg = service.get_average_rating("skill1")
        assert avg == 4.0

    def test_get_rating_count(self):
        service = RatingService()
        service.add_rating("skill1", "user1", 5)
        service.add_rating("skill1", "user2", 4)
        count = service.get_rating_count("skill1")
        assert count == 2


class TestSecurityAuditor:
    """Security Auditor 测试"""

    def test_safe_skill(self):
        auditor = SecurityAuditor()
        yaml_content = """name: test
trigger:
  type: keyword
  pattern: hello
response:
  type: text
  template: Hi
"""
        result = auditor.audit_skill(yaml_content)
        assert result["passed"]
        assert result["level"] == "safe"

    def test_dangerous_import(self):
        auditor = SecurityAuditor()
        yaml_content = """name: test
actions:
  - type: python
    params:
      code: |
        import os
        os.system("ls")
"""
        result = auditor.audit_skill(yaml_content)
        assert not result["passed"]


class TestAnalyticsService:
    """Analytics Service 测试"""

    def test_record_view(self):
        service = AnalyticsService()
        service.record_view("skill1")
        stats = service.get_stats("skill1")
        assert stats["views"] == 1

    def test_record_download(self):
        service = AnalyticsService()
        service.record_download("skill1")
        stats = service.get_stats("skill1")
        assert stats["downloads"] == 1


class TestCategoryService:
    """Category Service 测试"""

    def test_get_all(self):
        service = CategoryService()
        categories = service.get_all()
        assert len(categories) >= 7

    def test_get_by_id(self):
        service = CategoryService()
        category = service.get_by_id("utility")
        assert category["name"] == "实用工具"


class TestRecommendationService:
    """Recommendation Service 测试"""

    def test_record_install(self):
        service = RecommendationService()
        service.record_install("user1", "skill1")
        service.record_install("user1", "skill2")
        assert "skill1" in service.user_skills["user1"]

    def test_get_recommendations(self):
        service = RecommendationService()
        service.register_skill_tags("skill1", ["weather", "utility"])
        service.register_skill_tags("skill2", ["weather", "api"])
        service.record_install("user1", "skill1")
        recs = service.get_recommendations("user1")
        assert "skill2" in recs


class TestPaymentService:
    """Payment Service 测试"""

    def test_create_payment(self):
        service = PaymentService()
        payment = service.create_payment("skill1", "user1", 9.99)
        assert payment.amount == 9.99

    def test_complete_payment(self):
        service = PaymentService()
        payment = service.create_payment("skill1", "user1", 9.99)
        service.complete_payment(payment.payment_id)
        assert service.check_purchased("user1", "skill1")


class TestPrivacyService:
    """Privacy Service 测试"""

    def test_analyze_safe(self):
        service = PrivacyService()
        yaml_content = """name: test
trigger:
  type: keyword
  pattern: hello
response:
  type: text
  template: Hi
"""
        level = service.analyze(yaml_content)
        assert level == PrivacyLevel.PUBLIC

    def test_analyze_http(self):
        service = PrivacyService()
        yaml_content = """name: test
actions:
  - type: http
    params:
      url: https://api.example.com
"""
        level = service.analyze(yaml_content)
        assert level == PrivacyLevel.LOW

    def test_get_all_levels(self):
        service = PrivacyService()
        levels = service.get_all_levels()
        assert len(levels) >= 4


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
