"""agents.advanced_intelligence — C10 高级智能 10 个模块 (C-091~C-100)。

包括:WebSearchFusion/PreferenceLearner/ABFramework/DecisionExplainer/
CausalReasoner/MetaLearner/UncertaintyQuantifier/AutoPromptGenerator/
CrossSessionLearner/WorkflowRecommender。

注意: AutoPromptGenerator 已移至 agents.designer.prompt_generator，
此处从 designer 导入以保持向后兼容。
"""
from __future__ import annotations

import json
import logging
import math
import random
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set

# AutoPromptGenerator 从 designer 导入 (复用实现)
from agents.designer.prompt_generator import AutoPromptGenerator, PromptTemplate

logger = logging.getLogger(__name__)


# ────────────────────────── C-091 WebSearchFusion ──────────────────────────


@dataclass
class SearchSource:
    name: str
    results: List["SearchResult"] = field(default_factory=list)


@dataclass
class SearchResult:
    title: str
    url: str
    snippet: str = ""
    score: float = 0.0
    source: str = ""


class WebSearchFusion:
    """多搜索引擎结果融合与去重。

    用法:
        fusion = WebSearchFusion()
        fusion.add_source(SearchSource(name="google", results=[...]))
        fusion.add_source(SearchSource(name="bing", results=[...]))
        deduped = fusion.dedup_by_url()
        fused = fusion.score_fusion(weights={"google": 0.6, "bing": 0.4})
    """

    def __init__(self) -> None:
        self._sources: List[SearchSource] = []

    def add_source(self, source: SearchSource) -> None:
        if not source.name:
            raise ValueError("source name cannot be empty")
        self._sources.append(source)

    def dedup_by_url(self) -> List[SearchResult]:
        """按 URL 去重,保留分数最高的。"""
        seen: Dict[str, SearchResult] = {}
        for src in self._sources:
            for r in src.results:
                url = r.url.strip().lower()
                if url and (url not in seen or r.score > seen[url].score):
                    seen[url] = r
        return list(seen.values())

    def dedup_by_title(self) -> List[SearchResult]:
        """按标题去重,保留分数最高的。"""
        seen: Dict[str, SearchResult] = {}
        for src in self._sources:
            for r in src.results:
                title = r.title.strip().lower()
                if title and (title not in seen or r.score > seen[title].score):
                    seen[title] = r
        return list(seen.values())

    def score_fusion(self, weights: Optional[Dict[str, float]] = None) -> List[SearchResult]:
        """加权融合,返回按综合分排序的结果。

        weights: source_name -> weight (默认等权重)。
        """
        if weights is None:
            weights = {src.name: 1.0 for src in self._sources}

        # 按 URL 去重
        deduped = self.dedup_by_url()

        # 计算综合分
        source_scores: Dict[str, Dict[str, float]] = {src.name: {} for src in self._sources}
        for src in self._sources:
            for r in src.results:
                key = r.url.strip().lower()
                if key:
                    source_scores[src.name][key] = r.score

        fused: List[SearchResult] = []
        total_weight = sum(weights.values())
        if total_weight <= 0:
            total_weight = 1.0

        for r in deduped:
            url = r.url.strip().lower()
            fused_score = 0.0
            for src_name, w in weights.items():
                s_scores = source_scores.get(src_name, {})
                score = s_scores.get(url, 0.0)
                fused_score += (w / total_weight) * score

            new_r = SearchResult(
                title=r.title,
                url=r.url,
                snippet=r.snippet,
                score=fused_score,
                source=r.source,
            )
            fused.append(new_r)

        # 按综合分降序
        fused.sort(key=lambda x: x.score, reverse=True)
        return fused


# ────────────────────────── C-092 PreferenceLearner ──────────────────────────


@dataclass
class PreferenceRecord:
    key: str
    value: str
    weight: float


