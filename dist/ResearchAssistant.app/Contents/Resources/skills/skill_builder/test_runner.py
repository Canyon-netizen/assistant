"""
Test Runner - Skill 测试运行器

在沙箱环境中测试 Skill 的触发和响应。
"""

import re
import time
import traceback
from typing import Dict, Any, List, Optional
from dataclasses import dataclass, field
from enum import Enum


class TestResult(Enum):
    """测试结果"""
    PASSED = "passed"
    FAILED = "failed"
    ERROR = "error"
    SKIPPED = "skipped"


@dataclass
class TestCase:
    """测试用例"""
    name: str
    input_text: str
    expected_trigger: bool = True
    expected_contains: Optional[str] = None
    expected_type: Optional[str] = None


@dataclass
class TestResultData:
    """单个测试结果"""
    case_name: str
    result: TestResult
    actual_trigger: bool = False
    actual_response: str = ""
    actual_type: str = ""
    duration_ms: float = 0
    error_message: Optional[str] = None
    stack_trace: Optional[str] = None


@dataclass
class TestReport:
    """测试报告"""
    skill_name: str
    total: int
    passed: int
    failed: int
    errors: int
    results: List[TestResultData] = field(default_factory=list)
    duration_ms: float = 0


class TestRunner:
    """Skill 测试运行器"""

    def __init__(self, sandbox=None):
        """
        初始化

        Args:
            sandbox: 沙箱实例，用于安全执行
        """
        self.sandbox = sandbox

    async def run_test(self, skill_yaml: str, test_cases: List[Dict]) -> TestReport:
        """运行测试"""
        import yaml
        start_time = time.time()

        # 解析 Skill 配置
        try:
            skill_config = yaml.safe_load(skill_yaml)
        except yaml.YAMLError as e:
            return TestReport(
                skill_name="unknown",
                total=len(test_cases),
                passed=0,
                failed=0,
                errors=len(test_cases),
                results=[
                    TestResultData(
                        case_name=t.get("name", "unknown"),
                        result=TestResult.ERROR,
                        error_message=f"YAML 解析失败: {str(e)}"
                    ) for t in test_cases
                ]
            )

        skill_name = skill_config.get("name", "unknown")
        trigger = skill_config.get("trigger", {})
        response = skill_config.get("response", {})

        results = []

        for test_case_dict in test_cases:
            case = TestCase(**test_case_dict)
            result = await self._run_single_test(
                case, trigger, response, skill_config
            )
            results.append(result)

        duration_ms = (time.time() - start_time) * 1000

        passed = sum(1 for r in results if r.result == TestResult.PASSED)
        failed = sum(1 for r in results if r.result == TestResult.FAILED)
        errors = sum(1 for r in results if r.result == TestResult.ERROR)

        return TestReport(
            skill_name=skill_name,
            total=len(test_cases),
            passed=passed,
            failed=failed,
            errors=errors,
            results=results,
            duration_ms=duration_ms
        )

    async def _run_single_test(self, case: TestCase, trigger: Dict, response: Dict,
                                skill_config: Dict) -> TestResultData:
        """运行单个测试"""
        start_time = time.time()

        try:
            # 测试触发匹配
            trigger_type = trigger.get("type", "keyword")
            trigger_pattern = trigger.get("pattern", "")
            case_sensitive = trigger.get("caseSensitive", False)

            actual_trigger = self._check_trigger(
                case.input_text, trigger_type, trigger_pattern, case_sensitive
            )

            # 检查触发结果
            if case.expected_trigger and not actual_trigger:
                return TestResultData(
                    case_name=case.name,
                    result=TestResult.FAILED,
                    actual_trigger=actual_trigger,
                    duration_ms=(time.time() - start_time) * 1000,
                    error_message="期望触发但实际未触发"
                )

            if not case.expected_trigger and actual_trigger:
                return TestResultData(
                    case_name=case.name,
                    result=TestResult.FAILED,
                    actual_trigger=actual_trigger,
                    duration_ms=(time.time() - start_time) * 1000,
                    error_message="期望不触发但实际触发了"
                )

            # 如果触发了，测试响应
            if actual_trigger:
                actual_response, actual_type = self._generate_response(
                    case.input_text, response, skill_config
                )

                # 检查响应内容
                if case.expected_contains:
                    if case.expected_contains not in actual_response:
                        return TestResultData(
                            case_name=case.name,
                            result=TestResult.FAILED,
                            actual_trigger=actual_trigger,
                            actual_response=actual_response[:200],
                            actual_type=actual_type,
                            duration_ms=(time.time() - start_time) * 1000,
                            error_message=f"响应不包含期望内容: {case.expected_contains}"
                        )

                # 检查响应类型
                if case.expected_type and case.expected_type != actual_type:
                    return TestResultData(
                        case_name=case.name,
                        result=TestResult.FAILED,
                        actual_trigger=actual_trigger,
                        actual_response=actual_response[:200],
                        actual_type=actual_type,
                        duration_ms=(time.time() - start_time) * 1000,
                        error_message=f"响应类型不匹配: 期望 {case.expected_type}, 实际 {actual_type}"
                    )

            return TestResultData(
                case_name=case.name,
                result=TestResult.PASSED,
                actual_trigger=actual_trigger,
                actual_response=actual_response[:200] if actual_trigger else "",
                actual_type=actual_type if actual_trigger else "",
                duration_ms=(time.time() - start_time) * 1000
            )

        except Exception as e:
            return TestResultData(
                case_name=case.name,
                result=TestResult.ERROR,
                duration_ms=(time.time() - start_time) * 1000,
                error_message=str(e),
                stack_trace=traceback.format_exc()
            )

    def _check_trigger(self, text: str, trigger_type: str,
                      pattern: str, case_sensitive: bool) -> bool:
        """检查触发条件"""
        if not pattern:
            return False

        if not case_sensitive:
            text = text.lower()
            pattern = pattern.lower()

        if trigger_type == "keyword":
            return pattern in text
        elif trigger_type == "prefix":
            return text.startswith(pattern)
        elif trigger_type == "regex":
            return bool(re.search(pattern, text))
        elif trigger_type == "event":
            return pattern == text.strip()

        return False

    def _generate_response(self, input_text: str, response: Dict,
                         skill_config: Dict) -> tuple:
        """生成响应"""
        response_type = response.get("type", "text")
        template = response.get("template", "")

        # 简单的模板替换
        output = template.replace("{{.user_input}}", input_text)
        output = output.replace("{{.input}}", input_text)

        # 添加占位符数据
        output = output.replace("{{.data.city}}", "北京")
        output = output.replace("{{.data.weather}}", "晴")
        output = output.replace("{{.data.temp}}", "25")

        return output, response_type


# 同步版本用于非 async 环境
def run_test_sync(skill_yaml: str, test_cases: List[Dict]) -> TestReport:
    """同步运行测试"""
    import asyncio
    runner = TestRunner()
    return asyncio.run(runner.run_test(skill_yaml, test_cases))
