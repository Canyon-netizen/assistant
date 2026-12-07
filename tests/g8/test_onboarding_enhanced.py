"""tests/g8/test_onboarding_enhanced.py — G8 首次价值流增强测试。

测试覆盖：
1. 向导状态机（4 步）
2. 示例论文
3. 啊哈时刻检测
4. 反馈收集
"""
import pytest
import tempfile
import os
import sys
from pathlib import Path
from unittest.mock import patch

# 添加项目根到路径
# ⚠ 原先是 parents[3] —— 本文件在 tests/g8/ 下（[0]=g8 [1]=tests [2]=根），
# 那个索引指向仓库根的**上一级**。之所以长期没炸，是根 conftest.py
# 早就把真根塞进 sys.path 了 —— 这条 insert 一直在靠别人兜着。
# 被 tests/repo_hygiene/test_syspath_insert_depth.py 新增的
# 「先赋值再 insert」那一遍扫出来的。
PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT))


class TestOnboardingWizard:
    """测试 4 步引导向导。"""

    def test_wizard_initial_state(self):
        """测试初始状态。"""
        # 用临时状态文件测试
        with tempfile.TemporaryDirectory() as tmpdir:
            with patch("app.onboarding.wizard.STATE_FILE", Path(tmpdir) / "onboarding.json"):
                from app.onboarding.wizard import OnboardingWizard, Step
                wizard = OnboardingWizard()
                assert wizard.step == Step.WELCOME
                assert wizard.progress_percent == 0
                assert not wizard.is_completed

    def test_wizard_start(self):
        """测试开始引导。"""
        with tempfile.TemporaryDirectory() as tmpdir:
            with patch("app.onboarding.wizard.STATE_FILE", Path(tmpdir) / "onboarding.json"):
                from app.onboarding.wizard import OnboardingWizard, Step
                wizard = OnboardingWizard()
                wizard.start()
                assert wizard.step == Step.IMPORT

    def test_wizard_progress(self):
        """测试进度计算。"""
        with tempfile.TemporaryDirectory() as tmpdir:
            with patch("app.onboarding.wizard.STATE_FILE", Path(tmpdir) / "onboarding.json"):
                from app.onboarding.wizard import OnboardingWizard
                wizard = OnboardingWizard()
                wizard.start()
                state = wizard.update_index_progress(5, 10)
                assert state["indexed"] == 5
                assert state["progress_percent"] == 40  # 10 + (5/10)*60

    def test_wizard_complete(self):
        """测试完成流程。"""
        with tempfile.TemporaryDirectory() as tmpdir:
            with patch("app.onboarding.wizard.STATE_FILE", Path(tmpdir) / "onboarding.json"):
                from app.onboarding.wizard import OnboardingWizard, Step
                wizard = OnboardingWizard()
                wizard.start()
                wizard.set_imported("/test", 10)
                wizard.finish_indexing()
                wizard.complete()
                assert wizard.step == Step.DONE
                assert wizard.is_completed
                assert wizard.progress_percent == 100


class TestSamplePapers:
    """测试示例论文。"""

    def test_sample_papers_list(self):
        """测试示例论文列表。"""
        from app.onboarding.sample_papers import SAMPLE_PAPERS, get_sample_papers
        papers = get_sample_papers()
        assert len(papers) == 5
        assert all("arxiv_id" in p for p in papers)
        assert all("title" in p for p in papers)

    def test_sample_papers_by_id(self):
        """测试按 ID 获取论文。"""
        from app.onboarding.sample_papers import get_sample_paper_by_id
        paper = get_sample_paper_by_id("1706.03762")
        assert paper is not None
        assert paper["title"] == "Attention Is All You Need"

    def test_all_sample_questions(self):
        """测试所有示例问题。"""
        from app.onboarding.sample_papers import get_all_sample_questions
        questions = get_all_sample_questions()
        assert len(questions) > 0


