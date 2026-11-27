"""盲评 UI 的 JSON Schema（题目 / 答案 / 评分维度）。

用于：
- 前端渲染评测题目卡
- 答案提交接口验证
- 评分维度定义（4 个维度：准确性/完整性/推理深度/表达清晰）
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field, asdict
from datetime import datetime
from typing import Any, Dict, List, Optional


# Schema constants
DIMENSION_DEFINITIONS = {
    "accuracy": {
        "name": "准确性",
        "description": "答案内容的准确性和正确性",
        "min_score": 0,
        "max_score": 10,
    },
    "completeness": {
        "name": "完整性",
        "description": "答案覆盖问题所有方面的程度",
        "min_score": 0,
        "max_score": 10,
    },
    "reasoning": {
        "name": "推理深度",
        "description": "推理过程的深度和逻辑性",
        "min_score": 0,
        "max_score": 10,
    },
    "clarity": {
        "name": "表达清晰",
        "description": "表达的清晰度和可读性",
        "min_score": 0,
        "max_score": 10,
    },
}

DIFFICULTY_LEVELS = ["easy", "medium", "hard", "expert"]


@dataclass
class Rubric:
    """评分规则细项。"""
    dimension: str
    criteria: str
    max_points: int = 10

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> Rubric:
        return cls(**data)


@dataclass
class EvalQuestion:
    """评测题目。"""
    question_id: str
    question_text: str
    domain: str
    difficulty: str
    reference_answer: str
    rubric: List[Rubric] = field(default_factory=list)
    dimensions: List[str] = field(default_factory=list)

    def __post_init__(self):
        if not self.dimensions:
            self.dimensions = list(DIMENSION_DEFINITIONS.keys())
        if not self.difficulty:
            self.difficulty = "medium"

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data["rubric"] = [r.to_dict() for r in self.rubric]
        return data

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> EvalQuestion:
        if isinstance(data.get("rubric"), list):
            data["rubric"] = [Rubric.from_dict(r) if isinstance(r, dict) else r for r in data["rubric"]]
        return cls(**data)


@dataclass
class EvalAnswer:
    """模型回答。"""
    answer_id: str
    question_id: str
    model_id: str
    model_name: str
    content: str
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> EvalAnswer:
        return cls(**data)


@dataclass
class EvalScore:
    """评分结果。"""
    score_id: str
    answer_id: str
    evaluator_id: str
    dimension_scores: Dict[str, float]
    overall_score: float
    comments: str = ""
    timestamp: Optional[datetime] = None

    def __post_init__(self):
        if self.timestamp is None:
            self.timestamp = datetime.now()

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data["timestamp"] = self.timestamp.isoformat() if self.timestamp else None
        return data

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> EvalScore:
        if isinstance(data.get("timestamp"), str):
            data["timestamp"] = datetime.fromisoformat(data["timestamp"])
        return cls(**data)


@dataclass
class EvaluationSession:
    """评测会话。"""
    session_id: str
    questions: List[EvalQuestion] = field(default_factory=list)
    answers: List[EvalAnswer] = field(default_factory=list)
    scores: List[EvalScore] = field(default_factory=list)
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data["questions"] = [q.to_dict() for q in self.questions]
        data["answers"] = [a.to_dict() for a in self.answers]
        data["scores"] = [s.to_dict() for s in self.scores]
        return data

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> EvaluationSession:
        data = dict(data)
        data["questions"] = [EvalQuestion.from_dict(q) if isinstance(q, dict) else q for q in data.get("questions", [])]
        data["answers"] = [EvalAnswer.from_dict(a) if isinstance(a, dict) else a for a in data.get("answers", [])]
        data["scores"] = [EvalScore.from_dict(s) if isinstance(s, dict) else s for s in data.get("scores", [])]
        return cls(**data)


def create_question(
    question_id: str,
    question_text: str,
    domain: str,
    reference_answer: str,
    difficulty: str = "medium",
) -> EvalQuestion:
    """创建评测题目的便捷函数。"""
    return EvalQuestion(
        question_id=question_id,
        question_text=question_text,
        domain=domain,
        difficulty=difficulty,
        reference_answer=reference_answer,
    )


def create_answer(
    question_id: str,
    model_id: str,
    model_name: str,
    content: str,
) -> EvalAnswer:
    """创建模型回答的便捷函数。"""
    return EvalAnswer(
        answer_id=str(uuid.uuid4()),
        question_id=question_id,
        model_id=model_id,
        model_name=model_name,
        content=content,
    )


def create_score(
    answer_id: str,
    evaluator_id: str,
    dimension_scores: Dict[str, float],
    overall_score: Optional[float] = None,
    comments: str = "",
) -> EvalScore:
    """创建评分的便捷函数，自动计算总分。"""
    if overall_score is None:
        if dimension_scores:
            overall_score = sum(dimension_scores.values()) / len(dimension_scores)
        else:
            overall_score = 0.0
    return EvalScore(
        score_id=str(uuid.uuid4()),
        answer_id=answer_id,
        evaluator_id=evaluator_id,
        dimension_scores=dimension_scores,
        overall_score=overall_score,
        comments=comments,
    )
