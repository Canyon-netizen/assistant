# -*- coding: utf-8 -*-
"""_extract_authors_title 的多行标题续行判定。

基线数据全部来自**真 PDF**（pdflatex 产出，PyMuPDF 抽文本），
不是手写的「我以为 PDF 抽出来长什么样」。
`REAL_PDF_HEAD` 是本仓库 .cache/probe/paper.pdf 第 1 页的真实抽取结果。

⚠ 本文件只放正向用例。变异自测在 test_title_continuation_mutant.py
（必须分文件：变异自测自己改源码，和被测用例同文件会互相污染）。
"""
import pytest

from skills.research.paper_summarizer import (
    _TITLE_NAME_LIST_RE,
    _extract_authors_title,
    _title_continuation,
    _title_line_veto,
)

# 真 PDF 抽取结果：xelatex/pdflatex 排的 4 页论文，标题用 \\ 断成两行。
REAL_PDF_HEAD = (
    "Cross-Encoder Re-ranking for Dense Retrieval:\n"
    "A Controlled Study on Latency-Accuracy Trade-offs\n"
    "A. Researcher, B. Scientist, C. Engineer\n"
    "Department of Computer Science, Institute for Retrieval Research\n"
    "Oct 2026\n"
    "Abstract\n"
    "Dense retrieval systems achieve strong recall but often miss top-ranked precision. We present\n"
    "a controlled study of cross-encoder re-ranking applied on top of bi-encoders, measuring the\n"
    "latency-accuracy trade-off across 14 open-domain retrieval benchmarks.\n"
)

REAL_TITLE = ("Cross-Encoder Re-ranking for Dense Retrieval: "
              "A Controlled Study on Latency-Accuracy Trade-offs")


def _lines(*ls):
    return [l.strip() for l in "\n".join(ls).splitlines() if l.strip()]


# ── 正向：真 PDF 形态 ──────────────────────────────────────────────────

class TestRealPdf:
    def test_multiline_title_is_complete(self):
        """真 PDF：\\title{A:\\B} 必须抽到整条，缺副标题就是截断。"""
        got = _extract_authors_title(REAL_PDF_HEAD)
        assert got["title"] == REAL_TITLE

    def test_authors_not_absorbed_into_title(self):
        got = _extract_authors_title(REAL_PDF_HEAD)
        assert got["authors"] == "A. Researcher, B. Scientist, C. Engineer"

    def test_affiliation_not_in_title(self):
        got = _extract_authors_title(REAL_PDF_HEAD)
        assert "Institute" not in got["title"]
        assert "Department" not in got["title"]

    def test_date_not_in_title(self):
        got = _extract_authors_title(REAL_PDF_HEAD)
        assert "2026" not in got["title"]


# ── 反向：已正确的三种形态不许回归 ──────────────────────────────────────

class TestNoRegression:
    def test_single_line_title_untouched(self):
        text = "\n".join([
            "Attention Is All You Need",
            "Ashish Vaswani, Noam Shazeer",
            "June 2017",
            "Abstract",
            "The dominant sequence transduction models are based on complex networks.",
        ])
        got = _extract_authors_title(text)
        assert got["title"] == "Attention Is All You Need"
        assert got["authors"] == "Ashish Vaswani, Noam Shazeer"

    def test_title_containing_comma_not_eaten_as_authors(self):
        """标题里本来就有逗号 —— 第二个作者条件认得逗号。

        这里还盖住一条潜在缺陷：authors 扫描原本固定从 lines[1:] 起，
        与标题落在第几行无关。标题**前面**若有一行（比如 PDF 的 running
        header），标题自己就会被当成 authors 返回。
        """
        text = "\n".join([
            "Preprint — do not distribute",           # running header 在最前
            "Retrieval-Augmented Generation, Revisited: A Survey",
            "Jane Doe, John Roe",
            "March 2026",
        ])
        got = _extract_authors_title(text)
        assert got["title"] == "Retrieval-Augmented Generation, Revisited: A Survey"
        assert got["authors"] == "Jane Doe, John Roe"


# ── 续行的三种锚点 ─────────────────────────────────────────────────────

class TestAnchors:
    def test_colon_anchor(self):
        assert _title_continuation(
            _lines("Robust Parsing:",
                   "A Study of Real Inputs",
                   "A. Alpha, B. Beta"), 0) == ["A Study of Real Inputs"]

    def test_dangling_preposition_anchor(self):
        """\\title{Deep Learning\\\\for Sequence Labeling}：首行无任何标点。"""
        assert _title_continuation(
            _lines("Deep Learning", "for Sequence Labeling", "October 2026"), 0) \
            == ["for Sequence Labeling"]

    def test_lowercase_start_anchor(self):
        lines = _lines("Deep Learning", "for sequence labeling over long documents")
        assert _title_continuation(lines, 0) == ["for sequence labeling over long documents"]

    def test_no_anchor_no_absorption(self):
        """首行以完整实词收尾、下一行是大写开头 —— 没有理由往下吃。"""
        assert _title_continuation(
            _lines("Deep Learning", "For Sequence Labeling"), 0) == []


