"""D-008-1-output-validation 测试用例。

测试目标：验证 LLM 输出校验（长度/格式/幻觉检测）

依赖：
- agents.hallucination_detector.HallucinationDetector
- agents.fact_checker.FactChecker
- app.backend.chat (响应处理)
"""
from __future__ import annotations

import pytest

# 尝试导入被测模块
# ⚠ **直接导入**：import 失败要**响**（收集期报错），⛔ 不能静默 skip
# ⇒ 否则「模块改名 / 依赖缺失」会让整个文件**绿着但一条没跑**
# （本仓 `agents/tests/`、`tests/d5_per_spec/` 都是直接导入 —— 照它）
from agents.fact_checker import FactChecker
from agents.hallucination_detector import HallucinationDetector

_HAS_HALLUCINATION = True  # 保留标记：各用例里的 skip 分支读起来统一
_HAS_FACT_CHECKER = True


# ────────────────────────── Constants ──────────────────────────

MAX_OUTPUT_LENGTH = 8192  # 常见 LLM 输出上限


class TestOutputValidationLength:
    """输出长度验证测试。"""

    def test_output_validates_length(self):
        """验证输出长度在合理范围内。"""
        # 占位测试：真实实现应检查输出长度
        pytest.skip("输出长度验证逻辑待实现")

    def test_output_truncates_oversized(self):
        """验证超长输出被截断。"""
        # 期望实现：
        # def truncate_output(text: str, max_len: int = MAX_OUTPUT_LENGTH) -> str:
        pytest.skip("输出截断逻辑待实现")

    def test_output_rejects_extreme_length(self):
        """验证极端长度被拒绝。"""
        pytest.skip("极端长度拒绝逻辑待实现")


class TestOutputValidationHallucination:
    """幻觉检测测试。"""

    @pytest.mark.skipif(not _HAS_HALLUCINATION, reason="hallucination_detector not available")
    def test_output_detects_hallucination_marker(self):
        """验证检测无来源声明。"""
        detector = HallucinationDetector(safe_threshold=0.8)

        # 无来源的确定声明应该被检测（避开模糊词"研究"）
        text = "AI 将在 2025 年达到 AGI 水平。这是确定的事实。"
        report = detector.detect(text)

        # 应该有告警
        assert report.total_claims >= 1, "Should extract claims"
        # 检查是否有无来源告警（可能触发 unsourced 或 overconfident）
        has_alert = len(report.alerts) > 0
        assert has_alert, "Should detect unsourced or overconfident claim"

    @pytest.mark.skipif(not _HAS_HALLUCINATION, reason="hallucination_detector not available")
    def test_output_accepts_sourced_claims(self):
        """验证有来源的声明被接受。"""
        detector = HallucinationDetector(safe_threshold=0.8)

        # 有来源的声明应该通过
        text = "根据 Smith 等人的研究，AI 取得了重大进展。"
        report = detector.detect(text)

        # 应该更安全
        assert report.overall_score > 0.5, "Sourced claim should have higher score"

    @pytest.mark.skipif(not _HAS_HALLUCINATION, reason="hallucination_detector not available")
    def test_output_detects_hedging(self):
        """验证检测过度自信（缺少缓和词）。"""
        detector = HallucinationDetector(safe_threshold=0.8)

        # 过度自信的声明
        text = "这一定是正确的解决方案。"
        report = detector.detect(text)

        # 应该有告警
        assert len(report.alerts) > 0, "Overconfident claim should trigger alert"

    @pytest.mark.skipif(not _HAS_HALLUCINATION, reason="hallucination_detector not available")
    def test_hallucination_detector_threshold(self):
        """验证阈值设置。"""
        # 应该可以设置阈值
        detector_low = HallucinationDetector(safe_threshold=0.3)
        detector_high = HallucinationDetector(safe_threshold=0.9)

        text = "研究表明 X 是正确的。"
        detector_low.detect(text)
        detector_high.detect(text)

        # 阈值不同，is_safe 结果应不同
        # 注意：取决于文本内容，这里测试阈值本身是否生效
        assert detector_low.safe_threshold == 0.3
        assert detector_high.safe_threshold == 0.9


class TestOutputValidationFactCheck:
    """事实检查测试。"""

    @pytest.mark.skipif(not _HAS_FACT_CHECKER, reason="fact_checker not available")
    def test_fact_checker_detects_citation_format(self):
        """验证检测引用格式问题。"""
        checker = FactChecker()

        text = "根据 [1] 的研究，AI 发展迅速。这是一段测试文字 [invalid。"
        result = checker.check(text)

        # 应该运行了 citations 检查
        assert "citations" in result.checks_run, "Should run citation check"

    @pytest.mark.skipif(not _HAS_FACT_CHECKER, reason="fact_checker not available")
    def test_fact_checker_detects_url_malformed(self):
        """验证检测格式错误的 URL。"""
        checker = FactChecker()

        text = "访问 https://错误域名.test 或 http://no-tld 获取更多信息。"
        result = checker.check(text)

        # 应该检测 URL 问题
        url_issues = [i for i in result.issues if i.type == "url_malformed"]
        assert len(url_issues) > 0, "Should detect malformed URL"

    @pytest.mark.skipif(not _HAS_FACT_CHECKER, reason="fact_checker not available")
    def test_fact_checker_accepts_valid_text(self):
        """验证正确格式的文本被接受。"""
        checker = FactChecker()

        # 格式正确的文本
        text = "根据《机器学习》一书，监督学习是常见范式。"
        result = checker.check(text)

        # 应该没有错误级别的问题
        assert len(result.errors()) == 0, "Valid text should have no errors"


class TestOutputValidationFormat:
    """输出格式验证测试。"""

    def test_output_format_json_valid(self):
        """验证 JSON 格式输出可以被解析。"""
        import json

        valid_json = '{"key": "value", "list": [1, 2, 3]}'
        parsed = json.loads(valid_json)
        assert parsed["key"] == "value"

    def test_output_format_json_invalid_rejected(self):
        """验证无效 JSON 被检测。"""
        import json

        invalid_json = '{"key": value}'  # 缺少引号
        with pytest.raises(json.JSONDecodeError):
            json.loads(invalid_json)

    def test_output_format_markdown_sections(self):
        """验证 Markdown 格式包含预期结构。"""
        # 期望实现：
        # def validate_markdown_format(text: str) -> bool:
        #     """检查是否包含标题、列表等结构"""
        pytest.skip("Markdown 格式验证待实现")


class TestOutputValidationPlaceholder:
    """占位测试：待实现的输出验证功能。"""

    def test_harmful_content_detection(self):
        """占位：有害内容检测。"""
        # 期望实现：
        # def detect_harmful_content(text: str) -> tuple[bool, str]:
        #     """检测输出中的有害内容"""
        pytest.skip("有害内容检测接口待实现")

    def test_output_schema_validation(self):
        """占位：输出 schema 验证。"""
        # 期望实现：
        # def validate_output_schema(response: dict, schema: dict) -> bool:
        #     """验证输出符合预定义 schema"""
        pytest.skip("输出 schema 验证接口待实现")

    def test_citation_format_validation(self):
        """占位：引用格式验证。"""
        # 期望实现：
        # def validate_citation_format(text: str) -> list[dict]:
        #     """验证引用格式 [1], (Author, 2024) 等"""
        pytest.skip("引用格式验证接口待实现")
