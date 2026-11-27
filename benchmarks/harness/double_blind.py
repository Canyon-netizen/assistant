"""双盲评分协议：评估者与被评估者双向匿名化。"""
from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass, field, asdict
from typing import Any, Dict, List, Optional

from benchmarks.harness.eval_ui_schema import (
    EvalQuestion,
    EvalAnswer,
    EvalScore,
    EvaluationSession,
)


# 默认盐值，生产环境应从环境变量读取
DEFAULT_SALT = "eval_blind_salt_v1"


@dataclass
class AnonymizedIdentity:
    """匿名化身份。"""
    original_id: str
    anonymous_id: str
    role: str  # "evaluator" or "subject"

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> AnonymizedIdentity:
        return cls(**data)


class DoubleBlindRegistry:
    """双向匿名化注册表。"""

    def __init__(self, salt: Optional[str] = None):
        self._salt = salt or DEFAULT_SALT
        self._subject_map: Dict[str, str] = {}  # original_id -> anonymous_id
        self._evaluator_map: Dict[str, str] = {}  # original_id -> anonymous_id
        self._reverse_subject: Dict[str, str] = {}  # anonymous_id -> original_id
        self._reverse_evaluator: Dict[str, str] = {}  # anonymous_id -> original_id

    def _hash(self, original_id: str) -> str:
        """生成匿名 ID。"""
        raw = f"{self._salt}:{original_id}"
        return hashlib.sha256(raw.encode()).hexdigest()[:16]

    def register_subject(self, original_id: str) -> str:
        """注册被评估者，返回匿名 ID。"""
        if original_id in self._subject_map:
            return self._subject_map[original_id]
        anon_id = self._hash(original_id)
        self._subject_map[original_id] = anon_id
        self._reverse_subject[anon_id] = original_id
        return anon_id

    def register_evaluator(self, original_id: str) -> str:
        """注册评估者，返回匿名 ID。"""
        if original_id in self._evaluator_map:
            return self._evaluator_map[original_id]
        anon_id = self._hash(secrets.token_urlsafe(8))
        self._evaluator_map[original_id] = anon_id
        self._reverse_evaluator[anon_id] = original_id
        return anon_id

    def get_original(self, anonymous_id: str) -> Optional[str]:
        """根据匿名 ID 获取原始 ID。"""
        if anonymous_id in self._reverse_subject:
            return self._reverse_subject[anonymous_id]
        if anonymous_id in self._reverse_evaluator:
            return self._reverse_evaluator[anonymous_id]
        return None

    def get_anonymous(self, original_id: str) -> Optional[str]:
        """根据原始 ID 获取匿名 ID。"""
        if original_id in self._subject_map:
            return self._subject_map[original_id]
        if original_id in self._evaluator_map:
            return self._evaluator_map[original_id]
        return None


@dataclass
class DoubleBlindSession:
    """双盲评测会话。"""
    session_id: str
    registry: DoubleBlindRegistry = field(default_factory=DoubleBlindRegistry)
    masked_questions: List[EvalQuestion] = field(default_factory=list)
    masked_answers: List[EvalAnswer] = field(default_factory=list)
    masked_scores: List[EvalScore] = field(default_factory=list)

    def mask(self, session: EvaluationSession) -> EvaluationSession:
        """将评测会话匿名化。"""
        masked = EvaluationSession(
            session_id=session.session_id,
            metadata=session.metadata.copy(),
        )

        # 收集所有需要匿名化的 ID
        subject_ids = set()
        evaluator_ids = set()

        for answer in session.answers:
            subject_ids.add(answer.model_id)
            subject_ids.add(answer.model_name)

        for score in session.scores:
            evaluator_ids.add(score.evaluator_id)

        # 注册并获取匿名 ID
        anon_subject = {}
        for sid in subject_ids:
            anon_subject[sid] = self.registry.register_subject(sid)

        anon_evaluator = {}
        for eid in evaluator_ids:
            anon_evaluator[eid] = self.registry.register_evaluator(eid)

        # 匿名化 questions（不包含敏感信息，简单复制）
        masked.questions = session.questions

        # 匿名化 answers
        for answer in session.answers:
            masked.answers.append(EvalAnswer(
                answer_id=answer.answer_id,
                question_id=answer.question_id,
                model_id=anon_subject.get(answer.model_id, answer.model_id),
                model_name=anon_subject.get(answer.model_name, answer.model_name),
                content=answer.content,
                metadata=answer.metadata.copy(),
            ))

        # 匿名化 scores
        for score in session.scores:
            masked.scores.append(EvalScore(
                score_id=score.score_id,
                answer_id=score.answer_id,
                evaluator_id=anon_evaluator.get(score.evaluator_id, score.evaluator_id),
                dimension_scores=score.dimension_scores.copy(),
                overall_score=score.overall_score,
                comments=score.comments,
                timestamp=score.timestamp,
            ))

        return masked

    def unmask(self, session: EvaluationSession) -> EvaluationSession:
        """恢复评测会话的原始身份。"""
        unmasked = EvaluationSession(
            session_id=session.session_id,
            metadata=session.metadata.copy(),
        )

        # 收集所有匿名 ID
        anon_model_ids = set()
        anon_evaluator_ids = set()

        for answer in session.answers:
            anon_model_ids.add(answer.model_id)

        for score in session.scores:
            anon_evaluator_ids.add(score.evaluator_id)

        # 反向映射
        reverse_model = {}
        reverse_evaluator = {}

        for answer in session.answers:
            orig = self.registry.get_original(answer.model_id)
            if orig:
                reverse_model[answer.model_id] = orig

        for score in session.scores:
            orig = self.registry.get_original(score.evaluator_id)
            if orig:
                reverse_evaluator[score.evaluator_id] = orig

        # 恢复 answers
        unmasked.questions = session.questions
        for answer in session.answers:
            unmasked.answers.append(EvalAnswer(
                answer_id=answer.answer_id,
                question_id=answer.question_id,
                model_id=reverse_model.get(answer.model_id, answer.model_id),
                model_name=reverse_model.get(answer.model_name, answer.model_name),
                content=answer.content,
                metadata=answer.metadata.copy(),
            ))

        # 恢复 scores
        for score in session.scores:
            unmasked.scores.append(EvalScore(
                score_id=score.score_id,
                answer_id=score.answer_id,
                evaluator_id=reverse_evaluator.get(score.evaluator_id, score.evaluator_id),
                dimension_scores=score.dimension_scores.copy(),
                overall_score=score.overall_score,
                comments=score.comments,
                timestamp=score.timestamp,
            ))

        return unmasked

    def to_dict(self) -> Dict[str, Any]:
        return {
            "session_id": self.session_id,
            "registry_salt": self.registry._salt,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> DoubleBlindSession:
        return cls(
            session_id=data["session_id"],
            registry=DoubleBlindRegistry(salt=data.get("registry_salt")),
        )
