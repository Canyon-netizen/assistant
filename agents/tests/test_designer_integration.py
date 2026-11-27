"""DesignerAgent 与 designer 子模块集成测试。

测试 DesignerAgent 使用 agents/designer/* 子模块的功能。
"""
import json
import unittest
from unittest.mock import MagicMock, AsyncMock

from agents.orchestrator import DesignerAgent, Proposal
from agents.designer import (
    TaskType,
    PromptConfig,
    PromptGenerator,
    CoTStyle,
    CoTPromptBuilder,
    MultiLLMVoter,
    VotingStrategy,
    Schema,
    SchemaField,
    SchemaValidator,
    ConfidenceCalibrator,
)


class MockLLMClient:
    """Mock LLM client for testing."""

    def __init__(self, response: str = ""):
        self.response = response

    def chat(self, system: str = "", user: str = "", temperature: float = 0.7) -> str:
        return self.response


class TestDesignerAgentIntegration(unittest.TestCase):
    """DesignerAgent 集成测试。"""

    def test_default_init(self):
        """测试默认初始化（向后兼容）。"""
        llm = MockLLMClient()
        agent = DesignerAgent(llm, n=4)

        self.assertEqual(agent.llm, llm)
        self.assertEqual(agent.n, 4)
        self.assertIsNotNone(agent._prompt_gen)
        self.assertIsNotNone(agent._cot_builder)
        self.assertIsNone(agent._voter)
        self.assertIsNone(agent._validator)
        self.assertIsNotNone(agent._confidence)

    def test_custom_submodules_init(self):
        """测试自定义子模块初始化。"""
        llm = MockLLMClient()
        pg = PromptGenerator()  # Use default templates
        cot = CoTPromptBuilder(CoTStyle.STRUCTURED)
        conf = ConfidenceCalibrator()

        agent = DesignerAgent(
            llm,
            n=6,
            prompt_generator=pg,
            cot_builder=cot,
            confidence=conf,
        )

        self.assertIs(agent._prompt_gen, pg)
        self.assertIs(agent._cot_builder, cot)
        self.assertIs(agent._confidence, conf)

    def test_set_methods(self):
        """测试 set_* 方法。"""
        llm = MockLLMClient()
        agent = DesignerAgent(llm)

        # Test set_prompt_generator
        new_pg = PromptGenerator()
        agent.set_prompt_generator(new_pg)
        self.assertIs(agent._prompt_gen, new_pg)

        # Test set_cot_builder
        new_cot = CoTPromptBuilder(CoTStyle.FEW_SHOT)
        agent.set_cot_builder(new_cot)
        self.assertIs(agent._cot_builder, new_cot)

        # Test set_confidence
        new_conf = ConfidenceCalibrator()
        agent.set_confidence(new_conf)
        self.assertIs(agent._confidence, new_conf)

    def test_run_with_prompt_generator(self):
        """测试使用 prompt_generator 生成 prompt。"""
        llm = MockLLMClient(response='[{"id":"p1","title":"Test","content":"Test content","metadata":{"confidence":0.8}}]')
        agent = DesignerAgent(llm, n=3)

        ctx = {"user_request": "帮我设计一个项目"}
        result = agent.run(ctx)

        self.assertEqual(len(result["proposals"]), 1)
        self.assertEqual(result["proposals"][0].title, "Test")

    def test_run_with_cot_builder(self):
        """测试使用 CoT 构建器。"""
        llm = MockLLMClient(response='[{"id":"p1","title":"Test","content":"Test content","metadata":{}}]')
        cot_builder = CoTPromptBuilder(CoTStyle.STRUCTURED)
        agent = DesignerAgent(llm, n=2, cot_builder=cot_builder)

        ctx = {"user_request": "设计一个方案"}
        result = agent.run(ctx)

        self.assertEqual(len(result["proposals"]), 1)

    def test_run_with_schema_validator(self):
        """测试使用 Schema 校验器。"""
        # LLM returns array, but validator expects object - test validates error case
        llm = MockLLMClient(response='[{"id":"p1","title":"Test","content":"Test content","metadata":{}}]')
        schema = Schema({
            "id": SchemaField(type="string", required=True),
            "title": SchemaField(type="string", required=True),
        })
        agent = DesignerAgent(llm, n=2)
        agent.design_with_schema(schema)

        ctx = {"user_request": "设计"}
        result = agent.run(ctx)

        # Schema validation should fail because response is array, not object
        self.assertIn("error", result)
        self.assertIn("Schema validation failed", result["error"])

    def test_run_with_invalid_schema(self):
        """测试 Schema 校验失败。"""
        llm = MockLLMClient(response='not valid json')
        schema = Schema({
            "id": SchemaField(type="string", required=True),
        })
        agent = DesignerAgent(llm, n=2)
        agent.design_with_schema(schema)

        ctx = {"user_request": "设计"}
        result = agent.run(ctx)

        self.assertIn("error", result)
        self.assertIn("Schema validation failed", result["error"])

    def test_confidence_calibration(self):
        """测试置信度校准。"""
        llm = MockLLMClient(response='[{"id":"p1","title":"Test","content":"Test","metadata":{"confidence":0.9}}]')
        agent = DesignerAgent(llm, n=2)

        # Record some calibration data
        agent._confidence.record(0.9, True)
        agent._confidence.record(0.7, True)
        agent._confidence.calibrate_temperature()

        ctx = {"user_request": "设计"}
        result = agent.run(ctx)

        # Confidence should be calibrated
        self.assertEqual(len(result["proposals"]), 1)
        self.assertIn("confidence", result["proposals"][0].metadata)

    def test_get_stats(self):
        """测试 get_stats 方法。"""
        llm = MockLLMClient()
        agent = DesignerAgent(llm)

        stats = agent.get_stats()

        self.assertTrue(stats["prompt_generator_enabled"])
        self.assertTrue(stats["cot_builder_enabled"])
        self.assertFalse(stats["voter_enabled"])
        self.assertFalse(stats["validator_enabled"])
        self.assertTrue(stats["confidence_enabled"])

    def test_design_with_voting(self):
        """测试 design_with_voting 便捷方法。"""
        llm1 = MockLLMClient(response='[{"id":"p1","title":"Test","content":"Test","metadata":{}}]')
        llm2 = MockLLMClient(response='[{"id":"p1","title":"Test","content":"Test","metadata":{}}]')

        agent = DesignerAgent(llm1, n=2)
        agent.design_with_voting([llm1, llm2], VotingStrategy.MAJORITY)

        self.assertIsNotNone(agent._voter)
        self.assertEqual(agent._voter.strategy, VotingStrategy.MAJORITY)

    def test_design_with_schema_method(self):
        """测试 design_with_schema 便捷方法。"""
        llm = MockLLMClient()
        agent = DesignerAgent(llm)

        schema = Schema({
            "id": SchemaField(type="string", required=True),
        })
        agent.design_with_schema(schema)

        self.assertIsNotNone(agent._validator)

    def test_backward_compatibility(self):
        """测试向后兼容性：原有 run(ctx) 接口仍工作。"""
        llm = MockLLMClient(response='[{"id":"p1","title":"Test","content":"Test content","metadata":{}}]')
        agent = DesignerAgent(llm, n=4)

        # Old interface should still work
        ctx = {"user_request": "帮我设计"}
        result = agent.run(ctx)

        self.assertEqual(len(result["proposals"]), 1)
        self.assertEqual(result["proposals"][0].id, "p1")

    def test_voting_no_consensus(self):
        """测试投票无共识情况。"""
        llm1 = MockLLMClient(response='[{"id":"p1","title":"A","content":"A","metadata":{}}]')
        llm2 = MockLLMClient(response='[{"id":"p2","title":"B","content":"B","metadata":{}}]')

        agent = DesignerAgent(llm1, n=2)
        agent.design_with_voting([llm1, llm2], VotingStrategy.UNANIMOUS)

        ctx = {"user_request": "设计"}
        result = agent.run(ctx)

        # Should fail due to no consensus
        self.assertIn("error", result)
        self.assertIn("Voting failed", result["error"])


