"""app.backend.server — 桌面 app 后端（FastAPI）。

职责：
- 把已完成的前端 spec（A1 界面 / A2 启动体验 / A3 设置面板）需要的端点接起来
- serve 前端静态文件（index.html / splash.html / welcome.html / components / js）
- 各功能模块自带 register_*_routes(app)，由本文件统一组装

启动方式：
    python -m app.backend.server     # 开发模式（端口 7860）
    python -m app.app                # 由 app.app 包装 → 弹 PyWebView 窗口

设计约定：
- 每个功能模块（config / health / llm / logging / update）自己声明路由，
  本文件只做组装，不吞业务逻辑。
- 所有注册都容错：某个模块坏了不影响 app 起来（降级优先）。
"""
from __future__ import annotations

from app.backend.config import _safe_client_error

import asyncio
import logging
import os
import re
import sys
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from core.paths import ensure_data_root

logger = logging.getLogger(__name__)

# 让"从项目根 import"成立
APP_ROOT = Path(__file__).resolve().parents[2]
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

_DANGEROUS_SKILLS = frozenset({
    "diff_apply",
    "test_runner",
    "lint_runner",
    "latex_compile",
    "python_sandbox",
    "code_reproduce",
    "benchmark_runner",
})


def _close_initialized_agent_pools() -> None:
    """在服务退出时安全关闭已初始化的 CLI 常驻进程池，不触发未加载模块的导入。"""
    for mod_name in ("core.codex_app_server", "core.minimax_acp"):
        mod = sys.modules.get(mod_name)
        if mod is None:
            continue
        pool = getattr(mod, "_POOL", None)
        if pool is None:
            continue
        close_fn = getattr(pool, "close", None)
        if not callable(close_fn):
            continue
        if hasattr(pool, "_workers"):
            has_live = (
                bool(getattr(pool, "_workers", None))
                or bool(getattr(pool, "_idle", None))
                or bool(getattr(pool, "_starting", 0))
            )
            if not has_live:
                continue
        try:
            close_fn()
        except Exception as exc:
            logger.warning("关闭 %s 进程池失败（不影响关服）: %s", mod_name, exc)


def _graceful_self_terminate(delay: float = 0.2, fallback_timeout: float = 5.0) -> None:
    """优雅退出当前进程：先向自身发 SIGTERM 走 lifespan 清理，超时后 os._exit(0) 兜底。"""
    import signal

    if delay > 0:
        time.sleep(delay)
    try:
        os.kill(os.getpid(), signal.SIGTERM)
    except (OSError, AttributeError):
        os._exit(0)
        return
    if fallback_timeout > 0:
        time.sleep(fallback_timeout)
    os._exit(0)


# ────────────────────────── 设置存取（对接 config.py） ──────────────────────────


def _settings_as_flat_dict() -> Dict[str, Any]:
    """把 config 的分组模型摊平成前端用的扁平 dict，**密钥是明文**。

    ⚠ 只给**内部逻辑**用（register_llm_routes / register_update_routes 的
      state_getter、locale 推断）。**绝不能**直接拿去当 HTTP 响应体返回 ——
      那会把 API Key 明文交给任何能访问本机端口的进程/网页。
      要发响应请用 ``_settings_for_response()``。

    这个区分是踩出来的：一开始图省事把打码直接加在这个函数里，
    结果 LLM 连通性探测通过 state_getter 拿到的是 ``***``，
    于是所有云端 provider 一律 401，状态栏永远显示"没探测到任何可用通道"，
    而实际对话是通的 —— 假警报比没修更糟。
    同一份数据，取出「给机器用」和「给人看」必须是两个出口。
    """
    from app.backend import config as cfg_mod

    cfg = cfg_mod.config
    flat: Dict[str, Any] = {}

    for k, v in _as_dict(cfg.general).items():
        flat[k] = v
    for k, v in _as_dict(cfg.llm).items():
        flat[k] = v

    # 兼容前端使用的别名
    flat.setdefault("llm_base_url", flat.get("llm_base_url", ""))
    return flat


def _settings_for_response() -> Dict[str, Any]:
    """给前端 /settings 的响应体，API Key 已打码。"""
    from app.backend import config as cfg_mod

    return cfg_mod.mask_secrets(_settings_as_flat_dict())


def _apply_flat_settings(payload: Dict[str, Any]) -> int:
    """把扁平 dict 写回 config 的分组模型，返回写入的键数。

    打码值（``***``）一律跳过：它代表「沿用已存的 Key」，
    不是「把 Key 改成 ***」。前端只在用户真的填了输入框时才下发 llm_api_key，
    但别的客户端未必这么守规矩，写入侧不能假设。
    """
    from app.backend import config as cfg_mod

    return cfg_mod.apply_flat_updates(payload)



def _as_dict(model: Any) -> Dict[str, Any]:
    """兼容 pydantic v1/v2 / dataclass 配置模型。"""
    if hasattr(model, "model_dump"):
        return model.model_dump()
    if hasattr(model, "dict"):
        return model.dict()
    import dataclasses
    if dataclasses.is_dataclass(model):
        return dataclasses.asdict(model)
    return dict(model)


# ────────────────────────── 声明式模块清单 & 路由完整性 & 全局异常处理 ──────────────────────────


@dataclass(frozen=True)
class ModuleSpec:
    """声明式后端模块注册规范。

    ``priority`` 越小越先注册（同 priority 保持声明顺序）。
    带贪婪通配路径的模块（如 ``library`` 的 ``/api/papers/{paper_id:path}``）
    必须设置高 priority（如 900），确保静态/子路径路由永不被遮蔽。
    每个模块必须归属到六大标准领域之一（``execution`` / ``tasks`` / ``assets`` /
    ``knowledge`` / ``workspace`` / ``platform``）并声明唯一能力标识。
    """

    name: str
    module: str
    register_fn: str
    priority: int = 100
    pass_settings: bool = False
    kwargs: Tuple[Tuple[str, Any], ...] = ()
    domain: str = "platform"
    capabilities: Tuple[str, ...] = ()


