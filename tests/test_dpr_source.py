"""pytest tests for the DPR → library adapter (db/dpr_source.py).

Fixtures reproduce DPR's on-disk layout (docs/papers/YYYY/MM/DD/<id>-<slug>.md
plus a same-named .txt) in a tmp dir, so these are hermetic and do not depend on
the real library being present. A final smoke test exercises the real corpus
when it is available.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from db.dpr_source import (
    CARD_MIN_CHARS,
    abstract_en,
    chunk_source,
    full_title,
    ingest_dpr,
    iter_papers,
    iter_unique_papers,
    paper_files,
    paper_id_of,
    parse_frontmatter,
)


_ZH = "这是一段用于测试的中文内容，长度接近真实论文的分析字段，以便卡片超过最小长度阈值。"


def _paper(root: Path, date: str, pid: str, slug: str = "some-paper",
           *, tldr=None, abstract=None,
           title="A Title", txt_body="full text " * 40, txt_bytes=None, score="9.0"):
    """Write one DPR paper (.md + .txt) under root/docs/papers/<date>/.

    Field lengths mirror the real corpus: DPR's cards run ~1900 chars, and a
    fixture that is too short would be (correctly) skipped by CARD_MIN_CHARS.
    """
    tldr = tldr if tldr is not None else "摘要：" + _ZH * 2
    abstract = abstract if abstract is not None else "This is the original English abstract. " * 6
    y, m, d = date.split("-")
    day = root / "docs" / "papers" / y / m / d
    day.mkdir(parents=True, exist_ok=True)
    stem = f"{pid}-{slug}"
    body = (
        "---\n"
        f'title: "{title}"\n'
        f"date: {date}\n"
        f'score: {score}\n'
        f'source: arxiv\n'
        f'pdf: "https://arxiv.org/pdf/{pid}"\n'
        f"tldr: {tldr}\n"
        f"motivation: 研究动机{_ZH}\n"
        f"method: 方法{_ZH}\n"
        f"result: 结果{_ZH}\n"
        f"conclusion: 结论{_ZH}\n"
        "---\n\n"
        f"# {title}\n\n## Abstract\n\n{abstract}\n\n## Introduction\n\nIntro body.\n"
    )
    md = day / f"{stem}.md"
    md.write_text(body, encoding="utf-8")
    txt = day / f"{stem}.txt"
    if txt_bytes is None:
        txt.write_text(txt_body, encoding="utf-8")
    else:
        txt.write_bytes(b"x" * txt_bytes)
    return md


class TestFrontmatterAndIds:
    def test_parse_frontmatter_reads_top_level_keys(self, tmp_path):
        md = _paper(tmp_path, "2026-08-23", "2608.14945v1", score="8.5")
        meta = parse_frontmatter(md)
        assert meta["score"] == "8.5"
        assert meta["source"] == "arxiv"
        assert meta["date"] == "2026-08-23"

    def test_paper_id_from_pdf_url(self, tmp_path):
        md = _paper(tmp_path, "2026-08-23", "2608.14945v1")
        assert paper_id_of(md, parse_frontmatter(md)) == "2608.14945v1"

    def test_paper_id_biorxiv_doi(self, tmp_path):
        """bioRxiv filenames cannot be split on '-' — the DOI must come from the URL."""
        day = tmp_path / "docs" / "papers" / "2026" / "07" / "14"
        day.mkdir(parents=True)
        md = day / "biorxiv-10-64898-2026-07-13-738284-v1-the-unique-value.md"
        md.write_text(
            "---\n"
            'title: "The unique value of zero prediction errors"\n'
            'pdf: "https://www.biorxiv.org/content/10.64898/2026.07.13.738284v1.full.pdf"\n'
            "---\n",
            encoding="utf-8",
        )
        assert paper_id_of(md, parse_frontmatter(md)) == "10.64898/2026.07.13.738284v1"

    def test_paper_files_locates_txt_and_figures(self, tmp_path):
        md = _paper(tmp_path, "2026-08-23", "2608.14945v1")
        fig = tmp_path / "docs" / "assets" / "figures" / "arxiv" / "2608.14945v1"
        fig.mkdir(parents=True)
        (fig / "fig-001.webp").write_bytes(b"webp")
        files = paper_files(md, parse_frontmatter(md), tmp_path)
        assert files["txt"].exists()
        assert files["figures"] == fig


class TestFullTitle:
    def test_multiline_yaml_title_is_joined(self, tmp_path):
        """parse_frontmatter skips indented lines, so a folded YAML title loses
        its tail unless full_title glues the continuations back on."""
        day = tmp_path / "docs" / "papers" / "2026" / "08" / "23"
        day.mkdir(parents=True)
        md = day / "2608.1-x.md"
        md.write_text(
            "---\n"
            'title: "StarBench: A Benchmark for\n'
            '  Agentic Decision-Making and Information Seeking"\n'
            "date: 2026-08-23\n"
            "---\n",
            encoding="utf-8",
        )
        meta = parse_frontmatter(md)
        # the naive line parser keeps only the first line (and the stray opening quote)
        assert "Information Seeking" not in meta["title"]
        assert full_title(md, meta) == (
            "StarBench: A Benchmark for Agentic Decision-Making and Information Seeking"
        )

    def test_single_line_title_unchanged(self, tmp_path):
        md = _paper(tmp_path, "2026-08-23", "2608.14945v1", title="Short Title")
        assert full_title(md, parse_frontmatter(md)) == "Short Title"


class TestAbstractEn:
    def test_extracts_abstract_section(self, tmp_path):
        md = _paper(tmp_path, "2026-08-23", "2608.14945v1",
                    abstract="We propose a new method for credit assignment.")
        got = abstract_en(md)
        assert "new method for credit assignment" in got
        assert "Intro body" not in got  # stops at the next heading

    def test_missing_abstract_returns_empty(self, tmp_path):
        day = tmp_path / "docs" / "papers" / "2026" / "08" / "23"
        day.mkdir(parents=True)
        md = day / "2608.1-x.md"
        md.write_text("---\ntitle: T\n---\n\n# T\n\nNo abstract here.\n", encoding="utf-8")
        assert abstract_en(md) == ""


class TestChunkSource:
    def test_card_contains_title_fields_and_english_abstract(self, tmp_path):
        md = _paper(tmp_path, "2026-08-23", "2608.14945v1",
                    title="Influence Calibration", tldr="中文摘要内容",
                    abstract="English abstract text.")
        card = chunk_source(md, parse_frontmatter(md))
        assert card is not None
        assert "Influence Calibration" in card
        assert "中文摘要内容" in card
        assert "English abstract text." in card
        # Chinese field labels are what make Chinese queries match
        assert "研究动机" in card and "方法" in card

    def test_missing_fields_are_skipped_not_blank(self, tmp_path):
        day = tmp_path / "docs" / "papers" / "2026" / "08" / "23"
        day.mkdir(parents=True)
        md = day / "2608.1-x.md"
        md.write_text(
            "---\ntitle: Only Title\ntldr: 有摘要\n---\n\n# Only Title\n\n## Abstract\n\n"
            + "abstract words " * 30,
            encoding="utf-8",
        )
        card = chunk_source(md, parse_frontmatter(md))
        assert card is not None
        assert "方法" not in card  # no method field → no dangling label

    def test_too_short_card_is_skipped(self, tmp_path):
        day = tmp_path / "docs" / "papers" / "2026" / "08" / "23"
        day.mkdir(parents=True)
        md = day / "2608.1-x.md"
        md.write_text("---\ntitle: T\n---\n\n# T\n", encoding="utf-8")
        assert chunk_source(md, parse_frontmatter(md)) is None
        assert CARD_MIN_CHARS > 0

    def test_control_characters_stripped(self, tmp_path):
        """figures_json / formulas_json carry C0 controls that must not reach SQLite."""
        md = _paper(tmp_path, "2026-08-23", "2608.14945v1",
                    tldr="摘要\x00带\x07控制符", abstract="abstract " * 40)
        card = chunk_source(md, parse_frontmatter(md))
        assert "\x00" not in card and "\x07" not in card
        import sqlite3 as _s
        conn = _s.connect(":memory:")
        conn.execute("CREATE TABLE t(x TEXT)")
        conn.execute("INSERT INTO t VALUES (?)", (card,))  # must not raise

    def test_one_card_is_one_chunk(self, tmp_path):
        """The whole point of the card: it must fit in a single chunker output."""
        from indexer.chunker import chunk_text
        md = _paper(tmp_path, "2026-08-23", "2608.14945v1", abstract="abstract " * 120)
        card = chunk_source(md, parse_frontmatter(md))
        assert len(chunk_text(card)) == 1


class TestIterUniquePapers:
    def test_dedupes_repeated_ids(self, tmp_path):
        """DPR copies a paper's .md into each later day directory."""
        _paper(tmp_path, "2026-07-21", "2607.17560v1", slug="dup")
        _paper(tmp_path, "2026-07-25", "2607.17560v1", slug="dup")
        _paper(tmp_path, "2026-07-28", "2607.17560v1", slug="dup")
        assert len(list(iter_papers(tmp_path))) == 3
        assert len(list(iter_unique_papers(tmp_path))) == 1

    def test_prefers_the_copy_with_an_intact_txt(self, tmp_path):
        """A later copy can be a truncated fetch remnant — preferring the newest
        blindly would point citation verification at a near-empty file."""
        _paper(tmp_path, "2026-07-21", "2607.17560v1", slug="dup", txt_body="real full text " * 100)
        _paper(tmp_path, "2026-07-28", "2607.17560v1", slug="dup", txt_bytes=208)  # remnant
        kept = list(iter_unique_papers(tmp_path))
        assert len(kept) == 1
        md, _ = kept[0]
        assert md.parent.name == "21", "should keep the copy with the intact .txt"

    def test_picks_newest_when_both_intact(self, tmp_path):
        _paper(tmp_path, "2026-07-21", "2607.17560v1", slug="dup")
        _paper(tmp_path, "2026-07-28", "2607.17560v1", slug="dup")
        md, _ = list(iter_unique_papers(tmp_path))[0]
        assert md.parent.name == "28"


