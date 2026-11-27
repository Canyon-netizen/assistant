"""agents.designer — C5 设计反馈子模块库。

按 `plans/commits/C-Agents核心/C5-设计反馈/C-04x-1-*.md` 规格实现，
每个子模块专注于一个独立的设计/反馈能力，供 orchestrator 或上层
DesignerAgent 组合使用。

子模块：
- voting: 多 LLM 投票（C-041）
- prompt_generator: 任务特化 prompt（C-042）
- confidence: 置信度校准（C-043）
- schema: JSON Schema 校验（C-044）
- streaming: 流式 LLM 输出（C-045）
- cot_prompt: CoT prompt 构建（C-046）
- ab_testing: A/B 测试（C-047）
- feedback_aggregator: 多源反馈聚合（C-048）
- fail_safe: 失败兜底（C-049）
- history_cache: 历史缓存（C-050）
- generation: 当前模型生成的原始 JSON 与交付一致性约束（C-041-3）

设计原则：
1. **纯算法与适配器**：算法模块无网络；generation 明确依赖注入的模型，CI 用软件替身
2. **可注入**：依赖通过构造参数传入（fake LLM / mock store 等）
3. **可序列化**：核心 dataclass 提供 to_dict()
4. **优雅降级**：异常被吞掉并返回中性值，不让主流程崩
5. **防御性输入**：所有参数 clamp 到合法范围，校验在 __init__ 完成
"""
from .voting import (
    VoteResult,
    VotingStrategy,
    MultiLLMVoter,
)
from .prompt_generator import (
    TaskType,
    PromptConfig,
    PromptGenerator,
    PromptTemplate,
    AutoPromptGenerator,
)
from .confidence import (
    CalibrationRecord,
    CalibrationStats,
    ConfidenceCalibrator,
)
from .schema import (
    ValidationResult,
    SchemaField,
    Schema,
    SchemaValidator,
)
from .streaming import (
    StreamChunk,
    StreamingLLM,
)
from .cot_prompt import (
    CoTStyle,
    CoTPromptResult,
    CoTPromptBuilder,
    COT_EXAMPLES,
)
from .ab_testing import (
    AllocationStrategy,
    Variant,
    ABTestResult,
    ABTester,
)
from .feedback_aggregator import (
    FeedbackSource,
    FeedbackRecord,
    AggregatedFeedback,
    FeedbackAggregator,
)
from .fail_safe import (
    FailLevel,
    FailSafeAction,
    FailEvent,
    FailSafe,
)
from .history_cache import (
    CacheEntry,
    HistoryCache,
)

__all__ = [
    # voting (C-041)
    "VoteResult",
    "VotingStrategy",
    "MultiLLMVoter",
    # prompt_generator (C-042)
    "TaskType",
    "PromptConfig",
    "PromptGenerator",
    "PromptTemplate",  # C-098 复用
    "AutoPromptGenerator",  # C-098 复用
    # confidence (C-043)
    "CalibrationRecord",
    "CalibrationStats",
    "ConfidenceCalibrator",
    # schema (C-044)
    "ValidationResult",
    "SchemaField",
    "Schema",
    "SchemaValidator",
    # streaming (C-045)
    "StreamChunk",
    "StreamingLLM",
    # cot_prompt (C-046)
    "CoTStyle",
    "CoTPromptResult",
    "CoTPromptBuilder",
    "COT_EXAMPLES",
    # ab_testing (C-047)
    "AllocationStrategy",
    "Variant",
    "ABTestResult",
    "ABTester",
    # feedback_aggregator (C-048)
    "FeedbackSource",
    "FeedbackRecord",
    "AggregatedFeedback",
    "FeedbackAggregator",
    # fail_safe (C-049)
    "FailLevel",
    "FailSafeAction",
    "FailEvent",
    "FailSafe",
    # history_cache (C-050)
    "CacheEntry",
    "HistoryCache",
]
from .generation import generate_proposals, validate_proposals, parse_model_json, ValidatedModelClient
__all__ += ["generate_proposals", "validate_proposals", "parse_model_json", "ValidatedModelClient"]
