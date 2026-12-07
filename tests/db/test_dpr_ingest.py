"""tests/db — 论文库层（DPR 适配 + 导入 CLI）的测试。

覆盖三件事：
1. `parse_frontmatter` 新增的一层嵌套解析（categories.task/method/type/venue）
   以及它对既有行为（标量折行仍被截断、无子项仍为空串）的向后兼容；
2. `ingest_dpr` 真正写进 papers 表的列（abstract/year/venue/source/…）；
3. `scripts/papers/ingest_dpr.py` 的 dry-run / 导入 / 幂等 / 不清库。

所有用例都用临时目录里造的 DPR 版式，不依赖真实语料。
"""
from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from db.dpr_source import (
    CARD_MIN_CHARS,
    categories_of,
    chunk_source,
    full_title,
    ingest_dpr,
    iter_unique_papers,
    paper_id_of,
    parse_frontmatter,
    to_record,
)
from scripts.papers import ingest_dpr as cli

_ROOT = Path(__file__).resolve().parents[2]
_ZH = "这是一段用于测试的中文内容，长度接近真实论文的分析字段，以便卡片超过最小长度阈值。"


def _frontmatter(pid: str, *, date="2026-08-23", source="arxiv", score="9.0",
                 tldr=None, categories=True, title="A Title", pdf=None,
                 abstract="This is the original English abstract. " * 6) -> str:
    """按真实 DPR 版式拼 frontmatter（含缩进的 categories 嵌套块）。"""
    tldr = tldr if tldr is not None else "中文摘要：" + _ZH * 2
    cats = ""
    if categories:
        cats = (
            "categories:\n"
            "  venue: []\n"
            "  task:\n"
            "    - vision\n"
            "    - agent\n"
            "  method: []\n"
            "  type:\n"
            "    - benchmark\n"
        )
    return (
        "---\n"
        f'title: "{title}"\n'
        "title_zh: 中文标题\n"
        "authors: Alice Zhang, Bob Li, Carol Wang\n"
        f"date: {date}\n"
        f"score: {score}\n"
        "related_papers:\n"
        "  - 2607.00392\n"
        f"{cats}"
        f'pdf: "{pdf or ("https://arxiv.org/pdf/" + pid)}"\n'
        f"tldr: {tldr}\n"
        f"motivation: 研究动机{_ZH}\n"
        f"method: 方法{_ZH}\n"
        f"result: 结果{_ZH}\n"
        f"conclusion: 结论{_ZH}\n"
        f"source: {source}\n"
        "---\n\n"
        f"# {title}\n\n## Abstract\n\n{abstract}\n\n## Introduction\n\nIntro body.\n"
    )


def _paper(root: Path, date: str, pid: str, slug: str = "some-paper", **kw) -> Path:
    y, m, d = date.split("-")
    day = root / "docs" / "papers" / y / m / d
    day.mkdir(parents=True, exist_ok=True)
    md = day / f"{pid}-{slug}.md"
    md.write_text(_frontmatter(pid, **kw), encoding="utf-8")
    (day / f"{pid}-{slug}.txt").write_text("full text " * 40, encoding="utf-8")
    return md


# ── ② parse_frontmatter：一层嵌套 ─────────────────────────────────────────


