"""D-056-1-eval-ui 实现 Evaluation UI Implementation 的测试用例"""

import pytest
from datetime import datetime

from benchmarks.harness.eval_ui_schema import (
    DIMENSION_DEFINITIONS,
    DIFFICULTY_LEVELS,
    Rubric,
    EvalQuestion,
    EvalAnswer,
    EvalScore,
    EvaluationSession,
    create_question,
    create_answer,
    create_score,
)


class TestEvalUISchema:
    """测试 Eval UI Schema 的序列化功能。"""

    def test_eval_question_serialization(self):
        """测试 EvalQuestion 的序列化与反序列化。"""
        # Create a question
        question = EvalQuestion(
            question_id="q001",
            question_text="What is machine learning?",
            domain="AI",
            difficulty="medium",
            reference_answer="Machine learning is...",
            rubric=[Rubric(dimension="accuracy", criteria="Correct facts", max_points=10)],
            dimensions=["accuracy", "completeness"],
        )

        # Test to_dict
        data = question.to_dict()
        assert data["question_id"] == "q001"
        assert data["question_text"] == "What is machine learning?"
        assert data["domain"] == "AI"
        assert data["difficulty"] == "medium"
        assert len(data["rubric"]) == 1
        assert data["rubric"][0]["dimension"] == "accuracy"

        # Test from_dict
        restored = EvalQuestion.from_dict(data)
        assert restored.question_id == question.question_id
        assert restored.question_text == question.question_text
        assert restored.domain == question.domain
        assert len(restored.rubric) == 1

    def test_eval_answer_serialization(self):
        """测试 EvalAnswer 的序列化与反序列化。"""
        answer = EvalAnswer(
            answer_id="a001",
            question_id="q001",
            model_id="model_001",
            model_name="TestModel",
            content="Machine learning is a method...",
            metadata={"temperature": 0.7},
        )

        # Test to_dict
        data = answer.to_dict()
        assert data["answer_id"] == "a001"
        assert data["question_id"] == "q001"
        assert data["model_id"] == "model_001"
        assert data["model_name"] == "TestModel"
        assert data["metadata"]["temperature"] == 0.7

        # Test from_dict
        restored = EvalAnswer.from_dict(data)
        assert restored.answer_id == answer.answer_id
        assert restored.model_id == answer.model_id
        assert restored.metadata["temperature"] == 0.7

    def test_eval_score_serialization(self):
        """测试 EvalScore 的序列化与反序列化。"""
        score = EvalScore(
            score_id="s001",
            answer_id="a001",
            evaluator_id="eval_001",
            dimension_scores={"accuracy": 8.0, "completeness": 7.0},
            overall_score=7.5,
            comments="Good answer",
            timestamp=datetime(2024, 1, 15, 10, 30, 0),
        )

        # Test to_dict
        data = score.to_dict()
        assert data["score_id"] == "s001"
        assert data["answer_id"] == "a001"
        assert data["dimension_scores"]["accuracy"] == 8.0
        assert data["overall_score"] == 7.5

        # Test from_dict
        restored = EvalScore.from_dict(data)
        assert restored.score_id == score.score_id
        assert restored.dimension_scores["accuracy"] == 8.0
        assert restored.timestamp.year == 2024
        assert restored.timestamp.month == 1

    def test_evaluation_session_serialization(self):
        """测试 EvaluationSession 的序列化与反序列化。"""
        question = create_question("q001", "Test question", "AI", "Reference answer")
        answer = create_answer("q001", "model_001", "TestModel", "Test answer content")
        score = create_score("a001", "eval_001", {"accuracy": 8.0}, 8.0, "Good")

        session = EvaluationSession(
            session_id="session_001",
            questions=[question],
            answers=[answer],
            scores=[score],
            metadata={"version": "1.0"},
        )

        # Test to_dict
        data = session.to_dict()
        assert data["session_id"] == "session_001"
        assert len(data["questions"]) == 1
        assert len(data["answers"]) == 1
        assert len(data["scores"]) == 1

        # Test from_dict
        restored = EvaluationSession.from_dict(data)
        assert restored.session_id == session.session_id
        assert len(restored.questions) == 1
        assert len(restored.answers) == 1
        assert len(restored.scores) == 1

    def test_schema_dimension_definitions(self):
        """测试 Schema 维度定义常量。"""
        # Test DIMENSION_DEFINITIONS
        assert "accuracy" in DIMENSION_DEFINITIONS
        assert "completeness" in DIMENSION_DEFINITIONS
        assert "reasoning" in DIMENSION_DEFINITIONS
        assert "clarity" in DIMENSION_DEFINITIONS

        # Check structure
        for dim, definition in DIMENSION_DEFINITIONS.items():
            assert "name" in definition
            assert "description" in definition
            assert "min_score" in definition
            assert "max_score" in definition
            assert definition["min_score"] == 0
            assert definition["max_score"] == 10

        # Test DIFFICULTY_LEVELS
        assert "easy" in DIFFICULTY_LEVELS
        assert "medium" in DIFFICULTY_LEVELS
        assert "hard" in DIFFICULTY_LEVELS
        assert "expert" in DIFFICULTY_LEVELS
        assert len(DIFFICULTY_LEVELS) == 4


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
