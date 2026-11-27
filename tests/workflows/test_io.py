"""workflows.io 模块测试 (C-068-1)。"""
import json
import tempfile
from pathlib import Path

import pytest
import yaml

from workflows.io import (
    export_workflow_yaml,
    export_workflow_json,
    import_workflow_json,
    WorkflowIO,
)


class TestExportWorkflowYaml:
    """YAML 导出测试。"""

    def test_export_yaml_basic(self):
        """基本 YAML 导出。"""
        spec = {"name": "test_wf", "version": "1.0"}
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "workflow.yaml"
            export_workflow_yaml(spec, path)
            assert path.exists()

            content = path.read_text(encoding="utf-8")
            loaded = yaml.safe_load(content)
            assert loaded["name"] == "test_wf"

    def test_export_yaml_creates_parent_dirs(self):
        """自动创建父目录。"""
        spec = {"name": "wf"}
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "subdir" / "nested" / "wf.yaml"
            export_workflow_yaml(spec, path)
            assert path.exists()

    def test_export_yaml_unicode(self):
        """支持 Unicode。"""
        spec = {"name": "测试工作流", "description": "中文描述"}
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "wf.yaml"
            export_workflow_yaml(spec, path)
            loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
            assert loaded["name"] == "测试工作流"


class TestExportWorkflowJson:
    """JSON 导出测试。"""

    def test_export_json_basic(self):
        """基本 JSON 导出。"""
        spec = {"name": "test_wf", "version": "1.0", "nodes": []}
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "workflow.json"
            export_workflow_json(spec, path)
            assert path.exists()

            content = path.read_text(encoding="utf-8")
            loaded = json.loads(content)
            assert loaded["name"] == "test_wf"

    def test_export_json_unicode(self):
        """支持 Unicode。"""
        spec = {"name": "测试工作流", "描述": "中文"}
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "wf.json"
            export_workflow_json(spec, path)
            loaded = json.loads(path.read_text(encoding="utf-8"))
            assert loaded["name"] == "测试工作流"


class TestImportWorkflowJson:
    """JSON 导入测试。"""

    def test_import_json_basic(self):
        """基本 JSON 导入。"""
        spec = {"name": "imported_wf", "version": "1.0"}
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "wf.json"
            path.write_text(json.dumps(spec), encoding="utf-8")

            loaded = import_workflow_json(path)
            assert loaded["name"] == "imported_wf"

    def test_import_json_file_not_found(self):
        """文件不存在时抛异常。"""
        with pytest.raises(FileNotFoundError):
            import_workflow_json("/nonexistent/path.json")


class TestWorkflowIO:
    """WorkflowIO 工具类测试。"""

    def test_import_yaml(self):
        """YAML 导入。"""
        spec = {"name": "yaml_wf", "version": "1.0"}
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "wf.yaml"
            path.write_text(yaml.safe_dump(spec), encoding="utf-8")

            loaded = WorkflowIO.import_yaml(path)
            assert loaded["name"] == "yaml_wf"

    def test_import_yaml_file_not_found(self):
        """文件不存在时抛异常。"""
        with pytest.raises(FileNotFoundError):
            WorkflowIO.import_yaml("/nonexistent.yaml")

    def test_export_yaml_via_class(self):
        """通过类方法导出 YAML。"""
        spec = {"name": "class_wf"}
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "wf.yaml"
            WorkflowIO.export_yaml(spec, path)
            assert path.exists()

    def test_export_json_via_class(self):
        """通过类方法导出 JSON。"""
        spec = {"name": "class_wf"}
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "wf.json"
            WorkflowIO.export_json(spec, path)
            assert path.exists()

    def test_convert_format_json_to_yaml(self):
        """JSON 转 YAML。"""
        spec = {"name": "convert_wf", "version": "1.0"}
        with tempfile.TemporaryDirectory() as tmpdir:
            src = Path(tmpdir) / "source.json"
            dst = Path(tmpdir) / "target.yaml"

            WorkflowIO.export_json(spec, src)
            WorkflowIO.convert_format(src, dst)

            assert dst.exists()
            loaded = yaml.safe_load(dst.read_text(encoding="utf-8"))
            assert loaded["name"] == "convert_wf"

    def test_convert_format_yaml_to_json(self):
        """YAML 转 JSON。"""
        spec = {"name": "convert_wf", "version": "1.0"}
        with tempfile.TemporaryDirectory() as tmpdir:
            src = Path(tmpdir) / "source.yaml"
            dst = Path(tmpdir) / "target.json"

            WorkflowIO.export_yaml(spec, src)
            WorkflowIO.convert_format(src, dst)

            assert dst.exists()
            loaded = json.loads(dst.read_text(encoding="utf-8"))
            assert loaded["name"] == "convert_wf"