MODULE_SPECS: Tuple[ModuleSpec, ...] = (
    # ── 1. Platform 基础设施域 ──
    ModuleSpec("config", "app.backend.config", "register_config_routes", priority=10,
               domain="platform", capabilities=("platform.config",)),
    ModuleSpec("profile", "app.backend.profile", "register_profile_routes", priority=10,
               domain="platform", capabilities=("platform.profiles",)),
    ModuleSpec("llm", "app.backend.llm", "register_llm_routes", priority=10, pass_settings=True,
               domain="platform", capabilities=("platform.llm_status",)),
    ModuleSpec("openai_auth", "app.backend.openai_auth_api", "register_openai_auth_routes", priority=20,
               domain="platform", capabilities=("platform.openai_auth",)),
    ModuleSpec("logging", "app.backend.logging", "register_startup_routes", priority=20,
               domain="platform", capabilities=("platform.logging",)),
    ModuleSpec("update", "app.backend.update", "register_update_routes", priority=20, pass_settings=True,
               domain="platform", capabilities=("platform.update",)),
    ModuleSpec("installer", "app.backend.installer", "register_installer_routes", priority=100,
               domain="platform", capabilities=("platform.installer",)),
    ModuleSpec("embed_probe", "app.backend.installer", "register_embed_probe_routes", priority=100,
               domain="platform", capabilities=("platform.embed_probe",)),
    ModuleSpec("throughput_probe", "app.backend.installer", "register_throughput_routes", priority=100,
               domain="platform", capabilities=("platform.throughput_probe",)),
    ModuleSpec("modelscope", "app.backend.modelscope_api", "register_modelscope_routes", priority=100,
               domain="platform", capabilities=("platform.modelscope",)),
    ModuleSpec("monitor", "app.backend.monitor", "register_monitor_routes", priority=100,
               domain="platform", capabilities=("platform.monitor",)),
    ModuleSpec("onboarding", "app.backend.onboarding", "register_onboarding_routes", priority=100,
               domain="platform", capabilities=("platform.onboarding",)),
    ModuleSpec("export", "app.backend.export", "register_export_routes", priority=100,
               domain="platform", capabilities=("platform.export",)),
    ModuleSpec("favorite", "app.backend.favorite", "register_favorite_routes", priority=100,
               domain="platform", capabilities=("platform.favorites",)),
    ModuleSpec("feedback", "app.backend.feedback", "register_feedback_routes", priority=100,
               domain="platform", capabilities=("platform.feedback",)),
    ModuleSpec("github_issues", "app.backend.github_issues_api", "register_github_issues_routes", priority=100,
               domain="platform", capabilities=("platform.github_issues",)),
    ModuleSpec("feature_modules", "app.backend.feature_modules_api", "register_feature_modules_routes", priority=25,
               domain="platform", capabilities=("platform.feature_modules",)),
    ModuleSpec("agent_permissions", "app.backend.permissions_api", "register_permissions_routes", priority=25,
               domain="execution", capabilities=("execution.permissions",)),
    ModuleSpec("brainstorm", "app.backend.brainstorm_api", "register_brainstorm_routes", priority=30,
               domain="workspace", capabilities=("workspace.brainstorm",)),
    # ── 2. Execution 执行与跨 CLI 迁移域 ──
    ModuleSpec("cli_agents", "app.backend.cli_agents_api", "register_cli_agent_routes", priority=20,
               domain="execution", capabilities=("execution.cli_agents",)),
    ModuleSpec("task_migration", "app.backend.task_migration_api", "register_task_migration_routes", priority=25,
               domain="execution", capabilities=("execution.adapters", "execution.task_migration")),
    ModuleSpec("agent_hub", "app.backend.agent_hub", "register_agent_hub_routes", priority=100,
               domain="execution", capabilities=("execution.agent_hub",)),
    ModuleSpec("budget_relay", "app.backend.budget_relay_api", "register_budget_relay_routes", priority=100,
               domain="execution", capabilities=("execution.budget_relay",)),
    ModuleSpec("gpu_cluster", "app.backend.gpu_cluster_api", "register_gpu_cluster_routes", priority=100,
               domain="execution", capabilities=("execution.gpu_cluster",)),
    ModuleSpec("token_efficiency", "app.backend.token_efficiency_api", "register_token_efficiency_routes", priority=100,
               domain="execution", capabilities=("execution.token_efficiency",)),
    ModuleSpec("quota_knowledge", "app.backend.quota_knowledge_api", "register_quota_knowledge_routes", priority=100,
               domain="execution", capabilities=("execution.quota_knowledge",)),
    ModuleSpec("quota_command", "app.backend.quota_command_api", "register_quota_command_routes", priority=100,
               domain="execution", capabilities=("execution.quota_command",)),
    ModuleSpec(
        "superagent",
        "app.backend.superagent_api",
        "register_superagent_routes",
        priority=100,
        kwargs=(("start_watchdog", True),),
        domain="execution",
        capabilities=("execution.superagent",),
    ),
    ModuleSpec(
        "subagent_squads",
        "app.backend.subagent_squads_api",
        "register_subagent_squads_routes",
        priority=100,
        domain="execution",
        capabilities=("execution.subagent_squads",),
    ),
    # ── 3. Assets 技能与工作流资产域 ──
    ModuleSpec("academic_prompts", "app.backend.academic_prompts_api", "register_academic_prompt_routes", priority=20,
               domain="assets", capabilities=("assets.academic_prompts",)),
    ModuleSpec("assets", "app.backend.assets_api", "register_assets_routes", priority=90,
               domain="assets", capabilities=("assets.import_extract", "assets.cross_cli_export")),
    ModuleSpec("workflows", "app.backend.workflows_api", "register_workflow_routes", priority=100,
               domain="assets", capabilities=("assets.workflows",)),
    ModuleSpec("workflow_ai_author", "app.backend.workflow_ai_author", "register_workflow_ai_author_routes", priority=100,
               domain="assets", capabilities=("assets.workflow_ai_author",)),
    ModuleSpec("playbook_presets", "app.backend.playbook_presets", "register_playbook_preset_routes", priority=100,
               domain="assets", capabilities=("assets.playbooks",)),
    ModuleSpec("format_templates", "app.backend.format_templates_api", "register_format_templates_routes", priority=100,
               domain="assets", capabilities=("assets.format_templates",)),
    # ── 4. Tasks 对话与任务协作域 ──
    ModuleSpec("session", "app.backend.session", "register_session_routes", priority=100,
               domain="tasks", capabilities=("tasks.sessions",)),
    ModuleSpec("chat", "app.backend.chat", "register_chat_routes", priority=100,
               domain="tasks", capabilities=("tasks.chat",)),
    ModuleSpec("proactive", "app.backend.proactive_api", "register_proactive_routes", priority=100,
               domain="tasks", capabilities=("tasks.proactive",)),
    ModuleSpec("research_projects", "app.backend.research_projects", "register_research_project_routes", priority=100,
               domain="tasks", capabilities=("tasks.projects",)),
    ModuleSpec("project_directions", "app.backend.project_directions", "register_direction_routes", priority=100,
               domain="tasks", capabilities=("tasks.project_directions",)),
    ModuleSpec("research_artifacts", "app.backend.research_artifacts", "register_research_artifact_routes", priority=100,
               domain="tasks", capabilities=("tasks.research_artifacts",)),
    ModuleSpec("project_papers", "app.backend.project_papers", "register_project_paper_routes", priority=100,
               domain="tasks", capabilities=("tasks.project_papers",)),
    ModuleSpec("research_plans", "app.backend.research_plans", "register_research_plan_routes", priority=100,
               domain="tasks", capabilities=("tasks.research_plans",)),
    ModuleSpec("project_experiments", "app.backend.project_experiments", "register_project_experiment_routes",
               priority=100, domain="tasks", capabilities=("tasks.project_experiments",)),
    ModuleSpec("project_evidence_exports", "app.backend.project_evidence_exports",
               "register_project_evidence_export_routes", priority=100, domain="tasks",
               capabilities=("tasks.project_evidence_exports",)),
    ModuleSpec("task_reviews", "app.backend.task_reviews", "register_task_review_routes", priority=100,
               domain="tasks", capabilities=("tasks.reviews",)),
    ModuleSpec("scheduled_tasks", "app.backend.scheduled_tasks_api", "register_scheduled_tasks_routes", priority=100,
               domain="tasks", capabilities=("tasks.scheduled",)),
    ModuleSpec("daily_todos", "app.backend.daily_todos_api", "register_daily_todos_routes", priority=100,
               domain="tasks", capabilities=("tasks.daily_todos",)),
    ModuleSpec("im_bot", "app.backend.im_bot_gateway", "register_im_bot_routes", priority=100,
               domain="tasks", capabilities=("tasks.im_bot",)),
    ModuleSpec("group_meeting", "app.backend.group_meeting_api", "register_group_meeting_routes", priority=100,
               domain="tasks", capabilities=("tasks.group_meeting",)),
    ModuleSpec("meeting_pptx", "app.backend.meeting_pptx_api", "register_meeting_pptx_routes", priority=100,
               domain="tasks", capabilities=("tasks.meeting_pptx",)),
    ModuleSpec("team", "app.backend.collaboration_api", "register_c9_routes", priority=100,
               domain="tasks", capabilities=("tasks.team",)),
    # ── 5. Workspace 工作台与可编辑 Harness 域 ──
    ModuleSpec("home_today", "app.backend.home_today", "register_home_routes", priority=100,
               domain="workspace", capabilities=("workspace.home_today",)),
    ModuleSpec("appearance", "app.backend.appearance_api", "register_appearance_routes", priority=100,
               domain="workspace", capabilities=("workspace.appearance",)),
    ModuleSpec("designer", "app.backend.designer", "register_designer_routes", priority=100,
               domain="workspace", capabilities=("workspace.designer",)),
    ModuleSpec("multi_option", "app.backend.multi_option_api", "register_multi_option_routes", priority=100,
               domain="workspace", capabilities=("workspace.multi_option",)),
    ModuleSpec("domain_evolution", "app.backend.domain_evolution_api", "register_domain_evolution_routes", priority=100,
               domain="workspace", capabilities=("workspace.domain_evolution",)),
    ModuleSpec("unified_harness", "app.backend.unified_harness_api", "register_unified_harness_routes", priority=95,
               domain="workspace", capabilities=("workspace.unified_harness", "workspace.live_ui_editor")),
    # ── 6. Knowledge 知识库与科研资料域 ──
    ModuleSpec("personal_memory", "app.backend.personal_memory", "register_personal_memory_routes", priority=100,
               domain="knowledge", capabilities=("knowledge.personal_memory",)),
    ModuleSpec("claim_review", "app.backend.claim_review", "register_claim_review_routes", priority=100,
               domain="knowledge", capabilities=("knowledge.claim_review",)),
    ModuleSpec("source_verification", "app.backend.source_verification", "register_source_verification_routes", priority=100,
               domain="knowledge", capabilities=("knowledge.source_verification",)),
    ModuleSpec("arxiv_pull", "app.backend.arxiv_pull_api", "register_arxiv_pull_routes", priority=100,
               domain="knowledge", capabilities=("knowledge.arxiv_pull",)),
    ModuleSpec("paper_feedback", "app.backend.paper_feedback", "register_paper_feedback_routes", priority=100,
               domain="knowledge", capabilities=("knowledge.paper_feedback",)),
    ModuleSpec("paper_notes", "app.backend.paper_notes_api", "register_paper_notes_routes", priority=100,
               domain="knowledge", capabilities=("knowledge.paper_notes",)),
    ModuleSpec("paper_matrix", "app.backend.paper_matrix_api", "register_paper_matrix_routes", priority=100,
               domain="knowledge", capabilities=("knowledge.paper_matrix",)),
    ModuleSpec("latex_audit", "app.backend.latex_audit_api", "register_latex_audit_routes", priority=100,
               domain="knowledge", capabilities=("knowledge.latex_audit",)),
    ModuleSpec("research_discovery", "app.backend.research_discovery_api", "register_research_discovery_routes", priority=100,
               domain="knowledge", capabilities=("knowledge.research_discovery",)),
    ModuleSpec("paper_studio", "app.backend.paper_studio_api", "register_paper_studio_routes", priority=100,
               domain="knowledge", capabilities=("knowledge.paper_studio",)),
    ModuleSpec("paper_figure", "app.backend.paper_figure_api", "register_paper_figure_routes", priority=100,
               domain="knowledge", capabilities=("knowledge.paper_figure",)),
    ModuleSpec("submission_rebuttal", "app.backend.submission_rebuttal", "register_submission_rebuttal_routes", priority=100,
               domain="knowledge", capabilities=("knowledge.submission_rebuttal",)),
    # 论文子路径端点：必须早于 library 的贪婪路由 `/api/papers/{paper_id:path}`
    ModuleSpec("paper_digest", "app.backend.paper_digest", "register_digest_routes", priority=200,
               domain="knowledge", capabilities=("knowledge.paper_digest",)),
    ModuleSpec("paper_synthesis", "app.backend.paper_synthesis", "register_synthesis_routes", priority=200,
               domain="knowledge", capabilities=("knowledge.paper_synthesis",)),
    ModuleSpec("paper_import", "app.backend.paper_import", "register_paper_import_routes", priority=200,
               domain="knowledge", capabilities=("knowledge.paper_import",)),
    ModuleSpec("paper_add", "app.backend.paper_add", "register_paper_add_routes", priority=200,
               domain="knowledge", capabilities=("knowledge.paper_add",)),
    ModuleSpec("paper_duplicates", "app.backend.paper_duplicates", "register_duplicate_routes", priority=200,
               domain="knowledge", capabilities=("knowledge.paper_duplicates",)),
    ModuleSpec("blog", "app.backend.blog_api", "register_blog_routes", priority=200,
               domain="knowledge", capabilities=("knowledge.blogs",)),
    # 含贪婪通配路由 `/api/papers/{paper_id:path}`，永远最后注册
    ModuleSpec("library", "app.backend.library", "register_library_routes", priority=900,
               domain="knowledge", capabilities=("knowledge.library",)),
)

_PARAM_PATTERN = re.compile(r"\{([^}:]+)(?::([^}]+))?\}")
_EXC_SENSITIVE_RE = re.compile(
    r"(?i)(?:"
    r"(?:api[_-]?key|access[_-]?token|secret|password|passwd|authorization|token)\s*[:=]\s*['\"]?[^\s'\",;]+"
    r"|bearer\s+[a-z0-9._\-]+"
    r"|sk-[a-z0-9_\-]{6,}"
    r"|gh[pousr]_[a-z0-9_]{6,}"
    r"|hf_[a-z0-9]{6,}"
    r"|-----begin\s+[^-\r\n]*private\s+key-----[\s\S]*?-----end\s+[^-\r\n]*private\s+key-----"
    r")"
)


def _import_module(module_path: str):
    """通过 ``__import__(parent, fromlist=(child,))`` 懒导入子模块，保持与 ``from pkg import mod`` 一致。"""
    if "." in module_path:
        parent, child = module_path.rsplit(".", 1)
        pkg = __import__(parent, fromlist=(child,))
        mod = getattr(pkg, child, None)
        if mod is not None:
            return mod
        return sys.modules[module_path]
    return __import__(module_path)


