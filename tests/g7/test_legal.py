"""G7 合规测试（6 用例）。"""
import os
import pytest
from pathlib import Path


class TestLegalDocuments:
    """法律文档存在性测试。"""

    def test_license_decision_exists(self):
        """LICENSE-DECISION.md 存在。"""
        path = Path(__file__).parent.parent.parent / "LEGAL" / "LICENSE-DECISION.md"
        assert path.exists(), f"Missing: {path}"

    def test_paper_copyright_exists(self):
        """PAPER-COPYRIGHT.md 存在。"""
        path = Path(__file__).parent.parent.parent / "LEGAL" / "PAPER-COPYRIGHT.md"
        assert path.exists(), f"Missing: {path}"

    def test_privacy_policy_exists(self):
        """PRIVACY.md 存在。"""
        path = Path(__file__).parent.parent.parent / "LEGAL" / "PRIVACY.md"
        assert path.exists(), f"Missing: {path}"

    def test_contributing_exists(self):
        """CONTRIBUTING.md 存在。"""
        path = Path(__file__).parent.parent.parent / "LEGAL" / "CONTRIBUTING.md"
        assert path.exists(), f"Missing: {path}"


class TestLicenseCheck:
    """许可证扫描测试。"""

    def test_check_license_script_exists(self):
        """许可证扫描脚本存在。"""
        path = Path(__file__).parent.parent.parent / "scripts" / "release" / "check_license.py"
        assert path.exists(), f"Missing: {path}"

    def test_check_license_imports(self):
        """许可证扫描脚本可导入。"""
        import sys
        scripts_path = Path(__file__).parent.parent.parent / "scripts"
        sys.path.insert(0, str(scripts_path))
        try:
            import check_license
            assert hasattr(check_license, "check_licenses")
            assert hasattr(check_license, "ALLOWED_LICENSES")
        finally:
            sys.path.pop(0)
