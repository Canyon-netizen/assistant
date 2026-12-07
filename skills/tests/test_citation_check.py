r"""Tests for citation_check skill — citation format and fact checking wrapper."""
from __future__ import annotations

import pytest
from unittest.mock import patch, MagicMock

from skills.research.citation_check import run


class TestRun:
    def test_basic_text_check(self):
        """Clean text should return valid=True with no errors."""
        text = "This is a well-formed sentence without citations."
        result = run(text=text)
        assert isinstance(result, dict)
        assert "valid" in result

    def test_text_with_arxiv_citation(self):
        """Text with proper arXiv citation should be recognized."""
        text = "The model was proposed in arXiv:1706.03762 by Vaswani et al."
        result = run(text=text)
        assert isinstance(result, dict)
        # valid depends on whether the citation resolves
        assert "checks_run" in result or "issues" in result

    def test_text_with_numeric_brackets(self):
        """Text with [1] style citations."""
        text = "Previous work [1] shows that attention mechanisms are effective [2]."
        result = run(text=text)
        assert isinstance(result, dict)
        assert "valid" in result

    def test_context_passed_through(self):
        """Context dict should be passed to FactChecker."""
        text = "Our method achieves 95% accuracy."
        context = {"paper_authors": "Test Author", "paper_date": "2024"}
        result = run(text=text, context=context)
        assert isinstance(result, dict)
        assert "valid" in result

    def test_known_papers_not_found(self, tmp_path):
        """known_papers_path that does not exist should return error."""
        result = run(text="test", known_papers_path="/nonexistent/path.json")
        # Should return error dict since file doesn't exist
        assert isinstance(result, dict)
        assert "error" in result or "valid" in result

    def test_known_papers_invalid_json(self, tmp_path):
        """known_papers_path with invalid JSON should return error."""
        bad_file = tmp_path / "bad.json"
        bad_file.write_text("{ invalid json }", encoding="utf-8")
        result = run(text="test", known_papers_path=str(bad_file))
        assert isinstance(result, dict)
        # Should either error or return valid result
        assert "error" in result or "valid" in result

    @patch("agents.fact_checker.FactChecker")
    def test_fact_checker_called(self, mock_fc_cls):
        """FactChecker should be instantiated and check() called."""
        mock_instance = MagicMock()
        mock_result = MagicMock()
        mock_result.to_dict.return_value = {"valid": True, "issues": [], "checks_run": ["citation_format"], "text": "test"}
        mock_instance.check.return_value = mock_result
        mock_fc_cls.return_value = mock_instance

        result = run(text="test citation in arXiv:1706.03762")
        mock_fc_cls.assert_called_once()
        mock_instance.check.assert_called_once()
        assert result["valid"] is True

    def test_empty_text(self):
        """Empty text should not crash."""
        result = run(text="")
        assert isinstance(result, dict)
        # Should either return valid or gracefully handle empty input
        assert "valid" in result or "error" in result


# ══════════════════════════════════════════════════════════════
# 「核查了 0 项」和「核查通过」必须能分开
#
# 2026-10-01 补。上面那些用例的断言是 `assert "valid" in result`，
# 什么都没保证 —— 它们对「返回的到底是不是核查结论」毫无约束。
#
# 真实缺陷：输入守卫只挡「文本为空 / 全是 None 占位 / 含未解析变量」。
# 但一段有模有样、**一个 [N] / arXiv: / DOI / URL 都没有**的正文
# （citation_audit 里 S2 被限流后剩下的摘要正文就是这样）
# 过得了每一道守卫，然后 fc.check() 什么也找不到，返回
#     valid=True / issues=[] / checks_run=['citations','urls']
# —— 与「查了 10 条引用、都没问题」**逐字节相同**。
#
# 在学术场景里这是最有害的一种假绿：核查报告凭空多出一条
# 「引用核查通过」。用户据此认为引用可信。
# ══════════════════════════════════════════════════════════════

ZERO_ITEM_BODY = (
    "扩散模型的可控生成近年来受到广泛关注。\n\n"
    "我们提出了一种新的采样策略，在保持图像质量的同时提升了可控性。\n\n"
    "实验表明该方法在多个数据集上优于基线。\n"
)


def test_零个可核查项必须判not_checked():
    """有内容但一个可核查项都没有 = 这一轮什么都没查。"""
    r = run(text=ZERO_ITEM_BODY)
    assert r.get("verdict") == "not_checked", (
        "0 个可核查项却判成 %r —— 这是把「没查」说成「通过」" % r.get("verdict"))
    assert r.get("valid") is False, "没查就不能 valid=True：那是凭空造一个正面结论"
    assert "可核查" in (r.get("error") or ""), "要说清为什么没查：%r" % r.get("error")


def test_有可核查项时给出计数与verdict():
    """真查了就要说清查了几项、结论是什么。"""
    r = run(text="如 [1] 所示，另见 https://arxiv.org/abs/2401.00001 与 doi: 10.1000/xyz。")
    assert r.get("verdict") == "passed", r.get("verdict")
    assert r.get("items_checked") == 3, (
        "查了 3 项却报 %r —— 计数口径必须和 FactChecker 的正则一致"
        % r.get("items_checked"))


def test_not_checked形状不与通过同形():
    """两种返回必须一眼能分开，而不只是「valid 不同」。"""
    zero = run(text=ZERO_ITEM_BODY)
    some = run(text="见 [1] 和 [2]。")
    assert zero.get("verdict") != some.get("verdict")
    assert zero.get("items_checked") is None, "没查成时不该报一个查了几项"
    assert some.get("items_checked") == 2


def test_空文本与占位文本仍然是not_checked():
    """原有的输入守卫不能被这次改动弄丢。"""
    for text in ("", "   ", "标题：None\n摘要：None\n年份：None\n作者：None"):
        r = run(text=text)
        assert r.get("verdict") == "not_checked", (text, r)


def test_未解析模板变量仍然被拦():
    r = run(text="结论见 [1]。«未解析:steps.truth.result.title»")
    assert r.get("verdict") == "not_checked", r
    assert "未解析" in (r.get("error") or "")


def test_计数用的是FactChecker自己的正则():
    """守卫数的东西必须和检查器认的东西是同一批。

    判据用 grep 证明：本文件不许自己抄一份引用正则 ——
    抄一份必然有一天跟 agents/fact_checker.py 对不上，
    而对不上就意味着「它认得的」和「我们数的」不是一回事，
    于是又会出现「我们说查了 N 项、它其实一项没查」。
    """
    import inspect
    from skills.research import citation_check as mod
    src = inspect.getsource(mod)
    assert "from agents.fact_checker import" in src, \
        "必须从 agents.fact_checker 导入正则，不要在本地重抄"
    assert "BRACKET_CITE_RE" in src and "URL_RE" in src