class PreferenceLearner:
    """用户偏好学习与持久化。

    用法:
        learner = PreferenceLearner()
        learner.record_preference("theme", "dark", weight=1.0)
        learner.record_preference("theme", "light", weight=0.5)
        learner.get_preference("theme")  # -> "dark"
        learner.persist("prefs.json")
    """

    def __init__(self) -> None:
        self._preferences: Dict[str, List[PreferenceRecord]] = defaultdict(list)

    def record_preference(self, key: str, value: str, weight: float = 1.0) -> None:
        """记录偏好,key-value 对,权重可选。"""
        if not key:
            raise ValueError("key cannot be empty")
        if weight < 0:
            weight = 0.0
        self._preferences[key].append(PreferenceRecord(key=key, value=value, weight=weight))

    def get_preference(self, key: str) -> Optional[str]:
        """按权重投票返回最热门的 value。"""
        records = self._preferences.get(key, [])
        if not records:
            return None

        # 按 value 分组,汇总权重
        value_weights: Dict[str, float] = defaultdict(float)
        for r in records:
            value_weights[r.value] += r.weight

        if not value_weights:
            return None
        return max(value_weights, key=value_weights.get)

    def get_all_preferences(self, key: str) -> Dict[str, float]:
        """返回某 key 下所有 value 及权重。"""
        records = self._preferences.get(key, [])
        value_weights: Dict[str, float] = defaultdict(float)
        for r in records:
            value_weights[r.value] += r.weight
        return dict(value_weights)

    def persist(self, path: str) -> None:
        """持久化到 JSON。"""
        data = {
            key: [{"value": r.value, "weight": r.weight} for r in records]
            for key, records in self._preferences.items()
        }
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)

    def load(self, path: str) -> None:
        """从 JSON 加载。"""
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        self._preferences.clear()
        for key, records in data.items():
            for r in records:
                self._preferences[key].append(
                    PreferenceRecord(key=key, value=r["value"], weight=r.get("weight", 1.0))
                )


# ────────────────────────── C-093 ABFramework ──────────────────────────


@dataclass
class Experiment:
    name: str
    variants: Dict[str, float]  # name -> weight
    outcomes: Dict[str, List[bool]] = field(default_factory=lambda: defaultdict(list))


class ABFramework:
    """Per-task A/B 测试框架(与 designer.ab_testing 区分)。

    用法:
        exp = Experiment(name="prompt_v1_vs_v2", variants={"A": 0.5, "B": 0.5})
        framework = ABFramework()
        framework.create_experiment(exp)
        variant = framework.assign("user-1", "prompt_v1_vs_v2")
        # ... run task ...
        framework.record_outcome(variant, success=True)
        winner = framework.get_winner("prompt_v1_vs_v2", min_samples=10)
    """

    def __init__(self) -> None:
        self._experiments: Dict[str, Experiment] = {}
        self._assignments: Dict[str, Dict[str, str]] = defaultdict(dict)  # exp -> user -> variant

    def create_experiment(self, exp: Experiment) -> None:
        """创建实验。"""
        if not exp.name:
            raise ValueError("experiment name cannot be empty")
        if not exp.variants:
            raise ValueError("at least one variant required")
        total = sum(exp.variants.values())
        if total <= 0:
            raise ValueError("variant weights must be positive")
        self._experiments[exp.name] = exp

    def assign(self, user_id: str, experiment_name: str) -> str:
        """为用户分配 variant。"""
        exp = self._experiments.get(experiment_name)
        if exp is None:
            raise ValueError(f"experiment '{experiment_name}' not found")

        # 缓存分配
        if experiment_name in self._assignments and user_id in self._assignments[experiment_name]:
            return self._assignments[experiment_name][user_id]

        # 加权随机
        total = sum(exp.variants.values())
        r = random.uniform(0, total)
        cum = 0.0
        chosen = None
        for name, weight in exp.variants.items():
            cum += weight
            if r <= cum:
                chosen = name
                break
        if chosen is None:
            chosen = list(exp.variants.keys())[-1]

        self._assignments[experiment_name][user_id] = chosen
        return chosen

    def record_outcome(self, variant_name: str, success: bool, experiment_name: str = "") -> None:
        """记录实验结果。"""
        if experiment_name:
            exp = self._experiments.get(experiment_name)
        else:
            # 查找包含该 variant 的实验
            exp = None
            for e in self._experiments.values():
                if variant_name in e.variants:
                    exp = e
                    break
        if exp is None:
            return
        exp.outcomes[variant_name].append(success)

    def get_winner(self, experiment_name: str, min_samples: int = 30) -> Optional[str]:
        """返回胜出 variant(需要足够样本)。"""
        exp = self._experiments.get(experiment_name)
        if exp is None:
            return None

        best_name: Optional[str] = None
        best_rate = -1.0

        for name, outcomes in exp.outcomes.items():
            if len(outcomes) < min_samples:
                continue
            rate = sum(1 for o in outcomes if o) / len(outcomes)
            if rate > best_rate:
                best_rate = rate
                best_name = name

        return best_name

    def get_stats(self, experiment_name: str) -> Dict[str, Any]:
        """获取实验统计。"""
        exp = self._experiments.get(experiment_name, None)
        if exp is None:
            return {}
        return {
            name: {
                "samples": len(outcomes),
                "success_rate": sum(outcomes) / len(outcomes) if outcomes else 0.0,
            }
            for name, outcomes in exp.outcomes.items()
        }


