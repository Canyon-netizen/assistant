"""代码可读性与复杂度防反弹棘轮守卫。

防止新增超大单文件、过期行号日志回流，以及 onboarding/message 反馈文件再次碰撞。
"""
from __future__ import annotations

import ast
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
NEW_FILE_MAX_LINES = 1000
_SKIP_PREFIXES = ("tests/", "docs/", "plans/", "website/", "benchmarks/", "harness/")
_STALE_IGNORED_LOG_RE = re.compile(r'Ignored error in [^\n"]+:\d+:')

# 历史超 1000 行的生产代码文件基线（只减不增；拆小后请同步下调对应上限或移出清单）
LEGACY_LARGE_FILE_MAX_LINES: dict[str, int] = {
    "app/backend/chat.py": 6573,
    "app/backend/library.py": 5454,
    "indexer/search.py": 4984,
    "app/backend/im_bot_gateway.py": 3092,
    "core/research_harness.py": 2482,
    "skills/research/arxiv_search.py": 2362,
    "scripts/quota/minimax_quota_daemon.py": 2211,
    "core/cli_agents.py": 2298,
    "workflows/engine.py": 2231,
    "app/backend/server.py": 1831,
    "scripts/papers/backfill_embeddings.py": 1664,
    "skills/router.py": 1592,
    "app/backend/export.py": 1587,
    "core/domain_evolution.py": 1528,
    "core/figure_advisor.py": 1519,
    "scripts/papers/doctor_papers.py": 1517,
    "core/superagent.py": 1456,
    "skills/network/web_search.py": 1425,
    "app/backend/installer.py": 1384,
    "skills/research/paper_evidence_audit.py": 1369,
    "core/quota_command_center.py": 1241,
    "app/backend/agent_hub.py": 1251,
    "core/quota_harvester.py": 1238,
    "core/quota_knowledge.py": 1216,
    "app/backend/gpu_cluster_api.py": 1201,
    "app/backend/intelligence/intelligence.py": 1182,
    "app/backend/workflows_api.py": 1161,
    "core/execution/migration.py": 1110,
    "app/backend/arxiv_pull_api.py": 1101,
    "app/backend/config.py": 1073,
    "app/installer/ollama.py": 1072,
    "core/runtime_relay_client.py": 1045,
    "core/subagent_squads.py": 1044,
    "core/gpu_antiban.py": 1008,
    "reading/latex_citation_audit.py": 1005,
}


def _tracked_prod_files() -> list[str]:
    out = subprocess.check_output(["git", "-C", str(ROOT), "ls-files"], text=True)
    result: list[str] = []
    for rel in out.splitlines():
        if not rel.endswith((".py", ".js")):
            continue
        if rel.startswith(_SKIP_PREFIXES):
            continue
        parts = rel.split("/")
        if "tests" in parts or "vendor" in parts:
            continue
        base = parts[-1]
        if base.startswith("test_") or ".test." in base or ".spec." in base:
            continue
        if (ROOT / rel).is_file():
            result.append(rel)
    return result


def test_production_files_respect_size_ratchet() -> None:
    """新文件不得超过 1000 行，既有超大文件只许减不许涨。"""
    new_oversized: list[tuple[str, int]] = []
    legacy_grown: list[tuple[str, int, int]] = []

    for rel in _tracked_prod_files():
        lines = len((ROOT / rel).read_text(encoding="utf-8", errors="replace").splitlines())
        if rel in LEGACY_LARGE_FILE_MAX_LINES:
            cap = LEGACY_LARGE_FILE_MAX_LINES[rel]
            if lines > cap:
                legacy_grown.append((rel, lines, cap))
        elif lines > NEW_FILE_MAX_LINES:
            new_oversized.append((rel, lines))

    assert not new_oversized, (
        f"存在超过 {NEW_FILE_MAX_LINES} 行的新生产文件（请拆分为小模块）: {new_oversized}"
    )
    assert not legacy_grown, (
        f"既有大文件行数突破防反弹棘轮上限（只减不增）: {legacy_grown}"
    )