def _sample_path_for_route(path: str) -> str:
    def _sub(match: re.Match[str]) -> str:
        conv = (match.group(2) or "str").strip().lower()
        if conv == "path":
            return "__seg_a__/__seg_b__"
        if conv == "int":
            return "12345"
        if conv == "float":
            return "12.5"
        if conv == "uuid":
            return "00000000-0000-0000-0000-000000000000"
        return "__param__"

    return _PARAM_PATTERN.sub(_sub, path)


def _iter_effective_api_routes(app):
    """展开顶层 APIRoute 与 FastAPI ``include_router`` 生成的嵌套有效路由。"""
    from fastapi.routing import APIRoute

    for route in getattr(app, "routes", ()):
        if isinstance(route, APIRoute):
            yield (
                route.path,
                route.path_regex,
                sorted(route.methods or ()),
                getattr(route.endpoint, "__qualname__", repr(route.endpoint)),
            )
        elif hasattr(route, "effective_route_contexts"):
            for ctx in route.effective_route_contexts():
                orig = getattr(ctx, "original_route", None)
                if isinstance(orig, APIRoute):
                    path = getattr(ctx, "path_format", None) or orig.path
                    rx = getattr(ctx, "path_regex", None) or orig.path_regex
                    yield (
                        path,
                        rx,
                        sorted(orig.methods or ()),
                        getattr(orig.endpoint, "__qualname__", repr(orig.endpoint)),
                    )


def find_route_integrity_issues(app) -> List[str]:
    """检查 FastAPI 路由完整性：无重复 (method, path) 且静态/具体路由不被同级 {param} 路由遮蔽。"""
    issues: List[str] = []
    seen: Dict[Tuple[str, str], str] = {}
    by_method: Dict[str, List[Tuple[str, Any, str]]] = {}

    for path, path_regex, methods, endpoint_name in _iter_effective_api_routes(app):
        for method in methods:
            if method in ("HEAD", "OPTIONS"):
                continue
            key = (method, path)
            if key in seen:
                issues.append(
                    f"duplicate route {method} {path} ({seen[key]} vs {endpoint_name})"
                )
            else:
                seen[key] = endpoint_name
            by_method.setdefault(method, []).append((path, path_regex, endpoint_name))

    for method, entries in by_method.items():
        for i, (path1, rx1, fn1) in enumerate(entries):
            if "{" not in path1:
                continue
            for path2, _rx2, fn2 in entries[i + 1:]:
                if path1 == path2:
                    continue
                sample = _sample_path_for_route(path2)
                if rx1.match(sample):
                    issues.append(
                        f"shadowed route: {method} {path1} ({fn1}) shadows {method} {path2} ({fn2})"
                    )
    return issues


def _assert_route_integrity(app) -> None:
    """断言 FastAPI 应用中无重复或被遮蔽的路由。"""
    issues = find_route_integrity_issues(app)
    if issues:
        raise RuntimeError("FastAPI route integrity check failed:\n" + "\n".join(issues))


def _redact_exception_text(text: str) -> str:
    try:
        from core.runtime_relay_client import redact_relay_secrets

        text = redact_relay_secrets(text)
    except Exception:
        pass
    return _EXC_SENSITIVE_RE.sub("[REDACTED]", text)


def _friendly_exception_suggestion(exc: Exception) -> str:
    lower = str(exc).lower()
    if "connection" in lower or "connect" in lower:
        return "请检查网络连接或 API 服务是否运行"
    if "timeout" in lower or "timed out" in lower:
        return "请求超时，请稍后重试或检查网络"
    if "permission" in lower or "denied" in lower:
        return "权限不足，请检查文件或目录访问权限"
    if "no such file" in lower or "not found" in lower:
        return "文件或资源不存在，请检查路径配置"
    if "memory" in lower:
        return "内存不足，请关闭其他应用或减小模型"
    return "请查看日志获取详细信息"


def register_global_exception_handler(app) -> None:
    """把未捕获异常转换为带 trace_id 且过滤敏感原文的友好 500 JSON 响应。"""
    from fastapi.responses import JSONResponse

    @app.exception_handler(Exception)
    async def global_exception_handler(request, exc: Exception):
        trace_id = str(uuid.uuid4())
        safe_log_msg = _redact_exception_text(str(exc))
        logger.error(
            "[error] trace_id=%s path=%s %s: %s",
            trace_id,
            getattr(getattr(request, "url", None), "path", ""),
            type(exc).__name__,
            safe_log_msg[:500],
        )
        return JSONResponse(
            status_code=500,
            content={
                "error": "服务器内部错误，请稍后重试或凭 trace_id 排查后端日志",
                "error_type": type(exc).__name__,
                "suggestion": _friendly_exception_suggestion(exc),
                "trace_id": trace_id,
            },
        )


# ────────────────────────── App 组装 ──────────────────────────


def _register_module_routes(app, *, specs: Optional[Tuple[ModuleSpec, ...]] = None) -> List[str]:
    """按优先级依次注册各功能模块的路由，返回注册成功的模块名并记录失败模块。"""
    from fastapi import Depends, HTTPException
    from fastapi.responses import JSONResponse

    from app.backend.security import require_local_origin
    from core.architecture.domains import build_architecture_report, validate_module_manifest

    registered: List[str] = []
    failed: List[Dict[str, str]] = []
    route_counts: Dict[str, int] = {}

    active_specs = MODULE_SPECS if specs is None else specs
    manifest_dicts = [
        {
            "name": spec.name,
            "module": spec.module,
            "domain": spec.domain,
            "capabilities": spec.capabilities,
        }
        for spec in active_specs
    ]
    manifest_errors, _manifest_warnings = validate_module_manifest(manifest_dicts)
    if manifest_errors:
        raise RuntimeError("Module manifest validation failed:\n" + "\n".join(manifest_errors))

    ordered_specs = sorted(active_specs, key=lambda spec: spec.priority)
    for spec in ordered_specs:
        before_routes = len(getattr(app, "routes", ()))
        try:
            mod = _import_module(spec.module)
            fn = getattr(mod, spec.register_fn)
            args = (app, _settings_as_flat_dict) if spec.pass_settings else (app,)
            fn(*args, **dict(spec.kwargs))
            registered.append(spec.name)
            route_counts[spec.name] = max(0, len(getattr(app, "routes", ())) - before_routes)
        except Exception as e:  # 单模块失败不影响其他域整体启动（故障域隔离）
            err_summary = _safe_client_error(e)
            failed.append({"name": spec.name, "error": err_summary})
            print(f"[server] 模块 {spec.name} ({spec.domain}) 注册失败: {err_summary}", file=sys.stderr)

    arch_report = build_architecture_report(
        manifest_dicts,
        registered_names=registered,
        failed_records=failed,
        route_counts=route_counts,
    )
    if hasattr(app, "state"):
        app.state.architecture_report = arch_report

    @app.get("/api/architecture/domains")
    def api_architecture_domains():
        """按六大标准领域返回模块归类与健康隔离快照（前端单一真源）。"""
        return {"status": "ok", **arch_report.to_dict()}

    @app.get("/api/architecture/modules")
    def api_architecture_modules(domain: Optional[str] = None):
        """按可选领域筛选模块清单与能力声明。"""
        mods = arch_report.modules
        if domain:
            mods = [m for m in mods if m["domain"] == domain]
        return {"status": "ok", "modules": mods, "count": len(mods)}

    # A-014：环境检测（health.py 只提供 HealthChecker，路由在这里接）
    try:
        health_mod = _import_module("app.backend.health")
        checker = health_mod.get_health_checker()
        _health_lock = threading.Lock()

        @app.get("/api/health")
        def api_health():
            """环境检查（同步阻塞探针在线程池执行，不阻塞事件循环与 SSE 聊天流）。"""
            checks = checker.run_all_sync()
            try:
                from app.backend.degradation import degradation_checks

                extra = degradation_checks()
            except Exception as e:  # noqa: BLE001
                extra = [{
                    "name": "降级档位",
                    "status": "unknown",
                    "message": _safe_client_error(e),
                    "suggestion": None,
                }]
            with _health_lock:
                checker.checks = list(checks) + list(extra)
                combined = list(checker.checks)
                summary = checker.summary()
            return {"checks": combined, "summary": summary}

        @app.get("/setup/full-check")
        def setup_full_check():
            """完整环境检查（A-012 welcome 页用；同步探测跑在工作线程）。"""
            results = {}
            for item in checker.run_all_sync():
                key = {
                    "Python 版本": "python",
                    "依赖包": "deps",
                    "Ollama 安装": "ollama",
                    "磁盘空间": "disk",
                }.get(item["name"], item["name"])
                results[key] = {
                    "status": item["status"],
                    "message": item["message"],
                    "icon": {"ok": "✅", "warning": "⚠️", "error": "❌"}.get(item["status"], ""),
                }
            return results

        registered.append("health")
    except Exception as e:
        err_summary = _safe_client_error(e)
        failed.append({"name": "health", "error": err_summary})
        print(f"[server] 模块 health 注册失败: {err_summary}", file=sys.stderr)

    # ── Skills 路由端点 ──
    # 注意：skills 和 telemetry 模块在启动时很慢，改为懒加载 + 锁保护
    _skills_loaded: Dict[str, Any] = {"ready": False}
    _skills_lock = threading.Lock()
    _telemetry_loaded: Dict[str, Any] = {"ready": False}
    _telemetry_lock = threading.Lock()

    def _ensure_skills():
        """懒加载 skill 注册中心（init_router_registry 会 scan 磁盘上的 skills/*.py）。"""
        if not _skills_loaded["ready"]:
            with _skills_lock:
                if not _skills_loaded["ready"]:
                    from skills.router_registry import init_router_registry

                    _skills_loaded["reg"] = init_router_registry()
                    _skills_loaded["ready"] = True
        return _skills_loaded["reg"]

    def _registry_for_skill(name: str):
        if _skills_loaded["ready"]:
            return _skills_loaded["reg"]
        from core.assets.clawsgo_local import register_workflows
        from skills.router_registry import SkillRouterRegistry

        # 单个内置示例只加载自身依赖，通用技能仍通过完整注册表查询。
        registry = SkillRouterRegistry()
        if register_workflows(registry, name=name):
            return registry
        return _ensure_skills()

    def _ensure_telemetry():
        if not _telemetry_loaded["ready"]:
            with _telemetry_lock:
                if not _telemetry_loaded["ready"]:
                    from telemetry.skill_monitor import get_skill_monitor

                    _telemetry_loaded["monitor"] = get_skill_monitor()
                    _telemetry_loaded["ready"] = True
        return _telemetry_loaded["monitor"]

    @app.get("/api/skills/list")
    def list_skills(details: bool = False):
        """列出所有已注册的 skills。"""
        reg = _ensure_skills()
        skills = []
        for name in reg.list_skills():
            item = {"name": name, "category": reg.category_for(name)}
            if details:
                description = reg.get_metadata(name).get("description")
                item["description"] = description.strip() if isinstance(description, str) else ""
            skills.append(item)
        return {"skills": skills, "count": len(skills)}

    @app.get("/api/skills/info/{name}")
    def skill_info(name: str):
        """查看 skill 详情。不存在时返回规范 404 JSONResponse。"""
        reg = _registry_for_skill(name)
        metadata = reg.get_metadata(name)
        if "error" in metadata:
            return JSONResponse({"error": metadata["error"]}, status_code=404)
        return metadata

    @app.post("/api/skills/run/{name}", dependencies=[Depends(require_local_origin)])
    async def run_skill(name: str, body: Dict[str, Any] = None):
        """执行 skill。默认拦截危险写盘/执行技能，并在工作线程运行避免阻塞事件循环。"""
        payload = dict(body or {})
        allow_dangerous = payload.pop("allow_dangerous", False)
        if name in _DANGEROUS_SKILLS and allow_dangerous is not True:
            raise HTTPException(
                status_code=403,
                detail=f"技能 {name} 具有写盘或命令执行权限，默认禁止通过 API 直接执行",
            )
        reg = await asyncio.to_thread(_registry_for_skill, name)
        result = await asyncio.to_thread(reg.dispatch, name, payload)
        return result

    # ── Skill 监控端点（静态路由必须在 /{name} 之前注册，防止路由遮蔽） ──
    @app.get("/api/telemetry/skills/top")
    def telemetry_skills_top(limit: int = 10):
        """最常调用的 skills。"""
        try:
            monitor = _ensure_telemetry()
            return {"status": "ok", "skills": monitor.get_top_skills(limit)}
        except Exception as e:
            return {"status": "error", "error": _safe_client_error(e), "skills": []}

    @app.get("/api/telemetry/skills/slowest")
    def telemetry_skills_slowest(limit: int = 10):
        """最慢的 skills。"""
        try:
            monitor = _ensure_telemetry()
            return {"status": "ok", "skills": monitor.get_slowest_skills(limit)}
        except Exception as e:
            return {"status": "error", "error": _safe_client_error(e), "skills": []}

    @app.get("/api/telemetry/skills/overview")
    def telemetry_skills_overview():
        """整体概览（必须在 /api/telemetry/skills/{name} 之前注册）。"""
        try:
            monitor = _ensure_telemetry()
            return {"status": "ok", **monitor.get_overview()}
        except Exception as e:
            return {"status": "error", "error": _safe_client_error(e)}

    @app.get("/api/telemetry/skills/{name}")
    def telemetry_skills_stats(name: str):
        """单个 skill 的统计信息。"""
        try:
            monitor = _ensure_telemetry()
            stats = monitor.get_stats(name)
            return {"status": "ok", "name": name, **stats}
        except Exception as e:
            return {"status": "error", "error": _safe_client_error(e)}

    # 防御性去重：避免任何路由重复 append 导致 /health.modules 出现重复项
    deduped = list(dict.fromkeys(registered))
    app.state.registered_modules = deduped
    app.state.failed_modules = list(failed)
    return deduped