# ────────────────────────── C-094 DecisionExplainer ──────────────────────────


class DecisionExplainer:
    """决策解释生成。

    用法:
        explainer = DecisionExplainer()
        explanation = explainer.explain(
            decision="推荐 X",
            factors=["用户喜欢 A", "B 更流行"],
            weights=[0.7, 0.3]
        )
    """

    def explain(self, decision: str, factors: List[str], weights: List[float]) -> str:
        """生成解释字符串。

        因 X (0.7) 和 Y (0.3)，所以 Z。
        """
        if not decision:
            raise ValueError("decision cannot be empty")
        if len(factors) != len(weights):
            raise ValueError("factors and weights must have same length")

        # 防御:过滤无效
        valid_pairs = [(f, w) for f, w in zip(factors, weights) if f]
        if not valid_pairs:
            return f"所以 {decision}。"

        parts = []
        for factor, weight in valid_pairs:
            # 归一化权重显示
            total = sum(w for _, w in valid_pairs)
            norm = weight / total if total > 0 else 0
            parts.append(f"{factor} ({norm:.1f})")

        joined = " 和 ".join(parts)
        return f"因 {joined}，所以 {decision}。"

    def explain_with_confidence(self, decision: str, factors: List[str], weights: List[float]) -> Dict[str, Any]:
        """带置信度的解释。"""
        explanation = self.explain(decision, factors, weights)
        total_weight = sum(weights) if weights else 1.0
        confidence = max(weights) / total_weight if total_weight > 0 else 0.0
        return {
            "explanation": explanation,
            "confidence": confidence,
            "factor_count": len(factors),
        }


# ────────────────────────── C-095 CausalReasoner ──────────────────────────


@dataclass
class CausalNode:
    id: str
    label: str = ""


@dataclass
class CausalEdge:
    source: str
    target: str
    weight: float = 1.0


@dataclass
class CausalGraph:
    nodes: Dict[str, CausalNode] = field(default_factory=dict)
    edges: List[CausalEdge] = field(default_factory=list)

    def add_node(self, id: str, label: str = "") -> None:
        self.nodes[id] = CausalNode(id=id, label=label or id)

    def add_edge(self, source: str, target: str, weight: float = 1.0) -> None:
        self.edges.append(CausalEdge(source=source, target=target, weight=weight))


class CausalReasoner:
    """简化因果推理。

    用法:
        reasoner = CausalReasoner()
        reasoner.add_causal_relation("X", "Z")
        reasoner.add_causal_relation("Y", "Z")
        confounders = reasoner.identify_confounders("X", "Z")
        effect = reasoner.estimate_effect("X", "Z", data)
    """

    def __init__(self) -> None:
        self._graphs: Dict[str, CausalGraph] = {}
        self._current_graph: Optional[CausalGraph] = None

    def create_graph(self, name: str = "default") -> CausalGraph:
        """创建因果图。"""
        graph = CausalGraph()
        self._graphs[name] = graph
        self._current_graph = graph
        return graph

    def set_current_graph(self, name: str) -> bool:
        """设置当前图。"""
        if name in self._graphs:
            self._current_graph = self._graphs[name]
            return True
        return False

    def add_causal_relation(self, x: str, y: str, weight: float = 1.0) -> None:
        """添加因果边 x -> y。"""
        graph = self._current_graph
        if graph is None:
            graph = self.create_graph()
        graph.add_node(x)
        graph.add_node(y)
        graph.add_edge(x, y, weight)

    def identify_confounders(self, x: str, y: str) -> List[str]:
        """识别 x 和 y 的共同原因(混杂因素)。"""
        graph = self._current_graph
        if graph is None:
            return []

        # 找所有指向 x 和 y 的节点
        parents_x: Set[str] = set()
        parents_y: Set[str] = set()

        for edge in graph.edges:
            if edge.target == x:
                parents_x.add(edge.source)
            if edge.target == y:
                parents_y.add(edge.source)

        # 共同父母即为混杂因素
        confounders = parents_x & parents_y
        return list(confounders)

    def estimate_effect(self, x: str, y: str, data: List[Dict[str, Any]]) -> float:
        """简化因果效应估计。

        基于数据中 x 与 y 的关联强度。
        data: [{"x": 0/1, "y": 0/1, ...}, ...]
        """
        if not data:
            return 0.0

        # 简化:计算 x=1 时 y=1 的比例 - x=0 时 y=1 的比例
        x1_y1 = sum(1 for d in data if d.get("x") == 1 and d.get("y") == 1)
        x1_total = sum(1 for d in data if d.get("x") == 1)
        x0_y1 = sum(1 for d in data if d.get("x") == 0 and d.get("y") == 1)
        x0_total = sum(1 for d in data if d.get("x") == 0)

        p_y1_given_x1 = x1_y1 / x1_total if x1_total > 0 else 0.0
        p_y1_given_x0 = x0_y1 / x0_total if x0_total > 0 else 0.0

        return p_y1_given_x1 - p_y1_given_x0


