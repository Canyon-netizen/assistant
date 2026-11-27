"""agents.routing_extras — C4 技能路由补充模块 (C-032/033/034/035/036/037/038/039/040)。

9 个紧凑模块涵盖 C4 剩余 9 个 commit。
"""
from __future__ import annotations

import time
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple


def _make_skill_stats() -> Dict[str, int]:
    return {"calls": 0, "successes": 0}


# ────────────────────────── C-032 多技能组合 ──────────────────────────


@dataclass
class SkillCall:
    skill: str
    params: Dict[str, Any] = field(default_factory=dict)


@dataclass
class ComposeResult:
    results: Dict[str, Any]
    elapsed_ms: float = 0.0
    failed: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "results": self.results,
            "elapsed_ms": self.elapsed_ms,
            "failed": list(self.failed),
        }


class MultiSkillComposer:
    """组合多个 skill 串行/并行执行。"""

    def __init__(self, registry: Optional[Callable[[str], Callable]] = None) -> None:
        self.registry = registry or (lambda name: None)

    def compose_serial(self, calls: List[SkillCall], initial_ctx: Optional[Dict[str, Any]] = None) -> ComposeResult:
        ctx = dict(initial_ctx or {})
        results: Dict[str, Any] = {}
        failed: List[str] = []
        t0 = time.time()
        for call in calls:
            try:
                fn = self.registry(call.skill)
                if fn is None:
                    failed.append(call.skill)
                    continue
                out = fn(**{**call.params, "context": ctx})
                results[call.skill] = out
                ctx[f"skill.{call.skill}"] = out
            except Exception as e:
                failed.append(call.skill)
                ctx[f"skill.{call.skill}.error"] = str(e)
        return ComposeResult(
            results=results, failed=failed,
            elapsed_ms=(time.time() - t0) * 1000,
        )

    def compose_parallel(self, calls: List[SkillCall]) -> ComposeResult:
        results: Dict[str, Any] = {}
        failed: List[str] = []
        t0 = time.time()
        for call in calls:
            try:
                fn = self.registry(call.skill)
                if fn is None:
                    failed.append(call.skill)
                    continue
                results[call.skill] = fn(**call.params)
            except Exception as e:
                failed.append(call.skill)
                results[call.skill] = str(e)
        return ComposeResult(
            results=results, failed=failed,
            elapsed_ms=(time.time() - t0) * 1000,
        )


# ────────────────────────── C-033 依赖图 ──────────────────────────


@dataclass
class DependencyNode:
    skill: str
    depends_on: List[str] = field(default_factory=list)


class SkillDependencyGraph:
    """技能依赖图(检测循环 + 拓扑排序)。"""

    def __init__(self) -> None:
        self._nodes: Dict[str, DependencyNode] = {}

    def add(self, skill: str, depends_on: Optional[List[str]] = None) -> None:
        self._nodes[skill] = DependencyNode(skill=skill, depends_on=depends_on or [])

    def has_cycle(self) -> bool:
        state: Dict[str, int] = {n: 0 for n in self._nodes}  # 0=未访问,1=在栈上,2=已访问
        def dfs(node: str) -> bool:
            if state[node] == 1:
                return True
            if state[node] == 2:
                return False
            state[node] = 1
            for dep in self._nodes[node].depends_on:
                if dep in self._nodes and dfs(dep):
                    return True
            state[node] = 2
            return False
        return any(state[n] == 0 and dfs(n) for n in self._nodes)

    def topological_order(self) -> List[str]:
        """返回拓扑排序(若存在环则抛 ValueError)。"""
        if self.has_cycle():
            raise ValueError("依赖图存在循环依赖")
        # Kahn 算法:adj[dep] 记录依赖 dep 的节点
        in_degree: Dict[str, int] = {n: 0 for n in self._nodes}
        adj: Dict[str, List[str]] = {n: [] for n in self._nodes}
        for node in self._nodes.values():
            for dep in node.depends_on:
                if dep in in_degree:
                    in_degree[node.skill] += 1
                    adj[dep].append(node.skill)
        queue = sorted(n for n, d in in_degree.items() if d == 0)
        order: List[str] = []
        while queue:
            cur = queue.pop(0)
            order.append(cur)
            for nxt in adj[cur]:
                in_degree[nxt] -= 1
                if in_degree[nxt] == 0:
                    queue.append(nxt)
            queue.sort()
        return order


# ────────────────────────── C-034 反馈学习 ──────────────────────────


@dataclass
class RoutingFeedback:
    query: str
    chosen_skill: str
    success: bool
    timestamp: float = field(default_factory=time.time)


class FeedbackLearner:
    """基于反馈调整 skill 路由偏好。"""

    def __init__(self) -> None:
        # category -> skill -> {calls, successes}
        self._scores: Dict[str, Dict[str, Dict[str, int]]] = defaultdict(
            lambda: defaultdict(_make_skill_stats)
        )

    def record(self, fb: RoutingFeedback) -> None:
        skill = fb.chosen_skill
        cat = self.query_category(fb.query)
        self._scores[cat][skill]["calls"] += 1
        if fb.success:
            self._scores[cat][skill]["successes"] += 1

    @staticmethod
    def query_category(query: str) -> str:
        """简单 query 分类(实际可用 embedding)。"""
        q = query.lower()
        if any(k in q for k in ("arxiv", "论文", "paper")):
            return "paper"
        if any(k in q for k in ("code", "代码", "github")):
            return "code"
        return "general"

    def get_success_rate(self, category: str, skill: str) -> float:
        stats = self._scores[category][skill]
        return stats["successes"] / stats["calls"] if stats["calls"] > 0 else 0.0

    def best_skill(self, query: str) -> Optional[str]:
        cat = self.query_category(query)
        scored = [(s, self.get_success_rate(cat, s)) for s in self._scores[cat].keys()]
        if not scored:
            return None
        return max(scored, key=lambda x: x[1])[0]


