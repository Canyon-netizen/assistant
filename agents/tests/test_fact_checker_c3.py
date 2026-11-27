"""Test FactChecker C3 delegation — 5 tests for C3 module integration."""
import pytest
from agents.fact_checker import FactChecker, FactIssue, FactCheckResult
from agents.citation_graph import CitationGraph, CitationNode
from agents.hallucination_detector import HallucinationDetector


class TestFactCheckerC3Integration:
    """Test C3 module delegation in FactChecker."""

    # ─── Test 1: 无 C3 模块时行为不变 ───

    def test_without_c3_modules_backward_compatible(self):
        """默认参数时，FactChecker 行为与修改前一致。"""
        fc = FactChecker()
        result = fc.check("根据 arxiv:1706.03762，Transformer 在 NLP 任务上取得 SOTA。")

        # 基本检查仍然运行
        assert "citations" in result.checks_run
        assert "urls" in result.checks_run
        # C3 模块未启用
        assert "citation_graph" not in result.checks_run
        assert "hallucination_detection" not in result.checks_run

    def test_without_c3_basic_citation_check(self):
        """无 C3 模块时，引用格式检查正常工作。"""
        fc = FactChecker()
        # 使用一个较大的引用编号 [99] 会触发格式检查
        result = fc.check("论文 [1] 和 [99] 表明深度学习有显著效果。")

        # 仍有基本检查
        assert result.valid  # 无错误，只有 warning
        issues_by_type = {i.type for i in result.issues}
        # 引用编号过大时会触发
        assert "citation_format" in issues_by_type

    # ─── Test 2: 有 CitationGraph 时结果合并 ───

    def test_with_citation_graph_merges_results(self):
        """启用 CitationGraph 时，结果包含引用图检查。"""
        # 构建一个简单的引用图
        cg = CitationGraph()
        # 添加一些节点（但不是 1706.03762）
        cg.add_source("https://arxiv.org/2101.00001", "Some Paper")

        fc = FactChecker(citation_graph=cg)

        text = "根据 arxiv:1706.03762，Transformer 模型在机器翻译任务上取得了突破。"
        result = fc.check(text)

        assert "citation_graph" in result.checks_run
        # 引用图检查应该能找到 1706.03762 不存在
        citation_graph_issues = [i for i in result.issues if i.type == "citation_unresolved"]
        # 应该有 "未找到" 的 issue
        unresolved_not_found = [i for i in citation_graph_issues if "在引用图中未找到" in i.message]
        assert len(unresolved_not_found) > 0

    def test_citation_graph_missing_node(self):
        """引用图中缺少节点时，生成 warning。"""
        cg = CitationGraph()  # 空图
        fc = FactChecker(citation_graph=cg)

        text = "根据 arxiv:9999.99999，XXX 论文表明..."
        result = fc.check(text)

        # 应该有 citation_graph 检查
        assert "citation_graph" in result.checks_run
        # 图中无此论文，应报 warning
        issues = [i for i in result.issues if "citation" in i.type]
        assert len(issues) > 0

    # ─── Test 3: 有 HallucinationDetector 时检测 hallucination ───

    def test_with_hallucination_detector(self):
        """启用 HallucinationDetector 时，检测无来源的事实性声明。"""
        hd = HallucinationDetector(safe_threshold=0.8)
        fc = FactChecker(hallucination_detector=hd)

        # 一个没有来源的事实性声明
        text = "Transformer 在所有任务上都达到了 100% 准确率。"
        result = fc.check(text)

        assert "hallucination_detection" in result.checks_run
        # 应该检测到 hallucination
        hallucination_issues = [i for i in result.issues if i.type.startswith("hallucination_")]
        assert len(hallucination_issues) > 0

    # ─── Test 4: 两者同时启用 ───

    def test_with_both_c3_modules(self):
        """同时启用 CitationGraph 和 HallucinationDetector。"""
        cg = CitationGraph()
        cg.add_node(CitationNode(
            node_id="1706.03762",
            node_type="source",
            content="Attention Is All You Need",
            score=0.9,
        ))

        hd = HallucinationDetector(safe_threshold=0.8)
        fc = FactChecker(citation_graph=cg, hallucination_detector=hd)

        text = "根据 arxiv:1706.03762，Transformer 是最好的模型。"
        result = fc.check(text)

        assert "citation_graph" in result.checks_run
        assert "hallucination_detection" in result.checks_run

    # ─── Test 5: check_with_c3 跳过正则 ───

    def test_check_with_c3_skips_regex(self):
        """check_with_c3 只走 C3 模块，跳过正则规则。"""
        cg = CitationGraph()
        hd = HallucinationDetector(safe_threshold=0.8)
        fc = FactChecker(
            citation_graph=cg,
            hallucination_detector=hd,
            check_citations=False,  # 关闭正则检查
            check_urls=False,
        )

        text = "根据 arxiv:9999.99999，模型达到 99% 准确率。"
        result = fc.check_with_c3(text)

        # 不应有正则检查
        assert "citations" not in result.checks_run
        assert "urls" not in result.checks_run
        # 只有 C3 检查
        assert "citation_graph" in result.checks_run or "hallucination_detection" in result.checks_run

    def test_check_with_c3_no_c3_modules(self):
        """无 C3 模块时，check_with_c3 返回空结果。"""
        fc = FactChecker()  # 无 C3 模块
        result = fc.check_with_c3("some text")

        assert result.valid
        assert len(result.checks_run) == 0
        assert len(result.issues) == 0


class TestFactCheckerC3BackwardCompatibility:
    """确保向后兼容：现有调用方不受影响。"""

    def test_old_init_signature_works(self):
        """旧调用方式仍然有效。"""
        # 模拟旧代码：只传基本参数
        fc = FactChecker(
            check_citations=True,
            check_numbers=False,
            check_urls=True,
        )
        assert fc.check_citations is True
        assert fc.check_numbers is False
        assert fc.check_urls is True
        # C3 模块为 None
        assert fc.citation_graph is None
        assert fc.hallucination_detector is None

    def test_known_paper_metadata_still_works(self):
        """known_paper_metadata 参数仍然有效。"""
        known = {"1706.03762": {"title": "Attention Is All You Need"}}
        fc = FactChecker(known_paper_metadata=known)

        text = "arxiv:1706.03762 表明 Transformer 有效。"
        result = fc.check(text)

        # 原有检查仍运行
        assert "citations" in result.checks_run
