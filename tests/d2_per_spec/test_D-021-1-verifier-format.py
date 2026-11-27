"""D-021-1-verifier-format 测试用例。

测试目标：agents/fact_checker.py 的 FactChecker（引用/URL 格式核查）

⚠⚠ **为什么它算「Verifier · Format」**：
规格模板写的是 `app.components.get_component("D-021-1")`（零信息量），
而仓库里**真正做格式核查**的就是 `FactChecker`：
它跑一组规则（citations / urls / numbers / metadata_consistency），
产出带 severity 的 `FactIssue` 列表 ⇒ 正是「格式验证器」。

⚠ **测的是真实现**（`agents/fact_checker.py`）：
- `citations` 与 `urls` **无条件**跑
- `numbers` 与 `metadata_consistency` **只在给了 context 时**才跑
  ⇒ 门是 `if self.check_numbers and context:` ⇒ **context 必须非空**
  （空 dict 是 falsy ⇒ 照样不跑）⇒ 「checks_run 里有什么」本身就是可断言的性质
- `[N]` 引用编号 > 50 ⇒ warning
- `arxiv:ID` 不在 `known_paper_metadata` 里 ⇒ warning（且**只在 known 非空时**才查）

⚠ **纯本地、无网络**（只做正则匹配）⇒ 任何环境都能跑。

⚠⚠⚠ **本文件与 `agents/tests/test_fact_checker_c3.py` 的分工（别把重复当增量）**
那个文件是**主覆盖**，但它**只测 C3 委派**（`citation_graph` / `hallucination_detector`
的接线与 `check_with_c3`）⇒ ⛔ **不测 `check()` 的核心语义**。
⇒ **本文件是 D2 十二个 per-spec 里「新增覆盖占比最高」的一个**：
`check()` 的**门控**（numbers / metadata 需 context）·
**`stats.total` 的口径**（= 问题数，不是检查项数）·
**`valid` 只由 error 决定**（warning 不影响）·
**`url_malformed` 的两条判据**（缺 domain=error / 末尾标点=warning）——
这四条主覆盖**一条都没碰**。
⚗ 其余断言（引用编号 > 50、arxiv 未解析、`[N]` 引用格式）与主覆盖有重叠，
⚗ **有意保留** —— 规格文件要能独立读懂「D-021 到底测了什么」。
"""
from __future__ import annotations

import pytest

# ⚠ **直接导入**：import 失败要**响**（收集期报错），⛔ 不能静默 skip
# ⇒ 否则「模块改名 / 依赖缺失」会让整个文件**绿着但一条没跑**
# （本仓 `agents/tests/`、`tests/d5_per_spec/` 都是直接导入 —— 照它）
from agents.fact_checker import FactChecker, FactCheckResult, FactIssue

_HAS_FC = True  # 保留标记：各用例里的 `_skip()` 分支读起来统一


class TestFactIssue:
    """FactIssue 数据结构。"""

    def test_defaults(self):
        """默认：location/span None、details 空 dict。"""
        if not _HAS_FC:
            pytest.skip("agents.fact_checker not available")
        i = FactIssue(type="citation_format", severity="warning", message="m")
        assert i.type == "citation_format"
        assert i.severity == "warning"
        assert i.message == "m"
        assert i.location is None
        assert i.span is None
        assert i.details == {}


class TestFactCheckResult:
    """FactCheckResult 的聚合方法。"""

    def _result(self):
        if not _HAS_FC:
            pytest.skip("agents.fact_checker not available")
        return FactCheckResult(
            text="t",
            issues=[
                FactIssue(type="a", severity="error", message="e1"),
                FactIssue(type="b", severity="warning", message="w1"),
                FactIssue(type="c", severity="info", message="i1"),
            ],
            checks_run=["citations"],
            valid=False,
        )

    def test_errors_filters_severity(self):
        """errors() 只给 severity=='error'。"""
        if not _HAS_FC:
            pytest.skip("agents.fact_checker not available")
        errs = self._result().errors()
        assert len(errs) == 1
        assert errs[0].message == "e1"

    def test_warnings_filters_severity(self):
        """warnings() 只给 severity=='warning'。"""
        if not _HAS_FC:
            pytest.skip("agents.fact_checker not available")
        warns = self._result().warnings()
        assert len(warns) == 1
        assert warns[0].message == "w1"

    def test_to_dict_stats_shape(self):
        """to_dict() 的 stats 四项齐全。"""
        if not _HAS_FC:
            pytest.skip("agents.fact_checker not available")
        d = self._result().to_dict()
        assert set(d) >= {"valid", "checks_run", "issues", "stats"}
        stats = d["stats"]
        for key in ("total", "issues_found", "errors", "warnings"):
            assert key in stats, f"stats should have '{key}'"
        assert stats["total"] == 3
        assert stats["errors"] == 1
        assert stats["warnings"] == 1

    def test_to_dict_stats_total_is_issue_count_not_checked_count(self):
        """⚠ `total` 是**发现的问题数**，不是「被检查的项目数」。

        ⚗ 这个区分很重要：源码注释里明写「拿 total == 0 当『什么都没检查』
        的判据，结果把每一段干净文本都误判成没核查 —— 判据和事实相反」。
        ⇒ 本条钉住 `total == len(issues)`。
        """
        if not _HAS_FC:
            pytest.skip("agents.fact_checker not available")
        r = self._result()
        assert r.to_dict()["stats"]["total"] == len(r.issues)
        assert r.to_dict()["stats"]["issues_found"] == len(r.issues)


