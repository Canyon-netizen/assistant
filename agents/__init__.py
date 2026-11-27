"""Agents framework — multi-agent orchestration components.

参考 dpr astro-src/lib/agents/{designer,feedback,modifier,gate,paper-compiler}.ts
但用 Python 重新实现，避免 TS/JS 跨语言。

MVP 模块：
- gate.py: Gate 决策（纯规则，无需 LLM）
- fact_checker.py: 验证引用 + 数字一致性（正则 + 模板）
- orchestrator.py: 串联 designer/feedback/gate/fact-checker

C3 事实核查库（plans/commits/C-Agents核心/C3-事实核查/）：
- scorer / citation_graph / number_checker / consistency_checker
- hallucination_detector / calibration / explainer
- threshold_config / false_positive_controller / online_learner

C10 高级智能库（plans/commits/C-Agents核心/C10-高级智能/）：
- WebSearchFusion / PreferenceLearner / ABFramework
- DecisionExplainer / CausalReasoner / MetaLearner
- UncertaintyQuantifier / AutoPromptGenerator / CrossSessionLearner / WorkflowRecommender
"""
from .gate import Gate, GateDecision, GatePolicy, GateResult
from .fact_checker import FactChecker, FactCheckResult, FactIssue, SourceClaimReviewer, SourceReviewResult
from .reproduction_checker import ReproductionChecker
from .orchestrator import (
    Orchestrator, OrchestratorResult,
    Agent, DesignerAgent, FeedbackAgent,
    Proposal, Feedback,
)

# C3 事实核查库
from .citation_graph import CitationNode, CitationEdge, CitationGraph, CitationMetadata, CitationIdentityVerifier
from .number_checker import NumberFact, NumberCheckResult, NumberChecker
from .consistency_checker import (
    FactStatement, Inconsistency, FactStore, ConsistencyChecker,
)
from .explainer import ReasonStep, CheckExplanation, CheckExplainer
from .false_positive_controller import (
    DetectionOutcome, FPRReport, FalsePositiveController,
)
from .hallucination_detector import (
    HallucinationAlert, HallucinationReport, HallucinationDetector,
)
from .online_learner import (
    FeedbackEntry, LearningResult, FeedbackStore, OnlineLearner,
)
from .threshold_config import (
    ThresholdConfig, ThresholdManager,
)

# C10 高级智能库
from .advanced_intelligence import (
    # C-091
    SearchSource, SearchResult, WebSearchFusion,
    # C-092
    PreferenceRecord, PreferenceLearner,
    # C-093
    Experiment, ABFramework,
    # C-094
    DecisionExplainer,
    # C-095
    CausalNode, CausalEdge, CausalGraph, CausalReasoner,
    # C-096
    TaskRecord, MetaLearner,
    # C-097
    UncertaintyReport, UncertaintyQuantifier,
    # C-098
    PromptTemplate, AutoPromptGenerator,
    # C-099
    Action, CrossSessionLearner,
    # C-100
    WorkflowRecommendation, WorkflowRecommender,
)

__all__ = [
    "ReproductionChecker",
    # MVP
    "Gate", "GateDecision", "GatePolicy", "GateResult",
    "FactChecker", "FactCheckResult", "FactIssue", "SourceClaimReviewer", "SourceReviewResult",
    "Orchestrator", "OrchestratorResult",
    "Agent", "DesignerAgent", "FeedbackAgent",
    "Proposal", "Feedback",
    # C3 事实核查
    "CitationNode", "CitationEdge", "CitationGraph",
    "CitationMetadata", "CitationIdentityVerifier",
    "NumberFact", "NumberCheckResult", "NumberChecker",
    "FactStatement", "Inconsistency", "FactStore", "ConsistencyChecker",
    "ReasonStep", "CheckExplanation", "CheckExplainer",
    "DetectionOutcome", "FPRReport", "FalsePositiveController",
    "HallucinationAlert", "HallucinationReport", "HallucinationDetector",
    "FeedbackEntry", "LearningResult", "FeedbackStore", "OnlineLearner",
    "ThresholdConfig", "ThresholdManager",
    # C10 高级智能
    "SearchSource", "SearchResult", "WebSearchFusion",
    "PreferenceRecord", "PreferenceLearner",
    "Experiment", "ABFramework",
    "DecisionExplainer",
    "CausalNode", "CausalEdge", "CausalGraph", "CausalReasoner",
    "TaskRecord", "MetaLearner",
    "UncertaintyReport", "UncertaintyQuantifier",
    "PromptTemplate", "AutoPromptGenerator",
    "Action", "CrossSessionLearner",
    "WorkflowRecommendation", "WorkflowRecommender",
]
