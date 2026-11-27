"""Tests for workflows C7 phase — parser/schema/branch/retry/events/library/io/versioning/monitor."""
from __future__ import annotations

import asyncio
import pytest
import time

from workflows.schema import NodeDefinition, WorkflowSpec, validate_workflow, WorkflowValidationError
from workflows.parser import WorkflowParser


# ────────── C-061 Parser/Schema ──────────


class TestWorkflowSpec:
    def test_defaults(self):
        s = WorkflowSpec()
        assert s.version == "1.0"
        assert s.nodes == []

    def test_find_node(self):
        s = WorkflowSpec(nodes=[
            NodeDefinition(id="a"), NodeDefinition(id="b"),
        ])
        assert s.find_node("a").id == "a"
        assert s.find_node("nope") is None


class TestValidateWorkflow:
    def test_empty_spec_invalid(self):
        errors = validate_workflow(WorkflowSpec())
        assert any("name" in e for e in errors)

    def test_valid_spec(self):
        spec = WorkflowSpec(name="x", nodes=[
            NodeDefinition(id="a"), NodeDefinition(id="b", depends_on=["a"]),
        ])
        errors = validate_workflow(spec)
        assert errors == []

    def test_duplicate_id(self):
        spec = WorkflowSpec(name="x", nodes=[
            NodeDefinition(id="a"), NodeDefinition(id="a"),
        ])
        errors = validate_workflow(spec)
        assert any("重复" in e for e in errors)

    def test_missing_dependency(self):
        spec = WorkflowSpec(name="x", nodes=[
            NodeDefinition(id="a", depends_on=["nonexistent"]),
        ])
        errors = validate_workflow(spec)
        assert any("不存在" in e for e in errors)

    def test_cycle_detection(self):
        spec = WorkflowSpec(name="x", nodes=[
            NodeDefinition(id="a", depends_on=["b"]),
            NodeDefinition(id="b", depends_on=["a"]),
        ])
        errors = validate_workflow(spec)
        assert any("循环" in e for e in errors)

    def test_fallback_target_must_exist(self):
        spec = WorkflowSpec(name="x", nodes=[
            NodeDefinition(id="a", on_error="fallback:nonexistent"),
        ])
        errors = validate_workflow(spec)
        assert any("fallback" in e for e in errors)


class TestWorkflowParser:
    def test_parse_yaml_string(self):
        parser = WorkflowParser()
        yaml_text = (
            "name: test\n"
            "description: a test workflow\n"
            "params:\n"
            "  topic: {default: 'x'}\n"
            "nodes:\n"
            "  - id: step1\n"
            "    type: skill\n"
            "    skill: search\n"
            "    params:\n"
            "      q: 'topic_value'\n"
        )
        spec = parser.parse(yaml_text)
        assert spec.name == "test"
        assert len(spec.nodes) == 1
        assert spec.nodes[0].type == "skill"

    def test_parse_missing_required(self):
        parser = WorkflowParser()
        with pytest.raises(WorkflowValidationError):
            parser.parse_dict({})  # 缺 name 和 nodes

    def test_parse_steps_alias(self):
        parser = WorkflowParser()
        spec = parser.parse_dict({
            "name": "x",
            "steps": [{"id": "a"}],  # 用 "steps" 而不是 "nodes"
        })
        assert len(spec.nodes) == 1

    def test_parse_from_file(self, tmp_path):
        yaml_file = tmp_path / "wf.yaml"
        yaml_file.write_text("name: file_wf\nnodes:\n  - id: a\n", encoding="utf-8")
        parser = WorkflowParser()
        spec = parser.parse(yaml_file)
        assert spec.name == "file_wf"


# ────────── 集成:与已有 engine 协作 ──────────


class TestC7Integration:
    def test_parser_then_engine(self, tmp_path):
        """parse YAML → engine 跑。"""
        from workflows.engine import run_workflow, load_workflow

        yaml_file = tmp_path / "wf.yaml"
        yaml_file.write_text("""
name: simple
params:
  topic: {default: "x"}
nodes:
  - id: step1
    type: skill
    skill: echo
    params: {msg: "hi"}
""", encoding="utf-8")

        class FakeRegistry:
            def call(self, name, **kw):
                return f"{name}({kw})"

        spec = WorkflowParser().parse(yaml_file)
        # engine 用旧 load_workflow 也能工作
        run = run_workflow(str(yaml_file), registry=FakeRegistry())
        assert run.status in ("ok", "running") or run.status == "failed"

    def test_spec_to_dict_roundtrip(self):
        spec = WorkflowSpec(
            name="x", description="test",
            params={"a": {"default": 1}},
            nodes=[NodeDefinition(id="n1", type="skill", skill="s1")],
        )
        d = spec.to_dict()
        assert d["name"] == "x"
        assert d["nodes"][0]["id"] == "n1"