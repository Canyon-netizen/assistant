"""Regression tests for AutoResearch Markdown summary excerpt truncation."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.autoresearch_sessions import _safe_md_excerpt, build_structured_summary  # noqa: E402


def test_safe_md_excerpt_closes_unbalanced_tokens_at_truncation():
    long_text = (
        "- **要点一** 这是一段比较长的分析内容，用于测试在 800 字符边界附近截断时。\n"
        * 14
        + "- [ ] **P1｜未闭合的加粗标题被截断在这里"
        + "很长很长的尾巴" * 10
    )
    excerpt = _safe_md_excerpt(long_text, limit=800)
    assert len(excerpt) <= 810
    last_line = excerpt.splitlines()[-1]
    assert last_line.count("**") % 2 == 0, f"Unbalanced ** in last line: {last_line!r}"

    fenced = "```python\n" + ("print('hello')\n" * 80)
    fenced_excerpt = _safe_md_excerpt(fenced, limit=200)
    assert fenced_excerpt.count("```") % 2 == 0


def test_build_structured_summary_separates_unit_title_from_heading_or_table():
    summary = build_structured_summary(
        profile={"profile_id": "codex_cli", "model": "gpt-6.2-sol", "pacing_mode": "rolling_harvest"},
        executed_units=[
            {
                "unit_id": "u1",
                "title": "阶段定位索引",
                "operator_id": "context_anchor",
                "track": "project_advance",
                "output": "| 阶段 | 缺口 |\n|---|---|\n| L1 | 无 |",
            },
            {
                "unit_id": "u2",
                "title": "方向修订建议",
                "operator_id": "direction_revision",
                "track": "project_advance",
                "output": "#### Paper 1｜实验\n\n- **目标** 完整闭环",
            },
        ],
        deliverables=["a.md"],
        proposals_created=0,
        plan_summary={"web_papers": []},
        pacing_reason="test",
        tokens_used=100,
        cache_hit_rate_pct=50,
        stopped_reason="done",
    )
    md = summary["markdown"]
    assert "阶段定位索引：|" not in md
    assert "方向修订建议：###" not in md
    assert "#### 阶段定位索引\n\n| 阶段 | 缺口 |" in md
    assert "#### 方向修订建议\n\n#### Paper 1｜实验" in md
