"""架构领域边界守卫：确保高内聚低耦合、精确边级反向依赖棘轮、领域包无环依赖、模块/能力唯一与故障域隔离。"""
from __future__ import annotations

import ast
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend.server import (
    MODULE_SPECS,
    ModuleSpec,
    _register_module_routes,
    create_app,
    find_route_integrity_issues,
)
from core.architecture import (
    DOMAIN_BY_ID,
    STRICT_PURE_CORE_PACKAGES,
    validate_module_manifest,
)

ROOT = Path(__file__).resolve().parents[2]

# 历史遗留扁平 core/*.py 对 app.backend 的精确边级反向导入清单（只减不增；即使旧文件也不允许新增反向依赖边）。
LEGACY_CORE_BACKEND_IMPORT_EDGES = frozenset({
    ("core/app.py", "app.backend.config"),
    ("core/app.py", "app.backend.degradation"),
    ("core/app.py", "app.backend.resources"),
    ("core/blog_sources.py", "app.backend.config"),
    ("core/daily_todos.py", "app.backend.tasks"),
    ("core/feishu_calendar.py", "app.backend.tasks"),
    ("core/format_templates.py", "app.backend.paper_digest"),
    ("core/format_templates.py", "app.backend.research_reports"),
    ("core/github_issues.py", "app.backend.config"),
    ("core/im_pending_actions.py", "app.backend.research_projects"),
    ("core/im_research_chat.py", "app.backend"),
    ("core/im_research_chat.py", "app.backend.chat"),
    ("core/im_research_chat.py", "app.backend.config"),
    ("core/im_research_chat.py", "app.backend.generation_attempts"),
    ("core/im_research_chat.py", "app.backend.personal_memory"),
    ("core/im_research_chat.py", "app.backend.project_chat"),
    ("core/im_research_chat.py", "app.backend.session"),
    ("core/multi_option.py", "app.backend"),
    ("core/multi_option.py", "app.backend.chat"),
    ("core/multi_option.py", "app.backend.config"),
    ("core/multi_option.py", "app.backend.llm_runtime"),
    ("core/quota_command_center.py", "app.backend.budget_relay_api"),
    ("core/research_harness.py", "app.backend"),
    ("core/research_harness.py", "app.backend.chat"),
    ("core/research_harness.py", "app.backend.library"),
    ("core/research_harness.py", "app.backend.personal_memory"),
    ("core/research_harness.py", "app.backend.project_chat"),
    ("core/research_harness.py", "app.backend.research_projects"),
    ("core/research_harness.py", "app.backend.tasks"),
    ("core/scheduled_tasks.py", "app.backend.blog_api"),
    ("core/scheduled_tasks.py", "app.backend.chat"),
    ("core/scheduled_tasks.py", "app.backend.im_bot_gateway"),
    ("core/scheduled_tasks.py", "app.backend.proactive_scheduler"),
    ("core/scheduled_tasks.py", "app.backend.research_projects"),
    ("core/scheduled_tasks.py", "app.backend.research_reports"),
    ("core/scheduled_tasks.py", "app.backend.tasks"),
    ("core/subagent_squads.py", "app.backend.chat"),
    ("core/subagent_squads.py", "app.backend.config"),
    ("core/subagent_squads.py", "app.backend.llm_runtime"),
    ("core/superagent.py", "app.backend.budget_relay_api"),
})


def _extract_imported_modules(py_file: Path) -> set[str]:
    """扫描静态 import、from ... import ...、from app import backend 以及动态 import_module / __import__。"""
    tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if mod:
                found.add(mod)
                for alias in node.names:
                    if alias.name != "*":
                        found.add(f"{mod}.{alias.name}")
        elif isinstance(node, ast.Call):
            fn = node.func
            is_dyn = (
                (isinstance(fn, ast.Name) and fn.id == "__import__")
                or (isinstance(fn, ast.Attribute) and fn.attr == "import_module")
            )
            if is_dyn and node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                found.add(node.args[0].value)
    return found


def _app_backend_targets(py_file: Path) -> set[str]:
    targets: set[str] = set()
    for mod in _extract_imported_modules(py_file):
        if mod == "app.backend" or mod.startswith("app.backend."):
            parts = mod.split(".")
            # 归并到 app.backend 或 app.backend.<submodule> 级别，避免把函数名误拆为不同模块
            targets.add(".".join(parts[:3]) if len(parts) >= 3 else "app.backend")
    return targets


def test_new_core_domain_packages_have_zero_backend_reverse_imports():
    """新核心领域包（execution/architecture/assets/harness）绝对禁止任何形式的 app.backend 反向导入。"""
    violations = []
    for pkg in STRICT_PURE_CORE_PACKAGES:
        pkg_dir = ROOT / pkg
        if not pkg_dir.exists():
            continue
        for py_file in sorted(pkg_dir.rglob("*.py")):
            bad = sorted(_app_backend_targets(py_file))
            if bad:
                violations.append((py_file.relative_to(ROOT).as_posix(), bad))
    assert violations == [], f"核心领域包出现禁止的 app.backend 反向导入: {violations}"


