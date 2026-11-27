"""workflows.library — 工作流模板库 (C-066-1)。"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml


@dataclass
class WorkflowTemplate:
    name: str
    description: str = ""
    category: str = "general"
    tags: List[str] = field(default_factory=list)
    spec: Dict[str, Any] = field(default_factory=dict)
    source_path: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "category": self.category,
            "tags": list(self.tags),
            "source_path": self.source_path,
        }


class TemplateLibrary:
    """工作流模板库 - 加载/查询/实例化模板。"""

    def __init__(self) -> None:
        self._templates: Dict[str, WorkflowTemplate] = {}

    def register(self, template: WorkflowTemplate) -> None:
        if not template.name:
            raise ValueError("template name 不能为空")
        self._templates[template.name] = template

    def load_from_directory(self, directory: str, pattern: str = "*.yaml") -> int:
        """从目录加载所有 YAML 文件作为模板。"""
        path = Path(directory)
        if not path.exists():
            return 0
        count = 0
        for file in path.glob(pattern):
            template = self._load_template_file(file)
            if template is not None:
                self.register(template)
                count += 1
        return count

    @staticmethod
    def _load_template_file(file: Path) -> Optional[WorkflowTemplate]:
        try:
            data = yaml.safe_load(file.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                return None
            return WorkflowTemplate(
                name=data.get("name") or file.stem,
                description=data.get("description", ""),
                category=data.get("category", "general"),
                tags=list(data.get("tags") or []),
                spec=data,
                source_path=str(file),
            )
        except (OSError, UnicodeError, yaml.YAMLError, TypeError, ValueError):
            return None

    def get(self, name: str) -> Optional[WorkflowTemplate]:
        return self._templates.get(name)

    def list(self, category: Optional[str] = None, tag: Optional[str] = None) -> List[WorkflowTemplate]:
        result = list(self._templates.values())
        if category:
            result = [t for t in result if t.category == category]
        if tag:
            result = [t for t in result if tag in t.tags]
        return result

    def instantiate(self, name: str, params: Dict[str, Any]) -> Dict[str, Any]:
        """用 params 实例化模板 spec(覆盖 params 默认值)。"""
        template = self.get(name)
        if template is None:
            raise ValueError(f"template '{name}' not found")
        spec = dict(template.spec)
        existing_params = spec.get("params") or {}
        for k, v in existing_params.items():
            if isinstance(v, dict) and "default" in v and k not in params:
                params[k] = v["default"]
        spec["params"] = existing_params
        return spec

    def remove(self, name: str) -> bool:
        return self._templates.pop(name, None) is not None