class TestNestedFrontmatter:
    def test_categories_dict_and_lists(self, tmp_path):
        md = _paper(tmp_path, "2026-08-23", "2608.14945v1")
        cats = categories_of(parse_frontmatter(md))
        assert cats["task"] == ["vision", "agent"]
        assert cats["type"] == ["benchmark"]
        assert cats["method"] == []      # `method: []` 是内联空列表
        assert cats["venue"] == []

    def test_categories_reaches_meta_as_dict(self, tmp_path):
        """meta["categories"] 以前恒为 ''，现在是 dict。"""
        md = _paper(tmp_path, "2026-08-23", "2608.14945v1")
        meta = parse_frontmatter(md)
        assert isinstance(meta["categories"], dict)
        assert meta["categories"]["task"] == ["vision", "agent"]

    def test_flat_list_block(self, tmp_path):
        """只有列表项的块（related_papers）→ list，不是 dict。"""
        md = _paper(tmp_path, "2026-08-23", "2608.14945v1")
        assert parse_frontmatter(md)["related_papers"] == ["2607.00392"]

    def test_missing_categories_is_empty_dict(self, tmp_path):
        md = _paper(tmp_path, "2026-08-23", "2608.14945v1", categories=False)
        meta = parse_frontmatter(md)
        assert categories_of(meta) == {}
        assert meta["related_papers"] == ["2607.00392"]  # 其他嵌套块照常解析

    def test_sibling_keys_after_block_not_swallowed(self, tmp_path):
        """嵌套块结束后的顶层键必须还在（别把 source/pdf 吞进 categories）。"""
        md = _paper(tmp_path, "2026-08-23", "2608.14945v1")
        meta = parse_frontmatter(md)
        assert meta["source"] == "arxiv"
        assert meta["pdf"] == "https://arxiv.org/pdf/2608.14945v1"
        assert meta["title"] == "A Title"
        assert meta["title_zh"] == "中文标题"


class TestFrontmatterBackwardCompat:
    def test_scalar_fold_still_truncated(self, tmp_path):
        """向后兼容 1：顶层标量的 YAML 折行依旧只取首行。

        `full_title` 依赖这一点之外的自己那套拼接逻辑；这条用例同时是
        `tests/test_dpr_source.py::TestFullTitle` 的对照。
        """
        day = tmp_path / "docs" / "papers" / "2026" / "08" / "23"
        day.mkdir(parents=True)
        md = day / "2608.1-x.md"
        md.write_text(
            "---\n"
            'title: "StarBench: A Benchmark for\n'
            '  Agentic Decision-Making and Information Seeking"\n'
            "date: 2026-08-23\n"
            "---\n",
            encoding="utf-8")
        meta = parse_frontmatter(md)
        assert "Information Seeking" not in meta["title"]
        assert full_title(md, meta) == (
            "StarBench: A Benchmark for Agentic Decision-Making and Information Seeking")

    def test_full_title_with_nested_categories(self, tmp_path):
        """向后兼容 2：frontmatter 里有嵌套块时 full_title 仍取到完整标题。"""
        md = _paper(tmp_path, "2026-08-23", "2608.14945v1", title="Influence Calibration")
        assert full_title(md, parse_frontmatter(md)) == "Influence Calibration"

    def test_empty_valueless_key_stays_empty_string(self, tmp_path):
        day = tmp_path / "docs" / "papers" / "2026" / "08" / "23"
        day.mkdir(parents=True)
        md = day / "2608.1-x.md"
        md.write_text("---\ntitle: T\nrelated_papers:\nwiki: true\n---\n", encoding="utf-8")
        meta = parse_frontmatter(md)
        assert meta["related_papers"] == ""      # 没有子项 → 保持空串
        assert meta["wiki"] == "true"            # 后面的顶层键没被吞

    def test_card_unchanged_by_nested_parsing(self, tmp_path):
        """向后兼容 3：chunk_source 的键集没变，卡片内容不受嵌套解析影响。"""
        md = _paper(tmp_path, "2026-08-23", "2608.14945v1", tldr="中文摘要内容",
                    abstract="English abstract text.")
        card = chunk_source(md, parse_frontmatter(md))
        assert card is not None
        for label in ("TLDR", "研究动机", "方法", "结果", "结论"):
            assert label in card
        assert "English abstract text." in card
        assert "categories" not in card  # 嵌套分类不进索引文本

    def test_top_level_list_value_unchanged(self, tmp_path):
        day = tmp_path / "docs" / "papers" / "2026" / "08" / "23"
        day.mkdir(parents=True)
        md = day / "2608.1-x.md"
        md.write_text("---\ntags: [ml, nlp]\n---\n", encoding="utf-8")
        assert parse_frontmatter(md)["tags"] == ["ml", "nlp"]

    def test_single_quoted_scalar_is_unquoted(self, tmp_path):
        """实测 20 篇的 `date: '2026-07-13'` 带单引号；不剥 → papers.year NULL。"""
        day = tmp_path / "docs" / "papers" / "2026" / "08" / "23"
        day.mkdir(parents=True)
        md = day / "2608.1-x.md"
        md.write_text(
            "---\ntitle: 'Quoted Title'\ndate: '2026-07-13'\n"
            "is_milestone: 'true'\n---\n",
            encoding="utf-8")
        meta = parse_frontmatter(md)
        assert meta["date"] == "2026-07-13"
        assert meta["title"] == "Quoted Title"
        assert to_record(md, meta)["year"] == 2026


