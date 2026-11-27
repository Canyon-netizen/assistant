"""D-057-1-double-blind 实现 Double-Blind Comparison Test 的测试用例"""

import pytest

from benchmarks.harness.eval_ui_schema import (
    EvalQuestion,
    EvalAnswer,
    EvalScore,
    EvaluationSession,
    create_question,
    create_answer,
    create_score,
)
from benchmarks.harness.double_blind import (
    AnonymizedIdentity,
    DoubleBlindRegistry,
    DoubleBlindSession,
)


class TestDoubleBlind:
    """测试双盲评分协议。"""

    def test_register_subject_anonymization(self):
        """测试注册被评估者并获取匿名 ID。"""
        registry = DoubleBlindRegistry(salt="test_salt")

        # Register a subject
        anon_id = registry.register_subject("model_001")

        # Should return a valid anonymous ID
        assert anon_id is not None
        assert isinstance(anon_id, str)
        assert len(anon_id) > 0

        # Same subject should get same anonymous ID
        anon_id_2 = registry.register_subject("model_001")
        assert anon_id == anon_id_2

        # Different subjects should get different IDs
        anon_id_3 = registry.register_subject("model_002")
        assert anon_id != anon_id_3

    def test_register_evaluator_anonymization(self):
        """测试注册评估者并获取匿名 ID。"""
        registry = DoubleBlindRegistry(salt="test_salt")

        # Register an evaluator
        anon_id = registry.register_evaluator("evaluator_001")

        # Should return a valid anonymous ID
        assert anon_id is not None
        assert isinstance(anon_id, str)
        assert len(anon_id) > 0

        # Same evaluator should get same anonymous ID
        anon_id_2 = registry.register_evaluator("evaluator_001")
        assert anon_id == anon_id_2

        # Different evaluators should get different IDs
        anon_id_3 = registry.register_evaluator("evaluator_002")
        assert anon_id != anon_id_3

    def test_mask_unmask_roundtrip(self):
        """测试匿名化和去匿名化的往返。"""
        # Create a session with real IDs
        question = create_question("q001", "Test question", "AI", "Reference answer")
        answer = create_answer("q001", "model_001", "TestModel", "Answer content")
        score = create_score("a001", "eval_001", {"accuracy": 8.0}, 8.0, "Good")

        session = EvaluationSession(
            session_id="session_001",
            questions=[question],
            answers=[answer],
            scores=[score],
        )

        # Create double-blind session
        dbs = DoubleBlindSession(session_id="session_001")

        # Mask the session
        masked = dbs.mask(session)

        # The masked session should have different model_id
        assert masked.answers[0].model_id != "model_001"
        assert masked.scores[0].evaluator_id != "eval_001"

        # Unmask the session
        unmasked = dbs.unmask(masked)

        # Should restore original IDs
        assert unmasked.answers[0].model_id == "model_001"
        assert unmasked.scores[0].evaluator_id == "eval_001"

    def test_anonymous_id_not_reversible(self):
        """测试匿名 ID 无法通过简单方法还原。"""
        registry = DoubleBlindRegistry(salt="test_salt_12345")

        original_id = "secret_model_id"
        anon_id = registry.register_subject(original_id)

        # Without the salt and hash function, it's hard to reverse
        assert anon_id != original_id

        # Try to get original - should work with registry
        recovered = registry.get_original(anon_id)
        assert recovered == original_id

        # But without the registry, the hash cannot be reversed
        import hashlib
        # This would fail because we don't know the salt
        test_hash = hashlib.sha256(f"wrong_salt:{original_id}".encode()).hexdigest()[:16]
        assert test_hash != anon_id

    def test_double_blind_session(self):
        """测试 DoubleBlindSession 的完整流程。"""
        # Create multiple questions, answers, and scores
        questions = [
            create_question("q001", "Question 1", "AI", "Ref 1"),
            create_question("q002", "Question 2", "ML", "Ref 2"),
        ]
        answers = [
            create_answer("q001", "model_a", "Model A", "Answer 1"),
            create_answer("q002", "model_b", "Model B", "Answer 2"),
        ]
        scores = [
            create_score("a001", "eval_1", {"accuracy": 8.0}, 8.0),
            create_score("a002", "eval_2", {"accuracy": 7.0}, 7.0),
        ]

        session = EvaluationSession(
            session_id="eval_session",
            questions=questions,
            answers=answers,
            scores=scores,
        )

        # Create blind session
        dbs = DoubleBlindSession(session_id="eval_session")

        # Mask
        masked = dbs.mask(session)

        # Verify anonymization
        original_model_ids = {"model_a", "model_b"}
        masked_model_ids = {a.model_id for a in masked.answers}
        assert original_model_ids != masked_model_ids

        # Unmask
        unmasked = dbs.unmask(masked)

        # Verify restoration
        unmasked_model_ids = {a.model_id for a in unmasked.answers}
        assert unmasked_model_ids == original_model_ids


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
