"""skills.router_extensions — C4 技能路由剩余 8 个模块。

包括:
- SkillDependencyGraph: 解析 skill YAML dependencies,构建 DAG,检测环依赖
- RoutingFeedbackLearner: 记录路由反馈,学习 skill 评分
- DescriptionOptimizer: 收集失败样本,生成改进建议
- RoutingExplainer: 解释为什么选了这个 skill
- MultiLLMRouter: 多 LLM 投票路由
- ContextAwareRouter: 考虑 session history 的上下文感知路由
- InputValidator: 验证查询输入
- RoutingStats: 路由统计

按 c8/c9 模式: dataclass + 防御性输入 + 优雅降级。
"""
from __future__ import annotations

import json
import re
import time
from collections import defaultdict
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional, Set
import math


# ────────────────────────── C4-01 SkillDependencyGraph ──────────────────────────


class CircularDependencyError(ValueError):
    """检测到环依赖时抛出。"""
    pass


@dataclass
class SkillSpec:
    """Skill 规格。"""
    name: str
    description: str = ""
    dependencies: List[str] = field(default_factory=list)


class SkillDependencyGraph:
    """技能依赖图:解析 dependencies 字段,构建 DAG,检测环依赖。

    用法:
        graph = SkillDependencyGraph()
        graph.add_skill("a", ["b", "c"])
        graph.add_skill("b", ["d"])
        graph.add_skill("c", [])
        graph.add_skill("d", [])
        order = graph.topological_order()  # ["d", "b", "c", "a"]
    """

    def __init__(self) -> None:
        self._skills: Dict[str, SkillSpec] = {}
        self._graph: Dict[str, Set[str]] = defaultdict(set)  # skill -> dependencies

    def add_skill(self, name: str, dependencies: List[str] = None) -> None:
        """添加 skill 及其依赖。"""
        deps = dependencies or []
        self._skills[name] = SkillSpec(name=name, dependencies=deps)
        self._graph[name] = set(deps)

    def add_skill_from_spec(self, spec: SkillSpec) -> None:
        """从 SkillSpec 添加。"""
        self._skills[spec.name] = spec
        self._graph[spec.name] = set(spec.dependencies)

    def get_dependencies(self, skill: str) -> List[str]:
        """获取 skill 的直接依赖(正向)。"""
        return list(self._graph.get(skill, set()))

    def get_dependents(self, skill: str) -> List[str]:
        """获取依赖该 skill 的其他 skills(反向)。"""
        return [
            name for name, deps in self._graph.items()
            if skill in deps
        ]

    def topological_order(self) -> List[str]:
        """Kahn algorithm topological sort, returns order from dependencies to dependents.

        Raises:
            CircularDependencyError: circular dependency detected
        """
        # Build adjacency list: skill -> skills that depend on it
        dependents: Dict[str, Set[str]] = defaultdict(set)
        for skill, deps in self._graph.items():
            for dep in deps:
                dependents[dep].add(skill)

        # Calculate in-degree: number of dependencies each skill has
        in_degree: Dict[str, int] = defaultdict(int)
        all_nodes = set(self._graph.keys())
        for deps in self._graph.values():
            all_nodes.update(deps)

        for node in all_nodes:
            in_degree[node] = len(self._graph.get(node, set()))

        # Start with nodes that have no dependencies
        # deque.popleft() 是 O(1)；list.pop(0) 是 O(n)，整体会退化成 O(n²)
        from collections import deque
        queue = deque(n for n in all_nodes if in_degree[n] == 0)
        result = []

        while queue:
            node = queue.popleft()
            result.append(node)

            # Process skills that depend on this one
            for dependent in dependents.get(node, set()):
                in_degree[dependent] -= 1
                if in_degree[dependent] == 0:
                    queue.append(dependent)

        # If there's a cycle, result length < node count
        if len(result) != len(all_nodes):
            remaining = set(all_nodes) - set(result)
            raise CircularDependencyError(
                f"Circular dependency detected among: {remaining}"
            )

        return result

    def has_cycle(self) -> bool:
        """检测是否存在环依赖。"""
        try:
            self.topological_order()
            return False
        except CircularDependencyError:
            return True

    def validate(self) -> List[str]:
        """验证所有依赖都有对应的 skill 定义。"""
        missing = []
        for name, deps in self._graph.items():
            for dep in deps:
                if dep not in self._skills:
                    missing.append(f"skill '{name}' depends on undefined '{dep}'")
        return missing