# ────────────────────────── C-035 描述优化 ──────────────────────────


class DescriptionOptimizer:
    """根据历史调用数据优化 skill 描述(简化:tf-idf 关键词提取)。"""

    def extract_keywords(self, descriptions: Dict[str, str], top_k: int = 5) -> Dict[str, List[str]]:
        """为每个 skill 提取 top_k 个关键词。"""
        from collections import Counter
        all_text = " ".join(descriptions.values()).lower().split()
        common = {w for w, c in Counter(all_text).items() if c > 3}
        result: Dict[str, List[str]] = {}
        for skill, desc in descriptions.items():
            words = [w for w in desc.lower().split() if w not in common]
            counter = Counter(words)
            result[skill] = [w for w, _ in counter.most_common(top_k)]
        return result


# ────────────────────────── C-036 路由可解释 ──────────────────────────


@dataclass
class RoutingExplanation:
    chosen: str
    confidence: float
    candidates: List[Dict[str, Any]]
    reasoning: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "chosen": self.chosen,
            "confidence": self.confidence,
            "candidates": self.candidates,
            "reasoning": self.reasoning,
        }


class ExplainableRouter:
    """路由决策带解释。"""

    def route(self, candidates: List[Tuple[str, float]]) -> RoutingExplanation:
        """candidates: [(skill_name, score), ...]"""
        if not candidates:
            return RoutingExplanation(
                chosen="", confidence=0.0, candidates=[], reasoning="no candidates",
            )
        best = max(candidates, key=lambda x: x[1])
        return RoutingExplanation(
            chosen=best[0],
            confidence=best[1],
            candidates=[
                {"skill": n, "score": s, "rank": i + 1}
                for i, (n, s) in enumerate(sorted(candidates, key=lambda x: -x[1]))
            ],
            reasoning=f"{best[0]} 的得分最高({best[1]:.2f})",
        )


# ────────────────────────── C-037 多 LLM 路由 ──────────────────────────


@dataclass
class LLMRoutingDecision:
    chosen_llm: str
    confidence: float
    reasoning: str


class MultiLLMRouter:
    """根据任务类型路由到不同 LLM(本地 qwen / 远程 gpt-4 / claude 等)。"""

    def __init__(self, rules: Optional[Dict[str, str]] = None) -> None:
        # 默认规则:本地 Qwen 优先(隐私),远程兜底
        self.rules = rules or {
            "code": "qwen-local",
            "creative": "gpt-4-turbo",
            "analysis": "qwen-local",
            "general": "qwen-local",
        }

    def route(self, task_type: str, query: str = "") -> LLMRoutingDecision:
        chosen = self.rules.get(task_type, self.rules.get("general", "qwen-local"))
        return LLMRoutingDecision(
            chosen_llm=chosen,
            confidence=0.8 if task_type in self.rules else 0.3,
            reasoning=f"task_type={task_type} → rules[{task_type}]={chosen}",
        )


# ────────────────────────── C-038 上下文感知 ──────────────────────────


@dataclass
class ContextSignal:
    user_history: List[str] = field(default_factory=list)
    current_session: List[str] = field(default_factory=list)
    preferences: Dict[str, Any] = field(default_factory=dict)


class ContextAwareRouter:
    """基于上下文(用户历史/会话/偏好)调整路由。"""

    def boost_score(self, base_score: float, signal: ContextSignal, skill: str) -> float:
        boost = 0.0
        # 用户偏好权重
        if signal.preferences.get("preferred_skill") == skill:
            boost += 0.2
        # 历史频次
        if skill in signal.user_history:
            boost += 0.05 * min(len(signal.user_history), 5)
        return min(1.0, base_score + boost)


# ────────────────────────── C-039 输入验证 ──────────────────────────


class InputValidator:
    """路由前输入清洗 + 验证。"""

    DANGEROUS = ["<script>", "javascript:", "DROP TABLE", "rm -rf"]

    def validate(self, query: str) -> Tuple[bool, str]:
        if not query or not query.strip():
            return False, "empty"
        if len(query) > 10000:
            return False, "too_long"
        for dangerous in self.DANGEROUS:
            if dangerous.lower() in query.lower():
                return False, f"dangerous_pattern: {dangerous}"
        return True, "ok"

    def sanitize(self, query: str) -> str:
        """基本清理(去除多余空白 + 危险标签)。"""
        for dangerous in self.DANGEROUS:
            query = query.replace(dangerous, "")
        return " ".join(query.split())


# ────────────────────────── C-040 性能统计 ──────────────────────────


@dataclass
class RoutingStats:
    total_routes: int = 0
    per_skill: Dict[str, Dict[str, int]] = field(default_factory=dict)
    total_latency_ms: float = 0.0

    def record(self, skill: str, latency_ms: float) -> None:
        self.total_routes += 1
        self.total_latency_ms += latency_ms
        if skill not in self.per_skill:
            self.per_skill[skill] = {"calls": 0, "total_latency_ms": 0.0}
        self.per_skill[skill]["calls"] += 1
        self.per_skill[skill]["total_latency_ms"] += latency_ms

    def avg_latency(self) -> float:
        return self.total_latency_ms / self.total_routes if self.total_routes > 0 else 0.0

    def per_skill_avg(self) -> Dict[str, float]:
        return {
            skill: (
                stats["total_latency_ms"] / stats["calls"]
                if stats["calls"] > 0 else 0.0
            )
            for skill, stats in self.per_skill.items()
        }