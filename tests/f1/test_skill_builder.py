"""
Tests for Skill Builder module

F1 Skill 自建模块测试用例
"""

import pytest
import yaml
from skills.skill_builder.editor import SkillEditor, TriggerType, ResponseType, ActionType
from skills.skill_builder.validator import YAMLValidator
from skills.skill_builder.ai_describer import AIDescriber
from skills.skill_builder.conversational import ConversationalExtractor, ConversationState
from skills.skill_builder.test_runner import TestRunner, TestResult
from skills.skill_builder.debugger import SkillDebugger, DebugState
from skills.skill_builder.templates import TemplateLibrary
from skills.skill_builder.version import VersionManager
from skills.skill_builder.sandbox import SkillSandbox, PythonSandbox, ExecutionResult
from skills.skill_builder.permissions import PermissionManager, PermissionType, PermissionStatus


class TestSkillEditor:
    """Skill Editor 测试"""

    def test_create_editor(self):
        editor = SkillEditor()
        assert editor.config.name == ""
        assert editor.config.version == "1.0.0"

    def test_update_field(self):
        editor = SkillEditor()
        editor.update_field("name", "test-skill")
        assert editor.config.name == "test-skill"

    def test_add_action(self):
        editor = SkillEditor()
        editor.add_action(ActionType.HTTP, {"url": "https://api.example.com"})
        assert len(editor.config.actions) == 1
        assert editor.config.actions[0].action_type == ActionType.HTTP

    def test_validate_valid(self):
        editor = SkillEditor()
        editor.update_field("name", "test-skill")
        editor.update_field("trigger_pattern", "hello")
        editor.update_field("response_template", "Hello {{.user_input}}")
        is_valid, errors = editor.validate()
        assert is_valid
        assert len(errors) == 0

    def test_validate_invalid_name(self):
        editor = SkillEditor()
        editor.update_field("name", "Invalid-Name!")
        is_valid, errors = editor.validate()
        assert not is_valid

    def test_get_yaml(self):
        editor = SkillEditor()
        editor.update_field("name", "test-skill")
        yaml_content = editor.get_yaml()
        assert "test-skill" in yaml_content

    def test_load_from_yaml(self):
        yaml_content = """name: test-skill
version: 1.0.0
description: Test
trigger:
  type: keyword
  pattern: hello
response:
  type: text
  template: Hi
"""
        editor = SkillEditor()
        result = editor.load_from_yaml(yaml_content)
        assert result
        assert editor.config.name == "test-skill"


class TestYAMLValidator:
    """YAML Validator 测试"""

    def test_valid_yaml(self):
        validator = YAMLValidator()
        yaml_content = """name: test-skill
version: 1.0.0
trigger:
  type: keyword
  pattern: hello
response:
  type: text
  template: Hi
"""
        is_valid, data, errors = validator.validate(yaml_content)
        assert is_valid
        assert data is not None

    def test_invalid_yaml_syntax(self):
        validator = YAMLValidator()
        yaml_content = "name: test\n  invalid: indent"
        is_valid, data, errors = validator.validate(yaml_content)
        assert not is_valid

    def test_missing_required_field(self):
        validator = YAMLValidator()
        yaml_content = """name: test-skill
trigger:
  type: keyword
"""
        is_valid, data, errors = validator.validate(yaml_content)
        assert not is_valid


class TestAIDescriber:
    """AI Describer 测试"""

    def test_generate_fallback(self):
        describer = AIDescriber()
        result = describer.generate("创建一个天气查询的 Skill")
        assert result.name == "weather-query"

    def test_generate_custom_name(self):
        describer = AIDescriber()
        result = describer.generate("创建一个计算器 Skill")
        assert "calculator" in result.name or "skill" in result.name


class TestConversationalExtractor:
    """Conversational Extractor 测试"""

    def test_create_session(self):
        extractor = ConversationalExtractor()
        result = extractor.create_session("test-session")
        assert result["session_id"] == "test-session"
        assert result["state"] == "greeting"

    def test_process_message(self):
        extractor = ConversationalExtractor()
        extractor.create_session("test-session")
        result = extractor.process_message("test-session", "我想创建一个天气查询的 Skill")
        assert "message" in result
        assert result["state"] in [s.value for s in ConversationState]

    def test_get_session(self):
        extractor = ConversationalExtractor()
        extractor.create_session("test-session")
        session = extractor.get_session("test-session")
        assert session is not None

    def test_reset_session(self):
        extractor = ConversationalExtractor()
        extractor.create_session("test-session")
        result = extractor.reset_session("test-session")
        assert result