# ────────────────────────── C4-02 RoutingFeedbackLearner ──────────────────────────


@dataclass
class FeedbackRecord:
    """单条反馈记录。"""
    query: str
    skill: str
    success: bool
    weight: float
    timestamp: float = field(default_factory=time.time)


class RoutingFeedbackLearner:
    """路由反馈学习器:记录成功/失败,学习 skill 评分。

    用法:
        learner = RoutingFeedbackLearner()
        learner.record("搜索论文", "arxiv_search", success=True)
        learner.record("搜索论文", "pdf_parser", success=False)
        learner.learn()
        scores = learner.get_scores()  # {"arxiv_search": 0.8, "pdf_parser": 0.3}
    """

    def __init__(
        self,
        learning_rate: float = 0.1,
        decay_factor: float = 0.95,
    ) -> None:
        if not 0 < learning_rate <= 1:
            raise ValueError("learning_rate must be in (0, 1]")
        if not 0 < decay_factor <= 1:
            raise ValueError("decay_factor must be in (0, 1]")
        self.learning_rate = learning_rate
        self.decay_factor = decay_factor
        self._records: List[FeedbackRecord] = []
        self._scores: Dict[str, float] = {}  # skill -> score in [0, 1]
        self._total_weights: Dict[str, float] = {}  # skill -> sum of weights

    def record(
        self,
        query: str,
        skill: str,
        success: bool,
        weight: float = 1.0,
    ) -> None:
        """记录一次路由反馈。"""
        if weight <= 0:
            weight = 1.0
        self._records.append(FeedbackRecord(
            query=query,
            skill=skill,
            success=success,
            weight=weight,
        ))

    def learn(self) -> Dict[str, float]:
        """根据所有记录学习/更新 skill 评分。

        成功 +weight * learning_rate, 失败 -weight * learning_rate。
        分数 clamp 到 [0, 1]。
        """
        # 按 skill 聚合
        skill_deltas: Dict[str, float] = defaultdict(float)
        for rec in self._records:
            delta = self.learning_rate * rec.weight
            if rec.success:
                skill_deltas[rec.skill] += delta
            else:
                skill_deltas[rec.skill] -= delta

        # 更新分数
        for skill, delta in skill_deltas.items():
            old_score = self._scores.get(skill, 0.5)
            new_score = old_score + delta
            self._scores[skill] = max(0.0, min(1.0, new_score))

        return dict(self._scores)

    def get_scores(self) -> Dict[str, float]:
        """获取当前 skill 评分。"""
        return dict(self._scores)

    def get_score(self, skill: str) -> float:
        """获取单个 skill 评分,未记录过返回 0.5。"""
        return self._scores.get(skill, 0.5)

    def save(self, path: str) -> None:
        """保存到 JSON 文件。"""
        data = {
            "learning_rate": self.learning_rate,
            "decay_factor": self.decay_factor,
            "scores": self._scores,
            "records": [
                {"query": r.query, "skill": r.skill, "success": r.success,
                 "weight": r.weight, "timestamp": r.timestamp}
                for r in self._records
            ],
        }
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)

    def load(self, path: str) -> None:
        """从 JSON 文件加载。"""
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        self.learning_rate = data.get("learning_rate", 0.1)
        self.decay_factor = data.get("decay_factor", 0.95)
        self._scores = data.get("scores", {})
        self._records = [
            FeedbackRecord(
                query=r["query"],
                skill=r["skill"],
                success=r["success"],
                weight=r["weight"],
                timestamp=r.get("timestamp", time.time()),
            )
            for r in data.get("records", [])
        ]


# ────────────────────────── C4-03 DescriptionOptimizer ──────────────────────────


@dataclass
class FailureSample:
    """失败样本。"""
    query: str
    selected_skill: str
    expected_skill: Optional[str]
    reason: str = ""


