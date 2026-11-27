"""workflows.io — 工作流导入/导出 (C-068-1)。"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Union

import yaml


def export_workflow_yaml(spec: Dict[str, Any], target: Union[str, Path]) -> None:
    """导出 spec 为 YAML 文件。"""
    path = Path(target)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        yaml.safe_dump(spec, allow_unicode=True, sort_keys=False, default_flow_style=False),
        encoding="utf-8",
    )


def export_workflow_json(spec: Dict[str, Any], target: Union[str, Path]) -> None:
    """导出 spec 为 JSON 文件。"""
    path = Path(target)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(spec, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def import_workflow_json(source: Union[str, Path]) -> Dict[str, Any]:
    """从 JSON 文件导入。"""
    path = Path(source)
    if not path.exists():
        raise FileNotFoundError(f"file not found: {path}")
    return json.loads(path.read_text(encoding="utf-8"))


class WorkflowIO:
    """工作流 IO 工具类。"""

    @staticmethod
    def import_yaml(source: Union[str, Path]) -> Dict[str, Any]:
        path = Path(source)
        if not path.exists():
            raise FileNotFoundError(f"file not found: {path}")
        return yaml.safe_load(path.read_text(encoding="utf-8"))

    @staticmethod
    def export_yaml(spec: Dict[str, Any], target: Union[str, Path]) -> None:
        export_workflow_yaml(spec, target)

    @staticmethod
    def import_json(source: Union[str, Path]) -> Dict[str, Any]:
        return import_workflow_json(source)

    @staticmethod
    def export_json(spec: Dict[str, Any], target: Union[str, Path]) -> None:
        export_workflow_json(spec, target)

    @staticmethod
    def convert_format(source: Union[str, Path], target: Union[str, Path]) -> None:
        """按扩展名自动转换 YAML ↔ JSON。"""
        spec = import_workflow_json(source) if str(source).endswith(".json") else WorkflowIO.import_yaml(source)
        if str(target).endswith(".json"):
            export_workflow_json(spec, target)
        else:
            export_workflow_yaml(spec, target)