"""app.onboarding — 首次价值流增强模块（G-016 增强）。

本模块提供：
- wizard: 4 步引导向导
- sample_papers: 示例论文（供用户练手）
- value_moments: "啊哈时刻"检测
- feedback: 首次使用反馈收集

设计原则：
- 防御性输入：所有外部输入必须校验
- 优雅降级：LLM/网络不可用时提供 fallback
- 状态落盘：进度不因重启丢失
"""
from app.onboarding.wizard import OnboardingWizard, get_wizard
from app.onboarding.sample_papers import SAMPLE_PAPERS, get_sample_papers
from app.onboarding.value_moments import ValueMomentDetector, detect_aha_moment
from app.onboarding.feedback import FeedbackCollector, collect_feedback

__all__ = [
    "OnboardingWizard",
    "get_wizard",
    "SAMPLE_PAPERS",
    "get_sample_papers",
    "ValueMomentDetector",
    "detect_aha_moment",
    "FeedbackCollector",
    "collect_feedback",
]
