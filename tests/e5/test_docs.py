"""
E5 User Documentation Tests
验证用户文档的正确性和完整性
"""

import os
import sys
from pathlib import Path

import pytest

# 项目根目录
PROJECT_ROOT = Path(__file__).parent.parent.parent
DOCS_DIR = PROJECT_ROOT / "docs" / "user"

# 必需的文档列表
REQUIRED_DOCS = [
    "index.md",
    "quickstart.md",
    "installation.md",
    "faq.md",
    "troubleshooting.md",
    "glossary.md",
    "case_studies.md",
    "concepts.md",
    "privacy.md",
    "feedback.md",
]


class TestDocsExist:
    """测试所有文档文件是否存在"""

    @pytest.mark.parametrize("doc", REQUIRED_DOCS)
    def test_doc_exists(self, doc):
        """验证文档存在"""
        doc_path = DOCS_DIR / doc
        assert doc_path.exists(), f"Document not found: {doc_path}"

    def test_docs_directory_exists(self):
        """验证文档目录存在"""
        assert DOCS_DIR.exists(), f"docs/user directory not found: {DOCS_DIR}"


class TestDocsNotEmpty:
    """测试文档内容非空"""

    @pytest.mark.parametrize("doc", REQUIRED_DOCS)
    def test_doc_not_empty(self, doc):
        """验证文档非空"""
        doc_path = DOCS_DIR / doc
        content = doc_path.read_text(encoding="utf-8")
        assert len(content.strip()) > 0, f"Document is empty: {doc}"
        # 至少应该有 500 字符
        assert len(content.strip()) > 500, f"Document too short: {doc}"


class TestDocsStructure:
    """测试文档结构"""

    def test_index_has_table(self):
        """验证 index.md 包含文档索引表"""
        content = (DOCS_DIR / "index.md").read_text(encoding="utf-8")
        assert "快速开始" in content or "Quick Start" in content

    def test_quickstart_has_steps(self):
        """验证 quickstart.md 包含步骤"""
        content = (DOCS_DIR / "quickstart.md").read_text(encoding="utf-8")
        # 应该包含步骤关键词
        assert any(kw in content for kw in ["第 1 步", "步骤", "Step"])

    def test_installation_has_platforms(self):
        """验证 installation.md 包含各平台"""
        content = (DOCS_DIR / "installation.md").read_text(encoding="utf-8")
        assert "macOS" in content or "Mac" in content
        assert "Windows" in content
        assert "Linux" in content

    def test_faq_has_questions(self):
        """验证 faq.md 包含问题"""
        content = (DOCS_DIR / "faq.md").read_text(encoding="utf-8")
        # 应该至少有 10 个问题
        question_count = content.count("### ")
        assert question_count >= 10, f"FAQ should have at least 10 questions, found {question_count}"

    def test_troubleshooting_has_diagnostics(self):
        """验证 troubleshooting.md 包含诊断"""
        content = (DOCS_DIR / "troubleshooting.md").read_text(encoding="utf-8")
        assert "诊断" in content or "doctor" in content.lower()

    def test_glossary_has_terms(self):
        """验证 glossary.md 包含术语"""
        content = (DOCS_DIR / "glossary.md").read_text(encoding="utf-8")
        assert "Skill" in content
        assert "Agent" in content

    def test_case_studies_has_examples(self):
        """验证 case_studies.md 包含案例"""
        content = (DOCS_DIR / "case_studies.md").read_text(encoding="utf-8")
        # 应该包含案例相关关键词
        assert "案例" in content or "背景" in content

    def test_concepts_has_core_topics(self):
        """验证 concepts.md 包含核心主题"""
        content = (DOCS_DIR / "concepts.md").read_text(encoding="utf-8")
        assert "检索" in content or "RAG" in content
        assert "记忆" in content or "Memory" in content

    def test_privacy_has_sections(self):
        """验证 privacy.md 包含必要章节"""
        content = (DOCS_DIR / "privacy.md").read_text(encoding="utf-8")
        assert "数据" in content or "存储" in content
        assert "隐私" in content

    def test_feedback_has_channels(self):
        """验证 feedback.md 包含反馈渠道"""
        content = (DOCS_DIR / "feedback.md").read_text(encoding="utf-8")
        assert "Issue" in content or "反馈" in content


class TestMarkdownFormat:
    """测试 Markdown 格式"""

    @pytest.mark.parametrize("doc", REQUIRED_DOCS)
    def test_doc_has_title(self, doc):
        """验证文档有标题"""
        content = (DOCS_DIR / doc).read_text(encoding="utf-8")
        # 检查是否有 H1 标题
        assert content.strip().startswith("#"), f"Document should start with H1: {doc}"

    @pytest.mark.parametrize("doc", REQUIRED_DOCS)
    def test_doc_has_headings(self, doc):
        """验证文档有子标题"""
        content = (DOCS_DIR / doc).read_text(encoding="utf-8")
        # 应该有至少一个 H2 标题
        assert "## " in content, f"Document should have H2 headings: {doc}"


class TestCrossReferences:
    """测试文档间交叉引用"""

    def test_index_links_to_quickstart(self):
        """验证 index.md 链接到 quickstart"""
        content = (DOCS_DIR / "index.md").read_text(encoding="utf-8")
        assert "quickstart.md" in content

    def test_quickstart_links_to_installation(self):
        """验证 quickstart.md 链接到 installation"""
        content = (DOCS_DIR / "quickstart.md").read_text(encoding="utf-8")
        assert "installation.md" in content or "安装" in content

    def test_faq_links_to_troubleshooting(self):
        """验证 faq.md 链接到 troubleshooting"""
        content = (DOCS_DIR / "faq.md").read_text(encoding="utf-8")
        assert "troubleshooting.md" in content or "故障" in content


if __name__ == "__main__":
    # 运行测试
    sys.exit(pytest.main([__file__, "-v"]))
