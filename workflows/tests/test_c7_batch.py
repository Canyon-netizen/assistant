"""Tests for workflows C7 batch — events/library/io/versioning/monitor (C-064/C-066/C-068/C-069/C-070)."""
from __future__ import annotations

import asyncio
import pytest
import tempfile
from pathlib import Path

from workflows.events import (
    EventBus,
    EventType,
    ProgressTracker,
    WorkflowEvent,
)
from workflows.library import TemplateLibrary, WorkflowTemplate
from workflows.io import WorkflowIO, import_workflow_json, export_workflow_yaml
from workflows.versioning import (
    WorkflowVersion,
    VersionRegistry,
    compare_versions,
    is_compatible,
)


# ────────── C-064 Events ──────────


class TestEventBus:
    def test_subscribe_and_emit(self):
        bus = EventBus()
        received = []
        bus.subscribe(EventType.STEP_COMPLETED, lambda e: received.append(e.step_id))
        bus.emit(WorkflowEvent(type=EventType.STEP_COMPLETED, step_id="s1"))
        bus.emit(WorkflowEvent(type=EventType.STEP_COMPLETED, step_id="s2"))
        assert received == ["s1", "s2"]

    def test_unsubscribe(self):
        bus = EventBus()
        handler = lambda e: None
        bus.subscribe(EventType.STEP_COMPLETED, handler)
        assert bus.unsubscribe(EventType.STEP_COMPLETED, handler) is True
        assert bus.unsubscribe(EventType.STEP_COMPLETED, handler) is False

    def test_handler_exception_isolated(self):
        bus = EventBus()
        received = []
        bus.subscribe(EventType.STEP_COMPLETED, lambda e: 1 / 0)  # 抛异常
        bus.subscribe(EventType.STEP_COMPLETED, lambda e: received.append(e.step_id))
        # 不应让一个 handler 挂掉另一个
        bus.emit(WorkflowEvent(type=EventType.STEP_COMPLETED, step_id="ok"))
        assert received == ["ok"]

    def test_get_history(self):
        bus = EventBus()
        bus.emit(WorkflowEvent(type=EventType.STEP_STARTED, step_id="a"))
        bus.emit(WorkflowEvent(type=EventType.STEP_COMPLETED, step_id="a"))
        assert len(bus.get_history()) == 2
        completed = bus.get_history(EventType.STEP_COMPLETED)
        assert len(completed) == 1

    def test_clear_history(self):
        bus = EventBus()
        bus.emit(WorkflowEvent(type=EventType.STEP_STARTED))
        bus.clear_history()
        assert bus.get_history() == []


class TestProgressTracker:
    def test_initial_progress(self):
        t = ProgressTracker(total_steps=5)
        assert t.get_progress() == 0.0

    def test_mark_completed(self):
        t = ProgressTracker(total_steps=4)
        t.mark_step_completed("s1")
        assert t.get_progress() == 0.25
        t.mark_step_completed("s2")
        assert t.get_progress() == 0.5

    def test_mark_failed_doesnt_count(self):
        t = ProgressTracker(total_steps=4)
        t.mark_step_failed("s1")
        assert t.get_progress() == 0.0
        assert t.is_complete() is False

    def test_is_complete(self):
        t = ProgressTracker(total_steps=2)
        t.mark_step_completed("s1")
        assert not t.is_complete()
        t.mark_step_completed("s2")
        assert t.is_complete()

    def test_zero_total_steps(self):
        t = ProgressTracker(total_steps=0)  # 实际内部 max(1, 0)=1
        assert t.get_progress() == 0.0


class TestWorkflowEvent:
    def test_to_dict(self):
        e = WorkflowEvent(type=EventType.PROGRESS, workflow_name="x", step_id="s1", progress=0.5)
        d = e.to_dict()
        assert d["type"] == "progress"
        assert d["workflow_name"] == "x"
        assert d["progress"] == 0.5


# ────────── C-066 Library ──────────


