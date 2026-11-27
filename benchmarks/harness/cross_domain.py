"""跨域推理基准：跨越多个知识领域的复杂推理任务。"""
from __future__ import annotations

import hashlib
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

_HERE = Path(__file__).resolve().parent
_ROOT = _HERE.parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


@dataclass
class CrossDomainTask:
    """跨域推理任务数据类。"""
    task_id: str
    domains: List[str]
    problem: str
    required_knowledge_areas: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "task_id": self.task_id,
            "domains": self.domains,
            "problem": self.problem,
            "required_knowledge_areas": self.required_knowledge_areas,
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> CrossDomainTask:
        return cls(
            task_id=d.get("task_id", ""),
            domains=d.get("domains", []),
            problem=d.get("problem", ""),
            required_knowledge_areas=d.get("required_knowledge_areas", []),
        )


@dataclass
class CrossDomainResult:
    """跨域推理结果。"""
    task_id: str
    reasoning_chain: List[str]
    domain_coverages: Dict[str, float]
    accuracy: float
    score: float


class CrossDomainBenchmark:
    """跨域推理基准测试（mock 实现）。"""

    def __init__(self):
        """初始化基准测试。"""
        self.domain_keywords = {
            "mathematics": ["algorithm", "probability", "statistics", "optimization", "calculus"],
            "physics": ["force", "energy", "quantum", "relativity", "thermodynamics"],
            "biology": ["gene", "cell", "protein", "evolution", "DNA"],
            "chemistry": ["reaction", "molecule", "bond", "catalyst", "compound"],
            "computer_science": ["software", "hardware", "network", "database", "AI"],
            "medicine": ["disease", "treatment", "drug", "diagnosis", "therapy"],
            "economics": ["market", "price", "demand", "supply", "inflation"],
            "psychology": ["cognition", "behavior", "emotion", "memory", "perception"],
            "philosophy": ["logic", "ethics", "metaphysics", "epistemology", "ontology"],
            "linguistics": ["syntax", "semantics", "phonology", "morphology", "pragmatics"],
        }

    def _analyze_domain_coverage(self, problem: str, required_domains: List[str]) -> Dict[str, float]:
        """分析领域覆盖率。"""
        problem_lower = problem.lower()
        coverages = {}

        for domain in required_domains:
            keywords = self.domain_keywords.get(domain, [])
            if not keywords:
                coverages[domain] = 0.0
                continue

            # 计算问题中包含的领域关键词数量
            matched = sum(1 for kw in keywords if kw in problem_lower)
            coverage = matched / len(keywords) if keywords else 0.0
            coverages[domain] = round(min(coverage, 1.0), 2)

        return coverages

    def _generate_reasoning_chain(self, task: CrossDomainTask,
                                  coverages: Dict[str, float]) -> List[str]:
        """生成推理链。"""
        chain = [f"问题分析：{task.problem[:50]}..."]

        # 添加领域分析
        for domain, coverage in coverages.items():
            if coverage > 0:
                chain.append(f"应用 {domain} 知识 (覆盖率: {coverage:.0%})")

        # 生成结论
        chain.append("综合多领域知识进行推理")
        chain.append("得出最终结论")

        return chain

    def _compute_accuracy(self, task: CrossDomainTask,
                         coverages: Dict[str, float]) -> float:
        """计算准确率。"""
        if not task.required_knowledge_areas:
            return 0.5  # 默认

        # 基于覆盖率计算
        total_coverage = sum(coverages.values())
        expected_coverage = len(task.required_knowledge_areas)

        accuracy = total_coverage / expected_coverage if expected_coverage > 0 else 0.0
        return round(min(accuracy, 1.0), 2)

    def _compute_score(self, task: CrossDomainTask,
                       coverages: Dict[str, float],
                       accuracy: float) -> float:
        """计算总分。"""
        # 领域覆盖率权重 0.4
        domain_coverage = sum(coverages.values()) / len(coverages) if coverages else 0.0

        # 准确率权重 0.6
        score = 0.4 * domain_coverage + 0.6 * accuracy
        return round(score, 3)

    def run(self, task: CrossDomainTask,
            llm: Optional[Any] = None) -> CrossDomainResult:
        """运行跨域推理测试。

        Args:
            task: 跨域任务
            llm: 可选的 LLM 客户端（mock 模式下忽略）

        Returns:
            CrossDomainResult: 测试结果
        """
        # 防御性：处理空问题
        if not task.problem or not task.problem.strip():
            return CrossDomainResult(
                task_id=task.task_id,
                reasoning_chain=["SKIPPED: empty problem"],
                domain_coverages={},
                accuracy=0.0,
                score=0.0,
            )

        # 防御性：处理无效领域
        if not task.domains:
            return CrossDomainResult(
                task_id=task.task_id,
                reasoning_chain=["FAIL: no domains specified"],
                domain_coverages={},
                accuracy=0.0,
                score=0.0,
            )

        # 分析领域覆盖
        required = task.required_knowledge_areas or task.domains
        coverages = self._analyze_domain_coverage(task.problem, required)

        # 生成推理链
        reasoning_chain = self._generate_reasoning_chain(task, coverages)

        # 计算准确率
        accuracy = self._compute_accuracy(task, coverages)

        # 计算总分
        score = self._compute_score(task, coverages, accuracy)

        return CrossDomainResult(
            task_id=task.task_id,
            reasoning_chain=reasoning_chain,
            domain_coverages=coverages,
            accuracy=accuracy,
            score=score,
        )


def create_mock_task(task_id: str = "cross_domain_001") -> CrossDomainTask:
    """创建 mock 跨域任务（便捷函数）。"""
    return CrossDomainTask(
        task_id=task_id,
        domains=["computer_science", "mathematics", "statistics"],
        problem="设计一个机器学习算法来处理高维数据降维，需要用到概率统计和最优化的知识",
        required_knowledge_areas=["machine learning", "linear algebra", "probability theory"],
    )
