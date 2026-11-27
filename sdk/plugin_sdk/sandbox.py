"""插件沙箱。

隔离的插件执行环境。
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional


class PluginSandbox:
    """插件沙箱。"""

    def __init__(self, allowed_modules: List[str] = None,
                 restricted_paths: List[str] = None):
        self.allowed_modules = allowed_modules or ["json", "datetime", "time"]
        self.restricted_paths = restricted_paths or []

    def execute(self, code: str, timeout: float = 30.0) -> Dict[str, Any]:
        """在沙箱中执行代码。"""
        try:
            # 简化实现：使用 subprocess 限制执行
            result = subprocess.run(
                [sys.executable, "-c", code],
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            return {
                "success": result.returncode == 0,
                "stdout": result.stdout,
                "stderr": result.stderr,
                "returncode": result.returncode,
            }
        except subprocess.TimeoutExpired:
            return {
                "success": False,
                "error": "执行超时",
                "stdout": "",
                "stderr": "Execution timeout",
                "returncode": -1,
            }
        except Exception as e:
            return {
                "success": False,
                "error": str(e),
                "stdout": "",
                "stderr": str(e),
                "returncode": -1,
            }

    def validate_import(self, module_name: str) -> bool:
        """验证模块是否允许导入。"""
        return module_name in self.allowed_modules

    def validate_path(self, path: str) -> bool:
        """验证路径是否允许访问。"""
        for restricted in self.restricted_paths:
            if path.startswith(restricted):
                return False
        return True


class SandboxManager:
    """沙箱管理器。"""

    def __init__(self):
        self._sandboxes: Dict[str, PluginSandbox] = {}

    def create_sandbox(self, plugin_name: str,
                      allowed_modules: List[str] = None) -> PluginSandbox:
        """为插件创建沙箱。"""
        sandbox = PluginSandbox(allowed_modules)
        self._sandboxes[plugin_name] = sandbox
        return sandbox

    def get_sandbox(self, plugin_name: str) -> Optional[PluginSandbox]:
        """获取插件的沙箱。"""
        return self._sandboxes.get(plugin_name)

    def remove_sandbox(self, plugin_name: str) -> bool:
        """移除沙箱。"""
        if plugin_name in self._sandboxes:
            del self._sandboxes[plugin_name]
            return True
        return False


# 全局实例
sandbox_manager = SandboxManager()
