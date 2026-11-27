"""插件动态加载器。

基于 importlib 动态加载插件。
"""
from __future__ import annotations

import importlib
import importlib.util
import logging
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from plugin_sdk.manifest import Manifest

logger = logging.getLogger(__name__)


class PluginLoadError(Exception):
    """插件加载错误。"""
    pass


class PluginLoader:
    """插件动态加载器。"""

    def __init__(self):
        self._loaded_plugins: Dict[str, Any] = {}
        self._manifests: Dict[str, Manifest] = {}

    def load_from_directory(self, plugin_dir: Path) -> Any:
        """从目录加载插件。"""
        manifest_path = plugin_dir / "plugin.yaml"
        if not manifest_path.exists():
            raise PluginLoadError(f"找不到清单文件: {manifest_path}")

        manifest = Manifest.from_yaml(str(manifest_path))
        return self.load_manifest(manifest, plugin_dir)

    def load_manifest(self, manifest: Manifest, plugin_dir: Path) -> Any:
        """根据清单加载插件。"""
        name = manifest.name

        # 解析 entry
        module_name, _, cls_name = manifest.entry.partition(":")
        if not module_name or not cls_name:
            raise PluginLoadError(f"无效的 entry: {manifest.entry}")

        # 加载模块
        module = self._import_module(plugin_dir, module_name)

        # 获取插件类
        if not hasattr(module, cls_name):
            raise PluginLoadError(f"模块 {module_name} 中找不到类 {cls_name}")
        plugin_class = getattr(module, cls_name)

        # 实例化
        plugin = plugin_class()
        plugin._declared_tools = {t.name: t for t in manifest.tools}

        self._loaded_plugins[name] = plugin
        self._manifests[name] = manifest

        return plugin

    def _import_module(self, plugin_dir: Path, module_name: str) -> Any:
        """导入模块。"""
        # 添加到 sys.path
        plugin_path = str(plugin_dir)
        if plugin_path not in sys.path:
            sys.path.insert(0, plugin_path)

        try:
            return importlib.import_module(module_name)
        except ImportError as e:
            raise PluginLoadError(f"无法导入模块 {module_name}: {e}") from e
        finally:
            if plugin_path in sys.path:
                sys.path.remove(plugin_path)

    def load_from_entry_point(self, entry_point: str) -> Any:
        """从 entry point 加载插件。"""
        module_name, _, cls_name = entry_point.partition(":")
        try:
            spec = importlib.util.find_spec(module_name)
            if spec is None:
                raise PluginLoadError(f"找不到模块: {module_name}")
            module = importlib.util.module_from_spec(spec)
            sys.modules[module_name] = module
            spec.loader.exec_module(module)
        except Exception as e:
            raise PluginLoadError(f"加载失败: {entry_point}: {e}") from e

        if not hasattr(module, cls_name):
            raise PluginLoadError(f"找不到类: {cls_name}")

        plugin_class = getattr(module, cls_name)
        return plugin_class()

    def discover_from_entry_points(self) -> Dict[str, Any]:
        """从 entry points 发现并加载插件。"""
        from importlib.metadata import entry_points
        plugins = {}

        try:
            eps = entry_points(group="assistant.plugins")
            for ep in eps:
                try:
                    plugin = self.load_from_entry_point(ep.value)
                    name = getattr(plugin, "name", ep.name)
                    plugins[name] = plugin
                except PluginLoadError as e:
                    logger.warning(f"加载插件失败 {ep.name}: {e}")
        except Exception as e:
            logger.warning(f"发现插件失败: {e}")

        return plugins

    def unload(self, plugin_name: str) -> bool:
        """卸载插件。"""
        if plugin_name in self._loaded_plugins:
            plugin = self._loaded_plugins.pop(plugin_name)
            # 调用卸载钩子
            if hasattr(plugin, "on_unload"):
                try:
                    plugin.on_unload()
                except Exception as e:
                    logger.warning(f"插件卸载时出错: {plugin_name}: {e}")
            return True
        return False

    def get_loaded(self, plugin_name: str) -> Optional[Any]:
        """获取已加载的插件。"""
        return self._loaded_plugins.get(plugin_name)

    def list_loaded(self) -> List[str]:
        """列出已加载的插件。"""
        return list(self._loaded_plugins.keys())

    def get_manifest(self, plugin_name: str) -> Optional[Manifest]:
        """获取插件清单。"""
        return self._manifests.get(plugin_name)


# 全局实例
plugin_loader = PluginLoader()
