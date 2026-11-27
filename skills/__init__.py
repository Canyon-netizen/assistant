"""skills — 科研助手技能库。

按 `plans/commits/C-Agents核心/C4-技能路由/` 规格组织：
- semantic: 语义路由（C-031）
- executor: 多 skill 链式组合（C-032）
- c4_phase: 依赖图 / 反馈学习 / 描述优化 / 路由可解释 /
            多 LLM 路由 / 上下文感知 / 输入校验 / 性能统计（C-033~C-040）
- B3 数据场景 skills: sqlite_query, sqlite_schema, postgres_query, postgres_inspect,
  mysql_query, mysql_schema, duckdb_query, duckdb_export, parquet_ops, parquet_meta
"""
from .router_registry import SkillRouterRegistry, get_router_registry, init_router_registry
from .semantic import SemanticRouter
from .executor import ChainExecutor, ChainStep, ChainResult
from .router_extensions import (
    # C-033 依赖图
    CircularDependencyError, SkillSpec, SkillDependencyGraph,
    # C-034 反馈学习
    FeedbackRecord, RoutingFeedbackLearner,
    # C-035 描述优化
    FailureSample, DescriptionOptimizer,
    # C-036 路由可解释
    RoutingExplainer,
    # C-037 多 LLM 路由
    RouterStrategy, LLMRouterVote, MultiLLMRouter,
    # C-038 上下文感知
    SessionCall, ContextAwareRouter,
    # C-039 输入校验
    ValidationLevel, ValidationResult, InputValidator,
    # C-040 性能统计
    RouteStats, RoutingStats,
)

# B3 数据场景 skills
from . import sqlite_query
from . import sqlite_schema
from . import postgres_query
from . import postgres_inspect
from . import mysql_query
from . import mysql_schema
from . import duckdb_query
from . import duckdb_export
from . import parquet_ops
from . import parquet_meta

# B4 编程 skills
from . import git_log
from . import git_diff
from . import regex_test
from . import json_format
from . import yaml_format
from . import toml_format
from . import diff_apply
from . import lint_runner
from . import test_runner
from . import code_metrics
from core.report_compose import compose_report
from .arxiv_lookup import fetch_by_id, search_title, semantic_candidates

__all__ = [
    "SkillRouterRegistry", "get_router_registry", "init_router_registry",
    "compose_report",
    "fetch_by_id", "search_title", "semantic_candidates",
    # C-031
    "SemanticRouter",
    # C-032
    "ChainExecutor", "ChainStep", "ChainResult",
    # C-033
    "CircularDependencyError", "SkillSpec", "SkillDependencyGraph",
    # C-034
    "FeedbackRecord", "RoutingFeedbackLearner",
    # C-035
    "FailureSample", "DescriptionOptimizer",
    # C-036
    "RoutingExplainer",
    # C-037
    "RouterStrategy", "LLMRouterVote", "MultiLLMRouter",
    # C-038
    "SessionCall", "ContextAwareRouter",
    # C-039
    "ValidationLevel", "ValidationResult", "InputValidator",
    # C-040
    "RouteStats", "RoutingStats",
    # B3 数据 skills
    "sqlite_query", "sqlite_schema", "postgres_query", "postgres_inspect",
    "mysql_query", "mysql_schema", "duckdb_query", "duckdb_export",
    "parquet_ops", "parquet_meta",
]