class TestIngestDpr:
    def _ingest(self, tmp_path, **kw):
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.executescript(
            (Path(__file__).resolve().parents[1] / "db" / "schema.sql").read_text()
        )
        stats = ingest_dpr(conn, dpr_root=tmp_path, embed=False, **kw)
        return conn, stats

    def test_writes_papers_chunks_and_fts(self, tmp_path):
        _paper(tmp_path, "2026-08-23", "2608.14945v1")
        conn, stats = self._ingest(tmp_path)
        # 同上：形状即契约。localized/missing_local 是 2026-10-01 源文本本地化
        # 带来的两个键，_paper 写了 .md + .txt，所以源齐、复制成功。
        assert stats == {"papers": 1, "chunks": 1, "skipped": 0,
                         "localized": 1, "missing_local": 0}
        assert conn.execute("SELECT COUNT(*) FROM papers").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM chunks_fts").fetchone()[0] == 1

    def test_meta_json_points_at_source_artifacts(self, tmp_path):
        """Citation checking reopens the original .txt, so its path must be stored."""
        import json
        md = _paper(tmp_path, "2026-08-23", "2608.14945v1")
        conn, _ = self._ingest(tmp_path)
        meta = json.loads(conn.execute("SELECT meta_json FROM papers").fetchone()[0])
        assert meta["dpr_txt"].endswith(".txt")
        assert Path(meta["dpr_txt"]).exists()
        assert meta["card_chars"] > 0

    def test_is_idempotent(self, tmp_path):
        _paper(tmp_path, "2026-08-23", "2608.14945v1")
        conn, _ = self._ingest(tmp_path)
        ingest_dpr(conn, dpr_root=tmp_path, embed=False)
        assert conn.execute("SELECT COUNT(*) FROM papers").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0] == 1

    def test_fts_is_segmented_for_chinese(self, tmp_path):
        """Query-side cjk_segment must match index-side, or Chinese search finds nothing."""
        _paper(tmp_path, "2026-08-23", "2608.14945v1", tldr="信用分配的方法")
        conn, _ = self._ingest(tmp_path)
        from indexer.search import cjk_segment
        hit = conn.execute(
            "SELECT COUNT(*) FROM chunks_fts WHERE chunks_fts MATCH ?",
            ('"' + cjk_segment("信用分配") + '"',),
        ).fetchone()[0]
        assert hit == 1

    def test_limit_and_skip_counting(self, tmp_path):
        for i in range(5):
            _paper(tmp_path, "2026-08-2%d" % i, "2608.1000%dv1" % i, slug="p%d" % i)
        conn, stats = self._ingest(tmp_path, limit=3)
        assert stats["papers"] + stats["skipped"] == 3


@pytest.mark.skipif(
    not (Path(__file__).resolve().parents[2] / "daily-paper-reader").is_dir(),
    reason="real DPR library not present",
)
class TestRealCorpusSmoke:
    """Cheap assertions against the real library — guards against fixture drift
    (the synthetic layout above is our own reconstruction of DPR's)."""

    def test_dedupe_ratio_matches_reality(self):
        n_all = len(list(iter_papers()))
        n_unique = len(list(iter_unique_papers()))
        assert n_all > 1000, "real corpus should have >1000 paper files"
        assert 700 < n_unique < n_all, "dedupe should drop a meaningful number"

    def test_every_unique_paper_yields_a_card(self):
        skipped = 0
        total = 0
        for md_path, meta in iter_unique_papers():
            total += 1
            if chunk_source(md_path, meta) is None:
                skipped += 1
        assert total > 500
        assert skipped / total < 0.05, f"{skipped}/{total} papers produced no card"