# ────────────────────────── C-096 MetaLearner ──────────────────────────


@dataclass
class TaskRecord:
    signature: str
    strategy: str
    success: bool
    timestamp: float = field(default_factory=time.time)


class MetaLearner:
    """元学习:从任务历史中学习最优策略。

    用法:
        meta = MetaLearner()
        meta.learn_from_task("arxiv-search-q1", "cot", success=True)
        meta.learn_from_task("arxiv-search-q1", "react", success=False)
        strategy = meta.recommend_strategy("arxiv-search-q1")
    """

    def __init__(self) -> None:
        self._history: List[TaskRecord] = []

    def learn_from_task(self, task_signature: str, strategy: str, success: bool) -> None:
        """记录任务执行结果。"""
        if not task_signature or not strategy:
            return
        self._history.append(TaskRecord(
            signature=task_signature,
            strategy=strategy,
            success=success,
        ))

    def recommend_strategy(self, task_signature: str) -> Optional[str]:
        """基于历史成功率推荐最优策略。"""
        # 过滤该任务的历史
        relevant = [r for r in self._history if r.signature == task_signature]
        if not relevant:
            return None

        # 按策略分组计算成功率
        strategy_success: Dict[str, List[bool]] = defaultdict(list)
        for r in relevant:
            strategy_success[r.strategy].append(r.success)

        if not strategy_success:
            return None

        best_strategy: Optional[str] = None
        best_rate = -1.0

        for strategy, outcomes in strategy_success.items():
            if not outcomes:
                continue
            rate = sum(1 for o in outcomes if o) / len(outcomes)
            if rate > best_rate:
                best_rate = rate
                best_strategy = strategy

        return best_strategy

    def get_strategy_stats(self, task_signature: str) -> Dict[str, Dict[str, Any]]:
        """获取某任务各策略的统计。"""
        relevant = [r for r in self._history if r.signature == task_signature]
        strategy_success: Dict[str, List[bool]] = defaultdict(list)
        for r in relevant:
            strategy_success[r.strategy].append(r.success)

        result = {}
        for strategy, outcomes in strategy_success.items():
            result[strategy] = {
                "attempts": len(outcomes),
                "success_rate": sum(outcomes) / len(outcomes) if outcomes else 0.0,
            }
        return result


# ────────────────────────── C-097 UncertaintyQuantifier ──────────────────────────


@dataclass
class UncertaintyReport:
    variance: float
    entropy: float
    calibration_error: float
    confidence_mean: float
    confidence_std: float


