r"""Tests for report_generator outline (B-019-1)."""
from __future__ import annotations

from pathlib import Path

import pytest

from skills.research.report_generator import (
    build_outline,
    render_outline_markdown,
    scan_results,
    run,
)


# ─── 临时产物目录夹具 ────────────────────────────────────────────────────────


@pytest.fixture
def runs_dir(tmp_path):
    """构造一个模拟 runs/ 目录：

    config.yaml        → configs
    metrics.json       → metrics（顶层 key 抽取）
    metrics_extra.json → metrics
    results.csv        → tables
    acc.png            → figures
    notes.md           → notes
    misc.txt           → notes
    plain.json         → notes（无 metric 前缀）
    """
    runs = tmp_path / "runs"
    runs.mkdir()
    (runs / "config.yaml").write_text("lr: 0.001\nbatch: 32\n", encoding="utf-8")
    (runs / "metrics.json").write_text(
        '{"loss": 0.1, "acc": 0.9, "f1": 0.85}', encoding="utf-8"
    )
    (runs / "metrics_extra.json").write_text(
        '{"bleu": 0.7}', encoding="utf-8"
    )
    (runs / "results.csv").write_text(
        "model,acc\nbaseline,0.80\nours,0.90\n", encoding="utf-8"
    )
    (runs / "acc.png").write_bytes(b"\x89PNG\r\n\x1a\nfake")
    (runs / "notes.md").write_text("# 分析\n- 发现 ...", encoding="utf-8")
    (runs / "misc.txt").write_text("实验者的零散笔记", encoding="utf-8")
    # 没有 metric 前缀的 json → notes（避免抢分类）
    (runs / "plain.json").write_text('{"hello": "world"}', encoding="utf-8")
    return runs


# ─── scan_results ─────────────────────────────────────────────────────────────


class TestScanResults:
    """目录扫描 + 五类归档。"""

    def test_classifies_into_five_buckets(self, runs_dir):
        inv = scan_results(str(runs_dir))
        assert set(inv.keys()) == {"metrics", "tables", "figures", "configs", "notes"}
        assert len(inv["configs"]) == 1
        assert len(inv["metrics"]) == 2
        assert len(inv["tables"]) == 1
        assert len(inv["figures"]) == 1
        # notes：notes.md + misc.txt + plain.json = 3
        assert len(inv["notes"]) == 3

    def test_metrics_extracts_top_level_keys(self, runs_dir):
        inv = scan_results(str(runs_dir))
        # 找到 metrics.json 那条
        main = next(x for x in inv["metrics"] if x["path"] == "metrics.json")
        assert "keys" in main
        assert main["keys"] == ["acc", "f1", "loss"]

    def test_paths_relative_to_root(self, runs_dir):
        inv = scan_results(str(runs_dir))
        for item in inv["configs"] + inv["tables"] + inv["figures"]:
            assert not Path(item["path"]).is_absolute()

    def test_size_bytes_populated(self, runs_dir):
        inv = scan_results(str(runs_dir))
        for item in inv["configs"]:
            assert item["size_bytes"] > 0

    def test_missing_directory_raises(self, tmp_path):
        with pytest.raises(FileNotFoundError):
            scan_results(str(tmp_path / "does-not-exist"))

    def test_subdirectories_scanned(self, tmp_path):
        """rglob 会扫到子目录里的文件。"""
        (tmp_path / "sub").mkdir()
        (tmp_path / "sub" / "config.yaml").write_text("x: 1", encoding="utf-8")
        inv = scan_results(str(tmp_path))
        assert any("sub/config.yaml" in x["path"] for x in inv["configs"])


# ─── build_outline ────────────────────────────────────────────────────────────