class TestValueMoments:
    """测试啊哈时刻检测。"""

    def test_aha_moment_detection(self):
        """测试啊哈时刻检测。"""
        with tempfile.TemporaryDirectory() as tmpdir:
            with patch("app.onboarding.value_moments.STATE_FILE", Path(tmpdir) / "value.json"):
                from app.onboarding.value_moments import ValueMomentDetector, ValueEvent
                detector = ValueMomentDetector()

                # 记录首次带引用回答
                result = detector.record_answer_with_citation("这是回答 [1]", citation_count=1)
                assert result is True  # 首次触发

                # 再次记录不触发新时刻
                result = detector.record_answer_with_citation("又是回答 [2]", citation_count=2)
                assert result is False

    def test_aha_progress(self):
        """测试啊哈进度。"""
        with tempfile.TemporaryDirectory() as tmpdir:
            with patch("app.onboarding.value_moments.STATE_FILE", Path(tmpdir) / "value.json"):
                from app.onboarding.value_moments import ValueMomentDetector
                detector = ValueMomentDetector()
                progress = detector.get_aha_progress()
                assert "progress" in progress
                assert "completed_count" in progress
                assert progress["total_count"] == 4


class TestFeedback:
    """测试反馈收集。"""

    def test_feedback_collection(self):
        """测试反馈收集。"""
        with tempfile.TemporaryDirectory() as tmpdir:
            with patch("app.onboarding.feedback.STATE_FILE", Path(tmpdir) / "feedback.json"):
                from app.onboarding.feedback import FeedbackCollector, FeedbackType
                collector = FeedbackCollector()

                # 添加反馈
                result = collector.add(
                    feedback_type=FeedbackType.ONBOARDING_COMPLETE,
                    rating=5,
                    comment="很好用",
                )
                assert result["status"] == "ok"

                # 验证评分
                avg = collector.get_average_rating()
                assert avg == 5.0

    def test_feedback_rating_validation(self):
        """测试评分校验。"""
        with tempfile.TemporaryDirectory() as tmpdir:
            with patch("app.onboarding.feedback.STATE_FILE", Path(tmpdir) / "feedback.json"):
                from app.onboarding.feedback import FeedbackCollector
                collector = FeedbackCollector()

                # 无效评分应该抛异常
                with pytest.raises(ValueError):
                    collector.add("test", rating=0)

                with pytest.raises(ValueError):
                    collector.add("test", rating=6)

    def test_feedback_stats(self):
        """测试反馈统计。"""
        with tempfile.TemporaryDirectory() as tmpdir:
            with patch("app.onboarding.feedback.STATE_FILE", Path(tmpdir) / "feedback.json"):
                from app.onboarding.feedback import FeedbackCollector, FeedbackType
                collector = FeedbackCollector()

                collector.add(FeedbackType.ONBOARDING_COMPLETE, rating=5)
                collector.add(FeedbackType.ONBOARDING_COMPLETE, rating=4)
                collector.add(FeedbackType.GENERAL, rating=3)

                stats = collector.get_stats()
                assert stats["total_count"] == 3
                assert stats["average_rating"] == 4.0

    def test_feedback_store_isolated_from_message_feedback(self):
        """onboarding 反馈与消息反馈不得共用同一个 JSON 文件，且互不覆盖。"""
        import app.backend.feedback as msg_fb
        import app.onboarding.feedback as ob_fb

        assert ob_fb.STATE_FILE.name == "onboarding_feedback.json"
        assert ob_fb.STATE_FILE != msg_fb.FEEDBACK_FILE

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_dir = Path(tmpdir)
            ob_path = tmp_dir / ob_fb.STATE_FILE.name
            msg_path = tmp_dir / msg_fb.FEEDBACK_FILE.name
            with patch("app.onboarding.feedback.STATE_FILE", ob_path):
                collector = ob_fb.FeedbackCollector()
                collector.add(ob_fb.FeedbackType.ONBOARDING_COMPLETE, rating=5)
                mgr = msg_fb.FeedbackManager(path=msg_path)
                mgr.submit("sess-1", 0, "up", "helpful")

                assert ob_fb.FeedbackCollector().get_stats()["total_count"] == 1
                assert mgr.stats()["total"] == 1


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
