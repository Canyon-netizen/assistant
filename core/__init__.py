"""core — 整体框架层：统一组装 + 接口契约 + 配置。

分层架构（详见 plans/01-战略路线/25-system-architecture.md）：
    L5 交互层   app/（PyWebView + FastAPI）
    L4 编排层   skills/router + agents/（Orchestrator/Gate）
    L3 能力层   skills/ + workflows/ + bridge/
    L2 支撑层   memory/ + db/+indexer/ + agents/context_budget
    L1 基座层   LLMClient + core/config + ~/.assistant 存储
    贯穿：保障（degradation/resources/telemetry/compliance）

用法：
    from core import build_context
    ctx = build_context()          # 按序组装全部组件
    ctx.ensure_initialized()
    ctx.health()

CLI 入口：
    python3 -m core status    # 显示状态
    python3 -m core health    # 健康检查
    python3 -m core diag      # 诊断信息
"""
from core.app import AppContext, build_context  # noqa: F401
from core.config import Config  # noqa: F401
from core.model_context import ModelContext, use_model_context, scoped_client  # noqa: F401
from core.lifecycle import (  # noqa: F401
    LifecycleManager,
    register_startup_hook,
    register_shutdown_hook,
    run_startup_hooks,
    run_shutdown_hooks,
)
from core.health import (  # noqa: F401
    HealthChecker,
    HealthStatus,
    get_checker,
    get_health_summary,
)
from core.diagnostics import (  # noqa: F401
    collect_diagnostics,
    export_diagnostics,
    get_system_info,
    get_config_snapshot,
)
