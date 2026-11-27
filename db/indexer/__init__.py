"""db.indexer - 检索层模块（G2）。

包含：
- embedding_selector: embedding 模型选型
- paper_schema: SQLite schema
- incremental: 增量索引
- context_budget: 上下文预算
"""
from db.indexer.embedding_selector import (
    select_embedding_model,
    get_embedding_config,
    list_available_models,
    get_default_model,
    EMBEDDING_CONFIGS,
)
from db.indexer.paper_schema import (
    get_schema_sql,
    init_db,
    create_connection,
)
from db.indexer.incremental import (
    incremental_index,
    rebuild_index,
    index_single_pdf,
)
from db.indexer.context_budget import (
    RetrievalBudget,
    ContextBudget,
    count_tokens,
    fit_retrieved_chunks,
)

__all__ = [
    "select_embedding_model",
    "get_embedding_config",
    "list_available_models",
    "get_default_model",
    "EMBEDDING_CONFIGS",
    "get_schema_sql",
    "init_db",
    "create_connection",
    "incremental_index",
    "rebuild_index",
    "index_single_pdf",
    "RetrievalBudget",
    "ContextBudget",
    "count_tokens",
    "fit_retrieved_chunks",
]