class TestBuildOutline:
    """按五节骨架拼装大纲。"""

    def test_all_ok_when_assets_present(self, runs_dir):
        inv = scan_results(str(runs_dir))
        outline = build_outline(inv, title="My Run", root=str(runs_dir))

        assert outline["title"] == "My Run"
        assert outline["root"] == str(runs_dir)
        assert outline["assets_total"] == 8
        assert outline["missing"] == []
        assert len(outline["sections"]) == 5

    def test_empty_dir_marks_setup_results_figures_missing(self, tmp_path):
        (tmp_path / "empty").mkdir()
        inv = scan_results(str(tmp_path / "empty"))
        outline = build_outline(inv)
        # 没有 configs/metrics/tables/figures → 缺；discussion/conclusion 是 manual
        assert sorted(outline["missing"]) == ["figures", "results", "setup"]
        # discussion / conclusion 永远是 manual
        for sec in outline["sections"]:
            if sec["id"] in {"discussion", "conclusion"}:
                assert sec["status"] == "manual"

    def test_section_status_reflects_sources(self):
        inv = {
            "configs": [{"path": "c.yaml", "size_bytes": 1}],
            "metrics": [], "tables": [], "figures": [], "notes": [],
        }
        outline = build_outline(inv)
        sec_by_id = {s["id"]: s for s in outline["sections"]}
        assert sec_by_id["setup"]["status"] == "ok"
        assert sec_by_id["results"]["status"] == "missing"
        assert sec_by_id["figures"]["status"] == "missing"
        assert sec_by_id["discussion"]["status"] == "manual"
        assert sec_by_id["conclusion"]["status"] == "manual"

    def test_metrics_and_tables_both_in_results(self):
        inv = {
            "configs": [], "metrics": [{"path": "m.json", "size_bytes": 1}],
            "tables": [{"path": "t.csv", "size_bytes": 1}],
            "figures": [], "notes": [],
        }
        outline = build_outline(inv)
        results = next(s for s in outline["sections"] if s["id"] == "results")
        assert len(results["sources"]) == 2


# ─── render_outline_markdown ──────────────────────────────────────────────────


class TestRenderOutlineMarkdown:
    """大纲 → markdown 骨架。"""

    def test_includes_section_titles(self, runs_dir):
        inv = scan_results(str(runs_dir))
        outline = build_outline(inv, title="My Run")
        md = render_outline_markdown(outline)

        assert md.startswith("# My Run")
        assert "## 实验设置" in md
        assert "## 主要结果" in md
        assert "## 图表" in md
        assert "## 分析与讨论" in md
        assert "## 结论" in md

    def test_missing_section_has_html_comment(self, tmp_path):
        (tmp_path / "empty").mkdir()
        outline = build_outline(scan_results(str(tmp_path / "empty")))
        md = render_outline_markdown(outline)
        assert "<!-- 缺少数据源：请先补齐 setup 的产物 -->" in md
        assert "<!-- 缺少数据源：请先补齐 results 的产物 -->" in md

    def test_ok_section_includes_source_comments(self, runs_dir):
        inv = scan_results(str(runs_dir))
        outline = build_outline(inv)
        md = render_outline_markdown(outline)
        assert "<!-- source: config.yaml -->" in md
        assert "<!-- source: acc.png -->" in md

    def test_manual_section_has_todo_placeholder(self):
        outline = build_outline({"configs": [], "metrics": [],
                                 "tables": [], "figures": [], "notes": []})
        md = render_outline_markdown(outline)
        # 结论章节是 manual，没有数据源，但仍带 TODO
        assert "## 结论" in md
        # TODO 在结论或讨论前
        assert "_TODO:" in md


# ─── run() action=outline ─────────────────────────────────────────────────────


class TestRunOutline:
    """run() 的 outline 分支总入口。"""

    def test_outline_requires_root(self):
        result = run(action="outline")
        assert "error" in result
        assert "root" in result["error"]

    def test_outline_missing_dir_returns_error(self, tmp_path):
        result = run(action="outline", root=str(tmp_path / "ghost"))
        assert "error" in result

    def test_outline_returns_full_structure(self, runs_dir):
        result = run(action="outline", root=str(runs_dir), title="Test")
        assert "error" not in result
        assert result["title"] == "Test"
        assert result["assets_total"] == 8
        assert "sections" in result
        assert "markdown" in result
        assert "outline_yaml" in result

    def test_outline_yaml_roundtrips(self, runs_dir):
        """YAML 字符串能解析回 build_outline 的结果（契约稳定）。"""
        import yaml
        result = run(action="outline", root=str(runs_dir))
        parsed = yaml.safe_load(result["outline_yaml"])
        assert parsed["title"] == result["title"]
        assert len(parsed["sections"]) == len(result["sections"])
        assert parsed["missing"] == result["missing"]

    def test_outline_yaml_output_writes_file(self, runs_dir, tmp_path):
        out = tmp_path / "outline.yaml"
        result = run(action="outline", root=str(runs_dir), output=str(out))
        assert out.exists()
        assert "output" in result
        # 写回后还能 load 回 dict
        import yaml
        loaded = yaml.safe_load(out.read_text(encoding="utf-8"))
        assert "sections" in loaded

    def test_outline_md_output_writes_file(self, runs_dir, tmp_path):
        out = tmp_path / "outline.md"
        result = run(action="outline", root=str(runs_dir), output=str(out))
        assert out.exists()
        content = out.read_text(encoding="utf-8")
        assert content.startswith("# ")

    def test_unknown_action_returns_error(self):
        result = run(action="bogus")
        assert "error" in result
        assert "valid_actions" in result