def test_core_reverse_imports_never_grow_beyond_exact_edge_ratchet():
    """核心层不仅禁止新文件反向导入，连历史遗留文件也不允许新增对 app.backend 的反向依赖边。"""
    core_dir = ROOT / "core"
    measured_edges: set[tuple[str, str]] = set()
    for py_file in sorted(core_dir.rglob("*.py")):
        rel = py_file.relative_to(ROOT).as_posix()
        for target in _app_backend_targets(py_file):
            measured_edges.add((rel, target))
    new_edges = sorted(measured_edges - LEGACY_CORE_BACKEND_IMPORT_EDGES)
    assert new_edges == [], (
        f"检测到新增 core -> app.backend 反向依赖边（请改为依赖注入）: {new_edges}"
    )


def test_new_core_domain_packages_form_strict_acyclic_dag():
    """四个新建核心领域包（core.architecture / core.execution / core.assets / core.harness）之间必须严格无环。"""
    pkg_names = {pkg.replace("/", ".") for pkg in STRICT_PURE_CORE_PACKAGES}
    graph: dict[str, set[str]] = {p: set() for p in pkg_names}
    for pkg in STRICT_PURE_CORE_PACKAGES:
        src_pkg = pkg.replace("/", ".")
        pkg_dir = ROOT / pkg
        if not pkg_dir.exists():
            continue
        for py_file in sorted(pkg_dir.rglob("*.py")):
            for mod in _extract_imported_modules(py_file):
                for target_pkg in pkg_names:
                    if target_pkg != src_pkg and (mod == target_pkg or mod.startswith(target_pkg + ".")):
                        graph[src_pkg].add(target_pkg)

    visiting: set[str] = set()
    visited: set[str] = set()
    cycles: list[list[str]] = []

    def dfs(node: str, path: list[str]) -> None:
        visiting.add(node)
        for nxt in sorted(graph[node]):
            if nxt in visiting:
                cycles.append(path[path.index(nxt):] + [nxt])
            elif nxt not in visited:
                dfs(nxt, path + [nxt])
        visiting.remove(node)
        visited.add(node)

    for node in sorted(graph):
        if node not in visited:
            dfs(node, [node])

    assert cycles == [], f"核心领域包之间存在循环依赖环: {cycles}"


def test_server_module_specs_classified_with_unique_capabilities():
    """所有后端 ModuleSpec 均归属有效领域，模块名与能力 ID 均唯一。"""
    manifest = [
        {
            "name": spec.name,
            "module": spec.module,
            "domain": spec.domain,
            "capabilities": spec.capabilities,
        }
        for spec in MODULE_SPECS
    ]
    errors, _ = validate_module_manifest(manifest)
    assert errors == [], f"ModuleSpec 清单校验失败: {errors}"
    for spec in MODULE_SPECS:
        assert spec.domain in DOMAIN_BY_ID
        assert spec.capabilities, f"ModuleSpec {spec.name} 必须声明至少一个能力 ID"

    # 负控：重复能力 ID 或未知领域必须阻断
    bad_errors, _ = validate_module_manifest([
        {"name": "a", "module": "m.a", "domain": "execution", "capabilities": ("dup.cap",)},
        {"name": "b", "module": "m.b", "domain": "unknown_domain", "capabilities": ("dup.cap",)},
    ])
    assert len(bad_errors) >= 2


def test_domain_fault_isolation_and_architecture_introspection():
    """单模块注册异常只降级其所属领域，不拖垮其他领域，且 /api/architecture/* 如实报告。"""
    app = FastAPI()
    specs = (
        ModuleSpec("good_mod", "app.backend.appearance_api", "register_appearance_routes",
                   priority=10, domain="workspace", capabilities=("test.good",)),
        ModuleSpec("bad_mod", "app.backend.__nonexistent_fault_module__", "register_none",
                   priority=20, domain="execution", capabilities=("test.bad",)),
    )
    registered = _register_module_routes(app, specs=specs)
    assert "good_mod" in registered
    assert "bad_mod" not in registered

    client = TestClient(app)
    resp = client.get("/api/architecture/domains")
    assert resp.status_code == 200
    data = resp.json()
    domains = {d["id"]: d for d in data["domains"]}
    assert domains["workspace"]["health"] == "ok"
    assert domains["execution"]["health"] == "down"
    assert "execution" in data["fault_domains"]
    assert "workspace" not in data["fault_domains"]

    # 重复能力 ID 在注册期必须立即 fail-fast
    with pytest.raises(RuntimeError, match="Module manifest validation failed"):
        _register_module_routes(
            FastAPI(),
            specs=(
                ModuleSpec("m1", "app.backend.appearance_api", "register_appearance_routes",
                           domain="workspace", capabilities=("same.cap",)),
                ModuleSpec("m2", "app.backend.feedback", "register_feedback_routes",
                           domain="platform", capabilities=("same.cap",)),
            ),
        )


def test_full_app_route_integrity_and_domain_catalog():
    """完整 FastAPI 应用无重复 (method, path) 与路由遮蔽，且领域目录端点可达。"""
    app = create_app()
    assert find_route_integrity_issues(app) == []
    client = TestClient(app)
    resp = client.get("/api/architecture/domains")
    assert resp.status_code == 200
    payload = resp.json()
    assert len(payload["domains"]) == 6
    assert payload["duplicate_modules"] == []
    assert payload["duplicate_capabilities"] == []