class DescriptionOptimizer:
    """描述优化器:收集失败样本,生成改进建议。

    用法:
        optimizer = DescriptionOptimizer()
        optimizer.add_failure("搜索transformer", "pdf_parser", "arxiv_search", "描述不清晰")
        prompt = optimizer.generate_suggestions_prompt("arxiv_search")
    """

    def __init__(self) -> None:
        self._failures: Dict[str, List[FailureSample]] = defaultdict(list)

    def add_failure(
        self,
        query: str,
        selected_skill: str,
        expected_skill: Optional[str] = None,
        reason: str = "",
    ) -> None:
        """添加一个失败样本。"""
        sample = FailureSample(
            query=query,
            selected_skill=selected_skill,
            expected_skill=expected_skill,
            reason=reason,
        )
        self._failures[selected_skill].append(sample)

    def get_failures(self, skill: str) -> List[FailureSample]:
        """获取 skill 的失败样本。"""
        return list(self._failures.get(skill, []))

    def suggest_improvements(self, skill_name: str) -> str:
        """为 skill 生成改进建议(供 LLM 参考的文本)。"""
        failures = self._failures.get(skill_name, [])
        if not failures:
            return f"No failure samples for skill '{skill_name}'."

        lines = [f"Skill '{skill_name}' has {len(failures)} failure records:"]
        for i, f in enumerate(failures[:5], 1):  # 最多 5 条
            lines.append(f"  {i}. Query: '{f.query}'")
            if f.expected_skill:
                lines.append(f"     Expected: {f.expected_skill}, Got: {f.selected_skill}")
            if f.reason:
                lines.append(f"     Reason: {f.reason}")

        lines.append("\nSuggestions:")
        lines.append("- Make description more specific to the skill's purpose")
        lines.append("- Add keywords that differentiate from similar skills")
        lines.append("- Include example use cases")

        return "\n".join(lines)

    def generate_suggestions_prompt(self, skill_name: str) -> str:
        """生成调用 LLM 的 prompt(预留接口,暂不真调 LLM)。"""
        suggestions = self.suggest_improvements(skill_name)
        return f"""You are a skill description optimizer. Analyze the following failure cases and suggest improved descriptions.

{suggestions}

Please provide:
1. A revised description (2-3 sentences)
2. 3-5 keywords that should be included
3. Example queries that should match this skill
"""


# ────────────────────────── C4-04 RoutingExplainer ──────────────────────────


class RoutingExplainer:
    """路由解释器:解释为什么选了这个 skill。

    用法:
        explainer = RoutingExplainer()
        text = explainer.explain("搜索transformer论文", top_k=3, scores={
            "arxiv_search": 0.9,
            "pdf_parser": 0.3,
            "bibtex_manager": 0.1,
        })
    """

    def __init__(self, language: str = "zh") -> None:
        """language: "zh" for Chinese, "en" for English."""
        if language not in ("zh", "en"):
            raise ValueError("language must be 'zh' or 'en'")
        self.language = language
        self._texts = {
            "zh": {
                "header": "路由决策解释",
                "selected": "根据语义匹配,选择了",
                "score": "匹配度",
                "alternatives": "其他候选",
                "reason": "原因",
                "no_match": "没有找到匹配的技能",
            },
            "en": {
                "header": "Routing Decision Explanation",
                "selected": "Based on semantic matching, selected",
                "score": "score",
                "alternatives": "Other candidates",
                "reason": "Reason",
                "no_match": "No matching skills found",
            },
        }

    def explain(
        self,
        query: str,
        top_k: int,
        scores: Dict[str, float],
    ) -> str:
        """生成解释文本。"""
        t = self._texts[self.language]

        if not scores:
            return f"{t['header']}: {t['no_match']}"

        # 按分数排序
        sorted_skills = sorted(scores.items(), key=lambda x: x[1], reverse=True)
        top_skills = sorted_skills[:top_k]

        lines = [f"{t['header']}:", f"Query: {query}", ""]

        # 选中的
        winner, winner_score = top_skills[0]
        if self.language == "zh":
            lines.append(f"✓ {t['selected']} '{winner}' ({t['score']}: {winner_score:.2f})")
        else:
            lines.append(f"✓ {t['selected']} '{winner}' ({t['score']}: {winner_score:.2f})")

        # 原因(简化版)
        if winner_score > 0.7:
            reason = "语义高度匹配" if self.language == "zh" else "High semantic match"
        elif winner_score > 0.4:
            reason = "语义中度匹配" if self.language == "zh" else "Moderate semantic match"
        else:
            reason = "最佳可用匹配" if self.language == "zh" else "Best available match"
        lines.append(f"  {t['reason']}: {reason}")

        # 其他候选
        if len(top_skills) > 1:
            lines.append("")
            lines.append(f"{t['alternatives']}:")
            for skill, score in top_skills[1:]:
                lines.append(f"  - {skill}: {score:.2f}")

        return "\n".join(lines)


