"""G4 反馈管道测试（12 用例）。"""
import os
import shutil
import tempfile
from pathlib import Path
import pytest

# 设置临时目录以隔离测试
TEST_DIR = tempfile.mkdtemp()


def setup_module(module):
    """设置测试环境变量。"""
    os.environ["TELEMETRY_DIR"] = os.path.join(TEST_DIR, "telemetry")
    os.environ["FEEDBACK_DIR"] = os.path.join(TEST_DIR, "feedback")
    os.environ["TRAINING_POOL_DIR"] = os.path.join(TEST_DIR, "training_pool")
    # 清掉真实 ~/.assistant/telemetry/consent.json，避免之前测试污染
    real_consent = Path(os.path.expanduser("~")) / ".assistant" / "telemetry" / "consent.json"
    if real_consent.exists():
        try:
            real_consent.unlink()
        except Exception:
            pass


def teardown_module(module):
    """清理测试目录。"""
    shutil.rmtree(TEST_DIR, ignore_errors=True)


class TestConsent:
    """G-010 同意管理测试。"""

    def test_default_consent_is_false(self):
        """默认同意状态为 False。"""
        from telemetry.consent import is_consent_given
        assert is_consent_given() is False

    def test_set_consent_true(self):
        """设置同意为 True。"""
        from telemetry import consent
        consent.set_consent(True)
        assert consent.is_consent_given() is True

    def test_set_consent_false(self):
        """设置同意为 False。"""
        from telemetry import consent
        consent.set_consent(False)
        assert consent.is_consent_given() is False

    def test_get_consent_info(self):
        """获取完整同意信息。"""
        from telemetry import consent
        consent.set_consent(True, reason="test")
        info = consent.get_consent_info()
        assert info["enabled"] is True
        assert "changed_at" in info

    def test_withdraw_consent(self):
        """撤回同意。"""
        from telemetry import consent
        consent.set_consent(True)
        consent.withdraw_consent()
        assert consent.is_consent_given() is False


class TestFeedbackCollection:
    """G-011 反馈收集测试。"""

    def test_collect_valid_rating(self):
        """收集有效评级。"""
        from telemetry.feedback import FEEDBACK
        result = FEEDBACK.collect(rating="like", text="很好")
        assert result is True

    def test_collect_invalid_rating(self):
        """收集无效评级应失败。"""
        from telemetry.feedback import FEEDBACK
        result = FEEDBACK.collect(rating="invalid", text="test")
        assert result is False

    def test_collect_with_trace(self):
        """收集带 trace 的反馈。"""
        from telemetry.feedback import FEEDBACK
        trace = {"skill": "arxiv_search", "model": "qwen3:8b", "latency_ms": 500}
        result = FEEDBACK.collect(rating="like", text="ok", trace=trace)
        assert result is True

    def test_feedback_stats(self):
        """反馈统计。"""
        from telemetry.feedback import FEEDBACK
        FEEDBACK.collect(rating="like")
        FEEDBACK.collect(rating="like")
        FEEDBACK.collect(rating="dislike")
        stats = FEEDBACK.stats()
        assert stats.get("like", 0) >= 2
        assert stats.get("dislike", 0) >= 1


class TestTrainingPool:
    """训练池测试。"""

    def test_add_sample_requires_consent(self):
        """入池需要同意门。"""
        from training.pool import add_sample
        from telemetry import consent
        consent.set_consent(False)
        messages = [{"role": "user", "content": "hello"}]
        result = add_sample("sft_positive", messages, require_consent=True)
        assert result is False

    def test_add_sample_with_consent(self):
        """有同意时可入池。"""
        from training.pool import add_sample
        from telemetry import consent
        consent.set_consent(True)
        messages = [{"role": "user", "content": "test"}]
        result = add_sample("sft_positive", messages, require_consent=True)
        assert result is True

    def test_deduplication(self):
        """hash 去重。"""
        from training.pool import add_sample
        from telemetry import consent
        consent.set_consent(True)
        messages = [{"role": "user", "content": "dedup_test"}]
        result1 = add_sample("sft_positive", messages)
        result2 = add_sample("sft_positive", messages)
        assert result1 is True
        assert result2 is False  # 应该去重

    def test_pool_stats(self):
        """池统计。"""
        from training.pool import stats
        from telemetry import consent
        consent.set_consent(True)
        s = stats()
        assert "sft_positive" in s or s == {}
