"""benchmarks.harness — 基线评测工具。

用法：
    python3 benchmarks/harness/runner.py --mode bare --model qwen3:8b
"""

# D5 前沿测试适配器
from benchmarks.harness.swe_bench_adapter import SWETask, SWEResult, SWEBenchAdapter
from benchmarks.harness.cross_repo import CrossRepoTask, CrossRepoResult, CrossRepoBenchmark
from benchmarks.harness.context_long import ContextLongConfig, ContextLongResult, ContextLongBenchmark
from benchmarks.harness.complex_decision import DecisionScenario, DecisionResult, ComplexDecisionBenchmark
from benchmarks.harness.cross_domain import CrossDomainTask, CrossDomainResult, CrossDomainBenchmark

# D6 人类盲评协议
from benchmarks.harness.eval_ui_schema import (
    DIMENSION_DEFINITIONS,
    DIFFICULTY_LEVELS,
    Rubric,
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

from benchmarks.harness.consistency import (
    RatingMatrix,
    KrippendorffAlpha,
    Disagreement,
    ConsistencyReport,
    ConsistencyChecker,
)

from benchmarks.harness.score_calibration import (
    CalibratedScore,
    AggregatedResult,
    ScoreCalibrator,
    normalize_scores,
)

from benchmarks.harness.monthly_l5 import (
    L5ReviewSession,
    MonthlyL5Report,
    TrendAnalysis,
    MonthlyL5Aggregator,
)