class TestChecksRun:
    """哪些检查会被跑（依赖开关与 context）。"""

    def test_citations_and_urls_always_run(self):
        """citations 与 urls **无条件**跑（不需要 context）。"""
        if not _HAS_FC:
            pytest.skip("agents.fact_checker not available")
        r = FactChecker().check("一段普通文本，没有任何引用或链接")
        assert "citations" in r.checks_run
        assert "urls" in r.checks_run

    def test_numbers_needs_context(self):
        """⚠ numbers **只在给了 context 时**才跑。

        ⚠⚠ **context 必须是非空的**：实现的门是 `if self.check_numbers and context:`
        ⇒ **空 dict 是 falsy ⇒ 照样不跑**。
        ⛔ 第一版这里写的是 `context={}` ⇒ 那条断言**恒失败**（不是恒绿，是恒红）。
        """
        if not _HAS_FC:
            pytest.skip("agents.fact_checker not available")
        checker = FactChecker()
        assert "numbers" not in checker.check("文本 42", context=None).checks_run
        assert "numbers" not in checker.check("文本 42", context={}).checks_run
        assert "numbers" in checker.check(
            "文本 42", context={"abstract_numbers": {"42"}}).checks_run

    def test_metadata_needs_context(self):
        """⚠ metadata_consistency 同样需要**非空** context（门是 `and context`）。"""
        if not _HAS_FC:
            pytest.skip("agents.fact_checker not available")
        checker = FactChecker()
        assert "metadata_consistency" not in checker.check("t", context=None).checks_run
        assert "metadata_consistency" not in checker.check("t", context={}).checks_run
        assert "metadata_consistency" in checker.check(
            "Smith 1999", context={"paper_authors": ["Smith"], "paper_date": "1999"}).checks_run

    def test_disabled_check_not_run(self):
        """关掉某项 ⇒ 不在 checks_run 里。"""
        if not _HAS_FC:
            pytest.skip("agents.fact_checker not available")
        checker = FactChecker(check_citations=False, check_urls=False)
        r = checker.check("t", context={})
        assert "citations" not in r.checks_run
        assert "urls" not in r.checks_run

    def test_optional_modules_off_by_default(self):
        """C3 模块（citation_graph / hallucination_detector）默认不挂。"""
        if not _HAS_FC:
            pytest.skip("agents.fact_checker not available")
        r = FactChecker().check("t", context={})
        assert "citation_graph" not in r.checks_run
        assert "hallucination_detection" not in r.checks_run


class TestCitationFormat:
    """引用格式检查。"""

    def test_clean_text_is_valid(self):
        """干净文本 ⇒ valid 且无 issue。"""
        if not _HAS_FC:
            pytest.skip("agents.fact_checker not available")
        r = FactChecker().check("这是一段没有引用问题的普通文字。")
        assert r.valid is True
        assert r.issues == []

    def test_bracket_citation_over_50_is_flagged(self):
        """`[51]` ⇒ citation_format warning。"""
        if not _HAS_FC:
            pytest.skip("agents.fact_checker not available")
        r = FactChecker().check("引用 [51] 超出上限")
        issues = [i for i in r.issues if i.type == "citation_format"]
        assert issues, "expected a citation_format issue"
        assert issues[0].severity == "warning"

    def test_bracket_citation_under_limit_is_ok(self):
        """`[10]` 不超限 ⇒ 不报。"""
        if not _HAS_FC:
            pytest.skip("agents.fact_checker not available")
        r = FactChecker().check("引用 [10] 正常")
        assert not [i for i in r.issues if i.type == "citation_format"]

    def test_arxiv_unresolved_is_warning(self):
        """arxiv ID 不在 known 集合 ⇒ citation_unresolved warning。"""
        if not _HAS_FC:
            pytest.skip("agents.fact_checker not available")
        checker = FactChecker(known_paper_metadata={
            "2401.00001": {"title": "Known"},
        })
        r = checker.check("见 arxiv:2401.99999 的说法")
        issues = [i for i in r.issues if i.type == "citation_unresolved"]
        assert issues, "expected a citation_unresolved issue"
        assert issues[0].severity == "warning"
        assert issues[0].details["arxiv_id"] == "2401.99999"

    def test_arxiv_known_is_not_flagged(self):
        """arxiv ID 在 known 集合里 ⇒ 不报。"""
        if not _HAS_FC:
            pytest.skip("agents.fact_checker not available")
        checker = FactChecker(known_paper_metadata={
            "2401.00001": {"title": "Known"},
        })
        r = checker.check("见 arxiv:2401.00001 的说法")
        assert not [i for i in r.issues if i.type == "citation_unresolved"]

    def test_arxiv_not_checked_when_known_empty(self):
        """⚠ known 为空 ⇒ **不做** arxiv 解析检查（没有对照集就无从判「未解析」）。"""
        if not _HAS_FC:
            pytest.skip("agents.fact_checker not available")
        r = FactChecker().check("见 arxiv:2401.99999 的说法")
        assert not [i for i in r.issues if i.type == "citation_unresolved"]