def test_no_stale_line_numbers_in_ignored_error_logs() -> None:
    """禁止在生产代码保留带硬编码过期行号的 `Ignored error in file:lineno` 日志。"""
    hits: list[str] = []
    for rel in _tracked_prod_files():
        if not rel.endswith(".py"):
            continue
        txt = (ROOT / rel).read_text(encoding="utf-8", errors="replace")
        if _STALE_IGNORED_LOG_RE.search(txt):
            hits.append(rel)
    assert not hits, f"发现带硬编码行号的 Ignored error 日志: {hits}"


def test_feedback_stores_do_not_collide() -> None:
    """onboarding 反馈与消息反馈必须使用各自独立的持久化文件。"""
    import app.backend.feedback as msg_fb
    import app.onboarding.feedback as ob_fb

    assert ob_fb.STATE_FILE.name != msg_fb.FEEDBACK_FILE.name
    assert ob_fb.STATE_FILE.resolve() != msg_fb.FEEDBACK_FILE.resolve()


def _tracked_files_under(prefix: str, suffixes: tuple[str, ...]) -> list[str]:
    out = subprocess.check_output(["git", "-C", str(ROOT), "ls-files"], text=True)
    return [
        rel
        for rel in out.splitlines()
        if rel.startswith(prefix) and rel.endswith(suffixes) and (ROOT / rel).is_file()
    ]


def test_legacy_frontend_removed() -> None:
    """旧版 7860 app/frontend/ 已由 harness Nexus 工作台替代，不得回流。"""
    assert not (ROOT / "app/frontend").exists(), "旧版 app/frontend 目录不应再存在"


def test_backend_atomic_io_is_single_source() -> None:
    """除 core/io_utils.py 与 core/file_io.py 外，禁止在生产代码重新实现原子临时文件写入。"""
    target_names = {
        "atomic_json_write",
        "_atomic_write_json",
        "_atomic_write_text",
        "_atomic_text",
        "_atomic_write",
    }
    bad: list[str] = []
    for rel in _tracked_prod_files():
        if not rel.endswith(".py") or rel in {"core/io_utils.py", "core/file_io.py"}:
            continue
        txt = (ROOT / rel).read_text(encoding="utf-8", errors="replace")
        try:
            tree = ast.parse(txt, filename=rel)
        except SyntaxError:
            continue
        for node in tree.body:
            if isinstance(node, ast.FunctionDef) and node.name in target_names:
                has_raw_io = False
                for c in ast.walk(node):
                    if not isinstance(c, ast.Call):
                        continue
                    if isinstance(c.func, ast.Name) and c.func.id in {"mkstemp", "NamedTemporaryFile"}:
                        has_raw_io = True
                    elif isinstance(c.func, ast.Attribute):
                        if c.func.attr in {"mkstemp", "NamedTemporaryFile"}:
                            has_raw_io = True
                        elif c.func.attr == "replace" and isinstance(c.func.value, ast.Name) and c.func.value.id == "os":
                            has_raw_io = True
                if has_raw_io:
                    bad.append(f"{rel}:{node.name}")
    assert not bad, f"发现重复实现原子文件写入（请复用 core.io_utils）: {bad}"


