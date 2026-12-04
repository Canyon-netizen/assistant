"""架构领域边界守卫：确保高内聚低耦合、零新反向依赖、模块/能力唯一与故障域隔离。"""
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

# 历史遗留扁平 core/*.py 对 app.backend 的反向导入清单（只减不增；严禁任何新文件进入此列表）。
LEGACY_CORE_BACKEND_IMPORTS = frozenset({
    "core/app.py",
    "core/blog_sources.py",
    "core/daily_todos.py",
    "core/feishu_calendar.py",
    "core/format_templates.py",
    "core/github_issues.py",
    "core/im_pending_actions.py",
    "core/im_research_chat.py",
    "core/multi_option.py",
    "core/quota_command_center.py",
    "core/research_harness.py",
    "core/scheduled_tasks.py",
    "core/subagent_squads.py",
    "core/superagent.py",
})


def _imports_app_backend(py_file: Path) -> bool:
    tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "app.backend" or alias.name.startswith("app.backend."):
                    return True
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if mod == "app.backend" or mod.startswith("app.backend."):
                return True
    return False


def test_new_core_domain_packages_have_zero_backend_reverse_imports():
    """新核心领域包（execution/architecture/assets/harness）绝对禁止反向依赖 app.backend。"""
    violations = []
    for pkg in STRICT_PURE_CORE_PACKAGES:
        pkg_dir = ROOT / pkg
        if not pkg_dir.exists():
            continue
        for py_file in sorted(pkg_dir.rglob("*.py")):
            if _imports_app_backend(py_file):
                violations.append(str(py_file.relative_to(ROOT)))
    assert violations == [], f"核心领域包出现禁止的 app.backend 反向导入: {violations}"


def test_core_reverse_imports_never_grow_beyond_legacy_ratchet():
    """核心层任何新建文件均不得引入对 app.backend 的反向导入（只减不增棘轮）。"""
    core_dir = ROOT / "core"
    measured = {
        py_file.relative_to(ROOT).as_posix()
        for py_file in sorted(core_dir.rglob("*.py"))
        if _imports_app_backend(py_file)
    }
    new_offenders = sorted(measured - LEGACY_CORE_BACKEND_IMPORTS)
    assert new_offenders == [], (
        f"检测到新增 core -> app.backend 反向依赖（请改为依赖注入）: {new_offenders}"
    )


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
