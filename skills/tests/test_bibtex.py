"""pytest tests for BibTeX rendering (B-002-1)."""
from __future__ import annotations

import pytest
from skills.research.arxiv_search import (
    _bibtex_escape,
    _bibtex_key,
    paper_to_bibtex,
    papers_to_bibtex,
)


class TestBibtexEscape:
    def test_plain_text_unchanged(self):
        assert _bibtex_escape("Hello World") == "Hello World"

    def test_ampersand_escaped(self):
        assert _bibtex_escape("Tom & Jerry") == r"Tom \& Jerry"

    def test_underscore_escaped(self):
        assert _bibtex_escape("deep_learning") == r"deep\_learning"

    def test_percent_escaped(self):
        assert _bibtex_escape("100% accuracy") == r"100\% accuracy"

    def test_backslash_escaped(self):
        """Each literal backslash → \\textbackslash{}（结果字符串里含有该 escape sequence）。"""
        b = chr(92)
        result = _bibtex_escape("a" + b + "b")
        # 验证 escaped sequence 出现，而非验证 raw char 不存在（因为 \textbackslash{} 含 \）
        assert r"\textbackslash{}" in result

    def test_curly_braces_escaped(self):
        assert _bibtex_escape("{text}") == r"\{text\}"

    def test_none_returns_empty_string(self):
        assert _bibtex_escape(None) == ""

    def test_dollar_sign_escaped(self):
        assert _bibtex_escape("$100") == r"\$100"

    def test_hash_escaped(self):
        assert _bibtex_escape("Item #1") == r"Item \#1"

    def test_tilde_escaped(self):
        assert _bibtex_escape("~") == r"\textasciitilde{}"

    def test_caret_escaped(self):
        assert _bibtex_escape("^") == r"\textasciicircum{}"

    def test_combined_special_chars(self):
        assert _bibtex_escape("100% & $50") == r"100\% \& \$50"


class TestBibtexKey:
    def _paper(self, **kw) -> dict:
        return {
            "arxiv_id": "2301.00001",
            "title": "Attention Is All You Need",
            "authors": ["Ashish Vaswani", "Noam Shazeer"],
            "published": "2017-06-12T00:00:00Z",
            **kw,
        }

    def test_surname_and_year(self):
        key = _bibtex_key(self._paper())
        assert key.startswith("vaswani2017")
        assert key.islower()

    def test_stopwords_skipped(self):
        # Title starts with "On the Evaluation..." → "on" should be skipped, "evaluation" used
        key = _bibtex_key(self._paper(title="On the Evaluation of Neural Networks"))
        assert key.startswith("vaswani2017evaluation")

    def test_no_authors_returns_anon(self):
        key = _bibtex_key(self._paper(authors=[]))
        assert key.startswith("anon")

    def test_no_title_returns_untitled(self):
        key = _bibtex_key(self._paper(title=""))
        assert "untitled" in key

    def test_key_contains_no_special_chars(self):
        key = _bibtex_key(self._paper(title="A & B: Test_Case #1"))
        assert all(c.isalnum() for c in key)

    def test_year_from_published(self):
        key = _bibtex_key(self._paper(published="2024-12-31T00:00:00Z"))
        assert "2024" in key

    def test_only_numbers_in_title(self):
        key = _bibtex_key(self._paper(title="2024"))
        # Should not raise, first token is "2024" (not alpha)
        assert "anon" not in key or "2024" in key


