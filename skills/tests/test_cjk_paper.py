# -*- coding: utf-8 -*-
r"""中文论文：标题、小节、摘要三处原来都抽不对。

⚠ 本文件只放正向用例。变异自测在 test_cjk_paper_mutant.py。

## 缺陷本体（2026-10-02 造真中文 PDF 实测）

用 fitz 造一份结构完整的中文论文（标题/作者/单位/日期/摘要/1 引言/2 方法），
走 `indexer.pipeline.index_pdf` 真实落库，读回那一行：

    title    = 'cjk_paper'                  ← 文件名
    abstract = '基于深度学习的…\n张三, 李四, 王五\n北京大学计算机学院\n
               2026年10月\n摘要\n…\n1 引言\n…\n2 方法\n…'   ← 整页开头
    title_source    = 'filename'
    abstract_source = 'body_para'

三个独立的根因：

1. **标题**：`line[0].isupper()` —— CJK 字符 isupper() **恒为 False**，
   中文标题一行都认不出来。
2. **小节**：`SECTION_PATTERNS` 整块**只有英文**，中文论文切出 0 个 section。
3. **摘要**：只认 `startswith("abstract")`，不认「摘要」；掉进 body_para
   兜底后，兜底在**无空行 PDF**上会把整篇文档当摘要
   （这一条英文论文同样中招，实测 321/321 字）。

## 还修了一个英文侧的既有缺陷

`SECTION_RE` 配 `re.MULTILINE` 时模式里的 `\s` 含换行，
于是 `'2026\nIntroduction'` 被当成**一个**小节标题（实测切出来过），
start/end 全部错位。四个模式里的 `\s` 全部收紧成 `[ \t]`。
"""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

fitz = pytest.importorskip("fitz", reason="本机没装 PyMuPDF，造不了真 PDF")

from skills.research.paper_summarizer import (  # noqa: E402
    _extract_abstract,
    _extract_authors_title,
    _is_date_line,
    _looks_like_title_line,
    _split_sections,
)

# 造 PDF 用的版式。textwrap 宽度 34 是按中文字宽试出来的 ——
# 不换行地写长行会溢出页面右边界被裁掉（拉丁文那个坑在
# tests/indexer/test_papers_db_path.py 里也踩过）。
CJK_LAYOUT = [
    ("基于深度学习的跨模态检索方法研究", 16),
    ("张三, 李四, 王五", 12),
    ("北京大学计算机学院", 11),
    ("2026年10月", 11),
    ("摘要", 13),
    ("跨模态检索旨在给定一种模态的查询时，从另一种模态中找回语义相关的候选。"
     "近年来基于深度学习的方法在多个基准上取得了显著的提升。", 11),
    ("1 引言", 13),
    ("传统做法依赖人工设计的特征与浅层模型，面对高维语义空间时召回率有限。", 11),
    ("2 方法", 13),
    ("我们提出一个联合编码与对比对齐的框架，并在三个公开数据集上验证。", 11),
]

CJK_TITLE = "基于深度学习的跨模态检索方法研究"
CJK_TEXT = "\n".join(t for t, _ in CJK_LAYOUT)


@pytest.fixture
def cjk_pdf(tmp_path):
    """真中文 PDF（有文本层）。造法沿用 tests/indexer/test_incremental_honesty.py。"""
    import textwrap
    p = tmp_path / "2601.12345.pdf"
    doc = fitz.open()
    page = doc.new_page()
    y = 90.0
    for text, size in CJK_LAYOUT:
        for line in textwrap.wrap(text, width=34) or [""]:
            page.insert_text((72, y), line, fontsize=size, fontname="china-s")
            y += size + 8
        y += 6
    doc.save(str(p))
    doc.close()
    return p


# ── ① 标题 ─────────────────────────────────────────────────────────────