class TestDesignerSubmodules(unittest.TestCase):
    """Designer 子模块单元测试。"""

    def test_prompt_generator_question_answer(self):
        """测试 QA 类型 prompt 生成。"""
        pg = PromptGenerator()
        config = PromptConfig(
            task_type=TaskType.QUESTION_ANSWER,
            requirement="什么是 RAG",
        )
        prompt = pg.generate(config)
        self.assertIn("什么是 RAG", prompt)

    def test_cot_builder_structured(self):
        """测试 CoT 构建器。"""
        builder = CoTPromptBuilder(CoTStyle.STRUCTURED)
        result = builder.build("如何学习编程")
        self.assertIsNotNone(result.prompt)
        self.assertEqual(result.style, CoTStyle.STRUCTURED)

    def test_confidence_calibrator(self):
        """测试置信度校准器。"""
        cal = ConfidenceCalibrator()
        cal.record(0.9, True)
        cal.record(0.7, False)
        cal.record(0.8, True)

        temp = cal.calibrate_temperature()
        self.assertGreater(temp, 0)

        calibrated = cal.apply_calibration(0.8)
        self.assertGreaterEqual(calibrated, 0.0)
        self.assertLessEqual(calibrated, 1.0)

    def test_schema_validator(self):
        """测试 Schema 校验器。"""
        schema = Schema({
            "id": SchemaField(type="string", required=True),
            "title": SchemaField(type="string", required=True),
        })
        validator = SchemaValidator(schema)

        raw = '{"id":"p1","title":"Test"}'
        result = validator.validate(raw)

        self.assertTrue(result.valid)
        self.assertEqual(result.data["id"], "p1")

    def test_schema_validator_invalid(self):
        """测试 Schema 校验失败。"""
        schema = Schema({
            "id": SchemaField(type="string", required=True),
        })
        validator = SchemaValidator(schema)

        raw = '{"title":"Test"}'  # missing id
        result = validator.validate(raw)

        self.assertFalse(result.valid)
        self.assertTrue(len(result.errors) > 0)


if __name__ == "__main__":
    unittest.main()
