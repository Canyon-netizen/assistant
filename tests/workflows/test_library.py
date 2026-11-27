"""workflows.library 模块测试 (C-066-1)。"""
import tempfile
from pathlib import Path

import pytest
import yaml

from workflows.library import WorkflowTemplate, TemplateLibrary


class TestWorkflowTemplate:
    """工作流模板测试。"""

    def test_create_template(self):
        """创建模板。"""
        template = WorkflowTemplate(
            name="test_template",
            description="A test workflow",
            category="testing",
            tags=["test", "demo"],
        )
        assert template.name == "test_template"
        assert template.description == "A test workflow"
        assert template.category == "testing"
        assert template.tags == ["test", "demo"]

    def test_to_dict(self):
        """模板转字典。"""
        template = WorkflowTemplate(
            name="wf",
            description="desc",
            category="general",
            tags=["t1"],
            source_path="/path/to/wf.yaml",
        )
        d = template.to_dict()
        assert d["name"] == "wf"
        assert d["description"] == "desc"
        assert d["category"] == "general"
        assert d["tags"] == ["t1"]
        assert d["source_path"] == "/path/to/wf.yaml"


class TestTemplateLibrary:
    """模板库测试。"""

    def test_register_template(self):
        """注册模板。"""
        lib = TemplateLibrary()
        template = WorkflowTemplate(name="wf1", description="test")
        lib.register(template)

        retrieved = lib.get("wf1")
        assert retrieved is not None
        assert retrieved.name == "wf1"

    def test_register_empty_name_raises(self):
        """空名称抛异常。"""
        lib = TemplateLibrary()
        with pytest.raises(ValueError, match="不能为空"):
            lib.register(WorkflowTemplate(name=""))

    def test_get_nonexistent(self):
        """获取不存在的模板返回 None。"""
        lib = TemplateLibrary()
        assert lib.get("nonexistent") is None

    def test_list_all(self):
        """列出所有模板。"""
        lib = TemplateLibrary()
        lib.register(WorkflowTemplate(name="wf1", category="cat1"))
        lib.register(WorkflowTemplate(name="wf2", category="cat2"))

        all_templates = lib.list()
        assert len(all_templates) == 2

    def test_list_by_category(self):
        """按类别筛选。"""
        lib = TemplateLibrary()
        lib.register(WorkflowTemplate(name="wf1", category="research"))
        lib.register(WorkflowTemplate(name="wf2", category="research"))
        lib.register(WorkflowTemplate(name="wf3", category="general"))

        research = lib.list(category="research")
        assert len(research) == 2

    def test_list_by_tag(self):
        """按标签筛选。"""
        lib = TemplateLibrary()
        lib.register(WorkflowTemplate(name="wf1", tags=["ai", "ml"]))
        lib.register(WorkflowTemplate(name="wf2", tags=["ai"]))
        lib.register(WorkflowTemplate(name="wf3", tags=["ml"]))

        ai_templates = lib.list(tag="ai")
        assert len(ai_templates) == 2

    def test_remove_template(self):
        """删除模板。"""
        lib = TemplateLibrary()
        lib.register(WorkflowTemplate(name="wf1"))
        assert lib.remove("wf1") is True
        assert lib.get("wf1") is None

    def test_remove_nonexistent(self):
        """删除不存在的模板返回 False。"""
        lib = TemplateLibrary()
        assert lib.remove("nonexistent") is False

    def test_instantiate_template(self):
        """实例化模板。"""
        lib = TemplateLibrary()
        spec = {
            "name": "test_wf",
            "version": "1.0",
            "params": {
                "input": {"default": "default_input"},
                "limit": {"default": 10},
            },
            "nodes": [],
        }
        lib.register(WorkflowTemplate(name="wf1", spec=spec))

        result = lib.instantiate("wf1", {"input": "custom_input"})
        # params 保持原样（带 default 的结构）
        assert "params" in result
        assert "input" in result["params"]

    def test_instantiate_nonexistent_raises(self):
        """实例化不存在的模板抛异常。"""
        lib = TemplateLibrary()
        with pytest.raises(ValueError, match="not found"):
            lib.instantiate("nonexistent", {})

    def test_load_from_directory(self):
        """从目录加载模板。"""
        with tempfile.TemporaryDirectory() as tmpdir:
            # 创建测试 YAML 文件
            wf1 = {"name": "wf1", "description": "Workflow 1", "category": "test"}
            wf2 = {"name": "wf2", "description": "Workflow 2", "category": "test"}

            Path(tmpdir, "wf1.yaml").write_text(yaml.safe_dump(wf1), encoding="utf-8")
            Path(tmpdir, "wf2.yaml").write_text(yaml.safe_dump(wf2), encoding="utf-8")

            lib = TemplateLibrary()
            count = lib.load_from_directory(tmpdir)

            assert count == 2
            assert lib.get("wf1") is not None
            assert lib.get("wf2") is not None

    def test_load_from_nonexistent_directory(self):
        """从不存在目录加载返回 0。"""
        lib = TemplateLibrary()
        count = lib.load_from_directory("/nonexistent/path")
        assert count == 0

    def test_load_invalid_yaml_file(self):
        """加载无效 YAML 文件优雅处理。"""
        with tempfile.TemporaryDirectory() as tmpdir:
            # 写入无效 YAML
            Path(tmpdir, "invalid.yaml").write_text("invalid: yaml: content: [", encoding="utf-8")

            lib = TemplateLibrary()
            count = lib.load_from_directory(tmpdir)

            assert count == 0  # 无效文件被跳过

    def test_load_non_dict_yaml_file(self):
        """加载非字典 YAML 文件优雅处理。"""
        with tempfile.TemporaryDirectory() as tmpdir:
            # 写入列表而非字典
            Path(tmpdir, "list.yaml").write_text("- item1\n- item2", encoding="utf-8")

            lib = TemplateLibrary()
            count = lib.load_from_directory(tmpdir)

            assert count == 0  # 非字典被跳过
