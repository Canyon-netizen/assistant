"""training — 反馈 → 训练池管道（G-011）。

子模块：
- pool: 底层训练池（add_sample, from_feedback, from_skill_outcome, stats, export_all）
- feedback_pool: 高级入池接口
- feedback_router: 反馈路由
"""
from training.pool import (  # noqa: F401
    POOL_DIR,
    add_sample,
    export_all,
    from_feedback,
    from_skill_outcome,
    stats,
)
from training.feedback_pool import (  # noqa: F401
    add_conversation_sample,
    add_rating_feedback,
    add_skill_feedback,
    get_pool_stats,
    export_pool,
)
from training.feedback_router import (  # noqa: F401
    route_feedback,
    route_skill_feedback,
)