class TestTemplateLibrary:
    def test_register_and_get(self):
        lib = TemplateLibrary()
        t = WorkflowTemplate(name="x", description="test")
        lib.register(t)
        assert lib.get("x") is t

    def test_register_empty_name_raises(self):
        lib = TemplateLibrary()
        with pytest.raises(ValueError):
            lib.register(WorkflowTemplate(name=""))

    def test_list_by_category(self):
        lib = TemplateLibrary()
        lib.register(WorkflowTemplate(name="a", category="paper"))
        lib.register(WorkflowTemplate(name="b", category="data"))
        assert len(lib.list()) == 2
        assert len(lib.list(category="paper")) == 1
        assert lib.list(category="paper")[0].name == "a"

    def test_list_by_tag(self):
        lib = TemplateLibrary()
        lib.register(WorkflowTemplate(name="a", tags=["ml", "nlp"]))
        lib.register(WorkflowTemplate(name="b", tags=["ml"]))
        assert len(lib.list(tag="nlp")) == 1
        assert len(lib.list(tag="ml")) == 2

    def test_instantiate_with_params(self):
        lib = TemplateLibrary()
        spec = {
            "name": "x",
            "params": {"topic": {"default": "ml"}},
            "nodes": [{"id": "a"}],
        }
        lib.register(WorkflowTemplate(name="x", spec=spec))
        # 使用 default
        result = lib.instantiate("x", {})
        # params 没改,只覆盖
        assert result["name"] == "x"
        # instantiate 调用后,defaults 已写入 params 字典(全局副作用)
        assert result["params"]["topic"]["default"] == "ml"

    def test_instantiate_unknown_raises(self):
        lib = TemplateLibrary()
        with pytest.raises(ValueError):
            lib.instantiate("nonexistent", {})

    def test_remove(self):
        lib = TemplateLibrary()
        lib.register(WorkflowTemplate(name="x"))
        assert lib.remove("x") is True
        assert lib.remove("x") is False

    def test_load_from_directory(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            (tmp / "wf1.yaml").write_text("name: wf1\ndescription: t1\n", encoding="utf-8")
            (tmp / "wf2.yaml").write_text("name: wf2\ntags: [test]\n", encoding="utf-8")
            (tmp / "not_yaml.txt").write_text("ignore", encoding="utf-8")

            lib = TemplateLibrary()
            count = lib.load_from_directory(str(tmp))
            assert count == 2
            assert lib.get("wf1") is not None
            assert lib.get("wf2") is not None

    def test_load_from_nonexistent_directory(self):
        lib = TemplateLibrary()
        assert lib.load_from_directory("/nonexistent") == 0

    def test_to_dict(self):
        t = WorkflowTemplate(name="x", description="d", tags=["a"])
        d = t.to_dict()
        assert d["name"] == "x"
        assert d["tags"] == ["a"]


# ────────── C-068 IO ──────────


class TestWorkflowIO:
    def test_export_yaml_roundtrip(self):
        spec = {"name": "x", "nodes": [{"id": "a"}]}
        with tempfile.NamedTemporaryFile(suffix=".yaml", mode="w", delete=False) as f:
            path = f.name
        try:
            export_workflow_yaml(spec, path)
            loaded = WorkflowIO.import_yaml(path)
            assert loaded["name"] == "x"
            assert len(loaded["nodes"]) == 1
        finally:
            Path(path).unlink(missing_ok=True)

    def test_import_export_json(self):
        spec = {"name": "x", "nodes": [{"id": "a", "type": "skill"}]}
        with tempfile.NamedTemporaryFile(suffix=".json", mode="w", delete=False) as f:
            path = f.name
        try:
            export_workflow_yaml.__module__  # just to suppress unused
            import json
            Path(path).write_text(json.dumps(spec), encoding="utf-8")
            loaded = import_workflow_json(path)
            assert loaded["name"] == "x"
        finally:
            Path(path).unlink(missing_ok=True)

    def test_import_nonexistent_raises(self):
        with pytest.raises(FileNotFoundError):
            WorkflowIO.import_yaml("/nonexistent.yaml")


# ────────── C-069 Versioning ──────────


class TestWorkflowVersion:
    def test_parse_simple(self):
        v = WorkflowVersion.parse("1.2.3")
        assert v.major == 1
        assert v.minor == 2
        assert v.patch == 3

    def test_parse_with_prefix(self):
        v = WorkflowVersion.parse("v2.0.0")
        assert v.major == 2

    def test_str(self):
        v = WorkflowVersion(1, 2, 3)
        assert str(v) == "1.2.3"

    def test_compare(self):
        assert compare_versions("1.0.0", "1.0.1") < 0
        assert compare_versions("2.0.0", "1.9.9") > 0
        assert compare_versions("1.0.0", "1.0.0") == 0


class TestCompatibility:
    def test_same_major_compatible(self):
        assert is_compatible("1.2.3", "1.5.0") is True

    def test_different_major_incompatible(self):
        assert is_compatible("1.5.0", "2.0.0") is False


class TestVersionRegistry:
    def test_register_and_get_latest(self):
        reg = VersionRegistry()
        reg.register("wf", "1.0.0", {"a": 1})
        reg.register("wf", "1.1.0", {"b": 2})
        latest = reg.get_latest("wf")
        assert latest.version == "1.1.0"

    def test_get_specific_version(self):
        reg = VersionRegistry()
        reg.register("wf", "1.0.0", {"a": 1})
        reg.register("wf", "2.0.0", {"b": 2})
        assert reg.get("wf", "1.0.0")["a"] == 1
        assert reg.get("wf", "2.0.0")["b"] == 2

    def test_list_versions_sorted(self):
        reg = VersionRegistry()
        reg.register("wf", "1.2.0", {})
        reg.register("wf", "1.0.0", {})
        reg.register("wf", "1.1.0", {})
        versions = reg.list_versions("wf")
        assert [v.version for v in versions] == ["1.0.0", "1.1.0", "1.2.0"]

    def test_unknown_name_returns_none(self):
        reg = VersionRegistry()
        assert reg.get("nonexistent", "1.0.0") is None
        assert reg.get_latest("nonexistent") is None