class TestUrlCheck:
    """URL 格式检查。

    ⚠ 实现的**两条**判据（`agents/fact_checker.py::_check_urls`）：
      ① URL 末尾是标点（`, ; : .`）⇒ **warning**「末尾有可疑标点」
      ② URL 缺 domain（`https://` 之后没有 `.`）⇒ **error**「缺少 domain」
    ⚗ ⇒ 「域名是中文」**不是**它查的（`坏域名.test` 里有 `.` ⇒ 不报）。
    """

    def test_missing_domain_is_error(self):
        """缺 domain（`https://badurl`）⇒ url_malformed **error**。"""
        if not _HAS_FC:
            pytest.skip("agents.fact_checker not available")
        r = FactChecker().check("访问 https://badurl 获取信息")
        issues = [i for i in r.issues if i.type == "url_malformed"]
        assert issues, "expected a url_malformed issue"
        assert any(i.severity == "error" for i in issues), \
            "missing domain should be an error"

    def test_trailing_punctuation_is_warning(self):
        """末尾有可疑标点 ⇒ url_malformed **warning**。"""
        if not _HAS_FC:
            pytest.skip("agents.fact_checker not available")
        r = FactChecker().check("见 https://example.com. 更多信息")
        issues = [i for i in r.issues if i.type == "url_malformed"]
        assert issues, "expected a url_malformed issue"
        assert any(i.severity == "warning" for i in issues), \
            "trailing punctuation should be a warning"

    def test_valid_url_is_not_flagged(self):
        """正常 URL ⇒ 不报 url_malformed。"""
        if not _HAS_FC:
            pytest.skip("agents.fact_checker not available")
        r = FactChecker().check("访问 https://arxiv.org/abs/2401.00001 获取信息")
        assert not [i for i in r.issues if i.type == "url_malformed"]

    def test_only_error_makes_result_invalid(self):
        """⚠ `valid` **只由 error 决定**（warning 不影响）。

        ⇒ 末尾标点（warning）⇒ valid 仍是 True；
        ⇒ 缺 domain（error）⇒ valid 变 False。
        """
        if not _HAS_FC:
            pytest.skip("agents.fact_checker not available")

        warn_only = FactChecker().check("见 https://example.com. 更多信息")
        assert any(i.severity == "warning" for i in warn_only.issues)
        assert warn_only.valid is True, "warnings must not invalidate the result"

        with_error = FactChecker().check("访问 https://badurl 获取信息")
        assert any(i.severity == "error" for i in with_error.issues)
        assert with_error.valid is False, "errors must invalidate the result"

    def test_chinese_domain_is_not_flagged(self):
        """⚠ 「中文域名」**不报**（它只查「有没有点」与「末尾标点」）。

        ⚗ 钉这条是为了**别把「中文域名」当成它查的东西** ——
        真要查国际化域名是另一件事（IDNA），当前实现不管。
        """
        if not _HAS_FC:
            pytest.skip("agents.fact_checker not available")
        r = FactChecker().check("访问 https://坏域名.test 获取信息")
        assert not [i for i in r.issues if i.type == "url_malformed"]


class TestIssuesCarryLocation:
    """issue 带位置信息（界面要能指到原文）。"""

    def test_issue_has_span(self):
        """报出来的 issue 带 span（字符位置）。"""
        if not _HAS_FC:
            pytest.skip("agents.fact_checker not available")
        r = FactChecker().check("看这里 https://badurl 就行")
        issues = [i for i in r.issues if i.type == "url_malformed"]
        assert issues
        assert issues[0].span is not None, "issue should carry a text span"
        start, end = issues[0].span
        assert isinstance(start, int) and isinstance(end, int)
