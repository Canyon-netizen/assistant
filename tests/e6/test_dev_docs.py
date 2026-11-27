#!/usr/bin/env python3
"""测试 E6 开发者文档相关功能。"""
import os
import subprocess
import sys
from pathlib import Path


def test_dev_index_exists():
    """测试开发者文档索引存在。"""
    assert Path("docs/dev/index.md").exists(), "docs/dev/index.md not found"
    print("[PASS] test_dev_index_exists")


def test_api_docs():
    """测试 API 文档存在。"""
    assert Path("docs/api/index.md").exists(), "docs/api/index.md not found"
    print("[PASS] test_api_docs")


def test_architecture_docs():
    """测试架构文档存在。"""
    docs = [
        "docs/architecture/overview.md",
        "docs/architecture/request-flow.md",
        "docs/architecture/skill-execution.md",
    ]
    for d in docs:
        assert Path(d).exists(), f"{d} not found"
    print("[PASS] test_architecture_docs")


def test_skill_dev_guide():
    """测试 Skill 开发指南存在。"""
    assert Path("docs/skill-dev/index.md").exists(), "docs/skill-dev/index.md not found"
    print("[PASS] test_skill_dev_guide")


def test_workflow_dev_guide():
    """测试 Workflow 开发指南存在。"""
    assert Path("docs/workflow-dev/index.md").exists(), "docs/workflow-dev/index.md not found"
    print("[PASS] test_workflow_dev_guide")


def test_agent_dev_guide():
    """测试 Agent 开发指南存在。"""
    assert Path("docs/agent-dev/index.md").exists(), "docs/agent-dev/index.md not found"
    print("[PASS] test_agent_dev_guide")


def test_contributing():
    """测试贡献指南存在。"""
    assert Path("docs/dev/contributing.md").exists(), "docs/dev/contributing.md not found"
    print("[PASS] test_contributing")


def test_code_style():
    """测试代码规范存在。"""
    assert Path("docs/dev/code-style.md").exists(), "docs/dev/code-style.md not found"
    print("[PASS] test_code_style")


def test_testing():
    """测试测试规范存在。"""
    assert Path("docs/dev/testing.md").exists(), "docs/dev/testing.md not found"
    print("[PASS] test_testing")


def test_debugging():
    """测试调试指南存在。"""
    assert Path("docs/dev/debugging.md").exists(), "docs/dev/debugging.md not found"
    print("[PASS] test_debugging")


def test_release_process():
    """测试发布流程存在。"""
    assert Path("docs/dev/release_process.md").exists(), "docs/dev/release_process.md not found"
    print("[PASS] test_release_process")


def test_faq():
    """测试 FAQ 存在。"""
    assert Path("docs/dev/FAQ.md").exists(), "docs/dev/FAQ.md not found"
    print("[PASS] test_faq")


def test_security_whitepaper():
    """测试安全白皮书存在。"""
    assert Path("docs/security/whitepaper.md").exists(), "docs/security/whitepaper.md not found"
    print("[PASS] test_security_whitepaper")


def test_mermaid_diagrams():
    """测试 Mermaid 图表存在。"""
    # 检查架构文档中的 mermaid 图表
    overview = Path("docs/architecture/overview.md").read_text()
    assert "mermaid" in overview.lower(), "No mermaid diagram in overview"
    print("[PASS] test_mermaid_diagrams")


def test_docs_links():
    """测试文档链接有效性（基本检查）。"""
    # 检查索引文件中的链接
    index = Path("docs/dev/index.md").read_text()
    assert "./api/index.md" in index
    assert "./architecture/overview.md" in index
    print("[PASS] test_docs_links")


def test_dev_docs_complete():
    """测试开发者文档完整性。"""
    required = [
        "docs/dev/index.md",
        "docs/dev/contributing.md",
        "docs/dev/code-style.md",
        "docs/dev/testing.md",
        "docs/dev/debugging.md",
        "docs/dev/release_process.md",
        "docs/dev/FAQ.md",
    ]
    missing = [d for d in required if not Path(d).exists()]
    assert not missing, f"Missing docs: {missing}"
    print("[PASS] test_dev_docs_complete")


def main():
    # 切换到项目根目录
    os.chdir(Path(__file__).parent.parent.parent)
    tests = [
        test_dev_index_exists,
        test_api_docs,
        test_architecture_docs,
        test_skill_dev_guide,
        test_workflow_dev_guide,
        test_agent_dev_guide,
        test_contributing,
        test_code_style,
        test_testing,
        test_debugging,
        test_release_process,
        test_faq,
        test_security_whitepaper,
        test_mermaid_diagrams,
        test_docs_links,
        test_dev_docs_complete,
    ]

    passed = 0
    failed = 0
    for test in tests:
        try:
            test()
            passed += 1
        except AssertionError as e:
            print(f"[FAIL] {test.__name__}: {e}")
            failed += 1
        except Exception as e:
            print(f"[ERROR] {test.__name__}: {e}")
            failed += 1

    print(f"\n{passed} passed, {failed} failed")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
