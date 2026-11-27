"""插件文档校验。

验证插件文档的完整性。
"""
from __future__ import annotations

from typing import Any, Dict, List, Tuple


class DocValidator:
    """文档校验器。"""

    def __init__(self):
        self.errors: List[str] = []
        self.warnings: List[str] = []

    def validate(self, manifest: Any, doc: Dict[str, Any]) -> Tuple[bool, List[str], List[str]]:
        """校验文档完整性。"""
        self.errors = []
        self.warnings = []

        # 检查必要字段
        if not doc.get("name"):
            self.errors.append("文档缺少 name 字段")

        if not doc.get("description"):
            self.warnings.append("文档缺少 description 字段")

        # 检查工具文档
        manifest_tools = {t.name for t in manifest.tools} if hasattr(manifest, 'tools') else set()
        doc_tools = {t.get("name") for t in doc.get("tools", [])}
        missing_tools = manifest_tools - doc_tools
        if missing_tools:
            self.warnings.append(f"以下工具缺少文档: {missing_tools}")

        # 检查权限文档
        manifest_perms = {p.name for p in manifest.permissions} if hasattr(manifest, 'permissions') else set()
        doc_perms = {p.get("name") for p in doc.get("permissions", [])}
        missing_perms = manifest_perms - doc_perms
        if missing_perms:
            self.warnings.append(f"以下权限缺少文档: {missing_perms}")

        return (len(self.errors) == 0, self.errors, self.warnings)

    def validate_readme(self, readme_content: str) -> Tuple[bool, List[str]]:
        """校验 README 质量。"""
        issues = []

        if not readme_content:
            issues.append("README 为空")
            return False, issues

        if len(readme_content) < 100:
            issues.append("README 内容过短")

        required_sections = ["#", "##"]
        for section in required_sections:
            if section not in readme_content:
                issues.append(f"缺少 {section} 标题")

        return (len(issues) == 0, issues)


# 全局实例
doc_validator = DocValidator()