class TestPaperToBibtex:
    def _paper(self, **kw) -> dict:
        base = {
            "arxiv_id": "1706.03762",
            "title": "Attention Is All You Need",
            "authors": ["Ashish Vaswani", "Noam Shazeer"],
            "published": "2017-06-12T00:00:00Z",
            "arxiv_url": "https://arxiv.org/abs/1706.03762",
            **kw,
        }
        return base

    def test_article_with_venue(self):
        bib = paper_to_bibtex(self._paper(venue="NeurIPS 2017"))
        assert bib.startswith("@article{")
        assert "journal = {NeurIPS 2017}," in bib

    def test_misc_without_venue(self):
        bib = paper_to_bibtex(self._paper())
        assert bib.startswith("@misc{")
        assert "journal" not in bib

    def test_eprint_fields_for_arxiv(self):
        bib = paper_to_bibtex(self._paper())
        assert "eprint = {1706.03762}," in bib
        assert "archivePrefix = {arXiv}," in bib

    def test_url_field(self):
        bib = paper_to_bibtex(self._paper())
        assert "url = {https://arxiv.org/abs/1706.03762}," in bib

    def test_title_braces(self):
        bib = paper_to_bibtex(self._paper())
        # Double braces {{...}} are valid BibTeX — outer for field value, inner for title
        assert "title = {{Attention Is All You Need}}," in bib

    def test_author_and_separator(self):
        bib = paper_to_bibtex(self._paper())
        assert "Vaswani" in bib and "Shazeer" in bib
        assert " and " in bib

    def test_special_chars_in_title_escaped(self):
        bib = paper_to_bibtex(self._paper(title="Deep Learning: 100% New & Better"))
        assert r"\%" in bib
        assert r"\&" in bib

    def test_article_override(self):
        bib = paper_to_bibtex(self._paper(), entry_type="article")
        assert bib.startswith("@article{")

    def test_misc_override(self):
        bib = paper_to_bibtex(self._paper(venue="NeurIPS"), entry_type="misc")
        assert bib.startswith("@misc{")

    def test_invalid_entry_type_raises(self):
        with pytest.raises(ValueError, match="unknown entry_type"):
            paper_to_bibtex(self._paper(), entry_type="book")


# ── 2026-10-02 补：citation key 的取姓规则（生产路径与测试用的格式不是一回事）──
#
# ⚠ 这组判据补的是一个**前提就写错了**的守卫：
#   上面 TestBibtexKey._paper() 用的是 `["Ashish Vaswani", ...]`（First Last），
#   断言 `key.startswith("vaswani2017")` —— 绿的。
#   但 `papers_to_bibtex` 在生产上**只有一个调用方**：
#   `arxiv_search.py:927`，喂进去的是 arXiv API 的 `atom:name`，
#   格式是 `"Vaswani, Ashish"`（Last, First）。
#   实测那一版取姓取到的是**名**：
#       _bibtex_key({"authors": ["Vaswani, Ashish"], ...}) == "ashish2017attention"
#   测试全绿，生产生成的是错的 key。

class TestBibtexKeyAuthorFormats:
    """取姓规则：三种真实存在的 authors 格式都要对。"""

    def _key(self, authors, title="Attention Is All You Need"):
        return _bibtex_key({
            "authors": authors, "title": title, "published": "2017-06-12T00:00:00Z",
        })

    def test_arxiv_api_last_comma_first(self):
        # arXiv atom:name 原文就是这个形式，也是 BibTeX 规范里的写法
        assert self._key(["Vaswani, Ashish"]).startswith("vaswani2017")

    def test_arxiv_api_particle_surname_takes_from_comma_prefix(self):
        # 「van der Waals」这类带冠词的姓，取尾词会得到 "waals"。
        # 这条**如实钉住当前的取舍**：宁可少一个冠词，也不能取到名。
        # 想要 "vandervaals" 就得维护一张冠词表，那是另一件事。
        key = self._key(["van der Waals, Johannes Diderik"])
        assert key.startswith("waals2017")
        assert "johannes" not in key and "diderik" not in key

    def test_plain_first_last(self):
        # 论文库里 812 篇是这个形式
        assert self._key(["Guanzhi Wang"]).startswith("wang2017")

    def test_surname_only(self):
        # 论文库里 22 篇是「姓」与「首字母」拆成独立元素的列表
        assert self._key(["Chirkov", "V.", "Kurvers", "R."]).startswith("chirkov2017")

    def test_never_uses_given_name(self):
        """最直接的守卫：key 里不能出现 first name。"""
        assert "ashish" not in self._key(["Vaswani, Ashish"])
        assert "yann" not in self._key(["LeCun, Yann"])

    def test_comma_and_space_in_one_paper(self):
        """同一篇里两种格式并存时也要各取各的姓。"""
        key = _bibtex_key({
            "authors": ["Vaswani, Ashish", "Yann LeCun", "Gu, Alex"],
            "title": "Attention", "published": "2017",
        })
        assert key.startswith("vaswani2017")

    def test_non_ascii_surname_keeps_isalnum_filter(self):
        """姓里有非 ASCII 时不能变成空串（否则全落到 anon）。"""
        key = self._key(["张, 三"], title="Attention")
        assert key.startswith("anon2017") is False

    def test_empty_author_string_is_anon_not_crash(self):
        assert self._key([""]).startswith("anon2017")
        assert self._key(["   "]).startswith("anon2017")
        assert self._key([","]).startswith("anon2017")


