"""workflows.parser 模块测试 (C-061-1)。"""
import tempfile
from pathlib import Path

import pytest
import yaml

from workflows.parser import WorkflowParser
from workflows.schema import NodeDefinition, WorkflowSpec, WorkflowValidationError


class TestWorkflowParser:
    """工作流解析器测试。"""

    def test_parse_dict_basic(self):
        """解析基本字典。"""
        parser = WorkflowParser()
        data = {
            "name": "test_wf",
            "version": "1.0",
            "description": "A test workflow",
            "nodes": [
                {"id": "step1", "type": "skill", "skill": "arxiv_search"},
            ],
        }
        spec = parser.parse_dict(data)

        assert spec.name == "test_wf"
        assert spec.version == "1.0"
        assert len(spec.nodes) == 1
        assert spec.nodes[0].id == "step1"

    def test_parse_dict_with_steps_alias(self):
        """支持 steps 别名。"""
        parser = WorkflowParser()
        data = {
            "name": "wf",
            "steps": [
                {"id": "s1", "skill": "test"},
            ],
        }
        spec = parser.parse_dict(data)
        assert len(spec.nodes) == 1
        assert spec.nodes[0].id == "s1"

    def test_parse_dict_default_version(self):
        """默认版本。"""
        parser = WorkflowParser()
        data = {"name": "wf", "nodes": [{"id": "s1"}]}
        spec = parser.parse_dict(data)
        assert spec.version == "1.0"

    def test_parse_dict_node_type_inference(self):
        """节点类型推断。"""
        parser = WorkflowParser()
        data = {
            "name": "wf",
            "nodes": [
                {"id": "s1", "skill": "test"},
                {"id": "s2", "prompt": "test prompt"},
                {"id": "s3"},
            ],
        }
        spec = parser.parse_dict(data)
        assert spec.nodes[0].type == "skill"
        assert spec.nodes[1].type == "prompt"
        assert spec.nodes[2].type == "human"

    def test_parse_dict_node_params(self):
        """节点参数解析。"""
        parser = WorkflowParser()
        data = {
            "name": "wf",
            "params": {"limit": {"default": 10}},
            "nodes": [
                {"id": "s1", "params": {"query": "test"}},
            ],
        }
        spec = parser.parse_dict(data)
        assert spec.params["limit"]["default"] == 10
        assert spec.nodes[0].params["query"] == "test"

    def test_parse_dict_node_depends_on(self):
        """节点依赖解析。"""
        parser = WorkflowParser()
        data = {
            "name": "wf",
            "nodes": [
                {"id": "s1"},
                {"id": "s2", "depends_on": ["s1"]},
            ],
        }
        spec = parser.parse_dict(data)
        assert spec.nodes[1].depends_on == ["s1"]

    def test_parse_dict_node_on_error(self):
        """节点错误处理策略。"""
        parser = WorkflowParser()
        data = {
            "name": "wf",
            "nodes": [
                {"id": "s1", "on_error": "skip"},
                {"id": "s2", "on_error": "retry:3"},
                {"id": "s3", "on_error": "fallback:s1"},
            ],
        }
        spec = parser.parse_dict(data)
        assert spec.nodes[0].on_error == "skip"
        assert spec.nodes[1].on_error == "retry:3"
        assert spec.nodes[2].on_error == "fallback:s1"

    def test_parse_dict_node_condition(self):
        """节点条件解析。"""
        parser = WorkflowParser()
        data = {
            "name": "wf",
            "nodes": [
                {"id": "s1", "condition": "${result.success}"},
            ],
        }
        spec = parser.parse_dict(data)
        assert spec.nodes[0].condition == "${result.success}"

    def test_parse_yaml_file(self):
        """解析 YAML 文件。"""
        parser = WorkflowParser()
        data = {"name": "file_wf", "nodes": [{"id": "s1"}]}
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "wf.yaml"
            path.write_text(yaml.safe_dump(data), encoding="utf-8")

            spec = parser.parse(path)
            assert spec.name == "file_wf"

    def test_parse_yaml_string(self):
        """解析 YAML 字符串。"""
        parser = WorkflowParser()
        yaml_str = "name: string_wf\nnodes:\n  - id: s1"
        spec = parser.parse(yaml_str)
        assert spec.name == "string_wf"

    def test_parse_invalid_root_type(self):
        """无效根类型抛异常（非字典）。"""
        parser = WorkflowParser()
        # 列表形式的 YAML 根类型
        with pytest.raises(ValueError, match="root must be"):
            parser.parse("- item1\n- item2")

    def test_parse_validates_workflow(self):
        """解析时校验工作流。"""
        parser = WorkflowParser()
        data = {
            "name": "",  # 无效: 缺少 name
            "nodes": [],
        }
        with pytest.raises(WorkflowValidationError):
            parser.parse_dict(data)


class TestWorkflowParserIntegration:
    """解析器集成测试。"""

    def test_full_workflow_parse(self):
        """完整工作流解析。"""
        parser = WorkflowParser()
        data = {
            "name": "research_wf",
            "description": "Research workflow",
            "version": "1.0",
            "params": {
                "query": {"default": "LLM"},
                "limit": {"default": 10, "description": "max results"},
            },
            "nodes": [
                {
                    "id": "search",
                    "type": "skill",
                    "skill": "arxiv_search",
                    "params": {"query": "${params.query}"},
                },
                {
                    "id": "analyze",
                    "type": "prompt",
                    "prompt": "Analyze these papers",
                    "depends_on": ["search"],
                },
            ],
        }
        spec = parser.parse_dict(data)

        assert spec.name == "research_wf"
        assert spec.description == "Research workflow"
        assert len(spec.nodes) == 2
        assert spec.nodes[0].skill == "arxiv_search"
        assert spec.nodes[1].depends_on == ["search"]
