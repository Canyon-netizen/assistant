"""插件文档自动生成。

从插件代码自动生成文档。
"""
from __future__ import annotations

import inspect
from pathlib import Path
from typing import Any, Dict, List

from plugin_sdk.manifest import Manifest


class DocGenerator:
    """文档生成器。"""

    def __init__(self):
        pass

    def generate(self, manifest: Manifest, plugin_class: type) -> Dict[str, Any]:
        """生成插件文档。"""
        doc = {
            "name": manifest.name,
            "version": manifest.version,
            "description": manifest.description,
            "author": manifest.author,
            "permissions": [p.model_dump() for p in manifest.permissions],
            "tools": [],
            "hooks": [],
        }

        # 从类中提取工具文档
        for name in dir(plugin_class):
            attr = getattr(plugin_class, name)
            # 检查是否是工具
            if hasattr(attr, "__assistant_tool__"):
                tool_spec = attr.__assistant_tool__
                doc["tools"].append({
                    "name": tool_spec.name,
                    "description": tool_spec.description,
                    "parameters": tool_spec.parameters,
                })
            # 检查是否是钩子
            elif hasattr(attr, "__assistant_hook__"):
                hook_meta = attr.__assistant_hook__
                doc["hooks"].append({
                    "topic": hook_meta["topic"],
                    "priority": hook_meta["priority"],
                    "description": attr.__doc__ or "",
                })

        return doc

    def generate_markdown(self, doc: Dict[str, Any]) -> str:
        """生成 Markdown 文档。"""
        md = f"# {doc['name']}\n\n"
        md += f"版本: {doc['version']}\n\n"
        md += f"{doc['description']}\n\n"

        if doc.get("author"):
            md += f"作者: {doc['author']}\n\n"

        if doc.get("permissions"):
            md += "## 权限\n\n"
            for perm in doc["permissions"]:
                md += f"- `{perm['name']}`: {perm.get('reason', '')} ({perm.get('scope', '*')})\n"
            md += "\n"

        if doc.get("tools"):
            md += "## 工具\n\n"
            for tool in doc["tools"]:
                md += f"### {tool['name']}\n\n"
                md += f"{tool.get('description', '')}\n\n"
                if tool.get("parameters"):
                    md += "参数:\n\n"
                    params = tool["parameters"]
                    for pname, pdef in params.get("properties", {}).items():
                        required = pname in params.get("required", [])
                        md += f"- `{pname}`: {pdef.get('description', '')} {'(必填)' if required else ''}\n"
            md += "\n"

        if doc.get("hooks"):
            md += "## 钩子\n\n"
            for hook in doc["hooks"]:
                md += f"- `{hook['topic']}` (优先级: {hook['priority']})\n"
                md += f"  - {hook.get('description', '')}\n"
            md += "\n"

        return md


# 全局实例
doc_generator = DocGenerator()
