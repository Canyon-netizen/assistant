"""workflows.versioning — 工作流版本管理 (C-069-1)。"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional


@dataclass
class WorkflowVersion:
    """语义化版本。"""
    major: int
    minor: int
    patch: int

    @classmethod
    def parse(cls, version_str: str) -> "WorkflowVersion":
        s = version_str.strip().lstrip("v")
        m = re.match(r"^(\d+)\.(\d+)\.(\d+)$", s)
        if not m:
            raise ValueError(f"invalid version: {version_str}")
        return cls(int(m.group(1)), int(m.group(2)), int(m.group(3)))

    def __str__(self) -> str:
        return f"{self.major}.{self.minor}.{self.patch}"


def compare_versions(v1: str, v2: str) -> int:
    """比较两个语义版本,返回 -1/0/1。"""
    a, b = WorkflowVersion.parse(v1), WorkflowVersion.parse(v2)
    if (a.major, a.minor, a.patch) < (b.major, b.minor, b.patch):
        return -1
    if (a.major, a.minor, a.patch) > (b.major, b.minor, b.patch):
        return 1
    return 0


def is_compatible(v1: str, v2: str) -> bool:
    """主版本号相同即兼容。"""
    return WorkflowVersion.parse(v1).major == WorkflowVersion.parse(v2).major


@dataclass
class VersionEntry:
    version: str
    spec: Dict[str, Any]
    created_at: float = 0.0
    note: str = ""


class VersionRegistry:
    """工作流版本注册表。"""

    def __init__(self) -> None:
        self._registry: Dict[str, List[VersionEntry]] = {}

    def register(self, name: str, version: str, spec: Dict[str, Any], note: str = "") -> None:
        import time
        entry = VersionEntry(
            version=version, spec=spec,
            created_at=time.time(), note=note,
        )
        self._registry.setdefault(name, []).append(entry)

    def get(self, name: str, version: str) -> Optional[Dict[str, Any]]:
        for entry in self._registry.get(name, []):
            if entry.version == version:
                return entry.spec
        return None

    def get_latest(self, name: str) -> Optional[VersionEntry]:
        versions = self._registry.get(name, [])
        if not versions:
            return None
        def _key(v: VersionEntry) -> tuple:
            parsed = WorkflowVersion.parse(v.version)
            return (parsed.major, parsed.minor, parsed.patch)
        return max(versions, key=_key)

    def list_versions(self, name: str) -> List[VersionEntry]:
        versions = self._registry.get(name, [])
        def _key(v: VersionEntry) -> tuple:
            parsed = WorkflowVersion.parse(v.version)
            return (parsed.major, parsed.minor, parsed.patch)
        return sorted(versions, key=_key)

    def list_workflows(self) -> List[str]:
        return list(self._registry.keys())