def test_quota_time_window_is_single_source() -> None:
    """除 core/quota/schedule.py 外，禁止在生产代码重复定义配额时间窗常量、函数或小时判定逻辑。"""
    const_names = {
        "MINIMAX_OFF_PEAK_WINDOW",
        "MINIMAX_OFF_PEAK_DISCOUNT_WINDOW",
        "OFF_PEAK_DEFAULT_WINDOW",
        "OFF_PEAK_START_GUARD_S",
    }
    func_names = {
        "validate_nightly_window",
        "format_nightly_window",
        "format_active_window",
        "is_in_hour_window",
        "is_full_day_window",
        "in_active_hours",
        "can_open_new_window",
        "seconds_until_active_hours",
        "in_nightly_ingest_window",
        "_nightly_hours",
        "read_charter_active_policy",
        "read_charter_nightly_policy",
    }
    hour_regex_literal = r"(?:[01]?[0-9]|2[0-3])-(?:[01]?[0-9]|2[0-3])"
    bad: list[str] = []
    for rel in _tracked_prod_files():
        if not rel.endswith(".py") or rel == "core/quota/schedule.py":
            continue
        txt = (ROOT / rel).read_text(encoding="utf-8", errors="replace")
        if hour_regex_literal in txt or "start <= hour <= end" in txt:
            bad.append(f"{rel}:hour_window_logic")
        try:
            tree = ast.parse(txt, filename=rel)
        except SyntaxError:
            continue
        for node in tree.body:
            if isinstance(node, ast.FunctionDef) and node.name in func_names:
                bad.append(f"{rel}:def {node.name}")
            elif isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id in const_names:
                        bad.append(f"{rel}:{target.id}")
            elif isinstance(node, ast.AnnAssign):
                if isinstance(node.target, ast.Name) and node.target.id in const_names:
                    bad.append(f"{rel}:{node.target.id}")
    assert not bad, f"发现重复实现配额时间窗逻辑（请复用 core.quota.schedule）: {bad}"


def _css_top_level_layer_blocks(rel: str) -> list[str]:
    """提取 CSS 文件顶层块头（跳过注释与字符串），并校验花括号严格配对。"""
    src = re.sub(r"/\*[\s\S]*?\*/", " ", (ROOT / rel).read_text(encoding="utf-8"))
    stack: list[str] = []
    top_heads: list[str] = []
    start = 0
    for m in re.finditer(r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|[{}]', src):
        tok = m.group(0)
        if tok == "{":
            head = re.sub(r"\s+", " ", src[start:m.start()].strip())
            if not stack:
                top_heads.append(head)
            stack.append(head)
            start = m.end()
        elif tok == "}":
            assert stack, f"{rel} 存在多余右花括号"
            stack.pop()
            start = m.end()
    assert not stack, f"{rel} 存在未闭合的 CSS 花括号"
    return top_heads


def test_removed_zero_ref_subpackages_stay_absent() -> None:
    """已清理的零引用历史子包与根软链不得回流。"""
    for rel in ("sdk", "plugin_sdk", "workflow_editor"):
        assert not (ROOT / rel).exists(), f"零引用目录/软链 {rel} 不应存在"


def test_scripts_root_stays_organized() -> None:
    """scripts/ 根目录仅保留包入口与 CI/Makefile 硬编码脚本，新增脚本须归入职能子包。"""
    allowed_root = {
        "__init__.py",
        "changelog.py",
        "ci_auto_issue_on_failure.py",
        "ci_auto_release_on_bump.py",
        "ci_pr_auto_approve_merge.py",
        "ci_publish_draft_release.py",
        "ci_release_gate.py",
        "ci_secret_scan.py",
        "gate_smoke.py",
        "gen_test_dirs.py",
        "make_icon.py",
        "test_entry_report.py",
        "tree_fingerprint.py",
        "write_source_manifest.py",
    }
    found = {p.name for p in (ROOT / "scripts").iterdir() if p.is_file()}
    extra = sorted(found - allowed_root)
    assert not extra, f"scripts/ 根目录出现未归类扁平脚本（请移入对应子包）: {extra}"


def test_skills_root_has_no_flat_skill_files() -> None:
    """skills/ 根目录仅保留包入口与路由框架文件，技能实现与元数据必须归入 8 大领域子包。"""
    allowed_root = {
        "__init__.py",
        "cli.py",
        "registry.py",
        "router.py",
        "router_registry.py",
        "router_extensions.py",
        "executor.py",
        "_sandbox_runtime.py",
        "_research_habits.py",
        "registry.yaml",
        "registry.json",
        "README.md",
        "glossary.example.json",
    }
    found = {p.name for p in (ROOT / "skills").iterdir() if p.is_file()}
    extra = sorted(found - allowed_root)
    assert not extra, f"skills/ 根目录出现未归类扁平技能文件（请放入 8 大领域子包）: {extra}"