# ── ① ingest_dpr 写入的列 ────────────────────────────────────────────────


class TestIngestColumns:
    def _ingest(self, root: Path, **kw):
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.executescript((_ROOT / "db" / "schema.sql").read_text())
        return conn, ingest_dpr(conn, dpr_root=root, embed=False, **kw)

    def test_abstract_year_venue_filled(self, tmp_path):
        _paper(tmp_path, "2026-08-23", "2608.14945v1", tldr="这是中文 TLDR 摘要")
        conn, stats = self._ingest(tmp_path)
        row = conn.execute("SELECT * FROM papers").fetchone()
        assert stats["papers"] == 1
        assert row["abstract"] == "这是中文 TLDR 摘要"
        assert row["year"] == 2026
        assert row["url"] == "https://arxiv.org/pdf/2608.14945v1"
        # venue 来自 categories.venue，本 fixture 是空列表 → NULL 而非 "[]"
        assert row["year"] is not None and row["venue"] is None

    def test_no_column_is_null_anymore(self, tmp_path):
        """旧实现只写 5 列，abstract/year 全 NULL；这里逐列断言。"""
        _paper(tmp_path, "2026-08-23", "2608.14945v1")
        conn, _ = self._ingest(tmp_path)
        row = conn.execute("SELECT * FROM papers").fetchone()
        for col in ("id", "title", "abstract", "year", "url", "source"):
            assert row[col] not in (None, ""), col

    def test_source_is_frontmatter_source_not_hardcoded_dpr(self, tmp_path):
        _paper(tmp_path, "2026-08-23", "2608.14945v1", source="arxiv")
        # bioRxiv 的 id 里带 '/'，文件名只能是 slug 化的形式（paper_id_of 走 URL 解析）
        _paper(tmp_path, "2026-08-24", "biorxiv-10-64898-2026-07-13-738284-v1",
               slug="bio", source="biorxiv",
               pdf="https://www.biorxiv.org/content/10.64898/2026.07.13.738284v1.full.pdf")
        conn, stats = self._ingest(tmp_path)
        assert stats["papers"] == 2
        got = dict(conn.execute("SELECT source, COUNT(*) c FROM papers "
                                "GROUP BY source").fetchall())
        assert got == {"arxiv": 1, "biorxiv": 1}
        assert conn.execute("SELECT id FROM papers WHERE source='biorxiv'").fetchone()[0] \
            == "10.64898/2026.07.13.738284v1"

    def test_标题摘要进第三条腿(self, tmp_path):
        """`papers_fts`（标题/摘要那条检索腿）原来**只有全量重建一个写出口**
        ⇒ DPR 导进来的论文，标题和摘要一个字都进不了索引。"""
        _paper(tmp_path, "2026-08-23", "2608.14945v1", tldr="这是中文 TLDR 摘要")
        conn, stats = self._ingest(tmp_path)
        assert stats["papers"] == 1
        pid = conn.execute("SELECT id FROM papers").fetchone()[0]
        n = conn.execute(
            "SELECT COUNT(*) FROM papers_fts WHERE paper_id=?", (pid,)).fetchone()[0]
        assert n == 1, "DPR 入库的论文必须在标题/摘要索引里"
        # 中文必须按字分段（写入侧），否则 unicode61 把连续汉字当一个 token
        hit = conn.execute(
            "SELECT COUNT(*) FROM papers_fts WHERE papers_fts MATCH ?",
            ('"中 文"',)).fetchone()[0]
        assert hit == 1, "按字短语必须能命中（实测 %d）" % hit

    def test_meta_json_carries_tldr_flag_and_categories(self, tmp_path):
        _paper(tmp_path, "2026-08-23", "2608.14945v1", tldr="这是中文 TLDR 摘要")
        conn, _ = self._ingest(tmp_path)
        meta = json.loads(conn.execute("SELECT meta_json FROM papers").fetchone()[0])
        assert meta["abstract_is_tldr"] is True
        assert meta["tldr"] == "这是中文 TLDR 摘要"
        assert meta["title_zh"] == "中文标题"
        assert meta["categories"]["task"] == ["vision", "agent"]
        assert meta["authors"][0] == "Alice Zhang"
        assert meta["dpr_source"] == "arxiv"

    def test_venue_written_when_present(self, tmp_path):
        day = tmp_path / "docs" / "papers" / "2026" / "08" / "23"
        day.mkdir(parents=True)
        md = day / "2608.1-x.md"
        md.write_text(
            "---\n"
            'title: "V"\n'
            "date: 2026-08-23\n"
            "categories:\n"
            "  venue:\n"
            "    - NeurIPS\n"
            "  task:\n"
            "    - rl\n"
            'pdf: "https://arxiv.org/pdf/2608.1x"\n'
            "tldr: 摘要：" + _ZH * 2 + "\n"
            "---\n\n# V\n\n## Abstract\n\n" + "abstract words " * 40,
            encoding="utf-8")
        conn, _ = self._ingest(tmp_path)
        assert conn.execute("SELECT venue FROM papers").fetchone()[0] == "NeurIPS"

    def test_citation_count_not_clobbered_on_rerun(self, tmp_path):
        """重复导入不能把手工修过的引用数抹成 0。"""
        _paper(tmp_path, "2026-08-23", "2608.14945v1")
        conn, _ = self._ingest(tmp_path)
        conn.execute("UPDATE papers SET citation_count=42")
        conn.commit()
        self._ingest(tmp_path)[0]  # 第二次导入
        assert conn.execute("SELECT citation_count FROM papers").fetchone()[0] == 42

    def test_idempotent_counts_and_meta(self, tmp_path):
        for i in range(3):
            _paper(tmp_path, "2026-08-2%d" % i, "2608.1000%dv1" % i, slug="p%d" % i)
        conn, first = self._ingest(tmp_path)
        snap = conn.execute("SELECT id, title, abstract, year, source, meta_json, added_at "
                            "FROM papers ORDER BY id").fetchall()
        n_chunks = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        n_fts = conn.execute("SELECT COUNT(*) FROM chunks_fts").fetchone()[0]
        second = ingest_dpr(conn, dpr_root=tmp_path, embed=False)
        again = conn.execute("SELECT id, title, abstract, year, source, meta_json, added_at "
                             "FROM papers ORDER BY id").fetchall()
        assert first == second
        assert [tuple(r) for r in snap] == [tuple(r) for r in again]  # added_at 也不变
        assert conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0] == n_chunks
        assert conn.execute("SELECT COUNT(*) FROM chunks_fts").fetchone()[0] == n_fts
        assert (n_chunks, n_fts) == (3, 3)

    def test_limit_still_respected(self, tmp_path):
        for i in range(5):
            _paper(tmp_path, "2026-08-2%d" % i, "2608.1000%dv1" % i, slug="p%d" % i)
        conn, stats = self._ingest(tmp_path, limit=2)
        # 完整字典比对是刻意的：ingest_dpr 的返回形状本身就是契约。
        # 2026-10-01 起多了 localized / missing_local（源文本本地化），
        # 改成 stats["papers"] == 2 就能"通过"，但形状回退将再无守卫。
        # localized=2：_paper 同时写了 .md 和 .txt，两个都在，所以真的复制了。
        assert stats == {"papers": 2, "chunks": 2, "skipped": 0,
                         "localized": 2, "missing_local": 0}

    def test_progress_callback_called(self, tmp_path):
        _paper(tmp_path, "2026-08-23", "2608.14945v1")
        conn = sqlite3.connect(":memory:")
        conn.executescript((_ROOT / "db" / "schema.sql").read_text())
        seen = []
        ingest_dpr(conn, dpr_root=tmp_path, embed=False,
                   progress=lambda p, c, s: seen.append((p, c, s)))
        assert seen == [(1, 1, 0)]