class TestTestRunner:
    """Test Runner 测试"""

    def test_run_test_sync(self):
        from skills.skill_builder.test_runner import run_test_sync
        yaml_content = """name: test-skill
version: 1.0.0
trigger:
  type: keyword
  pattern: hello
response:
  type: text
  template: Hi {{.user_input}}
"""
        test_cases = [
            {"name": "test1", "input_text": "hello world", "expected_trigger": True}
        ]
        report = run_test_sync(yaml_content, test_cases)
        assert report.total == 1


class TestSkillDebugger:
    """Skill Debugger 测试"""

    def test_create_session(self):
        debugger = SkillDebugger()
        yaml_content = """name: test-skill
trigger:
  type: keyword
  pattern: hello
response:
  type: text
  template: Hi
"""
        session = debugger.create_session("debug-1", yaml_content, "hello world")
        assert session.session_id == "debug-1"

    def test_set_breakpoint(self):
        debugger = SkillDebugger()
        debugger.create_session("debug-1", "name: test\n", "test")
        result = debugger.set_breakpoint("debug-1", 1)
        assert result


class TestTemplateLibrary:
    """Template Library 测试"""

    def test_get_all_templates(self):
        library = TemplateLibrary()
        templates = library.get_all()
        assert len(templates) >= 20

    def test_get_by_id(self):
        library = TemplateLibrary()
        template = library.get_by_id("weather-query")
        assert template is not None
        assert template.name == "天气查询"

    def test_search(self):
        library = TemplateLibrary()
        results = library.search("天气")
        assert len(results) > 0

    def test_get_categories(self):
        library = TemplateLibrary()
        categories = library.get_categories()
        assert len(categories) > 0


class TestVersionManager:
    """Version Manager 测试"""

    def test_create_version(self, tmp_path):
        manager = VersionManager(str(tmp_path / "versions"))
        version = manager.create_version("test-skill", "name: test\n", "initial")
        assert version.skill_id == "test-skill"

    def test_get_versions(self, tmp_path):
        manager = VersionManager(str(tmp_path / "versions"))
        manager.create_version("test-skill", "name: test\n", "v1")
        versions = manager.get_versions("test-skill")
        assert len(versions) >= 1


class TestPythonSandbox:
    """Python Sandbox 测试"""

    def test_safe_code(self):
        sandbox = PythonSandbox()
        result = sandbox.execute("print('hello')")
        assert result["result"] == "success"

    def test_forbidden_import(self):
        sandbox = PythonSandbox()
        result = sandbox.execute("import os")
        assert result["result"] == "forbidden"

    def test_timeout(self):
        sandbox = PythonSandbox()
        result = sandbox.execute("import time; time.sleep(10)", timeout=1)
        assert result["result"] == "timeout"


class TestSkillSandbox:
    """Skill Sandbox 测试"""

    def test_execute_http_action(self):
        sandbox = SkillSandbox()
        result = sandbox.execute_action({
            "type": "http",
            "params": {"url": "https://api.example.com"}
        })
        assert "result" in result


class TestPermissionManager:
    """Permission Manager 测试"""

    def test_request_permission(self):
        manager = PermissionManager()
        permission = manager.request_permission(
            "test-skill",
            PermissionType.NETWORK,
            "user1",
            "需要访问天气API"
        )
        assert permission.status == PermissionStatus.PENDING

    def test_approve_permission(self):
        manager = PermissionManager()
        permission = manager.request_permission(
            "test-skill",
            PermissionType.NETWORK,
            "user1",
            "需要访问天气API"
        )
        result = manager.approve_permission(permission.permission_id, "admin")
        assert result
        assert permission.status == PermissionStatus.APPROVED

    def test_check_permission(self):
        manager = PermissionManager()
        permission = manager.request_permission(
            "test-skill",
            PermissionType.NETWORK,
            "user1",
            "需要访问天气API"
        )
        manager.approve_permission(permission.permission_id, "admin")
        assert manager.check_permission("test-skill", PermissionType.NETWORK)


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
