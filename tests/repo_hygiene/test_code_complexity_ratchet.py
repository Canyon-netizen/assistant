"""代码可读性与复杂度防反弹棘轮守卫。

防止新增超大单文件、过期行号日志回流，以及 onboarding/message 反馈文件再次碰撞。
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
NEW_FILE_MAX_LINES = 1000
_SKIP_PREFIXES = ("tests/", "docs/", "plans/", "website/", "app/frontend/vendor/", "benchmarks/")
_STALE_IGNORED_LOG_RE = re.compile(r'Ignored error in [^\n"]+:\d+:')

# 历史超 1000 行的生产代码文件基线（只减不增；拆小后请同步下调对应上限或移出清单）
LEGACY_LARGE_FILE_MAX_LINES: dict[str, int] = {
    "app/frontend/js/papers.js": 8255,
    "app/frontend/js/chat.js": 7250,
    "app/backend/chat.py": 6573,
    "app/backend/library.py": 5454,
    "indexer/search.py": 4984,
    "app/backend/im_bot_gateway.py": 3092,
    "app/frontend/js/workflow-client.js": 2818,
    "core/research_harness.py": 2482,
    "skills/arxiv_search.py": 2362,
    "scripts/minimax_quota_daemon.py": 2301,
    "core/cli_agents.py": 2298,
    "app/frontend/js/settings.js": 2280,
    "workflows/engine.py": 2231,
    "app/frontend/js/quota-command-center.js": 2209,
    "app/frontend/js/gpu-cluster.js": 1876,
    "app/backend/server.py": 1831,
    "app/frontend/js/proactive-client.js": 1728,
    "scripts/backfill_embeddings.py": 1664,
    "skills/router.py": 1592,
    "app/backend/export.py": 1587,
    "core/domain_evolution.py": 1528,
    "core/figure_advisor.py": 1519,
    "scripts/doctor_papers.py": 1517,
    "app/frontend/js/onboarding.js": 1497,
    "app/frontend/js/workspace-harness.js": 1458,
    "core/superagent.py": 1456,
    "skills/web_search.py": 1425,
    "app/backend/installer.py": 1384,
    "skills/paper_evidence_audit.py": 1369,
    "core/quota_command_center.py": 1305,
    "app/frontend/js/paper-studio.js": 1289,
    "app/backend/agent_hub.py": 1251,
    "core/quota_harvester.py": 1248,
    "app/frontend/js/workflow-graph.js": 1242,
    "core/quota_knowledge.py": 1216,
    "app/frontend/js/code-workbench.js": 1213,
    "app/backend/gpu_cluster_api.py": 1201,
    "app/frontend/js/agent-hub.js": 1191,
    "app/backend/intelligence/intelligence.py": 1182,
    "app/backend/workflows_api.py": 1161,
    "app/frontend/js/ideation-workbench.js": 1130,
    "app/frontend/js/budget-relay.js": 1123,
    "app/frontend/js/model-manager.js": 1116,
    "core/execution/migration.py": 1110,
    "app/backend/arxiv_pull_api.py": 1101,
    "app/backend/config.py": 1073,
    "app/installer/ollama.py": 1072,
    "app/frontend/js/superagent-console.js": 1056,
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
