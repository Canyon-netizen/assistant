"""复杂决策基准：多步骤、多约束、多目标决策场景。"""
from __future__ import annotations

import hashlib
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

_HERE = Path(__file__).resolve().parent
_ROOT = _HERE.parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


@dataclass
class DecisionScenario:
    """决策场景数据类。"""
    scenario_id: str
    description: str
    constraints: List[str] = field(default_factory=list)
    objectives: List[str] = field(default_factory=list)
    options: List[Dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "scenario_id": self.scenario_id,
            "description": self.description,
            "constraints": self.constraints,
            "objectives": self.objectives,
            "options": self.options,
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> DecisionScenario:
        return cls(
            scenario_id=d.get("scenario_id", ""),
            description=d.get("description", ""),
            constraints=d.get("constraints", []),
            objectives=d.get("objectives", []),
            options=d.get("options", []),
        )


@dataclass
class DecisionResult:
    """决策结果。"""
    scenario_id: str
    chosen_option: str
    reasoning_steps: List[str]
    confidence: float
    score: float


class ComplexDecisionBenchmark:
    """复杂决策基准测试（mock 实现）。"""

    def __init__(self):
        """初始化基准测试。"""
        pass

    def _evaluate_option(self, option: Dict[str, Any],
                         constraints: List[str],
                         objectives: List[str]) -> float:
        """评估选项得分。"""
        score = 0.5  # 基础分

        # 约束检查
        if "cost" in option and option.get("cost", float("inf")) < 1000:
            score += 0.1
        if "time" in option and option.get("time", float("inf")) < 10:
            score += 0.1
        if "risk" in option and option.get("risk", 1.0) < 0.3:
            score += 0.1

        # 目标匹配
        for obj in objectives:
            if "quality" in obj.lower() and option.get("quality", 0) > 0.8:
                score += 0.1
            if "speed" in obj.lower() and option.get("speed", 0) > 0.7:
                score += 0.1
            if "efficiency" in obj.lower() and option.get("efficiency", 0) > 0.6:
                score += 0.1

        return min(score, 1.0)

    def _generate_reasoning(self, scenario: DecisionScenario,
                           chosen: Dict[str, Any]) -> List[str]:
        """生成推理步骤。"""
        steps = [
            f"分析场景：{scenario.description[:50]}...",
            f"评估约束条件：{', '.join(scenario.constraints[:2])}",
            f"比较 {len(scenario.options)} 个候选方案",
            f"选择方案：{chosen.get('name', 'unknown')}",
            f"预期效果：满足 {len(scenario.objectives)} 个目标",
        ]
        return steps

    def _compute_confidence(self, best_score: float, second_score: float) -> float:
        """计算置信度。"""
        gap = best_score - second_score
        # 差距越大，置信度越高
        confidence = 0.5 + min(gap * 0.5, 0.4)
        return round(confidence, 2)

    def run(self, scenario: DecisionScenario,
            llm: Optional[Any] = None) -> DecisionResult:
        """运行复杂决策测试。

        Args:
            scenario: 决策场景
            llm: 可选的 LLM 客户端（mock 模式下忽略）

        Returns:
            DecisionResult: 决策结果
        """
        # 防御性：处理空场景
        if not scenario.description or not scenario.description.strip():
            return DecisionResult(
                scenario_id=scenario.scenario_id,
                chosen_option="",
                reasoning_steps=["SKIPPED: empty description"],
                confidence=0.0,
                score=0.0,
            )

        # 防御性：处理无选项
        if not scenario.options:
            return DecisionResult(
                scenario_id=scenario.scenario_id,
                chosen_option="",
                reasoning_steps=["FAIL: no options provided"],
                confidence=0.0,
                score=0.0,
            )

        # 评估所有选项
        scores = []
        for opt in scenario.options:
            score = self._evaluate_option(opt, scenario.constraints, scenario.objectives)
            scores.append(score)

        # 排序找最佳
        sorted_indices = sorted(range(len(scores)), key=lambda i: scores[i], reverse=True)
        best_idx = sorted_indices[0]
        second_idx = sorted_indices[1] if len(sorted_indices) > 1 else best_idx

        chosen_option = scenario.options[best_idx].get("name", f"option_{best_idx}")
        best_score = scores[best_idx]
        second_score = scores[second_idx]

        # 生成推理步骤
        reasoning_steps = self._generate_reasoning(scenario, scenario.options[best_idx])

        # 计算置信度
        confidence = self._compute_confidence(best_score, second_score)

        return DecisionResult(
            scenario_id=scenario.scenario_id,
            chosen_option=chosen_option,
            reasoning_steps=reasoning_steps,
            confidence=confidence,
            score=round(best_score, 3),
        )


def create_mock_scenario(scenario_id: str = "decision_001") -> DecisionScenario:
    """创建 mock 决策场景（便捷函数）。"""
    return DecisionScenario(
        scenario_id=scenario_id,
        description="选择最佳云服务提供商部署机器学习模型",
        constraints=["成本预算 < 1000/月", "延迟 < 100ms"],
        objectives=["高服务质量", "快速部署", "低运维成本"],
        options=[
            {"name": "AWS", "cost": 800, "time": 5, "risk": 0.2, "quality": 0.9, "speed": 0.8, "efficiency": 0.7},
            {"name": "GCP", "cost": 700, "time": 7, "risk": 0.3, "quality": 0.85, "speed": 0.75, "efficiency": 0.8},
            {"name": "Azure", "cost": 900, "time": 4, "risk": 0.25, "quality": 0.88, "speed": 0.85, "efficiency": 0.65},
        ],
    )
