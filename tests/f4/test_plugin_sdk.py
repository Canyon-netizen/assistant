"""插件 SDK 测试。"""
import pytest
from plugin_sdk import Plugin, tool, hook, collect_tools, collect_hooks
from plugin_sdk.manifest import Manifest, Permission, ToolSpec


class TestPlugin:
    """测试 Plugin 基类。"""

    def test_plugin_defaults(self):
        """测试默认值。"""
        class MyPlugin(Plugin):
            name = "test-plugin"

        p = MyPlugin()
        assert p.name == "test-plugin"
        assert p.version == "0.1.0"

    def test_config_get(self):
        """测试配置获取。"""
        class MyPlugin(Plugin):
            name = "test"

        p = MyPlugin()
        p.ctx = type('obj', (object,), {'config': {'key': 'value'}})()

        assert p.config_get("key") == "value"
        assert p.config_get("missing", "default") == "default"


class TestToolDecorator:
    """测试 @tool 装饰器。"""

    def test_tool_decorator(self):
        """测试工具装饰器。"""
        class MyPlugin(Plugin):
            name = "test"

            @tool(name="greet", description="打招呼")
            def greet(self, who: str = "world"):
                return {"message": f"hello {who}"}

        tools = collect_tools(MyPlugin())
        assert len(tools) == 1
        assert tools[0].name == "greet"
        assert tools[0].description == "打招呼"


class TestHookDecorator:
    """测试 @hook 装饰器。"""

    def test_hook_decorator(self):
        """测试钩子装饰器。"""
        class MyPlugin(Plugin):
            name = "test"

            @hook("chat.message", priority=50)
            def on_message(self, event):
                return event

        hooks = collect_hooks(MyPlugin())
        assert len(hooks) == 1
        assert hooks[0]["topic"] == "chat.message"
        assert hooks[0]["priority"] == 50


class TestManifest:
    """测试清单模型。"""

    def test_create_manifest(self):
        """测试创建清单。"""
        m = Manifest(name="test-plugin", entry="plugin:Plugin")
        assert m.name == "test-plugin"
        assert m.version == "0.1.0"

    def test_validate_name(self):
        """测试名称验证。"""
        from pydantic import ValidationError

        with pytest.raises(ValidationError):
            Manifest(name="Invalid-Name", entry="plugin:Plugin")

    def test_permission_names(self):
        """测试获取权限名称列表。"""
        m = Manifest(
            name="test",
            entry="plugin:Plugin",
            permissions=[
                Permission(name="storage.write", scope="data/*"),
                Permission(name="network.http"),
            ]
        )
        names = m.permission_names()
        assert "storage.write" in names
        assert "network.http" in names


class TestToolSpec:
    """测试工具规范。"""

    def test_tool_spec_creation(self):
        """测试创建工具规范。"""
        spec = ToolSpec(
            name="test",
            description="测试工具",
            parameters={"type": "object"},
            dangerous=True
        )
        assert spec.name == "test"
        assert spec.dangerous is True