# ────────────────────────── C4-05 MultiLLMRouter ──────────────────────────


class RouterStrategy(str, Enum):
    """多 LLM 路由策略。"""
    MAJORITY = "majority"          # 多数投票
    FIRST_PASS_WINS = "first_pass_wins"  # 首个达到阈值的返回


@dataclass
class LLMRouterVote:
    """单次 LLM 投票结果。"""
    skill: str
    confidence: float
    llm_id: str


class MultiLLMRouter:
    """多 LLM 路由:多个 LLM 实例投票,决定最终路由。

    用法:
        router = MultiLLMRouter(
            llms=[llm1, llm2, llm3],
            strategy=RouterStrategy.MAJORITY,
        )
        result = await router.route("搜索transformer论文", candidates)
    """

    def __init__(
        self,
        llms: List[Any],
        strategy: RouterStrategy = RouterStrategy.MAJORITY,
        confidence_threshold: float = 0.5,
    ) -> None:
        if not llms:
            raise ValueError("llms list must not be empty")
        self.llms = llms
        self.strategy = strategy
        self.confidence_threshold = confidence_threshold

    async def route(
        self,
        query: str,
        candidates: List[Dict[str, Any]],
    ) -> Optional[str]:
        """执行多 LLM 投票路由。

        Args:
            query: 用户查询
            candidates:候选 skills [{"name": "...", "description": "...", "score": ...}]

        Returns:
            选中的 skill name 或 None
        """
        if not candidates:
            return None

        # 并发调用所有 LLM
        import asyncio
        tasks = [self._call_llm(llm, query, candidates) for llm in self.llms]
        results = await asyncio.gather(*tasks, return_exceptions=True)

        votes = []
        for r in results:
            if isinstance(r, LLMRouterVote):
                votes.append(r)

        if not votes:
            # 无效响应,fallback 到第一个候选
            return candidates[0].get("name")

        if self.strategy == RouterStrategy.MAJORITY:
            return self._majority_vote(votes)
        elif self.strategy == RouterStrategy.FIRST_PASS_WINS:
            return self._first_pass_wins(votes)
        else:
            return candidates[0].get("name")

    async def _call_llm(
        self,
        llm: Any,
        query: str,
        candidates: List[Dict[str, Any]],
    ) -> LLMRouterVote:
        """调用单个 LLM 获取路由决策。"""
        # 构建 prompt
        candidate_str = "\n".join(
            f"- {c.get('name')}: {c.get('description', '')}"
            for c in candidates
        )
        prompt = f"""Given the query: "{query}"
Choose the best matching skill from:
{candidate_str}

Return ONLY the skill name (no explanation)."""

        try:
            # 尝试调用 LLM
            response = llm(prompt) if hasattr(llm, "__call__") else await llm.generate(prompt)
            skill_name = self._parse_skill_name(response, candidates)
            confidence = 0.7  # 简化:默认置信度
            return LLMRouterVote(skill=skill_name, confidence=confidence, llm_id=str(id(llm)))
        except Exception:
            # 失败时返回空
            return LLMRouterVote(skill="", confidence=0.0, llm_id=str(id(llm)))

    def _parse_skill_name(self, response: str, candidates: List[Dict[str, Any]]) -> str:
        """从 LLM 响应解析 skill name。"""
        response = response.strip()
        for c in candidates:
            if c.get("name", "").lower() in response.lower():
                return c["name"]
        # 返回响应中第一行作为 skill name
        first_line = response.split("\n")[0].strip()
        if first_line:
            return first_line
        return candidates[0].get("name", "")

    def _majority_vote(self, votes: List[LLMRouterVote]) -> str:
        """多数投票。"""
        from collections import Counter
        valid_votes = [v.skill for v in votes if v.skill and v.confidence > 0]
        if not valid_votes:
            return ""
        counter = Counter(valid_votes)
        winner, _ = counter.most_common(1)[0]
        return winner

    def _first_pass_wins(self, votes: List[LLMRouterVote]) -> str:
        """首个超过阈值的返回。"""
        for v in votes:
            if v.skill and v.confidence >= self.confidence_threshold:
                return v.skill
        # 没有超过阈值的,返回最高置信度
        if votes:
            best = max(votes, key=lambda x: x.confidence)
            return best.skill
        return ""