class TestCjkTitle:
    def test_中文标题抽得出来(self):
        got = _extract_authors_title(CJK_TEXT)
        assert got["title"] == CJK_TITLE, (
            "中文标题又认不出来了：%r" % got["title"])

    def test_作者不受影响(self):
        got = _extract_authors_title(CJK_TEXT)
        assert got["authors"] == "张三, 李四, 王五", got["authors"]

    @pytest.mark.parametrize("line, why", [
        ("2026年10月", "日期"),
        ("摘要", "小节标题"),
        ("1 引言", "编号小节"),
        ("2026", "裸年份"),
        ("3", "纯数字"),
        ("Oct 2026", "英文日期"),
        ("Abstract", "英文小节"),
    ])
    def test_不能当标题的行(self, line, why):
        assert _looks_like_title_line(line) is False, (
            "%s 被当成了标题：%r" % (why, line))

    @pytest.mark.parametrize("line", [
        CJK_TITLE,
        "大语言模型综述",
        "知识图谱构建与应用",
    ])
    def test_确实是标题的行(self, line):
        assert _looks_like_title_line(line) is True, line

    def test_英文标题不许回归(self):
        text = "\n".join([
            "Cross-Encoder Re-ranking for Dense Retrieval:",
            "A Controlled Study on Latency-Accuracy Trade-offs",
            "A. Researcher, B. Scientist",
            "Oct 2026",
        ])
        got = _extract_authors_title(text)
        assert got["title"].startswith("Cross-Encoder Re-running") or \
            got["title"].startswith("Cross-Encoder Re-ranking")
        assert got["authors"] == "A. Researcher, B. Scientist"


# ── ② 小节切分 ─────────────────────────────────────────────────────────

class TestCjkSections:
    def test_切出中文小节(self):
        titles = [s["title"] for s in _split_sections(CJK_TEXT)]
        assert "摘要" in titles, titles
        assert "1 引言" in titles, titles
        assert "2 方法" in titles, titles

    def test_中文编号写法(self):
        titles = [s["title"] for s in _split_sections(
            "1 引言\n正文\n二、相关工作\n正文\n3.1 数据集\n正文")]
        assert titles == ["1 引言", "二、相关工作", "3.1 数据集"], titles

    def test_日期行不是小节(self):
        """'2026年10月' 的行首 '2026' 长得像编号，曾被切成一个叫
        '2026年10月' 的小节，于是 start/end 全部错位。"""
        assert _is_date_line("2026年10月")
        assert _is_date_line("2026")
        assert _is_date_line("Oct 2026")
        titles = [s["title"] for s in _split_sections(CJK_TEXT)]
        assert not any("年" in t for t in titles), titles

    def test_小节标题不许跨行(self):
        """实测切出过一个小节标题叫 '2026\\nIntroduction'。

        成因：re.MULTILINE 下模式里的 \\s 含换行，
        \\d+ 吃 '2026'、\\s+ 吃 '\\n'、[A-Za-z ] 吃 'Introduction'。

        ⚠ 这里用 '1' 而不是 '2026' 开头：**'2026' 会被 _is_date_line
        当成日期挡掉**，那是另一道防线。只用 '2026' 的话，
        把模式改回 \\s 这条变异照样全绿 —— 用例看着在守跨行，
        实际守的是日期过滤。
        """
        text = ("Some Paper Title\nA. Alpha\nMIT\n1\nIntroduction\n"
                "Dense retrieval replaced sparse matching.")
        titles = [s["title"] for s in _split_sections(text)]
        assert "Introduction" in titles, titles
        assert not any("\n" in t for t in titles), titles

    def test_年份开头的跨行也被日期过滤挡一道(self):
        """两道防线是独立的：年份既让日期过滤生效，也不该被当成小节。"""
        text = ("Some Paper Title\nA. Alpha\nMIT\n2026\nIntroduction\n"
                "Dense retrieval replaced sparse matching.")
        titles = [s["title"] for s in _split_sections(text)]
        assert "Introduction" in titles, titles
        assert not any("\n" in t for t in titles), titles
        assert not any(t.strip() == "2026" for t in titles), titles

    def test_正文短句不许被切成小节(self):
        titles = [s["title"] for s in _split_sections(
            "实验表明该方法有效。\n我们在三个数据集上验证了有效性。")]
        assert titles == [], titles

    def test_英文小节不许回归(self):
        text = ("Neural Retrieval for Scientific Literature\nA. Alpha\n"
                "1 Introduction\n正文\n2 Related Work\n正文\n"
                "3 Conclusion\n正文")
        titles = [s["title"] for s in _split_sections(text)]
        assert "1 Introduction" in titles, titles
        assert "2 Related Work" in titles, titles
        assert "3 Conclusion" in titles, titles