# ── 否决清单：每一条都要能单独拦下 ─────────────────────────────────────

class TestVeto:
    @pytest.mark.parametrize("line, why", [
        ("A. Researcher, B. Scientist", "作者行（缩写带点）"),
        ("Ashish Vaswani, Noam Shazeer", "作者行（姓名并列）"),
        ("Department of Computer Science, Institute of Retrieval", "单位行"),
        ("alpha@example.org", "邮箱"),
        ("https://example.org/paper", "URL"),
        ("October 2026", "日期"),
        ("March 26, 2026", "长日期"),
        ("Abstract", "Abstract 小节"),
        ("Introduction", "章节标题"),
        ("1", "纯页码"),
        ("arXiv:2601.00001v1 [cs.CL]", "arXiv 戳"),
        ("Preprint — under review", "Preprint 行"),
        ("Dense retrieval achieves recall. We present a study.", "摘要正文（句中句号）"),
        ("Dense retrieval systems achieve strong recall.", "摘要正文（行尾句号）"),
        ("2026", "纯数字"),
        ("...", "空内容"),
    ])
    def test_vetoed(self, line, why):
        assert _title_line_veto(line) is True, "本该否决：%s -> %r" % (why, line)

    @pytest.mark.parametrize("line", [
        "A Controlled Study on Latency Trade-offs",
        "on Latency Trade-offs",
        "A Study of Real Inputs",
    ])
    def test_not_vetoed(self, line):
        assert _title_line_veto(line) is False, "本该放行：%r" % line

    def test_name_list_regex_does_not_swallow_titles(self):
        """名字清单判据不能把「含逗号的标题」也当成作者行。

        'Bar, Baz and Qux' 是标题的一部分（小写 and），
        不是「两个首字母大写的词并列」。
        """
        assert _TITLE_NAME_LIST_RE.match("Ashish Vaswani, Noam Shazeer")
        assert not _TITLE_NAME_LIST_RE.match("Bar, Baz and Qux")
        assert not _TITLE_NAME_LIST_RE.match("A Controlled Study on Trade-offs")


# ── 吸收的长度与行数上限 ───────────────────────────────────────────────

class TestCaps:
    def test_max_continuation_lines(self):
        lines = _lines("A Very Long Title:", "Part One Here", "Part Two Here",
                       "Part Three Here", "Part Four Here", "Part Five Here")
        assert len(_title_continuation(lines, 0)) == 3

    def test_stops_when_joined_exceeds_200(self):
        """单行过得了 10..200 的门（180 字），但拼上首行就越 200 —— 不许吃。

        两道门是**独立**的：只有逐行门的话，3 行续行能拼出 600 字的假标题。
        """
        long_line = "x" * 180
        lines = _lines("A Reasonably Long Title:", long_line, "Tail Line Here")
        assert _title_continuation(lines, 0) == []

    def test_three_line_title_round_trip(self):
        text = "\n".join([
            "Cross-Encoder Re-running:",
            "A Controlled Study",
            "on Latency Trade-offs",
            "A. Alpha, B. Beta",
        ])
        got = _extract_authors_title(text)
        assert got["title"] == "Cross-Encoder Re-running: A Controlled Study on Latency Trade-offs"
        assert got["authors"] == "A. Alpha, B. Beta"


# ── 摘要正文绝不进标题 ─────────────────────────────────────────────────

class TestAbstractNeverLeaks:
    @pytest.mark.parametrize("body_line", [
        "Dense retrieval systems achieve strong recall but miss top precision. We present",
        "Dense retrieval systems achieve strong recall.",
        "a controlled study measuring the latency and accuracy trade-off across benchmarks.",
    ])
    def test_body_line_after_colon_title(self, body_line):
        text = "\n".join(["Efficient Search:", body_line, "1", "Introduction"])
        assert _extract_authors_title(text)["title"] == "Efficient Search:"


# ── 边界 ───────────────────────────────────────────────────────────────

class TestEdges:
    def test_empty(self):
        assert _extract_authors_title("") == {"title": None, "authors": None}

    def test_no_title_found_keeps_old_scan_start(self):
        """没抽到标题时退回 lines[1:] —— 不在没证据的地方改行为。

        构造：把一个「能当作者、但当不了标题」的行放在**第 0 行**
        （小写开头 ⇒ 过不了标题门；带逗号 ⇒ 过得了作者门）。
        老规矩从第 1 行扫，扫不到它；要是顺手改成从第 0 行扫，
        它就会凭空变成 authors。
        """
        text = "\n".join([
            "alpha beta, gamma delta",          # 小写开头 → 不是标题
            "Abstract",
        ])
        got = _extract_authors_title(text)
        assert got["title"] is None
        assert got["authors"] is None, "没抽到标题时不该凭空冒出作者"

    def test_title_at_last_index_no_continuation_lookup_crash(self):
        assert _title_continuation(_lines("Some Title Line Here"), 0) == []

    def test_veto_tolerates_none(self):
        assert _title_line_veto(None) is True
        assert _title_line_veto("") is True