class TestBibtexTitleBraceHandling:
    r"""标题里的字面花括号必须转义 —— 这条**不是 bug，是约定**。

    2026-10-02 我一度把 `_bibtex_escape` 对 `{` / `}` 的转义当成缺陷
    （"破坏了 BibTeX 的大小写保护约定"），改完才发现自己错了：
      - BibTeX 正文里 `{}` 是**分组**，渲染出来什么都不剩。
        标题要出现字面的 `{GPT}`，唯一正确的写法就是 `\{GPT\}`。
      - 大小写保护由外层那一对 `{{…}}` 提供（`paper_to_bibtex` 加一对、
        拼 `body` 时再加一对），与内层转义互不干扰。
      - 去掉转义，标题会渲染成 `GPT` —— 字面花括号**直接消失**，
        比多两个反斜杠更糟。
    所以这里把当前行为**钉住**，防止下一个（包括我自己）再来"修"它。
    """

    def _bib(self, title):
        return paper_to_bibtex({
            "arxiv_id": "2301.00001", "title": title,
            "authors": ["Vaswani, Ashish"], "published": "2017-06-12",
        })

    def test_literal_braces_are_escaped(self):
        assert "title = {{\\{GPT\\} is great}}," in self._bib("{GPT} is great")

    def test_outer_double_brace_still_provides_case_protection(self):
        """转义内层不能动到外层那一对保护括号。"""
        line = [l for l in self._bib("{GPT} is great").splitlines() if "title =" in l][0]
        assert line.startswith("  title = {{"), line
        assert line.endswith("}},"), line

    def test_brace_free_title_unchanged(self):
        """没有花括号的标题必须与改动前一模一样（防回归）。"""
        assert "title = {{Attention Is All You Need}}," in self._bib("Attention Is All You Need")

    def test_other_specials_still_escaped(self):
        """转义花括号不能连 % 和 & 这些一起放过。"""
        bib = self._bib("{GPT} 100% & better")
        assert r"\%" in bib and r"\&" in bib and r"\{" in bib


class TestPapersToBibtex:
    def _paper(self, arxiv_id: str, title: str, authors: list, published: str, **kw) -> dict:
        return {
            "arxiv_id": arxiv_id,
            "title": title,
            "authors": authors,
            "published": published,
            "arxiv_url": f"https://arxiv.org/abs/{arxiv_id}",
            **kw,
        }

    def test_multiple_papers_separated_by_blank_line(self):
        papers = [
            self._paper("2301.00001", "Paper One", ["A Author"], "2023-01-01T00:00:00Z"),
            self._paper("2301.00002", "Paper Two", ["B Author"], "2024-01-01T00:00:00Z"),
        ]
        bib = papers_to_bibtex(papers)
        assert bib.count("\n\n") >= 1

    def test_duplicate_key_disambiguated(self):
        # Same author, same year → same key base → suffix added
        papers = [
            self._paper("2301.00001", "Paper A", ["A Author"], "2023-01-01T00:00:00Z"),
            self._paper("2301.00002", "Paper B", ["A Author"], "2023-01-01T00:00:00Z"),
        ]
        bib = papers_to_bibtex(papers)
        assert "author2023paper" in bib
        assert "author2023papera" in bib  # second entry has 'a' suffix

    def test_bib_closes_properly(self):
        paper = self._paper("2301.00001", "Paper", ["A Author"], "2023-01-01T00:00:00Z")
        bib = papers_to_bibtex([paper])
        assert bib.strip().endswith("}")

    def test_empty_list(self):
        assert papers_to_bibtex([]) == ""
