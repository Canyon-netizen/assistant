"""插件项目脚手架模板。

提供插件项目生成功能。
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict

MANIFEST_TEMPLATE = """name: {{name}}
version: 0.1.0
sdk_api: ">=1.0"
description: {{description}}
author: {{author}}
license: MIT
entry: plugin:Plugin
python_requires: ">=3.10"

permissions:
  - name: storage.write
    scope: "plugin-data/*"
    reason: 保存插件自身的数据

hooks: []
ui_extensions: []

settings_schema:
  type: object
  properties:
    greeting:
      type: string
      title: 问候语
      default: "你好"
"""

PLUGIN_TEMPLATE = '''"""{{name}} — {{description}}"""
from __future__ import annotations

from plugin_sdk import Plugin as BasePlugin, hook, tool


class Plugin(BasePlugin):
    name = "{{name}}"
    version = "0.1.0"
    description = "{{description}}"

    def on_load(self) -> None:
        self.log("插件已加载")

    def on_unload(self) -> None:
        self.log("插件已卸载")

    @tool(
        name="greet",
        description="根据名字生成问候语",
        parameters={
            "type": "object",
            "properties": {"who": {"type": "string", "description": "对象名字"}},
            "required": ["who"],
        },
    )
    def greet(self, who: str) -> dict:
        greeting = self.config_get("greeting", "你好")
        return {"message": f"{greeting}, {who}!"}

    @hook("chat.message")
    def on_chat_message(self, event: dict) -> dict:
        """每条聊天消息都会触发；返回 None 表示不干预。"""
        text = event.get("payload", {}).get("text", "")
        return {"length": len(text)}
'''

TEST_TEMPLATE = '''"""{{name}} 的最小测试。运行：pytest -q"""
from plugin import Plugin


def test_tool_greet():
    p = Plugin()
    assert p.greet("世界")["message"].endswith("世界!")


def test_plugin_metadata():
    assert Plugin.name == "{{name}}"
'''

PYPROJECT_TEMPLATE = """[build-system]
requires = ["setuptools>=68"]
build-backend = "setuptools.build_meta"

[project]
name = "assistant-plugin-{{name}}"
version = "0.1.0"
description = "{{description}}"
requires-python = ">=3.10"
dependencies = ["assistant-plugin-sdk>=0.1.0"]

[project.entry-points."assistant.plugins"]
{{name}} = "plugin:Plugin"

[tool.setuptools]
py-modules = ["plugin"]
"""

README_TEMPLATE = """# {{name}}

{{description}}

## 开发

```bash
pip install -e .
assistant-plugin validate --path .
assistant-plugin test --path .
```

## 打包发布

```bash
assistant-plugin pack --path .        # 生成 dist/*.whl
```
"""

FILES = {
    "plugin.yaml": MANIFEST_TEMPLATE,
    "plugin.py": PLUGIN_TEMPLATE,
    "pyproject.toml": PYPROJECT_TEMPLATE,
    "test_plugin.py": TEST_TEMPLATE,
    "README.md": README_TEMPLATE,
}


def render(template: str, values: Dict[str, Any]) -> str:
    """渲染模板。"""
    def sub(m):
        key = m.group(1).strip()
        if key not in values:
            raise KeyError(f"模板变量未提供: {key}")
        return str(values[key])
    return re.sub(r"\{\{\s*(\w+)\s*\}\}", sub, template)


def create_project(target: Path, *, name: str, description: str = "一个插件",
                   author: str = "") -> Dict[str, Path]:
    """创建插件项目。"""
    if target.exists() and any(target.iterdir()):
        raise FileExistsError(f"目录非空: {target}")
    target.mkdir(parents=True, exist_ok=True)
    values = {"name": name, "description": description, "author": author}
    written: Dict[str, Path] = {}
    for rel, tpl in FILES.items():
        path = target / rel
        path.write_text(render(tpl, values), encoding="utf-8")
        written[rel] = path
    (target / "tests").mkdir(exist_ok=True)
    (target / "tests" / "__init__.py").write_text("", encoding="utf-8")
    return written