# ────────────────────────── C4-06 ContextAwareRouter ──────────────────────────


@dataclass
class SessionCall:
    """单次会话中的 skill 调用记录。"""
    skill: str
    timestamp: float
    success: bool = True


class ContextAwareRouter:
    """上下文感知路由:考虑 session history,提升最近使用的 skill。

    用法:
        router = ContextAwareRouter(decay_half_life=300.0)  # 5分钟半衰期
        router.record_call("arxiv_search")  # 用户刚调用过
        scores = router.boost_recent({"arxiv_search": 0.5, "pdf_parser": 0.8})
        # pdf_parser 原始 0.8, arxiv_search 获得 boost 后可能更高
    """

    def __init__(
        self,
        decay_half_life: float = 300.0,  # 秒
        max_history: int = 20,
    ) -> None:
        if decay_half_life <= 0:
            raise ValueError("decay_half_life must be > 0")
        self.decay_half_life = decay_half_life
        self.max_history = max_history
        self._history: List[SessionCall] = []

    def record_call(self, skill: str, success: bool = True) -> None:
        """记录一次 skill 调用。"""
        self._history.append(SessionCall(
            skill=skill,
            timestamp=time.time(),
            success=success,
        ))
        # 限制历史长度
        if len(self._history) > self.max_history:
            self._history = self._history[-self.max_history:]

    def get_recent_skills(self, seconds: float = 60.0) -> List[str]:
        """获取最近 seconds 秒内调用过的 skills。"""
        now = time.time()
        cutoff = now - seconds
        return [
            call.skill for call in self._history
            if call.timestamp >= cutoff
        ]

    def get_boost(self, skill: str) -> float:
        """计算 skill 的 boost 因子(0~1)。"""
        if not self._history:
            return 0.0

        # 从最近到最远计算 boost
        now = time.time()
        boost = 0.0
        for call in reversed(self._history[-10:]):  # 只看最近 10 次
            if call.skill == skill:
                age = now - call.timestamp
                # 指数衰减
                factor = math.pow(0.5, age / self.decay_half_life)
                boost = max(boost, factor)
        return boost

    def boost_recent(
        self,
        base_scores: Dict[str, float],
        boost_factor: float = 0.3,
    ) -> Dict[str, float]:
        """Boost scores based on recent usage.

        Args:
            base_scores: original scores {"skill": score, ...}
            boost_factor: max boost factor

        Returns:
            boosted scores
        """
        result = {}
        for skill, score in base_scores.items():
            boost = self.get_boost(skill) * boost_factor
            result[skill] = min(1.0, score + boost)
        return result

    def clear_history(self) -> None:
        """Clear history."""
        self._history.clear()


# ────────────────────────── C4-07 InputValidator ──────────────────────────


class ValidationLevel(str, Enum):
    """验证级别。"""
    PASS = "pass"
    WARN = "warn"
    FAIL = "fail"


@dataclass
class ValidationResult:
    """验证结果。"""
    level: ValidationLevel
    message: str
    issues: List[str] = field(default_factory=list)


