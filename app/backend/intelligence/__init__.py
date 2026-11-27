"""高级智能（C-091~C-100）模块聚合导出。

用法::

    from app.backend.intelligence import SearchFusion, PreferenceLearner, ...

本目录聚合 10 个高级智能子模块，提供 sync/async 双入口 + 异常隔离 + trace 导出。
"""

from .intelligence import (
    # C-091
    SearchResult,
    SearchFusion,
    # C-092
    PreferenceSignal,
    UserPreferences,
    PreferenceLearner,
    # C-093
    ABExperiment,
    MetricObservation,
    ABFramework,
    # C-094
    DecisionFactor,
    DecisionExplanation,
    DecisionExplainer,
    # C-095
    CausalHypothesis,
    CounterfactualResult,
    CausalReasoner,
    # C-096
    Task,
    MetaKnowledge,
    AdaptationResult,
    MetaLearner,
    # C-097
    UncertaintyEstimate,
    EnsemblePrediction,
    UncertaintyQuantifier,
    # C-098
    PromptCandidate,
    PromptExperiment,
    PromptEvolution,
    AutoPromptOptimizer,
    # C-099
    SessionSummary,
    KnowledgeSnippet,
    CrossSessionMemory,
    CrossSessionLearner,
    # C-100
    WorkflowStep,
    Workflow,
    WorkflowRecommendation,
    WorkflowRecommender,
    # 通用
    afuse,
    export_trace,
)

__all__ = [
    "SearchResult",
    "SearchFusion",
    "PreferenceSignal",
    "UserPreferences",
    "PreferenceLearner",
    "ABExperiment",
    "MetricObservation",
    "ABFramework",
    "DecisionFactor",
    "DecisionExplanation",
    "DecisionExplainer",
    "CausalHypothesis",
    "CounterfactualResult",
    "CausalReasoner",
    "Task",
    "MetaKnowledge",
    "AdaptationResult",
    "MetaLearner",
    "UncertaintyEstimate",
    "EnsemblePrediction",
    "UncertaintyQuantifier",
    "PromptCandidate",
    "PromptExperiment",
    "PromptEvolution",
    "AutoPromptOptimizer",
    "SessionSummary",
    "KnowledgeSnippet",
    "CrossSessionMemory",
    "CrossSessionLearner",
    "WorkflowStep",
    "Workflow",
    "WorkflowRecommendation",
    "WorkflowRecommender",
    "afuse",
    "export_trace",
]