"""assistant-plugin-sdk — 开发插件的唯一依赖。

最小可用示例：

    from plugin_sdk import Plugin, tool, hook

    class MyPlugin(Plugin):
        name = "hello-plugin"

        @tool(name="hello", description="打个招呼")
        def hello(self, who: str = "world") -> dict:
            return {"message": f"hello {who}"}

        @hook("chat.message")
        def on_message(self, event):
            return {"seen": event["payload"]["text"][:20]}
"""
from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional

from plugin_sdk.manifest import (
    SDK_API_VERSION, Manifest, Permission, ToolSpec, UIExtensionSpec,
)

__version__ = "0.1.0"
__all__ = [
    "Plugin", "tool", "hook", "collect_tools", "collect_hooks",
    "Manifest", "Permission", "ToolSpec", "UIExtensionSpec", "SDK_API_VERSION",
    "PluginContext",
]


class PluginContext:
    """宿主注入给插件的运行时能力集合（由宿主构造，插件只读）。

    真实实现见 host 侧 app/backend/services/plugins/context.py；
    这里只定义协议，保证插件代码不依赖宿主内部模块。
    """

    def __init__(self, *, plugin_name: str, config: Dict[str, Any],
                 storage: Any = None, logger: Any = None, http: Any = None):
        self.plugin_name = plugin_name
        self.config = config
        self.storage = storage
        self.logger = logger
        self.http = http


class Plugin:
    """所有插件的基类。子类只需覆写 name / version 与若干 @tool / @hook。"""

    name: str = "unnamed"
    version: str = "0.1.0"
    description: str = ""

    # 宿主在实例化后注入；插件不要自行构造 PluginContext
    ctx: Optional[PluginContext] = None
    _declared_tools: Dict[str, "ToolSpec"] = {}

    # ── 生命周期钩子（可选覆写） ──
    def on_load(self) -> None:
        """插件被加载后调用。适合初始化资源。抛异常会导致加载失败。"""

    def on_unload(self) -> None:
        """插件卸载前调用。必须释放所有资源（线程/连接/文件句柄）。"""

    def on_config_changed(self, new_config: Dict[str, Any]) -> None:
        """配置变更时调用。"""

    # ── 便捷访问器 ──
    def log(self, message: str) -> None:
        if self.ctx and self.ctx.logger:
            self.ctx.logger.info("[%s] %s", self.ctx.plugin_name, message)

    def config_get(self, key: str, default: Any = None) -> Any:
        return (self.ctx.config.get(key, default) if self.ctx and self.ctx.config else default)

    def storage_get(self, key: str, default: Any = None) -> Any:
        if not self.ctx or not self.ctx.storage:
            return default
        return self.ctx.storage.get(key, default)

    def storage_set(self, key: str, value: Any) -> None:
        if self.ctx and self.ctx.storage:
            self.ctx.storage.set(key, value)


def tool(name: Optional[str] = None, description: str = "",
         parameters: Optional[Dict[str, Any]] = None, dangerous: bool = False):
    """把一个方法注册为工具。

    工具是插件对外的唯一"动作"入口，宿主会据此生成 ToolSpec 供 LLM 调用。
    """
    def decorate(fn: Callable) -> Callable:
        spec = ToolSpec(name=name or fn.__name__, description=description or (fn.__doc__ or ""),
                        parameters=parameters or {}, dangerous=dangerous)
        fn.__assistant_tool__ = spec
        return fn
    return decorate


def hook(topic: str, priority: int = 100):
    """订阅宿主事件。priority 越小越先执行。"""
    def decorate(fn: Callable) -> Callable:
        fn.__assistant_hook__ = {"topic": topic, "priority": priority}
        return fn
    return decorate


def collect_tools(plugin: Plugin) -> List[ToolSpec]:
    """扫描实例上被 @tool 标记的方法（含继承链）。"""
    out: List[ToolSpec] = []
    for klass in reversed(type(plugin).__mro__):
        for attr in vars(klass).values():
            spec = getattr(attr, "__assistant_tool__", None)
            if isinstance(spec, ToolSpec):
                out.append(spec)
    return out


def collect_hooks(plugin: Plugin) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for klass in reversed(type(plugin).__mro__):
        for name, attr in vars(klass).items():
            meta = getattr(attr, "__assistant_hook__", None)
            if meta:
                out.append({**meta, "method": name})
    return out