def create_app():
    """构造 FastAPI app。fastapi 未装时返回 None（调用方退到别的方式）。"""
    try:
        from fastapi import FastAPI
        from fastapi.middleware.cors import CORSMiddleware
        from fastapi.responses import FileResponse, JSONResponse
        from fastapi.staticfiles import StaticFiles
    except ImportError:
        return None

    class _NoHeuristicCache(StaticFiles):
        """给静态文件加 `Cache-Control: no-cache`。

        为什么需要：Starlette 的 StaticFiles 只发 ETag / Last-Modified，**不发
        Cache-Control**，浏览器于是按「距 last-modified 时间的 10%」做启发式缓存。
        对随二进制一起发布的桌面 app 来说这是错的 —— 前端 js 只在 app 升级时才变，
        但启发式缓存会让**升级后的用户继续跑旧代码**，而且没有任何症状提示。

        实测踩坑（2026-09-30）：修完 chat.js 的 ReferenceError 后重新打包，浏览器
        里点按钮依然报 1714 行的旧错误，而 curl 同一个 URL 拿到的是修好的 1721 行
        —— 服务器是对的，是客户端缓存。`?v=xxx` 只能冲 index.html，冲不到
        `<script src="/static/js/chat.js">`。

        选 no-cache 而不是 no-store：它保留 ETag 的 304 收益（未变更时只回一个
        轻量响应，不传文件体），同时保证每次都回源校验，拿到的永远是当前版本。

        定义在函数内是因为它继承 StaticFiles，而上面的 import 是包在 try 里
        为了 fastapi 缺失时能优雅降级 —— 模块级拿不到这个名字。
        """

        def file_response(self, *args, **kwargs):  # type: ignore[override]
            resp = super().file_response(*args, **kwargs)
            resp.headers["Cache-Control"] = "no-cache"
            return resp

    from contextlib import asynccontextmanager

    from app.backend.logging import log_startup_stage, startup_logger

    # 懒加载状态
    _lazy_modules = {"loaded": False}

    @asynccontextmanager
    async def lifespan(_app):
        log_startup_stage("backend", "start", "后端服务启动")

        # ⚠⚠ 2026-10-09：把配置里的 `llm.embed_url` 落成 `PAPER_EMBED_URL`。
        #
        #   `core/app.py` 的 `AppContext.__init__` 已经做了一次，
        #   那是**桌面 app** 那条路（`app/backend/app.py:137` 走它）。
        #   ⚠⚠ 但**开发服务器这条路不经过 AppContext**：
        #   这里的 AppContext 是懒加载的，而 `/api/papers` 直接调
        #   `library.list_papers()` ⇒ 那次落成**根本没发生**。
        #
        #   实测症状（走真 HTTP 打出来的，不是读代码得来的）：
        #       GET /api/papers?q=…&sort=interest
        #         → degraded=True degraded_kind=interest_no_backend
        #           degraded_reason=「语义排序不可用：embedding 后端
        #                               http://localhost:11434 不可用」
        #   ⚠ 而配置里明明配的是 zju-46 —— 降级报告是**诚实的**，
        #     错的是端点没落成，于是「配好了」和「用上了」对不上。
        #
        #   ⇒ 这正是本文件 `:629-636` 记过的那个形状的另一面：
        #     **判据/配置在类里验过了，不代表那条路由真的经过它。**
        #
        #   幂等：`apply_embed_url_env` 用 `setdefault`，重复调用无副作用。
        #   失败不阻断启动 —— 与下面「降级探测失败不许阻断启动」同一态度。
        try:
            from app.backend.config import apply_embed_url_env
            _embed_url_now = apply_embed_url_env()
            if _embed_url_now:
                print("[startup] 向量端点(配置) → %s" % _embed_url_now)
        except Exception as e:
            print("[startup] ⚠ 向量端点配置未生效: %s: %s"
                  % (type(e).__name__, e))

        # 记录启动时间（用于懒加载性能监控）
        import time as time_module
        from core.lifecycle import record_startup, finish_startup
        startup_start = time_module.time()

        # 监控启动事件只在这里记一次（create_app 在包导入期会被调用两次，
        # 注册时打日志会重复）
        try:
            from app.backend.monitor import get_monitor
            get_monitor().log("INFO", "应用启动（后端就绪）")
        except Exception as _exc:
            logger.debug("Ignored error in %s: %s", __name__, _exc)

        # 启动 C8 主动能力调度器
        try:
            from workflows.history import RunHistory
            await asyncio.to_thread(RunHistory().recover_interrupted)
        except Exception as exc:
            logger.warning("工作流中断恢复不可用：%s: %s", type(exc).__name__, exc)
        try:
            from app.backend.proactive_scheduler import run_c8_scheduler
            scheduler_task = asyncio.create_task(run_c8_scheduler())
        except Exception as e:
            logger.warning("Failed to start C8 scheduler: %s", e)
            scheduler_task = None

        # 本地报告独立运行，论文网络扫描不能延迟日/周归档。
        from app.backend.research_reports import run_report_scheduler
        report_task = asyncio.create_task(run_report_scheduler())

        async def _prune_stale_proxy_loop():
            try:
                from core.cli_agents import _DETACHED_EXISTING_FILE_ENV_KEYS, _PROXY_ENV_KEYS, prune_stale_proxy_env

                watch_keys = _PROXY_ENV_KEYS | _DETACHED_EXISTING_FILE_ENV_KEYS
                for delay in (0, 5, 15, 45):
                    if delay:
                        await asyncio.sleep(delay)
                    if not (watch_keys & os.environ.keys()):
                        return
                    removed = await asyncio.to_thread(prune_stale_proxy_env, os.environ)
                    if removed:
                        logger.warning("已清理失效的本地代理/CA 环境变量: %s", ", ".join(removed))
            except asyncio.CancelledError:
                raise
            except Exception as _exc:
                logger.debug("清理失效代理环境变量跳过: %s", type(_exc).__name__)

        proxy_prune_task = asyncio.create_task(_prune_stale_proxy_loop())

        # 后台线程懒加载 skills 和 agents（不阻塞启动响应）
        def _load_lazy_modules():
            try:
                # 只导入不立即初始化
                import skills.router_registry
                import agents.orchestrator
                _lazy_modules["loaded"] = True
                _lazy_modules["load_time_ms"] = (time_module.time() - startup_start) * 1000
                print(f"[startup] 懒加载模块已就绪 ({_lazy_modules['load_time_ms']:.0f}ms)")
            except Exception as e:
                _lazy_modules["error"] = _safe_client_error(e)
                print(f"[startup] 懒加载模块失败: {e}")

        import threading
        lazy_thread = threading.Thread(target=_load_lazy_modules, daemon=True)
        lazy_thread.start()

        # 启动降级探测（G-008 / G3）。⚠ 2026-10-07 第一次真的启动它。
        #
        # 为什么它此前一直没人启动：`core/degradation_matrix.py` 的
        # `start_background_probe` 全仓只有 `tests/g9/` 调它，
        # 而 `app/backend/degradation.py` 那边压根没有对应物。
        # ⇒ `/health` 的 `degradation` 块发的五个布尔
        #   从进程启动到进程结束都是 dataclass 的默认值 `True`。
        #
        # ⇒ 先在 `01983b7` 让它**不再说谎**（`mode:unknown` /
        #   未探测的腿给 `null`），现在才让它**真的有答案**。
        #
        # ⚠ 失败不许阻断启动：探测是辅助信息，不是应用的前提。
        # ⚠ 不许在这里 `join()`：它会阻塞启动响应。
        #
        # ⚠⚠ 这里**不保存返回值**：上一笔留了个
        # `degradation_thread = background_probe()`，赋值之后再没用过
        # ⇒ 线程活过了自己的 lifespan（实测见
        # `.cache/probe/probe_probe_thread_leak.py`：
        # `[lifespan 已退出] 线程数=1`），
        # 而 `STATE_DEG` 是模块级单例，被泄漏的线程持续改写它
        # ⇒「该文件单跑 24 绿、整目录跑 2 红」。
        # 停止靠下面 shutdown 里的 `stop_background_probe()`。
        try:
            from app.backend.degradation import background_probe
            background_probe()
        except Exception as e:
            logger.warning("降级探测线程未启动（不影响主功能）: %s", e)

        # 记录启动完成
        record_startup("backend_ready", (time_module.time() - startup_start) * 1000)

        yield

        # 待人工确认的同步线程须在关服时唤醒，避免等默认 30 分钟才退出。
        # 不强杀当前技能；排队和后续节点停止，已经完成的产物保留。
        try:
            from workflows.control import interrupt_interactive_runs, control_snapshot
            interrupted = interrupt_interactive_runs()
            deadline = asyncio.get_running_loop().time() + 2
            while any(control_snapshot(rid) is not None for rid in interrupted):
                if asyncio.get_running_loop().time() >= deadline:
                    break
                await asyncio.sleep(.01)
        except Exception as e:
            import logging
            logging.getLogger(__name__).warning("人工确认关服中断失败: %s", e)

        # 停止降级探测线程
        #
        # ⚠⚠ 与 startup 的 `background_probe()` **成对**，缺一不可：
        #   探测线程是个 daemon，而 daemon 进程退出时才会被强杀
        #   ⇒ 不显式停它，它会活过自己的 lifespan
        #   （实测 `.cache/probe/probe_probe_thread_leak.py`：
        #     `[lifespan 已退出] 线程数=1`）。
        #   同一进程内重启一轮就多一个线程，而它持续改写
        #   **模块级单例** `STATE_DEG` ⇒ 污染同进程内后续的一切。
        #
        # ⚠ 不许因它失败而阻断关服：探测是辅助信息。
        try:
            import logging

            from app.backend.degradation import stop_background_probe
            if not stop_background_probe(timeout=5.0):
                logging.getLogger(__name__).warning(
                    "降级探测线程未在 5 秒内停止（不影响关服）")
        except Exception as e:
            import logging
            logging.getLogger(__name__).warning(
                "降级探测线程停止时出错（不影响关服）: %s", e)

        # 标记启动完成
        cold_start_ms = finish_startup()

        # 停止 C8 调度器
        try:
            from app.backend.paper_scans import interrupt_scans
            interrupt_scans()
        except Exception as e:
            import logging
            logging.getLogger(__name__).warning("论文扫描退出中断未能记录: %s", e)
        if scheduler_task is not None:
            scheduler_task.cancel()
            try:
                await scheduler_task
            except asyncio.CancelledError:
                pass
        report_task.cancel()
        try:
            await report_task
        except asyncio.CancelledError:
            pass
        proxy_prune_task.cancel()
        try:
            await proxy_prune_task
        except asyncio.CancelledError:
            pass
        # 关闭已初始化的 CLI 常驻进程池（仅处理已导入且已初始化的池）
        try:
            await asyncio.to_thread(_close_initialized_agent_pools)
        except Exception as _exc:
            logger.warning("关闭 CLI 常驻进程池失败（不影响关服）: %s", _exc)
        # A-059：关服时把监控计数落盘
        try:
            from app.backend.monitor import get_monitor
            get_monitor()._save()
        except Exception as _exc:
            logger.debug("Ignored error in %s: %s", __name__, _exc)
        log_startup_stage("backend", "success", "后端服务停止")

    from fastapi import Depends
    from app.backend.security import LOCAL_ORIGIN_REGEX, require_local_origin

    app = FastAPI(title="Research Assistant", lifespan=lifespan)
    register_global_exception_handler(app)
    app.add_middleware(
        CORSMiddleware,
        allow_origin_regex=LOCAL_ORIGIN_REGEX,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    startup_logger.reset()
    # 记录启动时间
    # ⚠⚠ 2026-10-22（清 F811）：原先这里 import 了 `finish_startup`，
    #   但本函数（`create_app`）里**没有**任何调用点 —— 它只在**内层**的
    #   `lifespan()` 里用，而 lifespan 有自己那次导入（见上方 lifespan 开头）。
    #   ⇒ 这份多余的导入只会遮蔽 lifespan 那份 ⇒ 删掉，行为**完全不变**。
    from core.lifecycle import record_startup
    import time as time_module
    app_start_time = time_module.time()
    record_startup("app_create", 0)

    modules = _register_module_routes(app)

    # ── 纯 API 后端根路由（旧版 7860 前端已由 Nexus 工作台替代） ──
    @app.get("/")
    async def serve_api_root():
        return {
            "service": "Nexus Research API",
            "mode": "api-only",
            "version": _current_version(),
            "health": "/api/health",
            "workbench": "Use the Nexus desktop app or http://127.0.0.1:3080",
        }

    # ── 基础端点 ──
    started_at = time.time()

    @app.get("/health")
    async def health():
        """健康检查（A-002 前端 app.js / A-011 splash 轮询用）。

        ⚠⚠⚠ **2026-10-07 补上 `degradation` 块。**

        这个路由一直是**自己写死的 dict**，不读 `AppContext().health()` ——
        ⇒ 而 `core/app.py:130` 把降级快照放进健康快照的那一行，
        **对 HTTP 端点从来没生效过**。
        实测：`curl /health` 的返回里没有 `degradation` 这个键。

        ⇒ 所以 `01983b7` 修的「`/health` 在发布从未被测量的字段」
        **修的是 `AppContext.health()` 这条路**，HTTP 端点当时压根
        没发这块。那笔的判据叫 `test_health端点不再发布未测量的字段`
        却直接调 `AppContext().health()` —— **名字叫端点，测的是类**，
        而那条用例自己的 docstring 就写着
        「只测类是**没测「这个类有没有真的被发布出去」**」。
        ⇒ 名与实不符的判据比没有判据更坏：它让人以为发布路径验过了。

        ⇒ 现在把它**真的接上**，并把那条判据改成打真正的 HTTP 端点。
        ⚠ 探测失败不许让整个 /health 挂掉 —— 它是**辅助信息**，
          `/health` 首先要能回答「服务活着吗」。
        """
        out = {
            "status": "ok",
            "uptime_s": int(time.time() - started_at),
            "version": _current_version(),
            "modules": modules,
            "failed_modules": list(getattr(app.state, "failed_modules", [])),
        }
        try:
            from app.backend.degradation import STATE_DEG
            out["degradation"] = STATE_DEG.snapshot()
        except Exception as e:       # noqa: BLE001
            # ⚠ 读不到就给 None，**绝不给一个像样的默认值**：
            #   「读不到降级状态」与「一切正常」是两件事。
            out["degradation"] = None
            out["degradation_error"] = _safe_client_error(e)
        return out

    @app.get("/api/startup_metrics")
    async def startup_metrics():
        """返回启动性能指标。"""
        from core.lifecycle import get_startup_metrics, get_startup_history
        return {
            "current": get_startup_metrics(),
            "history": get_startup_history()[-5:],  # 最近 5 次
        }

    @app.post("/app/quit", dependencies=[Depends(require_local_origin)])
    async def quit_app():
        """退出应用（A-011 splash 的 Esc 退出用）。"""
        import threading

        threading.Thread(
            target=_graceful_self_terminate,
            daemon=True,
            name="app-graceful-quit",
        ).start()
        return {"ok": True}

    # ── i18n locales（A-079 / A-080） ──
    @app.get("/api/locales")
    def locales():
        """返回可用语言 + 当前默认 locale（直接读取 settings）。"""
        try:
            flat = _settings_as_flat_dict()
        except Exception:
            flat = {}
        current = flat.get("locale") or flat.get("language") or "zh-CN"
        available = ["zh-CN", "en-US"]
        return {"available": available, "current": current, "supported": available}

    # ── 扁平设置读写（A-021 settings.js / A-017 app.js 用） ──
    @app.get("/settings")
    async def get_settings():
        return {"settings": _settings_for_response()}

    @app.post("/settings")
    async def update_settings(body: Dict[str, Any]):
        from fastapi import HTTPException
        try:
            applied = _apply_flat_settings(body or {})
        except ValueError as exc:
            raise HTTPException(400,_safe_client_error(exc)) from exc
        except OSError as exc:
            raise HTTPException(503, _safe_client_error(exc)) from exc
        return {"settings": _settings_for_response(), "applied": applied}

    # ── A-027：当前激活 Profile ──
    def _current_profile_payload() -> Dict[str, Any]:
        """当前 Profile 信息。profile 模块坏掉时退回 default，绝不 500。"""
        try:
            from app.backend import profile as profile_mod

            info = profile_mod.get_manager().current_profile_info()
        except Exception as e:
            print(f"[server] 读取当前 Profile 失败（降级为 default）: {type(e).__name__}: {e}",
                  file=sys.stderr)
            info = {"name": "default", "is_default": True, "model": "", "updated_at": ""}
        payload = {"status": "ok", "ok": True}
        payload.update(info)
        # 兼容只想要"名字"的调用方
        payload.setdefault("active", payload.get("name", "default"))
        payload.setdefault("current", payload.get("name", "default"))
        return payload

    @app.get("/profile/current")
    async def profile_current():
        """当前激活的 Profile 名（A-027，前端 renderCurrentProfile 用）。"""
        return _current_profile_payload()

    # ── G9：AppContext + 检索/记忆端点（懒加载、全降级） ──

    _ctx: Dict[str, Any] = {"obj": None}
    _ctx_lock = threading.Lock()

    def _get_ctx():
        """懒加载 AppContext（第一次用才组装；失败返回 None）。"""
        if _ctx["obj"] is None:
            with _ctx_lock:
                if _ctx["obj"] is None:
                    try:
                        from core.app import build_context
                        _ctx["obj"] = build_context()
                    except Exception as e:
                        print(f"[server] AppContext 组装失败（端点降级）: {type(e).__name__}: {e}",
                              file=sys.stderr)
                        return None
        return _ctx["obj"]

    @app.get("/api/context/health")
    def context_health():
        """AppContext 健康快照（含降级状态；组装失败给明确说明）。"""
        ctx = _get_ctx()
        if ctx is None:
            return {"status": "degraded", "error": "AppContext 组装失败（详见后端日志）"}
        try:
            return {"status": "ok", **ctx.health()}
        except Exception as e:
            return {"status": "degraded", "error": _safe_client_error(e)}

    def _papers_db_hint() -> str:
        """论文库的真实路径。给「库不存在」的下一步提示用。

        必须和 chat._papers_db_path() 同一个来源（core.paths.data_path），
        否则这里报出的路径和聊天读的不是同一个文件，
        用户照着导入完还是会搜不到。
        """
        try:
            from core.paths import data_path
            return str(data_path("papers.db"))
        except Exception:
            return "（路径解析失败）"

    @app.get("/search")
    async def search(q: str = "", top_k: int = 5, max_per_paper: int = 0):
        """混合检索：论文库（有条件）+ 三层记忆（总是可用）。

        G8 首次价值闭环的检索入口。

        ⚠ 2026-10-01 修：论文检索抛异常时，旧代码只 `print` 到 stderr 就
        继续往下走，最后照旧返回 `{"status": "ok"}`。实测把
        `RuntimeError("papers.db 被锁死")` 变成
        `status=ok / papers=[] / papers_available=true` ——
        最坏的一种：界面读成「我查过库里了，没有」。
        在科研场景里它会直接把作者推向「这个方向没人做过」的错误结论。
        记忆检索那一路当时也是同样问题，一并改响亮。

        状态词沿用 chat.py 的 RETR_* 词汇（ok / empty / no_db /
        no_index / error），前端只需要认一套。

        ## `max_per_paper`（2026-10-02 补上）

        这个参数在 `PaperRetriever.retrieve()` 里从 2026-10-01 就存在，
        但**全仓 grep 下来零调用方** —— 路由、skills、前端都没有传它。
        也就是说「每篇最多贡献 N 条」这个能力写了但**没人调得到**，
        与本轮一直在清的「声明了却没兑现」是同一族失效的另一面。

        加上它之后，实测差别很大（**2026-10-07 重测**，真库 18142 篇 / 47867 块 /
        799 篇有正文 / 平均 59.9 块/篇，50 条真实问句）：

            max_per_paper=0（默认）  不同论文数 4.30   凑不满 5 条 0/50
            max_per_paper=1          不同论文数 **5.00**  凑不满 5 条 0/50

        ⚠⚠ 当年那张表（2026-10-02，51958 块 / 837 篇 / 平均 4.2 块/篇）
          **两项都已过期**：① 当时 `=1` 会「饿死 3/14 个查询」，现在**零代价**；
          ② 当时的收益是 3.7 → 4.8，现在是 4.30 → **5.00（拉满）**。

        默认仍是 0 = 不限，**而且这一条现在有了一个比「待决策」更硬的理由**。

        ## ⚠⚠⚠ 本端点当前**零前端消费方**（2026-10-07 全量 grep 实测）

            GET /search        前端调用点 **0**   ← 就是这个端点
            POST /api/search   1 处（settings.js，**联网搜索**实测按钮，同名不同端点）
            GET /api/papers    1 处（papers.js，论文库面板的搜索框走这条）
            /api/chat/sessions/{id}/search   1 处（会话内搜索）

        ⇒ 用户界面上三条检索路径全部**已经**满足「top_k 里是不同论文」：
            ① chat 主路径 `fetch_n=24` + 按 paper_id 去重
               ⇒ 实测 top4 已是 4.00 篇不同 / 同篇最多 1 格
            ② 论文库面板 `GET /api/papers`（SQL `GROUP BY p.id`）
               ⇒ 实测 5 组查询 × 20 条，**零重复**
            ③ 本端点**没人调**

        ⇒ 所以「本端点每多出 0.70 篇/次」这句话**对用户没有价值** ——
          收益存在，但没有走这条路的人。**默认值保持 0 不动是对的**，
          且理由不是「改默认值属于产品决策」，而是「**没有消费方**」。

        ⚠⚠ 这正是本项目反复治的那族病的**第三种形态**：
          `max_per_paper` 在 2026-10-02 被接到本端点时，理由写的是
          「在那之前它零调用方，写了也没人调得到」——
          接完之后它变成了「**有人调得到，但没人调**」。
          **接上 ≠ 用上**：HTTP 端点存在只是「能力可达」，不是「有人走到」。
          下次要动它，先确认消费方。

        ⚠ 当年用「本地导入 PDF 要的是最相关的几段」当默认 0 的理由，
          那条对 `paper_scope` 单篇场景仍然成立；但对**本端点**管不着
          （上面那三行实测才是对本端点有用的理由）。

        ⚠ 顺带记一个容易量错的地方：chat 主路径**走不到这张表的场景** ——
          `chat.py` 抓 `fetch_n=24` 条再按 paper_id 去重，实测生产路径 top4
          已经是 **4.00 篇不同 / 同篇最多 1 格**，与 `cap=1` 逐位相同。
          ⇒ 受益的是**本端点这种没有那层去重的调用方**。

        ⚠ 2026-10-02 这个参数**曾经是有害的**：限额原先跑在
        `[:top_k * 2]` 截断**之后**，位子空着不回填 ——
        `max_per_paper=1` 时 14 个查询有 3 个凑不满 5 条。
        同一天修成「截断前」之后才是上面这个表。**接出来之前先修了它**，
        否则等于把一个已知会饿死的开关交给用户。
        """
        query = (q or "").strip()
        if not query:
            return {"status": "error", "error": "q 不能为空"}
        # 负数/非整数都归 0（= 不限）。不报错是因为这不是安全边界，
        # 而是一个「用户会随手乱填」的旋钮 —— 为此返回 400 只会让人
        # 以为检索坏了。真正的理由写进响应里，不静默。
        try:
            mpp = max(0, int(max_per_paper))
        except (TypeError, ValueError):
            mpp = 0

        # ⚠⚠ 2026-10-03 补 `top_k` 的夹取。`max_per_paper` 当年夹了，
        #   `top_k`（同一个旋钮族的兄弟参数）**从没夹过** ⇒ 负数原样进
        #   `retrieve()` 里的 `[:top_k * 2]`。
        #
        # 实测（真库，`q=attention mechanism`）：
        #     top_k=5    →   5 条 /  6300 字节
        #     top_k=-1   →  46 条 / 70110 字节   ← 9.2 倍越界倾泻
        #     top_k=-100 →   0 条 /     2 字节   ← 静默清空
        #   负数走的是 **Python 负切片语义**：`top_k=-1` 时 `top_k*2 = -2`，
        #   `[:-2]` 的意思是「去掉末尾 2 条」，不是「不要」。
        #   ⇒ 越界倾泻与静默清空**两个方向同时坏**，而后者最毒：
        #   调用方读到 0 条会当成「我查过了，库里没有」——
        #   在科研场景里那会把人推向「这个方向没人做过」的错误结论。
        #
        # 上界 200 的依据是**实测**的，不是拍的：
        #   18 个查询逐个量过去，去重后的候选池在真库上是 25~65 条，
        #   最大 65 条 / 113KB / 1.57s ⇒ **200 在本库永远不会触发**。
        #   它只是给更大的库兜底：`top_k=10**7` 时 `[:20000000]` 变成
        #   「全都要」，整库候选都进 `_hydrate`（实测 "the" 要 1.57s）。
        # ⚠ 常量从 indexer 导入，与库层 `retrieve()` 的夹取**共用一份** ——
        #   抄两份就会有「路由夹了、库没夹」这种分家。
        # ⚠ 负数归**默认值**而不是下界：`top_k=0` 的含义是「不要结果」，
        #   归 0 等于把「非法输入」渲染成「库里没有」，而那正是要治的病。
        try:
            from indexer.search import TOP_K_DEFAULT, TOP_K_MAX, TOP_K_MIN
        except Exception:                                  # noqa: BLE001
            # 兜底常量。库层还会再夹一次，所以这里错了也不会漏成越界。
            TOP_K_MIN, TOP_K_DEFAULT, TOP_K_MAX = 0, 5, 200
        try:
            tk_raw = int(top_k)
        except (TypeError, ValueError):
            tk_raw = TOP_K_DEFAULT
        tk = (TOP_K_DEFAULT if tk_raw < 0
              else max(TOP_K_MIN, min(tk_raw, TOP_K_MAX)))

        papers: List[Dict[str, Any]] = []
        papers_state = "no_db"
        papers_error = ""
        # 中→英桥接说明（2026-10-02）。库是英文的、用户用中文提问时，
        # 检索器会额外发一条英文支路（见 indexer/search.py）。
        # 这属于「我们悄悄替你做了一件事」，必须回报给调用方：
        # 联网那条路每条结果都带 `query_rewritten_from`
        # （项目规则第 2 条「改写必须可追溯」），本地这条一度算出来就扔。
        zh_bridge = ""
        # ⚠ 必须在 `if retr is not None:` **之外**初始化：`retr` 为 None 时
        #   整个检索块被跳过，而下面那个 return 照样会读这两个变量。
        #   那条路是「压根没有检索器」，给 False 即「不是中文检索没兜住」。
        zh_unbridged = False
        ctx = _get_ctx()
        retr = getattr(ctx, "retriever", None) if ctx is not None else None
        if retr is not None:
            try:
                # ⚠ 只在**真的要限额时**才传这个 kwarg，不是图省事。
                #   `core.contracts.RetrieverLike` 声明的是
                #   `retrieve(query, top_k=5)`，无条件多传一个 kwarg
                #   会把任何鸭子类型的检索器打挂 —— 实测
                #   tests/app/backend/test_search_endpoint_honesty.py 的 stub
                #   立刻 `TypeError: unexpected keyword argument`，
                #   连带 9 条用例红（其中 4 条是变异守卫）。
                #   默认路径（mpp=0）因此逐位不变、契约照旧。
                #
                #   传了却不支持时**不会静默无效**：那个 TypeError 会
                #   被下面的 except 报成 papers_state="error" 并带上
                #   "unexpected keyword argument 'max_per_paper'"，
                #   调用方一眼看得出是「这个检索器不支持该参数」
                #   而不是「库锁了」。
                if mpp > 0:
                    papers = await asyncio.to_thread(
                        retr.retrieve, query, top_k=tk,
                        max_per_paper=mpp) or []
                else:
                    papers = await asyncio.to_thread(
                        retr.retrieve, query, tk) or []
                # 说明在检索**之前**算：即使检索抛异常，这次查询确实
                # 改写过，调用方也该知道（异常信封同样要回传）。
                try:
                    from indexer.search import _bridge_note
                    zh_bridge = _bridge_note(query) or ""
                except Exception:                       # noqa: BLE001
                    zh_bridge = ""
                # 「这次 FTS 手里一个拉丁词都没有」⇒ 整条表达式只有逐字短语。
                # 与 `zh_bridge` 分开算：桥接为空**可能**还留着英文词
                # （"attention 怎么调" 能搜），拿 `not zh_bridge` 顶替会误报。
                try:
                    from indexer.search import zh_query_unsearchable
                    zh_unbridged = zh_query_unsearchable(query)
                except Exception:                       # noqa: BLE001
                    zh_unbridged = False
                if papers:
                    papers_state = "ok"
                else:
                    # 0 命中有太多可能，必须问「索引到底能不能用」——
                    # 检索器里那两处 `except Exception: return []` 会把
                    # 「索引没建 / 库是空的 / 库锁住 / 真的没命中」全吞成
                    # 同一个空列表，而这四者的修法完全不同。
                    # 「库是空的」尤其要命：用户会读成「我查过了，没有」。
                    try:
                        probe = retr.index_status()
                    except Exception as pe:
                        probe = {"ok": False, "detail":
                                 _safe_client_error(pe)}
                    papers_state = "empty" if probe.get("ok") else "no_index"
                    papers_error = str(probe.get("detail", ""))
            except Exception as e:
                papers_state = "error"
                papers_error = _safe_client_error(e)
                if isinstance(e, TypeError) and mpp > 0 and "max_per_paper" in str(e):
                    papers_error = "当前检索器不支持 max_per_paper 参数"
                print(f"[server] 论文检索失败（上报为 error）: {papers_error}",
                      file=sys.stderr)

        memories: List[Dict[str, Any]] = []
        memories_state = "ok"
        memories_error = ""
        try:
            memories = await asyncio.to_thread(_mem().search, query, limit=tk)
        except Exception as e:
            memories_state = "error"
            memories_error = _safe_client_error(e)
            print(f"[server] 记忆检索失败（上报为 error）: {memories_error}",
                  file=sys.stderr)

        # 判据是「**不可用 ≠ 未配置**」：
        #   no_db     库还没导入 —— 首次运行的正常状态，不是故障。
        #             不该把 status 拉下来（否则新装的用户看到一片报错），
        #             但必须给一条真实可执行的下一步。
        #   no_index  库在、却检索不了 —— 这是**故障**，不允许读成 ok。
        #   error     检索抛异常 —— 故障。
        # 只靠 papers_state 是不够的：本端点目前没有任何前端消费方，
        # 只看 status 的调用方会把这两种情况都读成「查了，没有」——
        # 那正是本轮修掉的那个毛病，不能换个字段再犯一次。
        _papers_broken = papers_state in ("no_index", "error")
        _mem_broken = memories_state == "error"
        if _papers_broken or _mem_broken:
            status = "error" if (_papers_broken and _mem_broken) else "partial"
        else:
            status = "ok"
        return {
            "status": status,
            "query": query,
            "papers": papers,
            "memories": memories,
            # 与 chat.py 的 RETR_* 同一套词汇，前端只认一处。
            "papers_state": papers_state,
            "memories_state": memories_state,
            # 非空即有话要说：故障给原因，no_db 给可执行的下一步。
            "papers_error": papers_error or (
                "本地论文库不存在（%s），先导入：python3 scripts/papers/ingest_dpr.py "
                "--db \"%s\"" % (_papers_db_hint(), _papers_db_hint())
                if papers_state == "no_db" else ""),
            "memories_error": memories_error,
            # 「可用」= 这次**真的查了**，而不是「retriever 对象存在」。
            # 旧表达式 `bool(papers) or retriever is not None` 的后半句
            # 只说明有那个对象，检索抛异常时它照样为真 ——
            # 于是「库崩了」被报成「库可用，只是没命中」。
            "papers_available": papers_state in ("ok", "empty"),
            # 哪些中文词被换成了英文去检索；空串 = 没发生桥接。
            # 字段恒在，调用方不用「键不存在」去推断「没桥接」。
            "zh_bridge": zh_bridge,
            # ⚠ 2026-10-06 同族第三处：`zh_unbridged` 与列表接口同名同义。
            #   这里尤其需要它，因为本端点把 `papers_state == "empty"`
            #   并进 `papers_available`（索引确实可用，只是 0 命中），
            #   调用方看到 `available && 0 条` 只能读成「查了，没有」——
            #   而实测 31 句中文科研问句里 20 句（65%）根本没能被检索。
            #   `papers_state` 的取值集合**刻意不动**（多处判据钉着），
            #   改用新键把这层区分补回来。
            "zh_unbridged": zh_unbridged,
            # 回显**实际生效**的限额，而不是回显用户传的值。
            # 传了 -3 或 "abc" 会被归 0；不说的话调用方无从知道
            # 自己那次「要 1 篇」是不是真的一篇。
            "max_per_paper": mpp,
            # ⚠ `top_k` 同理，而且**更要紧**：不夹的话负数会变成
            #   46 条倾泻或 0 条清空（实测），而调用方无从分辨。
            #   `top_k_clamped` 明确说「你要的值没生效」，
            #   免得它把 0 条当成「库里没有」。
            "top_k": tk,
            "top_k_clamped": tk != tk_raw,
        }

    # ── 记忆端点（面板/未来 chat 集成用） ──

    _mem_obj: Dict[str, Any] = {"obj": None}
    _mem_lock = threading.Lock()

    def _mem():
        if _mem_obj["obj"] is None:
            with _mem_lock:
                if _mem_obj["obj"] is None:
                    from memory.manager import MemoryManager
                    _mem_obj["obj"] = MemoryManager(
                        root_dir=str(ensure_data_root()),
                        session_id="api", user_id="default")
        return _mem_obj["obj"]

    @app.get("/api/memory/stats")
    def memory_stats():
        try:
            return {"status": "ok", **(_mem().stats())}
        except Exception as e:
            return {"status": "error", "error": _safe_client_error(e)}

    @app.get("/api/memory/search")
    def memory_search(q: str = "", limit: int = 20):
        try:
            hits = _mem().search((q or "").strip(), limit=limit)
            return {"status": "ok", "results": hits}
        except Exception as e:
            return {"status": "error", "error": _safe_client_error(e), "results": []}

    @app.post("/api/memory/remember")
    def memory_remember(body: Dict[str, Any]):
        body = body or {}
        key = str(body.get("key") or "").strip()
        if not key:
            return {"status": "error", "error": "key 不能为空"}
        try:
            _mem().remember(key, body.get("value"))
            return {"status": "ok"}
        except Exception as e:
            return {"status": "error", "error": _safe_client_error(e)}

    @app.post("/api/memory/notes")
    def memory_add_note(body: Dict[str, Any]):
        body = body or {}
        project = str(body.get("project") or "default")
        text = str(body.get("text") or "").strip()
        if not text:
            return {"status": "error", "error": "text 不能为空"}
        try:
            # ⚠ 2026-10-03：用 `add_note_detailed` 而不是 `add_note`。
            #   正文有 4000 字上限，而旧实现把被截断这件事**整个吞掉**：
            #   6000 字的摘录回 `{"status":"ok"}`，界面弹「✓ 已保存」并清空
            #   草稿 —— 实测磁盘上只剩 4000 字，**丢了 2000 字且零提示**。
            #   「已保存」在这里是**谎报**。
            #   `add_note` 保留（既有判据钉着 is True / is False）。
            info = _mem().mid.add_note_detailed(
                project, text,
                tags=body.get("tags"),
                source=str(body.get("source") or ""),
                # 2026-10-03 加：锚点。「这句话从哪来」原来无处可写
                paper_id=str(body.get("paper_id") or ""),
                section=str(body.get("section") or ""))
            if info is None:
                return {"status": "error", "error": "写入失败"}
            return {
                "status": "ok",
                "error": None,
                # 截断事实（2026-10-03）。前端**必须**据此改文案：
                # 截断时不能说「已保存」，要说清丢了多少。
                "truncated": bool(info.get("truncated")),
                "stored_chars": info.get("stored_chars"),
                "total_chars": info.get("total_chars"),
                "limit": info.get("limit"),
            }
        except Exception as e:
            return {"status": "error", "error": _safe_client_error(e)}

    @app.get("/api/memory/notes")
    def memory_list_notes(project: str = "default",
                          paper_id: str = "", limit: int = 100):
        """读回笔记 —— 2026-10-03 新增，之前**只有 POST 没有 GET**。

        那意味着「记笔记」这个功能是**只写不读**的：能存进去，
        没有任何接口取出来。这不是「前端没接」，是端点本身不存在。

        `paper_id` 非空 → 只返回这篇的摘录，**按阅读顺序**（ts 升序）。
        不传 → 返回该项目的笔记流，**ts 降序**（最新在前）。
        方向不同是刻意的，见 `memory/mid_term.py::notes_for_paper` 的说明。

        ## 诚实性：锚点必须被核对，不能靠「读出来像真的」
        一条摘录指向的论文可能已经被删了 / 从没导入过。
        那种情况下若原样返回，界面上它就是一条**看着正常**的摘录，
        点进去什么也没有 —— 这正是本项目反复在治的
        「故障渲染成没有」。所以每条带 `paper_id` 的笔记都附 `paper_exists`，
        而它是**三态**：

            true   论文在库里
            false  论文**不在**库里（被删了 / 从没导入）—— 否定结论
            null   **查不到**（库打不开 / 路径不对）—— 故障，不是否定结论

        把第三种渲染成第二种，会让用户看着自己明明导入过的论文说
        「已不在库里」，于是重新导入、甚至以为摘录白记了。不可逆。
        """
        try:
            if str(paper_id or "").strip():
                rows = _mem().mid.notes_for_paper(project, paper_id, limit=limit)
            else:
                rows = _mem().mid.notes(project, limit=limit)
        except Exception as e:
            return {"status": "error", "error": _safe_client_error(e),
                    "notes": [], "count": 0}

        out: List[Dict[str, Any]] = []
        # **先收集、一次批量查、再回填** —— 不是每条笔记开一次库。
        # 这个端点一次能返回整个项目的笔记流，逐条查的开销见
        # `_paper_identity_map` 的实测数字。
        pids = [str(n.get("paper_id") or "").strip() for n in rows]
        ident = _paper_identity_map([p for p in pids if p])
        for n, pid in zip(rows, pids):
            item = dict(n)
            if pid:
                info = ident.get(pid) or {}
                item["paper_exists"] = info.get("exists")
                # ⚠⚠ 2026-10-04 真机跑出来才补上：全局摘录列表若只显示
                #   `paper_id`，一屏就是一列 `10.64898/2026.07.13.738284v1`
                #   —— **对研究者等于没说这是哪篇**。他记得的是
                #   「那篇讲行为涌现的」，认出自己记的东西要靠**标题**。
                #   真库 834 篇里 814 篇（97.6%）有中文标题（DPR 的
                #   `meta_json.title_zh`，论文列表显示的就是它）⇒ 中文优先。
                #   ⚠ 两个键**都要给**：中文可能缺（20 篇），
                #     只给一个的话那 20 篇又退化成裸 id。
                title_zh = str(info.get("title_zh") or "").strip()
                title_en = str(info.get("title") or "").strip()
                item["paper_title"] = title_zh or title_en
                item["paper_title_zh"] = title_zh
            out.append(item)
        env = {"status": "ok", "notes": out, "count": len(out),
               "paper_id": str(paper_id or "").strip() or None,
               "ordered_by": "reading" if str(paper_id or "").strip() else "recent"}
        # ⚠ 2026-10-03 补 `total`：按 `paper_id` 查时，`count` 是**返回条数**，
        #   不是这篇共有多少条。`notes_for_paper` 按阅读顺序升序排再 `[:limit]`，
        #   所以 limit 用尽时被丢掉的是**最新**的那批 ——
        #   实测：铺 200 条后记第 201 条，POST 回 ok、界面弹「✓ 已保存」，
        #   而面板 count 仍是 200、刚记的那条不在列表里，磁盘上却有 201 条。
        #   ⇒ 缺 `total` 时界面**无法把「被截断了」说出来**，
        #   「保存成功但读不回来」对用户就等于「系统丢数据」。
        if str(paper_id or "").strip():
            try:
                env["total"] = _mem().mid.count_notes_for_paper(project, paper_id)
            except Exception:
                # 读不到就**不给这个键**，不能给 0 ——
                # 「读不到」不能渲染成「一共 0 条」。
                env["total"] = None
        else:
            # ⚠⚠ 2026-10-04 补：全局笔记流也必须有 `total`。
            #   原来只有带 paper_id 的那条分支给总数，于是走全局流时
            #   `count` = 返回条数 = `len(notes)` —— 两者**恰好相等**，
            #   界面看不出「还有更多」，「显示 200 条」就被读成
            #   「一共就 200 条」。**没有报错、没有假绿，只是少显示了
            #   一部分而不说。**
            #   走这条路的正是「我记过的摘录都在哪」——那正是最需要
            #   知道「是不是全的」的场景。
            try:
                env["total"] = _mem().mid.count_notes(project)
            except Exception:
                env["total"] = None
        return env

    def _paper_identity_map(paper_ids: List[str]) -> Dict[str, Dict[str, Any]]:
        """一批 id → `{exists: 三态, title, title_zh}`。**一次开库**。

        ## 2026-10-04：为什么从 `_paper_exists_map` 改名并扩了返回

        原来只回三态。全局摘录列表接上后，界面上一屏十几条只显示
        `paper_id` —— 一列 `10.64898/2026.07.13.738284v1`，
        **对研究者等于没说这是哪篇**（他记得的是「那篇讲行为涌现的」）。
        ⇒ 一次查询把标题也带出来，**不多开一次库**。
        真库实测：834 篇里 814 篇（97.6%）有 `meta_json.title_zh`。

        ## 为什么必须是批量的（真库实测，不是估的）

        这个端点一次返回该项目的**全部**笔记。逐条调 `get_paper` 时，
        真库单次实测 **1.04ms**（走 404 分支 0.69ms）—— 每条笔记都要
        `_connect()` 一次：

            N= 10 →  10ms      N= 50 →  52ms
            N=200 → 208ms      N=500 → 520ms

        520ms 只为了画几个旗标，而科研用户一次项目记几百条摘录是现实的。
        批量版是 1 次连接 + 1 条 `IN (...)`（分批，见 library 侧注释）。

        ## 逐条版的三代历史（都留在注释里，因为它们各错在不同的地方）

        1. `return library.get_paper(paper_id) is not None`
           —— **恒为 True**。而 `get_paper` 真实返回值表里**没有 None**
           （2026-10-03 打真库实测，见 `library.existing_paper_ids` 与
           `tests/app/backend/test_notes_api.py` 的元判据）：
           存在→裸 dict / 不存在→404 JSONResponse / 库坏→**200+降级信封**。
           第一版的判据**全绿**，因为夹具里的替身老老实在实返回 `None`
           —— 替身比真实实现规整，测的是一个真实代码走不到的分支。

        2. 逐条返回三态版 —— 语义对了，但每次开一次库（上面的实测）。

        3. 批量版（本版）。`degraded_reason` 非 None 时**全部**给 `None`：
           库读不出来是一个**整体故障**，此时任何 id 是不是在库里都不可知，
           绝不能因为「没在命中集合里」就推成「不在库里」。
        """
        ids = [p for p in dict.fromkeys(paper_ids) if p]
        if not ids:
            return {}
        try:
            from app.backend import library
            # ⚠⚠ 2026-10-04：**一次**库查询同时拿存在性与标题。
            #   拆成 `existing_paper_ids` + `paper_identities` 两次调用
            #   = 两次开库 + 两次分批，而两者问的是**同一张表的同一批 id**
            #   —— 520ms 那个量级乘 2，而收益只是多几个字的标题。
            found, reason = library.paper_identities(ids)
        except Exception:
            # 库整个读不出来（含 import 失败）⇒ 查不到，不是「不存在」
            return {p: {"exists": None, "title": "", "title_zh": ""} for p in ids}
        if reason is not None:
            return {p: {"exists": None, "title": "", "title_zh": ""} for p in ids}
        return {p: {"exists": p in found,
                    "title": str((found.get(p) or {}).get("title") or ""),
                    "title_zh": str((found.get(p) or {}).get("title_zh") or "")}
                for p in ids}

    _assert_route_integrity(app)
    log_startup_stage("backend", "success", f"后端就绪（{len(modules)} 个模块）")
    return app


def _current_version() -> str:
    try:
        from app.backend.update import CURRENT_VERSION_STR
        return CURRENT_VERSION_STR
    except Exception:
        return "0.0.0"


_CACHED_APP: Any = None
_APP_INITIALIZED: bool = False
_APP_LOCK = threading.Lock()


def _get_or_create_app():
    global _CACHED_APP, _APP_INITIALIZED
    if not _APP_INITIALIZED:
        with _APP_LOCK:
            if not _APP_INITIALIZED:
                _CACHED_APP = create_app()
                _APP_INITIALIZED = True
    return _CACHED_APP


def __getattr__(name: str):
    if name == "app":
        instance = _get_or_create_app()
        globals()["app"] = instance
        return instance
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> List[str]:
    return sorted(set(globals()) | {"app"})


def _resolve_server_port_options(argv: Optional[List[str]] = None) -> tuple[int, bool]:
    """解析后端监听端口与自动找空闲端口开关。

    端口优先级：``--port N`` > 环境变量 ``APP_PORT`` > 已保存配置 ``general.server_port`` > 7860。
    自动空闲端口优先级：``--auto-port`` > 环境变量 ``APP_AUTO_PORT`` > 已保存配置 ``general.auto_find_free_port`` > False。
    """
    from core.background_service import PREFERRED_PORT, read_saved_port_preferences

    argv = list(sys.argv[1:] if argv is None else argv)
    port: Optional[int] = None
    auto_port: Optional[bool] = None
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--port":
            if i + 1 >= len(argv):
                raise SystemExit("--port 后面要跟端口号")
            raw = argv[i + 1]
            i += 2
        elif a.startswith("--port="):
            raw = a.split("=", 1)[1]
            i += 1
        elif a == "--auto-port":
            auto_port = True
            i += 1
            continue
        else:
            raise SystemExit(
                f"不认识的命令行参数: {a}\n"
                f"本模块只支持 --port N 与 --auto-port（或用环境变量 APP_PORT / APP_AUTO_PORT）。\n"
                f"注意它不转发 uvicorn 的参数 —— 想调别的请改用 "
                f"uvicorn app.backend.server:app。"
            )
        try:
            port = int(raw)
        except ValueError:
            raise SystemExit(f"--port 要一个整数，收到的是 {raw!r}")
        if not (1 <= port <= 65535):
            raise SystemExit(f"端口 {port} 超出 1-65535")

    saved_port, saved_auto = read_saved_port_preferences()
    if port is None:
        env = os.environ.get("APP_PORT", "").strip()
        if env:
            try:
                port = int(env)
            except ValueError:
                raise SystemExit(f"APP_PORT 要一个整数，收到的是 {env!r}")
            if not (1 <= port <= 65535):
                raise SystemExit(f"APP_PORT {port} 超出 1-65535")
        else:
            port = saved_port

    if auto_port is None:
        env_auto = os.environ.get("APP_AUTO_PORT", "").strip().lower()
        if env_auto:
            if env_auto in ("1", "true", "yes", "on"):
                auto_port = True
            elif env_auto in ("0", "false", "no", "off"):
                auto_port = False
            else:
                raise SystemExit(f"APP_AUTO_PORT 要一个布尔值（1/0/true/false），收到的是 {env_auto!r}")
        else:
            auto_port = saved_auto

    return port or PREFERRED_PORT, bool(auto_port)


def _resolve_port(argv: Optional[List[str]] = None) -> int:
    """决定监听端口：``--port N`` > 环境变量 ``APP_PORT`` > 已保存配置 > 7860。"""
    port, _ = _resolve_server_port_options(argv)
    return port


def main() -> None:
    """启动本机后端。"""
    if sys.platform == "win32":
        # Electron 捕获后端输出的管道。统一使用 UTF-8，避免中文日志中断请求。
        for stream in (sys.stdout, sys.stderr):
            configure = getattr(stream, "reconfigure", None)
            if configure is not None:
                configure(encoding="utf-8", errors="backslashreplace")
    asgi_app = _get_or_create_app()
    if asgi_app is None:
        print("⚠️ fastapi 未装。pip install fastapi uvicorn", file=sys.stderr)
        sys.exit(1)
    import uvicorn
    port, auto_port = _resolve_server_port_options()
    if auto_port:
        from core.background_service import find_available_port, is_port_available
        if not is_port_available(port):
            next_start = port + 1 if port < 65535 else 1024
            picked = find_available_port(next_start)
            print(f"⚠️ 端口 {port} 已被占用，已自动选用空闲端口 {picked}")
            port = picked
    uvicorn.run(asgi_app, host="127.0.0.1", port=port, log_level="info")


if __name__ == "__main__":
    main()