class InputValidator:
    """输入验证器:检查查询是否为空/过短/过长/可疑注入。

    用法:
        validator = InputValidator()
        result = validator.validate_query("搜索transformer论文")
        if result.level == ValidationLevel.FAIL:
            print(result.message)
    """

    def __init__(
        self,
        min_length: int = 2,
        max_length: int = 2000,
        block_patterns: List[str] = None,
    ) -> None:
        if min_length < 1:
            raise ValueError("min_length must be >= 1")
        if max_length < min_length:
            raise ValueError("max_length must be >= min_length")
        self.min_length = min_length
        self.max_length = max_length
        # 默认的注入检测模式
        self.block_patterns = block_patterns or [
            r"<script[^>]*>",
            r"javascript:",
            r"on\w+\s*=",
            r"\{\{.*\}\}",  # 模板注入
            r"\$\{.*\}",
        ]

    def validate_query(self, query: str) -> ValidationResult:
        """验证查询。

        Returns:
            ValidationResult: level 为 PASS/WARN/FAIL
        """
        if not query:
            return ValidationResult(
                level=ValidationLevel.FAIL,
                message="Query cannot be empty",
                issues=["empty_query"],
            )

        # 检查长度
        length = len(query)
        if length < self.min_length:
            return ValidationResult(
                level=ValidationLevel.FAIL,
                message=f"Query too short (min {self.min_length} characters)",
                issues=["too_short"],
            )

        if length > self.max_length:
            return ValidationResult(
                level=ValidationLevel.FAIL,
                message=f"Query too long (max {self.max_length} characters)",
                issues=["too_long"],
            )

        # 检查可疑模式
        issues = []
        for pattern in self.block_patterns:
            if re.search(pattern, query, re.IGNORECASE):
                issues.append(f"matched_blocked_pattern:{pattern}")

        if issues:
            return ValidationResult(
                level=ValidationLevel.FAIL,
                message="Query contains suspicious patterns",
                issues=issues,
            )

        # 警告:可能有问题但仍可处理
        warnings = []
        if length < 5:
            warnings.append("very_short")
        if query.strip() != query:
            warnings.append("leading_or_trailing_whitespace")

        if warnings:
            return ValidationResult(
                level=ValidationLevel.WARN,
                message="Query has minor issues",
                issues=warnings,
            )

        return ValidationResult(
            level=ValidationLevel.PASS,
            message="Query is valid",
            issues=[],
        )

    def sanitize(self, query: str) -> str:
        """清理查询(去除危险模式)。"""
        result = query
        for pattern in self.block_patterns:
            result = re.sub(pattern, "", result, flags=re.IGNORECASE)
        return result.strip()


# ────────────────────────── C4-08 RoutingStats ──────────────────────────


@dataclass
class RouteStats:
    """单个 skill 的路由统计。"""
    count: int = 0
    total_latency_ms: float = 0.0
    success_count: int = 0
    latencies: List[float] = field(default_factory=list)

    @property
    def avg_latency(self) -> float:
        return self.total_latency_ms / self.count if self.count > 0 else 0.0

    @property
    def success_rate(self) -> float:
        return self.success_count / self.count if self.count > 0 else 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "count": self.count,
            "avg_latency": self.avg_latency,
            "success_rate": self.success_rate,
            "p50": self.percentile(0.5),
            "p95": self.percentile(0.95),
        }

    def percentile(self, q: float) -> float:
        """计算分位数。"""
        if not self.latencies:
            return 0.0
        sorted_latencies = sorted(self.latencies)
        idx = int(len(sorted_latencies) * q)
        idx = min(idx, len(sorted_latencies) - 1)
        return sorted_latencies[idx]


class RoutingStats:
    """路由统计:记录 skill 调用次数/延迟/成功率。

    用法:
        stats = RoutingStats()
        stats.record_route("arxiv_search", latency_ms=150.0, success=True)
        stats.record_route("pdf_parser", latency_ms=200.0, success=False)
        data = stats.get_stats()
    """

    def __init__(self) -> None:
        self._stats: Dict[str, RouteStats] = defaultdict(RouteStats)

    def record_route(self, skill: str, latency_ms: float, success: bool) -> None:
        """记录一次路由。"""
        stats = self._stats[skill]
        stats.count += 1
        stats.total_latency_ms += latency_ms
        stats.latencies.append(latency_ms)
        # 只保留最近 1000 条 latency 记录
        if len(stats.latencies) > 1000:
            stats.latencies = stats.latencies[-1000:]
        if success:
            stats.success_count += 1

    def get_stats(self, skill: Optional[str] = None) -> Dict[str, Any]:
        """获取统计结果。

        Args:
            skill: 如果指定,只返回该 skill 的统计;否则返回所有
        """
        if skill:
            return self._stats[skill].to_dict()

        return {
            skill: stats.to_dict()
            for skill, stats in self._stats.items()
        }

    def get_skill_stats(self, skill: str) -> RouteStats:
        """获取单个 skill 的统计对象。"""
        return self._stats[skill]

    def reset(self, skill: Optional[str] = None) -> None:
        """重置统计。"""
        if skill:
            self._stats[skill] = RouteStats()
        else:
            self._stats.clear()

    def total_routes(self) -> int:
        """总路由次数。"""
        return sum(s.count for s in self._stats.values())
