"""workflows.versioning 模块测试 (C-069-1)。"""
import pytest

from workflows.versioning import (
    WorkflowVersion,
    compare_versions,
    is_compatible,
    VersionEntry,
    VersionRegistry,
)


class TestWorkflowVersion:
    """语义化版本测试。"""

    def test_create_version(self):
        """创建版本。"""
        v = WorkflowVersion(1, 2, 3)
        assert v.major == 1
        assert v.minor == 2
        assert v.patch == 3

    def test_version_str(self):
        """版本字符串表示。"""
        v = WorkflowVersion(2, 0, 1)
        assert str(v) == "2.0.1"

    def test_parse_version(self):
        """解析版本字符串。"""
        v = WorkflowVersion.parse("1.2.3")
        assert v.major == 1
        assert v.minor == 2
        assert v.patch == 3

    def test_parse_version_with_v_prefix(self):
        """解析带 v 前缀的版本。"""
        v = WorkflowVersion.parse("v2.1.0")
        assert v.major == 2

    def test_parse_version_with_spaces(self):
        """解析带空格的版本。"""
        v = WorkflowVersion.parse("  1.0.0  ")
        assert v.major == 1

    def test_parse_invalid_version(self):
        """无效版本抛异常。"""
        with pytest.raises(ValueError, match="invalid"):
            WorkflowVersion.parse("invalid")


class TestCompareVersions:
    """版本比较测试。"""

    def test_compare_less(self):
        """小于比较。"""
        assert compare_versions("1.0.0", "2.0.0") == -1
        assert compare_versions("1.1.0", "1.2.0") == -1
        assert compare_versions("1.0.1", "1.0.2") == -1

    def test_compare_equal(self):
        """相等比较。"""
        assert compare_versions("1.0.0", "1.0.0") == 0
        assert compare_versions("2.3.4", "2.3.4") == 0

    def test_compare_greater(self):
        """大于比较。"""
        assert compare_versions("2.0.0", "1.0.0") == 1
        assert compare_versions("1.2.0", "1.1.0") == 1
        assert compare_versions("1.0.2", "1.0.1") == 1


class TestIsCompatible:
    """版本兼容性测试。"""

    def test_same_major_compatible(self):
        """主版本相同则兼容。"""
        assert is_compatible("1.0.0", "1.5.0") is True
        assert is_compatible("2.0.0", "2.10.10") is True

    def test_different_major_incompatible(self):
        """主版本不同则不兼容。"""
        assert is_compatible("1.0.0", "2.0.0") is False
        assert is_compatible("2.0.0", "1.0.0") is False


class TestVersionEntry:
    """版本条目测试。"""

    def test_create_entry(self):
        """创建版本条目。"""
        entry = VersionEntry(
            version="1.0.0",
            spec={"name": "wf"},
            created_at=1234567890.0,
            note="initial version",
        )
        assert entry.version == "1.0.0"
        assert entry.spec["name"] == "wf"
        assert entry.note == "initial version"


class TestVersionRegistry:
    """版本注册表测试。"""

    def test_register_version(self):
        """注册版本。"""
        registry = VersionRegistry()
        registry.register("wf1", "1.0.0", {"name": "workflow 1"})

        spec = registry.get("wf1", "1.0.0")
        assert spec is not None
        assert spec["name"] == "workflow 1"

    def test_get_nonexistent(self):
        """获取不存在的版本。"""
        registry = VersionRegistry()
        assert registry.get("nonexistent", "1.0.0") is None

    def test_get_latest_version(self):
        """获取最新版本。"""
        registry = VersionRegistry()
        registry.register("wf", "1.0.0", {"v": "1.0.0"})
        registry.register("wf", "2.0.0", {"v": "2.0.0"})
        registry.register("wf", "1.5.0", {"v": "1.5.0"})

        latest = registry.get_latest("wf")
        assert latest is not None
        assert latest.version == "2.0.0"

    def test_get_latest_nonexistent_workflow(self):
        """获取不存在工作流的最新版本。"""
        registry = VersionRegistry()
        assert registry.get_latest("nonexistent") is None

    def test_list_versions(self):
        """列出所有版本。"""
        registry = VersionRegistry()
        registry.register("wf", "1.0.0", {})
        registry.register("wf", "2.0.0", {})
        registry.register("wf", "1.5.0", {})

        versions = registry.list_versions("wf")
        assert len(versions) == 3
        # 按版本排序
        assert [v.version for v in versions] == ["1.0.0", "1.5.0", "2.0.0"]

    def test_list_versions_nonexistent_workflow(self):
        """列出不存在工作流的版本。"""
        registry = VersionRegistry()
        assert registry.list_versions("nonexistent") == []

    def test_list_workflows(self):
        """列出所有工作流。"""
        registry = VersionRegistry()
        registry.register("wf1", "1.0.0", {})
        registry.register("wf2", "1.0.0", {})

        workflows = registry.list_workflows()
        assert len(workflows) == 2
        assert "wf1" in workflows
        assert "wf2" in workflows

    def test_multiple_versions_same_workflow(self):
        """同一工作流多个版本。"""
        registry = VersionRegistry()
        registry.register("wf", "1.0.0", {"name": "v1"})
        registry.register("wf", "1.0.1", {"name": "v1.0.1"})
        registry.register("wf", "2.0.0", {"name": "v2"})

        versions = registry.list_versions("wf")
        assert len(versions) == 3

        latest = registry.get_latest("wf")
        assert latest.version == "2.0.0"