class UncertaintyQuantifier:
    """不确定性量化:模型多次自评置信度的聚合。

    用法:
        quantifier = UncertaintyQuantifier()
        report = quantifier.compute([0.9, 0.8, 0.7, 0.85, 0.75])
    """

    def compute(self, confidences: List[float]) -> UncertaintyReport:
        """计算不确定性指标。"""
        if not confidences:
            return UncertaintyReport(
                variance=0.0, entropy=0.0, calibration_error=0.0,
                confidence_mean=0.0, confidence_std=0.0,
            )

        # 防御:过滤无效值
        valid = [c for c in confidences if 0.0 <= c <= 1.0]
        if not valid:
            return UncertaintyReport(
                variance=0.0, entropy=0.0, calibration_error=0.0,
                confidence_mean=0.0, confidence_std=0.0,
            )

        n = len(valid)
        mean_c = sum(valid) / n

        # 方差
        variance = sum((c - mean_c) ** 2 for c in valid) / n

        # 熵 (离散化 10 桶)
        bins = [0] * 10
        for c in valid:
            idx = min(9, int(c * 10))
            bins[idx] += 1
        entropy = 0.0
        for count in bins:
            if count > 0:
                p = count / n
                entropy -= p * math.log2(p)

        # 校准误差 (简化:假设正确率=均值)
        # 校准误差 = |confidence - actual|，这里用 confidence 方差近似
        calibration_error = math.sqrt(variance)

        # 标准差
        confidence_std = math.sqrt(variance)

        return UncertaintyReport(
            variance=variance,
            entropy=entropy,
            calibration_error=calibration_error,
            confidence_mean=mean_c,
            confidence_std=confidence_std,
        )

    def is_uncertain(self, report: UncertaintyReport, threshold: float = 0.3) -> bool:
        """判断是否高不确定性。"""
        return report.variance > threshold or report.entropy > 2.0


# ────────────────────────── C-099 CrossSessionLearner ──────────────────────────


@dataclass
class Action:
    session_id: str
    action_type: str
    outcome: str
    timestamp: float = field(default_factory=time.time)
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        """转换为字典，用于持久化。"""
        return {
            "session_id": self.session_id,
            "action_type": self.action_type,
            "outcome": self.outcome,
            "timestamp": self.timestamp,
            "metadata": self.metadata,
        }


class CrossSessionLearner:
    """跨会话学习:记录和检索历史行为。

    用法:
        learner = CrossSessionLearner()
        learner.record("session-1", "search", "success")
        actions = learner.get_session_similar_actions("session-1", k=3)

        # 或接入 memory store 进行持久化
        from memory.manager import MemoryManager
        mem = MemoryManager("./memory_store", "default")
        learner = CrossSessionLearner(memory_store=mem)
        learner.record("session-1", "search", "success")  # 也会写入 memory store
    """

    def __init__(self, memory_store: Optional[Any] = None) -> None:
        self._actions: List[Action] = []
        self._session_actions: Dict[str, List[Action]] = defaultdict(list)
        self._memory_store = memory_store

    def record(self, session_id: str, action: str, outcome: str, **metadata: Any) -> None:
        """记录动作。

        如果传入 memory_store，会同时写入短期记忆。
        """
        if not session_id or not action:
            return
        act = Action(
            session_id=session_id,
            action_type=action,
            outcome=outcome,
            metadata=dict(metadata),
        )
        self._actions.append(act)
        self._session_actions[session_id].append(act)

        # 持久化到 memory store
        if self._memory_store is not None:
            try:
                # 优先尝试 add_short_term 方法
                if hasattr(self._memory_store, "add_short_term"):
                    self._memory_store.add_short_term(
                        act.to_dict(),
                        tags=["action", f"session:{session_id}"]
                    )
                # 回退到 short.set
                elif hasattr(self._memory_store, "short"):
                    key = f"action:{session_id}:{act.timestamp}"
                    self._memory_store.short.set(key, act.to_dict())
            except Exception as e:
                logger.debug(f"[CrossSessionLearner] 写入 memory store 失败: {e}")

    def get_session_actions(self, session_id: str) -> List[Action]:
        """获取某 session 的所有动作。"""
        return list(self._session_actions.get(session_id, []))

    def get_session_similar_actions(self, session_id: str, k: int = 5) -> List[Action]:
        """获取与当前 session 相似的历史动作(跨 session)。

        优先使用 memory_store.search 返回结果（如果可用）。
        否则使用内存实现。
        """
        # 优先用 memory store 搜索
        if self._memory_store is not None and hasattr(self._memory_store, "search"):
            try:
                # 构建查询：使用 session_id 作为查询关键词
                query = f"session:{session_id} action"
                results = self._memory_store.search(query, top_k=k)
                if results:
                    # 将搜索结果转换回 Action 对象
                    actions: List[Action] = []
                    for r in results:
                        content = r.get("content", {})
                        if isinstance(content, dict):
                            try:
                                act = Action(
                                    session_id=content.get("session_id", session_id),
                                    action_type=content.get("action_type", ""),
                                    outcome=content.get("outcome", ""),
                                    timestamp=content.get("timestamp", time.time()),
                                    metadata=content.get("metadata", {}),
                                )
                                actions.append(act)
                            except Exception as _exc:
                                logger.debug("Skipped item after error in agents/advanced_intelligence.py:733: %s", _exc)
                                continue
                    if actions:
                        return actions[:k]
            except Exception as e:
                logger.debug(f"[CrossSessionLearner] memory store 搜索失败: {e}")

        # 回退到内存实现
        current = set(a.action_type for a in self._session_actions.get(session_id, []))
        if not current:
            return []

        # 找其他 session 中有相似动作的
        scored: List[tuple] = []
        for other_session, actions in self._session_actions.items():
            if other_session == session_id:
                continue
            other_types = set(a.action_type for a in actions)
            # Jaccard 相似度
            if not current or not other_types:
                continue
            intersection = len(current & other_types)
            union = len(current | other_types)
            score = intersection / union if union > 0 else 0.0
            if score > 0:
                scored.append((score, actions))

        # 排序返回 top-k
        scored.sort(key=lambda x: -x[0])
        result: List[Action] = []
        for _, actions in scored[:k]:
            result.extend(actions)
        return result[:k]

    def get_action_frequency(self) -> Dict[str, int]:
        """获取各动作类型的频率。"""
        return dict(Counter(a.action_type for a in self._actions))

    def clear_session(self, session_id: str) -> None:
        """清除某 session 的记录。"""
        self._session_actions.pop(session_id, None)
        self._actions = [a for a in self._actions if a.session_id != session_id]