class TestToRecord:
    def test_year_abstract_categories(self, tmp_path):
        md = _paper(tmp_path, "2026-08-23", "2608.14945v1")
        rec = to_record(md, parse_frontmatter(md))
        assert rec["year"] == 2026
        assert rec["abstract"].startswith("中文摘要：")
        assert rec["categories"]["type"] == ["benchmark"]
        assert rec["source"] == "arxiv"
        assert rec["title_zh"] == "中文标题"

    def test_missing_date_year_none(self, tmp_path):
        md = to_record(tmp_path / "1234.5678v1.md",
                      {"pdf": "https://arxiv.org/pdf/1234.5678v1"})
        assert md["year"] is None
        assert md["categories"] == {}

    def test_id_matches_paper_id_of(self, tmp_path):
        """两处 id 口径必须一致（paper_id_of 才是权威）。"""
        md = _paper(tmp_path, "2026-08-23", "2608.14945v1")
        meta = parse_frontmatter(md)
        assert to_record(md, meta)["id"] == paper_id_of(md, meta)


# ── ③ CLI ────────────────────────────────────────────────────────────────


class TestCli:
    def test_dry_run_counts_and_no_db(self, tmp_path, capsys):
        _paper(tmp_path, "2026-08-23", "2608.14945v1")
        _paper(tmp_path, "2026-08-24", "2608.14945v2", slug="dup")
        db = tmp_path / "papers.db"
        stats = cli.dry_run(tmp_path)
        out = capsys.readouterr().out
        assert stats == {"papers": 2, "skipped": 0}
        assert "会导入          2" in out
        assert not db.exists()  # dry-run 不建库

    def test_dry_run_reports_skip_reason(self, tmp_path, capsys):
        day = tmp_path / "docs" / "papers" / "2026" / "08" / "23"
        day.mkdir(parents=True)
        (day / "2608.1-x.md").write_text(
            "---\ntitle: T\ndate: 2026-08-23\n---\n\n# T\n", encoding="utf-8")
        stats = cli.dry_run(tmp_path)
        out = capsys.readouterr().out
        assert stats == {"papers": 0, "skipped": 1}
        assert "跳过明细" in out and "缺字段" in out

    def test_dry_run_honours_limit(self, tmp_path):
        for i in range(4):
            _paper(tmp_path, "2026-08-2%d" % i, "2608.1000%dv1" % i, slug="p%d" % i)
        assert cli.dry_run(tmp_path, limit=2)["papers"] == 2

    def test_ingest_keeps_existing_rows_and_is_idempotent(self, tmp_path, capsys):
        for i in range(3):
            _paper(tmp_path, "2026-08-2%d" % i, "2608.1000%dv1" % i, slug="p%d" % i)
        db = tmp_path / "papers.db"
        # 预置一条手工论文：导入绝不能清掉它
        seed = sqlite3.connect(db)
        seed.executescript((_ROOT / "db" / "schema.sql").read_text())
        seed.execute("INSERT INTO papers (id, title, source) VALUES (?,?,?)",
                     ("manual-1", "A Manual Paper", "manual"))
        seed.commit()
        seed.close()

        for _ in range(2):
            cli.do_ingest(str(db), tmp_path, None, embed=False)
        capsys.readouterr()
        conn = sqlite3.connect(db)
        try:
            assert conn.execute("SELECT COUNT(*) FROM papers").fetchone()[0] == 4
            assert conn.execute(
                "SELECT COUNT(*) FROM papers WHERE id='manual-1'").fetchone()[0] == 1
            assert conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0] == 3
            assert conn.execute("SELECT COUNT(*) FROM chunks_fts").fetchone()[0] == 3
        finally:
            conn.close()

    def test_ingest_reports_source_localization(self, tmp_path, capsys):
        """导入当场必须报出源文本本地化结果。

        这批 .md/.txt 是库脱离 DPR 仓库独立活着的唯一凭据。少复制一篇，
        要等到某天用户点开那篇论文时才发现打不开原文 —— 那时已经无法
        追溯是哪次导入漏的。所以「复制了几篇 / 缺几篇」必须打在 stdout 上。
        """
        md = _paper(tmp_path, "2026-08-23", "2608.14945v1")
        assert md.with_suffix(".txt").is_file(), "fixture 前提：.txt 存在"
        db = tmp_path / "papers.db"
        stats = cli.do_ingest(str(db), tmp_path, None, embed=False)
        out = capsys.readouterr().out
        assert "源文本：已复制进应用目录 1 篇" in out, out
        assert "缺源 0 篇" in out, "源齐全时也要说 0，不能不吭声"
        assert stats["localized"] == 1 and stats["missing_local"] == 0

    def test_ingest_reports_missing_source_loudly(self, tmp_path, capsys):
        """负控：源真的缺了，那一行必须出现且带非零计数。

        只有"报了 0 篇缺失"这一条是不够的 —— 过滤器写错会让缺源静默变 0，
        输出看上去和健康状态一模一样。
        """
        md = _paper(tmp_path, "2026-08-23", "2608.14945v1")
        md.with_suffix(".txt").unlink()          # 源文本没了
        db = tmp_path / "papers.db"
        stats = cli.do_ingest(str(db), tmp_path, None, embed=False)
        out = capsys.readouterr().out
        assert "缺源 1 篇" in out, "缺源却没有报出来：\n%s" % out
        assert stats["missing_local"] == 1, stats

    def test_ingest_rejects_missing_dpr_root(self, tmp_path):
        with pytest.raises(SystemExit) as ei:
            cli.do_ingest(str(tmp_path / "x.db"), tmp_path / "nope", None, embed=False)
        assert ei.value.code == 2
        assert not (tmp_path / "x.db").exists()

    def test_stats_on_missing_db(self, tmp_path, capsys):
        cli.print_stats(str(tmp_path / "none.db"))
        assert "库不存在" in capsys.readouterr().out

    def test_stats_after_ingest(self, tmp_path, capsys):
        _paper(tmp_path, "2026-08-23", "2608.14945v1")
        db = tmp_path / "papers.db"
        cli.do_ingest(str(db), tmp_path, None, embed=False)
        capsys.readouterr()
        cli.print_stats(str(db))
        out = capsys.readouterr().out
        assert "DPR 来源 1" in out
        assert "arxiv=1" in out
        assert "year 为空 0" in out

    def test_card_min_chars_guard_still_applies(self):
        assert CARD_MIN_CHARS == 200


class TestCliEntryPoint:
    """子进程跑真实命令行：参数解析 + sys.path 注入。"""

    def _run(self, *args):
        return subprocess.run(
            [sys.executable, str(_ROOT / "scripts" / "papers" / "ingest_dpr.py"), *args],
            capture_output=True, text=True, timeout=180)

    def test_help(self):
        r = self._run("--help")
        assert r.returncode == 0
        assert "--dry-run" in r.stdout and "--stats" in r.stdout

    def test_dry_run_then_stats(self, tmp_path):
        _paper(tmp_path, "2026-08-23", "2608.14945v1")
        db = tmp_path / "papers.db"
        r1 = self._run("--dry-run", "--dpr-root", str(tmp_path), "--db", str(db))
        assert r1.returncode == 0, r1.stderr
        assert "会导入          1" in r1.stdout
        assert not db.exists()
        r2 = self._run("--dpr-root", str(tmp_path), "--db", str(db),
                       "--no-embed", "--limit", "1")
        assert r2.returncode == 0, r2.stderr
        r3 = self._run("--stats", "--db", str(db))
        assert r3.returncode == 0, r3.stderr
        assert "papers      1" in r3.stdout