# ── ③ 摘要 ─────────────────────────────────────────────────────────────

class TestCjkAbstract:
    def test_从摘要小节抽(self):
        got, src = _extract_abstract(CJK_TEXT, _split_sections(CJK_TEXT))
        assert src == "section", (
            "中文「摘要」小节没认出来，退到了 %r" % src)
        assert got.startswith("跨模态检索旨在")
        assert "张三" not in got, "作者被卷进摘要了"
        assert "2026年10月" not in got, "日期被卷进摘要了"

    def test_英文摘要不许回归(self):
        text = "T\n\nAbstract\n\n" + ("This paper presents a new method. " * 10) + \
            "\n\n1 Intro\n\nb\n"
        got, src = _extract_abstract(text, _split_sections(text))
        assert src == "section", src
        assert got and got.startswith("This paper presents")

    def test_无空行时body_para不许返回整篇文档(self):
        """英文论文同样中招：无 Abstract 小节 + 无空行 → 整篇当摘要。"""
        text = ("Neural Retrieval for Scientific Literature\n"
                "Alice Alpha, Bob Beta\nMIT\n2026\nIntroduction\n"
                "Dense retrieval replaced sparse lexical matching in systems.\n"
                "Related Work\n"
                "We propose a novel approach that improves nDCG by 12 points "
                "and beats all baselines here.\n"
                "Method\nOur method jointly encodes queries and documents.\n"
                "Conclusion\nWe release all code.")
        got, src = _extract_abstract(text, _split_sections(text))
        assert src == "body_para", src
        assert got is not None
        assert "Neural Retrieval for Scientific Literature" not in got, (
            "整篇文档又被当成摘要了（%d 字）" % len(got))
        assert "Alice Alpha" not in got, "作者被卷进摘要了"
        assert "We propose" in got, "线索句本身不该被裁掉：%r" % got

    def test_裁剪锚点是线索句而不是块首(self):
        """第一版从块首开始走、在第一个小节标题处停，结果线索句整个
        落在外面，321 字的整篇文档变成 source='none'。"""
        from skills.research.paper_summarizer import _clip_around_cue
        block = ("Title\nAuthor\n2026\nIntroduction\n"
                 "Dense retrieval replaced sparse matching in systems.\n"
                 "Related Work\nWe propose a novel approach worth reporting.")
        out = _clip_around_cue(block)
        assert "We propose" in out, out
        assert "Title" not in out, out


# ── ④ 端到端：真 PDF 落库 ──────────────────────────────────────────────

class TestCjkEndToEnd:
    def test_导入中文论文后库里不是文件名(self, cjk_pdf, tmp_path, monkeypatch):
        import json
        import sqlite3
        from db.indexer.paper_schema import create_connection
        from indexer.pipeline import index_pdf

        conn = create_connection(str(tmp_path / "cjk.db"))
        conn.row_factory = sqlite3.Row      # create_connection 不设这个
        pid, _ = index_pdf(conn, str(cjk_pdf), embed=False)
        conn.commit()
        row = conn.execute(
            "SELECT title, abstract, meta_json FROM papers WHERE id = ?",
            (pid,)).fetchone()
        conn.close()

        assert row["title"] == CJK_TITLE, (
            "论文列表里显示的还是文件名/退化标题：%r" % row["title"])
        meta = json.loads(row["meta_json"] or "{}")
        assert meta.get("title_source") == "text", meta
        assert meta.get("abstract_source") == "section", meta
        assert meta.get("authors") == ["张三", "李四", "王五"], meta
        assert row["abstract"] and "跨模态检索旨在" in row["abstract"]
        assert "张三" not in row["abstract"], "作者被卷进摘要字段了"