# ────────────────────────── C-100 WorkflowRecommender ──────────────────────────


@dataclass
class WorkflowRecommendation:
    workflow_name: str
    score: float
    reason: str


class WorkflowRecommender:
    """工作流推荐:基于任务和历史使用模式推荐工作流。

    用法:
        recommender = WorkflowRecommender()
        recommender.record_usage("search-paper", "arxiv_daily")
        recs = recommender.recommend("查找最新论文", ["arxiv_daily", "citation_network", "github_search"])
    """

    def __init__(self) -> None:
        self._keyword_workflow: Dict[str, List[str]] = defaultdict(list)  # keyword -> workflows
        self._workflow_usage: Dict[str, int] = defaultdict(int)  # workflow -> count

    def register_keyword(self, keyword: str, workflow: str) -> None:
        """注册关键词与工作流的关联。"""
        if not keyword or not workflow:
            return
        self._keyword_workflow[keyword.lower()].append(workflow)

    def record_usage(self, task: str, workflow: str) -> None:
        """记录工作流使用。"""
        if not task or not workflow:
            return
        # 提取关键词
        keywords = task.lower().split()
        for kw in keywords:
            if kw not in self._keyword_workflow[workflow]:
                self._keyword_workflow[kw].append(workflow)
        self._workflow_usage[workflow] += 1

    def recommend(self, task: str, available_workflows: List[str]) -> List[WorkflowRecommendation]:
        """基于任务关键词 + 历史使用推荐工作流。"""
        if not task or not available_workflows:
            return []

        task_lower = task.lower()
        scores: Dict[str, float] = {w: 0.0 for w in available_workflows}

        # 关键词匹配得分
        for keyword, workflows in self._keyword_workflow.items():
            if keyword in task_lower:
                for wf in workflows:
                    if wf in scores:
                        scores[wf] += 1.0

        # 历史使用加权
        total_usage = sum(self._workflow_usage.values())
        if total_usage > 0:
            for wf in available_workflows:
                scores[wf] += (self._workflow_usage[wf] / total_usage) * 0.5

        # 构建推荐
        recs = []
        for wf in available_workflows:
            score = scores.get(wf, 0.0)
            if score > 0:
                reason = f"关键词匹配 + 历史使用 {self._workflow_usage.get(wf, 0)} 次"
                recs.append(WorkflowRecommendation(
                    workflow_name=wf,
                    score=score,
                    reason=reason,
                ))

        # 排序
        recs.sort(key=lambda x: -x.score)
        return recs

    def get_popular_workflows(self, top_k: int = 5) -> List[tuple]:
        """获取最热门的工作流。"""
        sorted_workflows = sorted(
            self._workflow_usage.items(), key=lambda x: -x[1]
        )
        return sorted_workflows[:top_k]
